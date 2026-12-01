"""Isolated OpenRouter model runner: call (one stateless request), pipeline (one pair, frozen
per-reference stages), batch.

Ported from category-prompt-library-v3 run_model.py. `post` is the only network function and
the one tests replace. The provider key comes from openrouter_key.read_key() and is never
printed or written: anything echoed back by the server is scrubbed before it is stored.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
from typing import NamedTuple
import urllib.error
import urllib.request

from jsonschema import ValidationError

from ..task.delivery import digest as file_digest
from ..gateway.openrouter_key import read_key
from . import prepare
from .common import add, digest, dump, now, parse_json, read, short

ENDPOINT = 'https://openrouter.ai/api/v1/chat/completions'
# request kind -> (name of the accepted output file, schema asset)
KINDS = {'classification_input': ('route.json', 'route.schema.json'),
         'target_extraction_input': ('targets.json', 'targets.schema.json'),
         'evaluation_input': ('result.json', 'result.schema.json')}


class PipelineError(Exception):
    pass


class CallFailed(PipelineError):
    """A model call for which no attempt produced a valid output; `record` is its call record."""

    def __init__(self, message, record):
        super().__init__(message)
        self.record = record


class RouteRejected(PipelineError):
    """The frozen route is not a usable selection (needs_review, out_of_scope, low confidence...)."""

    def __init__(self, message, route):
        super().__init__(message)
        self.route = route


@dataclass
class Options:
    model: str = None
    reasoning_effort: str = 'medium'
    temperature: float = None
    max_retries: int = 1
    timeout: int = 300
    max_tile_side: int = 2048
    allow_store_model_mismatch: bool = False


def say(message):
    print(message, flush=True)


def quiet(message):
    """A log function that prints nothing."""


def api_key():
    try:
        return read_key('OPENROUTER_API_KEY')
    except ValueError as error:
        raise RuntimeError('OPENROUTER_API_KEY missing from config/.env or the environment') from error


def post(url, headers, body, timeout):
    """The only network function; tests replace it. Returns (http_status, body_text); transport errors raise OSError."""
    req = urllib.request.Request(url, json.dumps(body).encode('utf-8'), headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, response.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode('utf-8', 'replace')


def check(kind, request, data):
    """Schema plus library checks; returns validate_result output for evaluation, else None."""
    prepare.validator('schemas/' + KINDS[kind][1]).validate(data)
    if kind == 'classification_input':
        if data['reference_sha256'] != request['reference_sha256']:
            raise ValueError('Route/reference hash mismatch')
    elif kind == 'target_extraction_input':
        prepare.check_targets(data, prepare.categories()[request['category_id']], request['reference_sha256'])
    else:
        return prepare.validate_result(request, data)
    return None


def call(prepared, out, o):
    """One stateless request (plus identical retries on failure). Returns the call record; accepted=False if nothing valid."""
    prepared = Path(prepared)
    out = Path(out)
    request_bytes = (prepared / 'request.json').read_bytes()
    messages_bytes = (prepared / 'messages.json').read_bytes()
    request = json.loads(request_bytes.decode('utf-8'))
    messages = json.loads(messages_bytes.decode('utf-8'))
    kind = request.get('kind')
    if kind not in KINDS:
        raise ValueError('Unsupported request kind: ' + str(kind))
    if kind == 'evaluation_input' and not request['ready_for_evaluation']:
        raise ValueError('Evaluation input is not ready (open blockers); refusing to call the model')
    if type(o.max_retries) is not int or o.max_retries < 0:
        raise ValueError('max_retries must be an integer >= 0')
    key = api_key()
    prepare.fresh(out)
    (out / 'responses').mkdir()
    body = dict(model=o.model, messages=messages, response_format=dict(type='json_object'))
    if o.reasoning_effort:
        body['reasoning'] = dict(effort=o.reasoning_effort)
    if o.temperature is not None:
        body['temperature'] = o.temperature
    sent = {k: v for k, v in body.items() if k != 'messages'}
    headers = {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'}

    def scrub(text):
        return text.replace(key, '[redacted]')

    record = dict(kind=kind, version=prepare.VERSION, model_requested=o.model, model_returned=None, provider=None,
                  endpoint=ENDPOINT, request_params=sent, messages_sha256=digest(messages_bytes),
                  request_sha256=digest(request_bytes), prepared_dir=str(prepared), started_at=now(),
                  ended_at=None, attempts=[], accepted=False, final_error=None)
    parsed = None
    validation = None
    for n in range(1, o.max_retries + 2):
        attempt = dict(n=n, http_status=None, generation_id=None, usage=None, error=None)
        record['attempts'].append(attempt)
        try:
            status, text = post(ENDPOINT, headers, body, o.timeout)
        except OSError as error:
            attempt['error'] = 'Transport error: ' + scrub(short(error))
            continue
        attempt['http_status'] = status
        text = scrub(text)
        (out / 'responses' / f'attempt-{n}.json').write_text(text, encoding='utf-8')
        if not 200 <= status < 300:
            attempt['error'] = f'HTTP {status}: ' + text[:2000]
            continue
        try:
            response = json.loads(text)
            attempt['generation_id'] = response.get('id')
            attempt['usage'] = response.get('usage')
            record['model_returned'] = response.get('model') or record['model_returned']
            record['provider'] = response.get('provider') or record['provider']
            if not response.get('choices'):
                raise ValueError('No choices in response: ' + json.dumps(response.get('error'))[:2000])
            data = parse_json(response['choices'][0]['message']['content'])
            validation = check(kind, request, data)
            parsed = data
            break
        except (ValueError, KeyError, TypeError, AttributeError, ValidationError) as error:
            # JSONDecodeError is a ValueError.
            attempt['error'] = scrub(short(error))
    record['ended_at'] = now()
    record['accepted'] = parsed is not None
    if parsed is not None:
        dump(out / KINDS[kind][0], parsed)
        if validation is not None:
            dump(out / 'validation.json', validation)
    else:
        record['final_error'] = record['attempts'][-1]['error']
    dump(out / 'call-record.json', record)
    return record


def cost(record):
    """Summed provider cost of a call's attempts, or None when no attempt reported one."""
    values = [a['usage'].get('cost') for a in record['attempts']
              if isinstance(a.get('usage'), dict) and isinstance(a['usage'].get('cost'), (int, float))]
    return sum(values) if values else None


def archive_stale(path):
    if path.exists():
        path.rename(path.with_name(path.name + '.failed-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')))


def _accepted_call(label, prepared_dir, call_dir, o, log):
    """One call for a prepared directory; returns its record, raises CallFailed unless a valid output was accepted."""
    log(f'  [{label}] calling {o.model}')
    record = call(prepared_dir, call_dir, o)
    outcome = 'accepted' if record['accepted'] else 'FAILED: ' + str(record['final_error'])[:200]
    log(f'  [{label}] {outcome} ({len(record["attempts"])} attempt(s))')
    if not record['accepted']:
        raise CallFailed(f'{label} not accepted after {len(record["attempts"])} attempt(s): {record["final_error"]}',
                         record)
    return record


def run_stage(label, prep, stage_dir, o, log=say):
    """prepare + call inside stage_dir (prepared/, call/); returns accepted call output path and record."""
    archive_stale(stage_dir)
    request, messages = prep
    prepare.write(stage_dir / 'prepared', request, messages)
    record = _accepted_call(label, stage_dir / 'prepared', stage_dir / 'call', o, log)
    return stage_dir / 'call' / KINDS[record['kind']][0], record


@dataclass
class FrozenReference:
    """The per-reference stages (route and targets) found in or added to the store."""
    sha256: str
    entry: Path
    route: dict = None
    route_file: Path = None
    targets_file: Path = None
    route_reused: bool = False
    targets_reused: bool = False
    stage_costs: list = field(default_factory=list)

    @property
    def category_id(self):
        return self.route['category_id']

    @property
    def targets_sha256(self):
        return file_digest(self.targets_file)


def freeze_reference(reference, store, o, ref_info=None, log=say, trace=None):
    """Classifies and extracts targets for a reference unless the store already holds them.

    Frozen stages are reused as they are, so every candidate of a reference shares one route and
    one set of targets. Raises RouteRejected for an unusable route and PipelineError for a failed
    stage or a stored stage produced by another model. `trace`, when given, receives store_dir,
    route_reused and targets_reused as soon as they are known (for failure records)."""
    reference = Path(reference)
    if ref_info is None:
        ref_info, _, _ = prepare.image(reference, 'reference')
    sha = ref_info['sha256']
    entry = Path(store) / sha
    entry.mkdir(parents=True, exist_ok=True)
    frozen = FrozenReference(sha256=sha, entry=entry, route_file=entry / 'route.json',
                             targets_file=entry / 'targets.json')
    trace = trace if trace is not None else {}
    trace['store_dir'] = str(entry)
    record_path = entry / 'store-record.json'
    record = read(record_path) if record_path.exists() else dict(reference_sha256=sha, stages={})

    def reuse_ok(stage):
        previous = record['stages'].get(stage)
        if previous and previous['model'] != o.model and not o.allow_store_model_mismatch:
            raise PipelineError(f"Store {stage} was produced by {previous['model']}, not {o.model}; "
                                'pass --allow-store-model-mismatch to reuse it')

    def save(stage, call_record):
        record['stages'][stage] = dict(
            model=o.model, model_returned=call_record['model_returned'], reasoning_effort=o.reasoning_effort,
            temperature=o.temperature, at=now(), cost=cost(call_record),
            call_record=str((entry / stage / 'call' / 'call-record.json').relative_to(entry)))
        dump(record_path, record)

    frozen.route_reused = trace['route_reused'] = frozen.route_file.exists()
    if frozen.route_reused:
        reuse_ok('classification')
        log('  [classification] reusing frozen route')
    else:
        path, call_record = run_stage('classification', prepare.classify(reference), entry / 'classification', o, log)
        shutil.copyfile(path, frozen.route_file)
        save('classification', call_record)
        frozen.stage_costs.append(cost(call_record))
    frozen.route = read(frozen.route_file)
    try:
        prepare.validate_route(frozen.route, sha)
    except ValueError as error:
        raise RouteRejected(f"Route status={frozen.route.get('status')}: {error}", frozen.route) from error
    frozen.targets_reused = trace['targets_reused'] = frozen.targets_file.exists()
    if frozen.targets_reused:
        reuse_ok('extraction')
        log('  [extraction] reusing frozen targets')
    else:
        path, call_record = run_stage('extraction', prepare.extract(frozen.route, reference), entry / 'extraction', o, log)
        shutil.copyfile(path, frozen.targets_file)
        save('extraction', call_record)
        frozen.stage_costs.append(cost(call_record))
    return frozen


class Judged(NamedTuple):
    request: dict
    result: dict
    validation: dict
    record: dict


def evaluate_pair(route, targets_file, contract, manifest, base_dir, call_dir, o, log):
    """Evaluation input for one reference-candidate pair, one accepted judge call, and its checked result.

    The prepared input goes to prepared/ next to call_dir, the call to call_dir. Raises CallFailed
    (a PipelineError carrying the call record) when the judge produced nothing valid."""
    call_dir = Path(call_dir)
    request, messages, assets = prepare.evaluate(route, contract, manifest, base_dir, targets_file, False,
                                                 o.max_tile_side)
    prepare.write(call_dir.parent / 'prepared', request, messages, assets)
    record = _accepted_call('evaluation', call_dir.parent / 'prepared', call_dir, o, log)
    return Judged(request, read(call_dir / KINDS['evaluation_input'][0]), read(call_dir / 'validation.json'), record)


def pipeline(reference, candidate, contract, store, out, o, candidate_provenance=None):
    """One reference-candidate pair: frozen stages from the store, then the evaluation call.

    `contract` is the delivery-contract mapping; it is copied to <out>/contract.json."""
    reference, candidate, store, out = map(Path, (reference, candidate, store, out))
    ref_info, _, _ = prepare.image(reference, 'reference')
    cand_info, _, _ = prepare.image(candidate, 'candidate')
    prepare.fresh(out)
    case = dict(reference=str(reference), candidate=str(candidate), reference_sha256=ref_info['sha256'],
                candidate_sha256=cand_info['sha256'], model=o.model, reasoning_effort=o.reasoning_effort,
                started_at=now(), error=None)
    try:
        frozen = freeze_reference(reference, store, o, ref_info, trace=case)
        case['category_id'] = frozen.category_id
        case['targets_sha256'] = frozen.targets_sha256
        inputs = out / 'inputs'
        inputs.mkdir()
        reference_copy = inputs / ('reference' + reference.suffix)
        candidate_copy = inputs / ('candidate' + candidate.suffix)
        shutil.copyfile(reference, reference_copy)
        shutil.copyfile(candidate, candidate_copy)
        manifest = [dict(view_id='reference', path=str(reference_copy.relative_to(out)),
                         provenance='reference source path: ' + str(reference)),
                    dict(view_id='candidate', path=str(candidate_copy.relative_to(out)),
                         provenance=candidate_provenance or 'candidate source path: ' + str(candidate))]
        dump(out / 'images.json', manifest)
        dump(out / 'contract.json', contract)
        judged = evaluate_pair(frozen.route, frozen.targets_file, contract, manifest, out, out / 'evaluation', o, say)
        case.update(decision=judged.validation['decision'],
                    criteria={c['id']: dict(status=c['status'], score=c['score']) for c in judged.result['criteria']},
                    cost=dict(evaluation=cost(judged.record), frozen_stages_run_now=add(*frozen.stage_costs),
                              total=add(cost(judged.record), *frozen.stage_costs)),
                    ended_at=now())
        dump(out / 'case.json', case)
        return case
    except Exception as error:
        case['error'] = short(error)
        case['ended_at'] = now()
        dump(out / 'case.json', case)
        raise


def batch(pairs, contract, store, out, o):
    """Runs pairs ([{case_id, reference, candidate, candidate_provenance}]) in order; one failure does not stop the rest."""
    pairs = read(pairs) if not isinstance(pairs, list) else pairs
    out = Path(out)
    ids = [p.get('case_id') for p in pairs]
    if any(not isinstance(i, str) or not re.fullmatch(r'[\w.-]+', i) for i in ids) or len(set(ids)) != len(ids):
        raise ValueError('case_id must be unique and filesystem-safe')
    prepare.fresh(out)
    say(f'batch: {len(pairs)} pair(s), model {o.model}, output {out}')
    rows = []
    for index, pair in enumerate(pairs, 1):
        say(f"[{index}/{len(pairs)}] {pair['case_id']}")
        row = dict(case_id=pair['case_id'], decision=None, criteria=None, cost=None, error=None)
        try:
            case = pipeline(pair['reference'], pair['candidate'], contract, store, out / pair['case_id'], o,
                            pair.get('candidate_provenance'))
            row.update(decision=case['decision'], criteria=case['criteria'], cost=case['cost'])
        except Exception as error:
            row['error'] = short(error)
            say(f"  ERROR: {row['error'][:300]}")
        rows.append(row)
    dump(out / 'summary.json', dict(version=prepare.VERSION, model=o.model, reasoning_effort=o.reasoning_effort,
                                    cases=rows, failed=sum(r['error'] is not None for r in rows)))
    say(f"summary: {out / 'summary.json'}")
    return rows
