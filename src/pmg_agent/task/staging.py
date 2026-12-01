import copy
import json
import os
from pathlib import PurePosixPath
import shutil

from .delivery import checked_relative, delivery_diagnostics, digest, reject_links, sbs_dependencies


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def safe_task_path(path):
    """Reject links (including Windows junctions) before creating or copying files."""
    return reject_links(path)


def staged_file(base, name):
    checked_relative(name, ('invalid staging relative path', 'staging path escapes or is not normalized', 'invalid Windows staging path'))
    return safe_task_path(base / name)


def _evidence_destination(name, attempt):
    """Map evidence/<x>/... to evidence/attempt-{n}/material/...; other paths are unchanged."""
    parts = PurePosixPath(name).parts
    return (f'evidence/attempt-{attempt}/material/' + '/'.join(parts[2:])
            if parts[0].casefold() == 'evidence' else name)


def _merge_sessions(*groups):
    """Dedupe sessions by id; later groups win."""
    return list({item['id']: item for group in groups for item in group}.values())


def collect_delivery(staging, case, candidate, initial, attempt=1):
    """Preflight the entire declared handoff before copying any artifacts."""
    staging = safe_task_path(staging).resolve()
    case = safe_task_path(case).resolve()
    if staging.is_relative_to(case) or case.is_relative_to(staging):
        raise ValueError('staging and the final case must not be the same or contain each other')
    if candidate['agent'] != initial['agent'] or candidate['stem'] != initial['stem'] or candidate['input'] != initial['input']:
        raise ValueError('agent changed the case stem or input provenance')
    if candidate['pmg']['path'] not in (None, f'{initial["stem"]}.sbs') or candidate['images']['render'] not in (None, 'render.png'):
        raise ValueError('agent did not deliver the expected SBS and render.png')
    if candidate['images']['reference'] != initial['images']['reference'] or candidate['images']['comparison'] is not None:
        raise ValueError('reference image and comparison are managed by the runner')
    if candidate['sessions'] != initial['sessions']:
        raise ValueError('agent sessions are archived by the runner')
    names = [name for name in (candidate['pmg']['path'], candidate['images']['render']) if name]
    if any(name.split('/')[0].casefold() == 'evidence' for name in candidate['pmg']['dependencies']):
        raise ValueError('SBS dependencies must not be in the evidence directory')
    names.extend(candidate['pmg']['dependencies'])
    for check in candidate['validation'].values():
        names.extend(check['evidence'])
    files = {}
    reserved = {'manifest.json', 'usage.json', 'comparison.png', initial['images']['reference'].casefold(), 'sessions'}
    for name in names:
        source = staged_file(staging, name)
        parts = PurePosixPath(name).parts
        destination = staged_file(case, _evidence_destination(name, attempt))
        if parts[0].casefold() in reserved or (parts[0].casefold() == 'evidence' and
                                               (len(parts) < 3 or parts[1] != 'material')):
            raise ValueError(f'manifest must not overwrite runner artifacts: {name}')
        if not source.is_file():
            raise ValueError(f'staging artifact does not exist: {name}')
        key = name.casefold()
        if key in files and files[key][0] != source:
            raise ValueError(f'delivery path case conflict: {name}')
        if destination.exists() and not destination.is_file():
            raise ValueError(f'delivery target is not a file: {name}')
        if destination.exists() and os.path.samefile(source, destination):
            raise ValueError(f'delivery source and target are the same: {name}')
        for parent in destination.parents:
            if parent == case.parent:
                break
            if parent.exists() and not parent.is_dir():
                raise ValueError(f'delivery target parent is not a directory: {name}')
        files[key] = (source, destination)
    for name in files:
        if any(parent.as_posix().casefold() in files for parent in PurePosixPath(name).parents if parent.as_posix() != '.'):
            raise ValueError(f'delivery file conflicts with a directory: {name}')
    # Preserve the same relative layout. Absolute workspace references are rejected,
    # not rewritten: rewriting would invalidate the agent's saved/compiled evidence.
    if candidate['pmg']['path']:
        sbs_dependencies(staging, candidate['pmg']['path'], candidate['pmg']['dependencies'])
    for source, destination in files.values():
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    for check in candidate['validation'].values():
        check['evidence'] = [files[name.casefold()][1].relative_to(case).as_posix() for name in check['evidence']]
    return [destination.relative_to(case).as_posix() for _, destination in files.values()]


def restore_managed_fields(candidate, initial):
    """Reset runner-managed manifest fields the agent changed; return their names."""
    if not isinstance(candidate, dict):
        return []
    restored = []
    for key in ('schema_version', 'agent', 'stem', 'input', 'sessions'):
        if candidate.get(key) != initial[key]:
            candidate[key] = copy.deepcopy(initial[key])
            restored.append(key)
    for section, keys in (('run', ('model', 'mode', 'backend', 'started_at', 'attempts', 'timeout_seconds',
                                   'max_rounds', 'evaluator')),
                          ('images', ('reference', 'comparison'))):
        if not isinstance(candidate.get(section), dict):
            candidate[section] = copy.deepcopy(initial[section])
            restored.append(section)
            continue
        for key in keys:
            if candidate[section].get(key) != initial[section].get(key):
                if key in initial[section]:
                    candidate[section][key] = copy.deepcopy(initial[section][key])
                else:
                    candidate[section].pop(key, None)
                restored.append(f'{section}.{key}')
    # Visual acceptance comes from the last round record, never from the agent's manifest.
    validation = candidate.get('validation')
    if isinstance(validation, dict) and validation.get('visual') != initial['validation']['visual']:
        validation['visual'] = copy.deepcopy(initial['validation']['visual'])
        restored.append('validation.visual')
    return restored


def collect_staged_manifest(staging, case, run, initial, attempt):
    agent_manifest = staged_file(staging, 'manifest.json')
    (run / 'manifest-agent.json').write_bytes(agent_manifest.read_bytes())
    try:
        candidate = json.loads(agent_manifest.read_text(encoding='utf-8-sig'))
    except (ValueError, UnicodeError) as error:
        write_json(run / 'delivery-check.json', {'errors': [f'{type(error).__name__}: {error}'],
                                                'scope': 'unreadable agent manifest; no artifacts collected'})
        raise
    restored = restore_managed_fields(candidate, initial)
    diagnostics = delivery_diagnostics(staging, candidate)
    if restored:
        # Runner-owned values are not agent output; restore them and keep a record.
        diagnostics['restored_fields'] = restored
    write_json(run / 'delivery-check.json', diagnostics)
    if diagnostics['errors']:
        raise ValueError('delivery check failed: ' + '; '.join(diagnostics['errors']))
    names = {name for name in (candidate['pmg']['path'], candidate['images']['render']) if name}
    names.update(candidate['pmg']['dependencies'])
    for check in candidate['validation'].values():
        names.update(check['evidence'])
    collected = collect_delivery(staging, case, candidate, initial, attempt)
    sources = {}
    for name in names:
        destination = _evidence_destination(name, attempt)
        source = staged_file(staging, name)
        if digest(source) != digest(staged_file(case, destination)):
            raise ValueError(f'delivered copy content mismatch: {name}')
        sources[name] = destination
    # delivery-check.json is rewritten after collection, so the reset fields are kept here too.
    write_json(run / 'collection.json', {'staging': staging.as_posix(), 'sources': sources,
                                        'restored_fields': restored, 'source_cleanup': 'pending',
                                        'sha256': {name: digest(case / name) for name in collected}})
    return candidate


def finish_delivery_move(staging, case, run):
    """Only remove declared sources after the task's collection and checks succeed."""
    record = json.loads((run / 'collection.json').read_text(encoding='utf-8'))
    files = []
    for name, destination in record['sources'].items():
        source = staged_file(staging, name)
        target = staged_file(case, destination)
        expected = record['sha256'][destination]
        if source.resolve() == target.resolve() or (target.exists() and os.path.samefile(source, target)):
            raise ValueError(f'delivery source and target are the same: {name}')
        if digest(source) != expected or digest(target) != expected:
            raise ValueError(f'delivery content changed before the move: {name}')
        files.append((source, target))
    try:
        for source, _ in files:
            safe_task_path(source).unlink()
        record['source_cleanup'] = 'completed'
        write_json(run / 'collection.json', record)
    except (Exception, KeyboardInterrupt):
        # Restore deleted sources from the verified copies on failure or interruption.
        for source, target in files:
            if not source.exists():
                shutil.copyfile(safe_task_path(target), safe_task_path(source))
        raise
