"""The shared store of frozen per-reference stages (route and targets) and its index.

Layout, per reference SHA-256: <store>/<sha>/route.json, targets.json, store-record.json,
classification/ and extraction/ (each with prepared/ and call/). <store>/index.json lists
every prepared reference for the runner to look up before a task starts.
"""
import dataclasses
import json
import os
from pathlib import Path
import re

from jsonschema import ValidationError

from ..task.delivery import digest as file_digest
from ..paths import ROOT, project_relative
from . import prepare, runner
from .common import add, digest, now, read, serialize, short

INDEX_NAME = 'index.json'
TEXTURES = ROOT / 'data' / 'textures'
IMAGE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp')
# Routes that mean "this reference cannot be judged", not "preparation failed".
LEGITIMATE_ROUTE_STATUSES = ('needs_review', 'out_of_scope')
_SHA256 = re.compile(r'[0-9a-f]{64}')


def default_references(textures=None):
    """Every image in data/textures, sorted by file name."""
    folder = Path(textures) if textures is not None else TEXTURES
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES)


def reference_sha256(reference_or_sha):
    """SHA-256 of a reference file's bytes, or the given 64-character hex digest itself."""
    if isinstance(reference_or_sha, str) and _SHA256.fullmatch(reference_or_sha):
        return reference_or_sha
    return file_digest(Path(reference_or_sha))


def stored_cost(entry):
    """Provider cost recorded for the frozen stages of a store entry, or None."""
    record_path = Path(entry) / 'store-record.json'
    if not record_path.exists():
        return None
    return add(*(stage.get('cost') for stage in read(record_path)['stages'].values()))


def entry_for(reference_or_sha, config, any_model=False):
    """Looks up a reference's frozen stages for the evaluator.

    Returns {available, route, targets_path, targets_sha256, reason}. Available means a selected
    route and targets that pass check_targets exist, produced by the configured judge model
    (by any model with `any_model`)."""
    unavailable = dict(available=False, route=None, targets_path=None, targets_sha256=None)
    sha = reference_sha256(reference_or_sha)
    entry = Path(config.store) / sha
    route_file = entry / 'route.json'
    targets_file = entry / 'targets.json'
    if not route_file.exists():
        return dict(unavailable, reason='reference not prepared: no frozen route in the store')
    route = read(route_file)
    unavailable['route'] = route
    try:
        category = prepare.validate_route(route, sha)
    except (ValueError, ValidationError) as error:
        return dict(unavailable, reason=f"route status {route.get('status')}: {error}")
    if not targets_file.exists():
        return dict(unavailable, reason='reference not prepared: no frozen targets in the store')
    record_path = entry / 'store-record.json'
    stages = read(record_path)['stages'] if record_path.exists() else {}
    for stage, stored in ({} if any_model else stages).items():
        if stored.get('model') != config.judge_model:
            return dict(unavailable, reason=f"stored {stage} was produced by {stored.get('model')}, "
                                            f'not {config.judge_model}')
    raw = targets_file.read_bytes()
    try:
        prepare.check_targets(json.loads(raw.decode('utf-8')), category, sha)
    except (ValueError, ValidationError) as error:
        return dict(unavailable, reason=f'targets failed the checks: {short(error, 300)}')
    return dict(available=True, route=route, targets_path=targets_file, targets_sha256=digest(raw),
                reason=None)


def read_index(store):
    path = Path(store) / INDEX_NAME
    return read(path) if path.exists() else {}


def write_index(store, index):
    """Atomic replace, so an interrupted run never leaves a half-written index."""
    path = Path(store) / INDEX_NAME
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(serialize(index), encoding='utf-8')
    os.replace(temporary, path)


def _route_fields(entry_dir):
    route_file = Path(entry_dir) / 'route.json'
    if not route_file.exists():
        return None, None, None
    route = read(route_file)
    return route.get('status'), route.get('category_id'), route.get('confidence')


def prepare_reference(reference, config, o):
    """Freezes one reference's route and targets into config.store. Returns (index entry, ok).

    ok is False for any failure other than a legitimate needs_review / out_of_scope route,
    which is recorded as an unavailable reference and is not an error."""
    reference = Path(reference)
    entry = dict(path=project_relative(reference), sha256=None, route_status=None, category_id=None,
                 confidence=None, targets='not_run', evaluation='unavailable', reason=None, cost=None,
                 reused=False)
    try:
        info, _, _ = prepare.image(reference, 'reference')
        entry['sha256'] = info['sha256']
    except (OSError, ValueError) as error:
        entry['reason'] = short(error, 300)
        return entry, False
    entry_dir = Path(config.store) / info['sha256']
    trace = {}
    frozen = failure = None
    try:
        frozen = runner.freeze_reference(reference, config.store, o, info, log=runner.quiet, trace=trace)
    except Exception as error:  # Any failure must leave the batch running.
        failure = error
    if frozen is not None:
        entry.update(route_status=frozen.route['status'], category_id=frozen.route['category_id'],
                     confidence=frozen.route['confidence'], reused=frozen.route_reused and frozen.targets_reused)
    else:
        entry['route_status'], entry['category_id'], entry['confidence'] = _route_fields(entry_dir)
    entry['cost'] = stored_cost(entry_dir)
    if isinstance(failure, runner.RouteRejected):
        entry['reason'] = str(failure)
        entry['reused'] = trace.get('route_reused', False)
        return entry, entry['route_status'] in LEGITIMATE_ROUTE_STATUSES
    if failure is not None:
        entry['reason'] = short(failure, 500)
        if entry['route_status'] == 'selected' and not (entry_dir / 'targets.json').exists():
            entry['targets'] = 'failed'
        return entry, False
    # A reused targets file was checked when it was accepted; check again in case it was edited.
    lookup = entry_for(info['sha256'], dataclasses.replace(config, judge_model=o.model),
                       any_model=o.allow_store_model_mismatch)
    if not lookup['available']:
        entry.update(targets='failed', reason=lookup['reason'])
        return entry, False
    entry.update(targets='accepted', evaluation='available')
    return entry, True


def result_text(entry, ok):
    """The result part of a reference's progress line."""
    cost = 'cost -' if entry['cost'] is None else f"cost ${entry['cost']:.4f}"
    if not ok:
        return f"FAILED ({entry['reason']}) {cost}"[:400]
    if entry['evaluation'] == 'available':
        return f"{'reused' if entry['reused'] else 'prepared'} {entry['category_id']} {cost}"
    return f"unavailable, route {entry['route_status']} {cost}"


def prepare_store(references, config, o, log=runner.say):
    """Prepares each reference sequentially into config.store and merges the results into index.json.

    Returns (index, failed stems). The index is rewritten after every reference, so an interrupted
    run keeps its progress and a rerun reuses the frozen stages."""
    references = [Path(r) for r in references]
    stems = [r.stem for r in references]
    if len(set(stems)) != len(stems):
        raise ValueError('reference file names (without extension) must be unique')
    store = Path(config.store)
    store.mkdir(parents=True, exist_ok=True)
    log(f'prepare-store: {len(references)} reference(s), model {o.model}, store {project_relative(store)}')
    existing = read_index(store)
    index = dict(library_version=prepare.VERSION, judge_model=o.model, reasoning_effort=o.reasoning_effort,
                 updated_at=None, references=dict(existing.get('references', {})))
    failed = []
    for number, reference in enumerate(references, 1):
        entry, ok = prepare_reference(reference, config, o)
        index['references'][reference.stem] = entry
        index['updated_at'] = now()
        write_index(store, index)
        if not ok:
            failed.append(reference.stem)
        log(f'[{number}/{len(references)}] {reference.stem}: {result_text(entry, ok)}')
    log(f"index: {project_relative(store / INDEX_NAME)}; {len(failed)} failed")
    return index, failed
