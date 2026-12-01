import hashlib
import json
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlsplit
import xml.etree.ElementTree as ET

from jsonschema import Draft202012Validator, FormatChecker
from PIL import Image

from ..paths import is_model_slug, model_slug


SCHEMA_PATH = Path(__file__).with_name('manifest.schema.json')
SESSION_PATHS = {'codex': 'sessions', 'dsh': 'sessions', 'claude': 'projects',
                 'gemini': '.gemini/tmp'}
CHECKS = {'files': 'File check', 'designer_open': 'Designer open', 'compile': 'Compile', 'render': 'Actual render', 'visual': 'Visual review'}


def completion_checks(manifest):
    """Checks a completed case must pass; tasks never open Designer."""
    return [key for key in CHECKS if key != 'designer_open']


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def reject_links(path):
    for part in (path, *path.parents):
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            raise ValueError(f'delivery path contains a link: {part}')
    return path


def sbs_dependencies(base, package, dependencies):
    """Inspect saved XML, including nested packages and pkg dependency UID links.

    Library URIs are recorded, not asserted to resolve in an offline Designer.
    """
    declared = {local_file(base, name).resolve() for name in dependencies}
    report = {'local': [], 'library': [], 'instances': [],
              'library_resolution': 'not_checked (requires Designer)'}
    packages = [package, *[name for name in dependencies if name.lower().endswith('.sbs')]]
    for name in dict.fromkeys(packages):
        source = local_file(base, name)
        tree = ET.parse(source)
        refs = {}
        for dependency in tree.iter():
            if dependency.tag.rsplit('}', 1)[-1].lower() != 'dependency':
                continue
            children = {child.tag.rsplit('}', 1)[-1].lower(): child for child in dependency}
            uid, filename = children.get('uid'), children.get('filename')
            if uid is not None and filename is not None:
                key = uid.get('v', uid.text or '')
                if key in refs:
                    raise ValueError(f'SBS has a duplicate dependency UID: {name}: {key}')
                refs[key] = filename.get('v', filename.text or '')
        for element in tree.iter():
            tag = element.tag.rsplit('}', 1)[-1].lower()
            value = element.get('v', element.text or '').strip()
            if tag == 'path' and value.startswith('pkg://'):
                ids = parse_qs(urlsplit(value).query).get('dependency', [])
                if any(uid not in refs for uid in ids):
                    raise ValueError(f'SBS pkg reference to an unknown dependency UID: {name}: {value}')
                report['instances'].append({'package': name, 'uri': value,
                                            'dependencies': [refs[uid] for uid in ids]})
            if tag not in ('filename', 'filepath') or not value:
                continue
            if value.startswith('sbs://'):
                report['library'].append({'package': name, 'uri': value})
                continue
            if value.startswith('pkg://'):
                raise ValueError(f'SBS file dependency must not use a pkg URI as its file source: {name}: {value}')
            value = value.replace('\\', '/')
            relative = PurePosixPath(value)
            if relative.is_absolute() or ':' in value:
                raise ValueError(f'SBS contains a non-portable absolute file reference: {value}')
            target = reject_links(source.parent / value).resolve()
            if not target.is_relative_to(base.resolve()) or target not in declared:
                raise ValueError(f'SBS references a dependency that is undeclared or outside the delivery directory: {name}: {value}')
            if not target.is_file():
                raise ValueError(f'SBS local dependency does not exist: {name}: {value}')
            report['local'].append({'package': name, 'reference': value,
                                    'path': target.relative_to(base.resolve()).as_posix()})
    return report


def sbs_outputs(base, package, graph_id):
    """Inspect only the declared material graph, not library dependency graphs."""
    tree = ET.parse(local_file(base, package))
    # Designer XML can carry a default namespace.
    for element in tree.iter():
        element.tag = element.tag.rsplit('}', 1)[-1]
    graphs = [graph for graph in tree.iter('graph')
              if graph.find('identifier') is not None and graph.find('identifier').get('v') == graph_id]
    if len(graphs) != 1:
        raise ValueError(f'SBS target graph is missing or not unique: {graph_id}')
    outputs = graphs[0].findall('./graphOutputs/graphoutput')
    identifiers = [item.find('identifier').get('v') if item.find('identifier') is not None else None
                   for item in outputs]
    if len(outputs) != 1:
        raise ValueError(f'SBS target graph must have exactly one basecolor output, got {len(outputs)}: {identifiers}')
    # Count validation does not establish usage, connections, or render provenance.
    return {'graph_id': graph_id, 'count': len(outputs), 'identifiers': identifiers,
            'usage_and_connections': 'not_checked (requires Designer evidence)'}

def delivery_diagnostics(case, manifest):
    """Aggregate schema and readable artifact issues, even for invalid candidates."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding='utf-8'))
    errors = [f'schema {"/".join(map(str, error.absolute_path)) or "<root>"}: {error.message}'
              for error in Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(manifest)]
    # This inspection view never repairs or replaces the raw candidate.
    def mapping(value):
        return value if isinstance(value, dict) else {}
    def strings(value):
        return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []
    manifest = mapping(manifest)
    pmg = mapping(manifest.get('pmg'))
    images = mapping(manifest.get('images'))
    manifest = {**manifest, 'stem': manifest.get('stem'),
                'pmg': {**pmg, 'path': pmg.get('path') if isinstance(pmg.get('path'), str) else None,
                        'dependencies': strings(pmg.get('dependencies'))},
                'images': {**images, 'reference': images.get('reference') if isinstance(images.get('reference'), str) else None,
                           'render': images.get('render') if isinstance(images.get('render'), str) else None,
                           'settings': mapping(images.get('settings'))},
                'validation': {key: {**mapping(item), 'status': mapping(item).get('status')
                                     if isinstance(mapping(item).get('status'), str) else None,
                                     'evidence': strings(mapping(item).get('evidence'))}
                               for key, item in mapping(manifest.get('validation')).items()}}
    def check(action):
        try:
            return action()
        except Exception as error:
            errors.append(f'{type(error).__name__}: {error}')
    stem = manifest['stem']
    for key, value, expected in [('pmg.path', manifest['pmg']['path'], f'{stem}.sbs'),
                                 ('images.render', manifest['images']['render'], 'render.png')]:
        if value != expected:
            errors.append(f'{key} must be {expected}, got {value!r}')
    # Reference/comparison and sessions are entry-managed (absent in staging).
    names = [manifest['pmg']['path'], *manifest['pmg']['dependencies'], manifest['images']['render']]
    for name in names:
        if name:
            check(lambda name=name: local_file(case, name))
    reserved = {'manifest.json', 'usage.json', 'sessions', 'evidence', 'comparison.png',
                (manifest['images']['reference'] or '').casefold(), 'render.png', f'{stem}.sbs'.casefold()}
    for name in manifest['pmg']['dependencies']:
        parts = PurePosixPath(name).parts
        if parts and parts[0].casefold() in reserved:
            errors.append(f'dependency must not overwrite runner artifacts or evidence: {name}')
    dependencies = None
    if manifest['pmg']['path']:
        dependencies = check(lambda: sbs_dependencies(case, manifest['pmg']['path'], manifest['pmg']['dependencies']))
    outputs = None
    if manifest['pmg']['path'] and manifest['pmg'].get('graph_id'):
        outputs = check(lambda: sbs_outputs(case, manifest['pmg']['path'], manifest['pmg']['graph_id']))
    for key, item in manifest['validation'].items():
        if item['status'] in ('passed', 'failed') and not item['evidence']:
            errors.append(f'{key} declares {item["status"]} but has no evidence file')
        for name in item['evidence']:
            check(lambda name=name: local_file(case, name))
    if manifest['images']['render']:
        def image_check():
            settings = manifest['images']['settings']
            with Image.open(local_file(case, manifest['images']['render'])) as image:
                if (image.format != 'PNG' or image.mode != 'RGB' or image.size != (512, 512)
                        or settings['channel'] != 'basecolor' or settings['bit_depth'] != 8
                        or (settings['width'], settings['height']) != image.size):
                    raise ValueError('material task requires the manifest to match the actual render: 512×512 RGB PNG, basecolor, 8-bit')
                image.verify()
        check(image_check)
    return {'errors': errors, 'dependencies': dependencies, 'outputs': outputs,
            'scope': 'local files only; Designer/compile/render provenance/visual not certified'}

def checked_relative(name, messages):
    """Validate a portable relative path; messages = (invalid, escaped, windows) prefixes."""
    invalid, escaped, windows = messages
    if not isinstance(name, str) or not name or '\\' in name or ':' in name:
        raise ValueError(f'{invalid}: {name!r}')
    relative = PurePosixPath(name)
    if relative.is_absolute() or '..' in relative.parts or relative.as_posix() != name or name == '.':
        raise ValueError(f'{escaped}: {name}')
    devices = {'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(1, 10)), *(f'lpt{i}' for i in range(1, 10))}
    if any(part.endswith((' ', '.')) or part.split('.')[0].casefold() in devices
           or any(ord(char) < 32 or char in '<>"|?*' for char in part) for part in relative.parts):
        raise ValueError(f'{windows}: {name}')
    return relative


def local_file(base, relative):
    path = checked_relative(relative, ('invalid relative path', 'path escapes the delivery directory or is not normalized', 'invalid Windows delivery path'))
    target = base / path
    reject_links(target)
    target = target.resolve()
    if not target.is_relative_to(base.resolve()) or not target.is_file():
        raise ValueError(f'artifact path does not exist or is outside the directory: {relative}')
    return target


def validate_manifest(root, case_dir, manifest, validator):
    validator.validate(manifest)
    agent, stem = manifest['agent'], manifest['stem']
    if case_dir.name != stem or case_dir.parent.parent.name != agent or not is_model_slug(case_dir.parent.name):
        raise ValueError(f'manifest stem does not match the case directory: {case_dir}')
    # DSH records no run.model (its routes are configuration only), so only recorded models are checked.
    if manifest['run']['model'] and model_slug(manifest['run']['model']) != case_dir.parent.name:
        raise ValueError(f'manifest model does not match the model directory: {manifest["run"]["model"]} / {case_dir.parent.name}')
    source = local_file(root, manifest['input']['path'])
    if not source.is_relative_to((root / 'data').resolve()) or source.stem != stem:
        raise ValueError('case input path does not match the stem')
    source_hash = digest(source)
    if manifest['input']['sha256'] is not None and source_hash != manifest['input']['sha256']:
        raise ValueError('original reference image SHA-256 mismatch')
    paths = [manifest['pmg']['path'], *manifest['pmg']['dependencies']]
    paths += [manifest['images'][key] for key in ('reference', 'render', 'comparison')]
    for value in paths:
        if value is not None:
            local_file(case_dir, value)
    expected_names = [(manifest['pmg']['path'], f'{stem}.sbs')]
    expected_names += [(manifest['images'][key], filename) for key, filename in
                       [('reference', f'reference{source.suffix.lower()}'), ('render', 'render.png'), ('comparison', 'comparison.png')]]
    for value, expected in expected_names:
        if value is not None and value != expected:
            raise ValueError(f'artifact path must be {expected}: {value}')
    if manifest['pmg']['path']:
        sbs_dependencies(case_dir, manifest['pmg']['path'], manifest['pmg']['dependencies'])
    for key, check in manifest['validation'].items():
        for evidence in check['evidence']:
            local_file(case_dir, evidence)
        if check['status'] == 'passed' and not check['evidence']:
            raise ValueError(f'{key} declares passed but has no evidence file')
    for key in ('designer_open', 'compile', 'render', 'visual'):
        if manifest['validation'][key]['status'] == 'passed':
            if not manifest['pmg']['path'] or not manifest['pmg']['graph_id']:
                raise ValueError(f'{key} declares passed but is missing the target PMG')
            if key in ('render', 'visual') and not manifest['images']['render']:
                raise ValueError(f'{key} declares passed but is missing the actual render')
    reference = manifest['images']['reference']
    if reference and digest(local_file(case_dir, reference)) != source_hash:
        raise ValueError('reference image copy does not match the original input')
    render = manifest['images']['render']
    if render:
        with Image.open(local_file(case_dir, render)) as image:
            settings = manifest['images']['settings']
            if image.format != 'PNG' or image.size != (settings['width'], settings['height']):
                raise ValueError('actual render format or size does not match the manifest')
            image.verify()
    comparison = manifest['images']['comparison']
    if comparison:
        with Image.open(local_file(case_dir, comparison)) as image:
            if image.format != 'PNG':
                raise ValueError('comparison image must be a PNG')
            image.verify()
    for session in manifest['sessions']:
        source_session = local_file(root, session['source'])
        session_root = (root / 'agent-state' / agent / SESSION_PATHS[agent]).resolve()
        if not source_session.is_relative_to(session_root):
            raise ValueError('native session source path is outside the session directory of this agent')
        if agent == 'gemini' and source_session.parent.name != 'chats':
            raise ValueError('Gemini native sessions must be in the chats directory')
        copy = local_file(case_dir, session['path'])
        if not copy.is_relative_to((case_dir / 'sessions').resolve()):
            raise ValueError('native session copy must be in the case sessions directory')
        if copy.name != source_session.name:
            raise ValueError('native session copy file name changed')
        if digest(copy) != session['sha256'] or digest(source_session) != session['sha256']:
            raise ValueError('native session source, copy and SHA-256 do not match')
        if agent == 'dsh' and not copy.name.endswith('.jsonl.zstd'):
            raise ValueError('DSH sessions must keep the .jsonl.zstd format')
    if manifest['status'] == 'completed' or manifest['validation']['files']['status'] == 'passed':
        required = [manifest['pmg']['path'], manifest['pmg']['graph_id'], reference, render, comparison,
                    manifest['input']['sha256'], manifest['sessions']]
        if not all(required):
            raise ValueError('completed or file-checked case is missing required artifacts')
    if manifest['status'] == 'completed':
        if any(manifest['validation'][key]['status'] != 'passed' for key in completion_checks(manifest)):
            raise ValueError('completed case still has checks that did not pass')
        if manifest['errors'] or any(manifest['run'][key] is None for key in ('model', 'cli_version', 'mode', 'started_at', 'ended_at')):
            raise ValueError('completed case is missing run information or has unresolved errors')
