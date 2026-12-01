"""Offline native usage accounting. No provider requests or credential access."""
from datetime import datetime, timezone
import json
from pathlib import Path

from ..task.delivery import digest
from ..paths import AGENTS
from ..agents.sessions import records
from .native import (ALIASES, TOKEN_KEYS, number, parse_native, root_ids, session_info,
                           snapshot_exceeds_native, sum_tokens, tokens)
from .pricing import (DEFAULT_PRICING, estimate_money, load_pricing, money,
                            resolve_pricing_model, sum_money)

__all__ = ['ALIASES', 'DEFAULT_PRICING', 'TOKEN_KEYS', 'account_task', 'estimate_money', 'format_usage_summary',
           'load_pricing', 'money', 'number', 'parse_native', 'reprice_usage_file', 'resolve_pricing_model',
           'root_ids', 'safe_path', 'session_info', 'snapshot_exceeds_native', 'sum_money', 'sum_tokens',
           'tokens', 'write_usage_file']


def safe_path(case, relative):
    path = (case / relative).resolve()
    if not path.is_relative_to(case.resolve()):
        raise ValueError('Usage evidence path escapes task folder')
    return path


def _filter_usage(parsed, sid, reused, warnings, charged_requests, cumulative_boundary):
    """Drop duplicate requests; turn cumulative snapshots into per-session deltas."""
    filtered = []
    for item in parsed:
        identity = item.get('request_id')
        key = (sid, identity)
        if identity is not None:
            if key in charged_requests:
                continue
            charged_requests.add(key)
        else:
            boundary_key = (sid, item['model'], item['channel'])
            previous = cumulative_boundary.get(boundary_key)
            current = dict(item['tokens'])
            cumulative_boundary[boundary_key] = current
            if reused:
                compatible = previous is not None and all(
                    previous[key] is not None and current[key] is not None and current[key] >= previous[key]
                    for key in ('input', 'output'))
                if not compatible:
                    warnings.append(f'Reused cumulative session {sid}: unverifiable/reset boundary')
                    item['tokens'] = {key: None for key in TOKEN_KEYS}
                else:
                    item['tokens'] = {key: current[key] - previous[key]
                                      if current[key] is not None and previous[key] is not None and current[key] >= previous[key]
                                      else None for key in TOKEN_KEYS}
                item['reported_usd'] = None  # no verified cumulative monetary boundary
        filtered.append(item)
    return filtered


class _Charged:
    """Cross-attempt accounting state: sessions and requests already charged, and cumulative boundaries."""
    def __init__(self):
        self.sessions, self.requests, self.boundary = set(), set(), {}


def _read_rows(case, path, warnings, evidence, native=False):
    try:
        if path.suffix == '.json':
            value = json.loads(path.read_text(encoding='utf-8-sig'))
            rows = value.get('messages', []) if native else value
        else:
            rows = records(path)
        evidence.append({'path': path.relative_to(case).as_posix(), 'sha256': digest(path)})
        return rows
    except (OSError, ValueError, StopIteration) as error:
        warnings.append(f'{path.relative_to(case).as_posix()}: {type(error).__name__}')
        return []


def _unavailable_entry(session_id, parent, evidence_path, indexed=False):
    """Placeholder for a session without native usage; indexed (missing archive) entries keep their own key order."""
    role = 'linked' if parent else 'main'
    zero = {key: None for key in TOKEN_KEYS}
    if indexed:
        return {'model': None, 'provider': None, 'channel': 'unavailable', 'session_id': session_id,
                'parent_session': parent, 'role': role, 'tokens': zero, 'reported_usd': None,
                'line': None, 'granular': False, 'evidence': evidence_path}
    return {'model': None, 'provider': None, 'channel': 'unavailable', 'session_id': session_id,
            'tokens': zero, 'reported_usd': None, 'line': None, 'granular': False,
            'role': role, 'parent_session': parent, 'evidence': evidence_path}


def _descriptor_for(case, descriptors, path):
    return next((d for d in descriptors if safe_path(case, d['path']) == path), {})


def _warn_legacy_resume(agent, directory, directories, ids, warnings):
    for other in directories:
        if other == directory:
            continue
        try:
            other_ids = root_ids(agent, records(other / 'events.jsonl'))
        except (OSError, ValueError):
            continue
        if ids & other_ids:
            warnings.append('Legacy resumed session has no immutable attempt boundary; known usage may span attempts')
            break


def _collect_native(case, agent, descriptors, ids, warnings, evidence, entries):
    """Read the attempt's native archives: descriptor-indexed, or legacy glob of the sessions folder."""
    native = []
    # Older tasks have no per-attempt index: match roots from events, not manifest's historical list.
    paths = [safe_path(case, item['path']) for item in descriptors] if descriptors else list((case / 'sessions').glob('**/*'))
    for path in paths:
        if not path.is_file() or not (path.name.endswith(('.jsonl', '.zstd', '.json'))):
            if descriptors:
                warnings.append(f'Indexed native archive missing: {path.relative_to(case).as_posix()}')
                descriptor = _descriptor_for(case, descriptors, path)
                entries.append(_unavailable_entry(descriptor.get('id'), descriptor.get('parent_session'),
                                                  descriptor['path'], indexed=True))
            continue
        evidence_before = len(evidence)
        warnings_before = len(warnings)
        rows = _read_rows(case, path, warnings, evidence, native=True)
        # Gemini session id is in the JSON envelope, not individual messages.
        if agent == 'gemini' and path.suffix == '.json' and rows:
            envelope = json.loads(path.read_text(encoding='utf-8-sig'))
            rows = [{'type': 'session', 'id': envelope.get('sessionId')}, *rows]
        descriptor = _descriptor_for(case, descriptors, path)
        sid, parent = session_info(agent, rows, descriptor.get('id', path.parent.name))
        parent = descriptor.get('parent_session') or parent
        native.append((sid, parent, rows, path))
        # Unrelated historical archives are discovery inputs, not billing evidence.
        if not descriptors and sid not in ids:
            del evidence[evidence_before:]
            del warnings[warnings_before:]
    return native


def _related_sessions(ids, native):
    """Root sessions plus all their descendants among the native archives."""
    related = set(ids)
    while True:
        children = {sid for sid, parent, _, _ in native if parent in related}
        if children <= related:
            return related
        related.update(children)


def _account_sessions(case, agent, model, native, related, has_index, warnings, evidence, entries, charged):
    """Parse each related session once into entries; return the set of session ids found."""
    found = set()
    for sid, parent, rows, path in native:
        if sid not in related or sid in found:
            continue
        found.add(sid)
        relative = path.relative_to(case).as_posix()
        if not any(item['path'] == relative for item in evidence):
            evidence.append({'path': relative, 'sha256': digest(path)})
        reused = sid in charged.sessions
        charged.sessions.add(sid)
        parsed = parse_native(agent, rows, sid, model)
        if reused and not has_index:
            warnings.append(f'Reused legacy session {sid}: no immutable attempt boundary; excluded')
            continue
        parsed = _filter_usage(parsed, sid, reused, warnings, charged.requests, charged.boundary)
        for item in parsed:
            item.update(role='linked' if parent else 'main', parent_session=parent, evidence=relative)
            if item['channel'] == 'main':
                item['channel'] = 'linked' if parent else 'main'
        entries.extend(parsed)
        if not parsed and not reused:
            warnings.append(f'No native usage for session {sid}')
            entries.append(_unavailable_entry(sid, parent, relative))
    return found


def _cli_fallback(agent, model, events, ids, events_path, warnings, charged):
    """Entries from the CLI's own summary when no native session was found."""
    sid = next(iter(ids), None)
    reused = sid in charged.sessions
    charged.sessions.add(sid)
    entries = _filter_usage(parse_native(agent, events, sid, model),
                            sid, reused, warnings, charged.requests, charged.boundary)
    if reused and (sid is None or len(ids) != 1):
        warnings.append('CLI fallback session boundary unverifiable')
        for item in entries:
            item.update(tokens={key: None for key in TOKEN_KEYS}, reported_usd=None)
    for item in entries:
        item.update(role='main', parent_session=None, evidence=events_path)
    warnings.append('Native usage unavailable; CLI summary fallback may omit linked sessions')
    return entries


def _check_gemini_coverage(agent, model, events, ids, events_path, entries, warnings):
    # Compare coverage only: never add or reprice CLI aggregate counters.
    known_models = {item['model'] for item in entries}
    for item in parse_native(agent, events, next(iter(ids), None), model):
        if item['model'] not in known_models or snapshot_exceeds_native(item, entries):
            warnings.append(f'Gemini model {item["model"]}: CLI stats include usage not covered by native requests')
            known_models.add(item['model'])
            item.update(tokens={key: None for key in TOKEN_KEYS}, reported_usd=None,
                        role='main', parent_session=None, evidence=events_path)
            entries.append(item)
    for item in entries:
        if item['tokens']['input'] is None or item['tokens']['output'] is None:
            warnings.append(f'Gemini model {item["model"]}: usage unavailable; zero stats are not proof of no calls')


def _price_entries(entries, pricing, warnings):
    for item in entries:
        if item.get('usage_warning'):
            warnings.append(f'{item["model"]}: {item["usage_warning"]}')
        if item['tokens']['total'] is None and item['tokens']['input'] is not None and item['tokens']['output'] is not None:
            warnings.append(f'{item["model"]}: input is a known lower bound; inclusive total unavailable')
        item['money'] = money(item['tokens'], item['model'], item.pop('reported_usd'), pricing,
                              item['granular'], item.get('cache_write_1h_tokens'))


def _group_details(entries):
    groups = {}
    for item in entries:
        key = (item['session_id'], item['model'], item['provider'], item['channel'], item['role'])
        groups.setdefault(key, []).append(item)
    return [{'session_id': key[0], 'model': key[1], 'provider': key[2], 'channel': key[3], 'role': key[4],
             'tokens': sum_tokens([v['tokens'] for v in values]), 'money': sum_money([v['money'] for v in values])}
            for key, values in groups.items()]


def _account_attempt(case, agent, manifest, pricing, directories, directory, index, charged):
    """Account one attempt directory; return its attempt dict."""
    warnings, evidence, entries = [], [], []
    model = manifest.get('run', {}).get('model')
    events_path = (directory / 'events.jsonl').relative_to(case).as_posix()
    events = _read_rows(case, directory / 'events.jsonl', warnings, evidence)
    ids = root_ids(agent, events)
    archive_index = directory / 'sessions.json'
    descriptors = _read_rows(case, archive_index, warnings, evidence) if archive_index.exists() else []
    if not descriptors:
        _warn_legacy_resume(agent, directory, directories, ids, warnings)
    native = _collect_native(case, agent, descriptors, ids, warnings, evidence, entries)
    related = _related_sessions(ids, native)
    found = _account_sessions(case, agent, model, native, related, bool(descriptors),
                              warnings, evidence, entries, charged)
    used_fallback = not entries and not (ids & found)
    if used_fallback:
        entries = _cli_fallback(agent, model, events, ids, events_path, warnings, charged)
    if agent == 'gemini' and not used_fallback:
        _check_gemini_coverage(agent, model, events, ids, events_path, entries, warnings)
    if not ids or not ids <= found:
        warnings.append('Native root session evidence missing')
    _price_entries(entries, pricing, warnings)
    details = _group_details(entries)
    run_file = directory / 'run.json'
    result = _read_rows(case, run_file, warnings, evidence) if run_file.exists() else {}
    partial = bool(warnings) or any(e['tokens']['input'] is None or e['tokens']['output'] is None or
                                    e['tokens']['total'] is None for e in entries)
    total_money = sum_money([e['money'] for e in entries])
    if partial:
        total_money.update(usd=None, complete=False)
    attempt = {'attempt': index, 'run': result, 'tokens': sum_tokens([e['tokens'] for e in entries]),
               'money': total_money, 'details': details, 'requests': entries,
               'completeness': 'partial' if partial else 'native_records',
               'warnings': warnings, 'evidence': evidence}
    # The open-rubric evaluator's judge sessions (and the card-creation sessions of a task that created its card) are
    # separate sessions: shown beside, never inside, the totals above.
    evaluator = result.get('evaluator') if isinstance(result, dict) and isinstance(result.get('evaluator'), dict) else {}
    if evaluator.get('judge_usage') is not None:
        attempt['judge'] = evaluator['judge_usage']
    if evaluator.get('card_usage') is not None:
        attempt['card'] = evaluator['card_usage']
    return attempt


def _models_report(attempts):
    by_model = {}
    for item in (entry for current in attempts for entry in current['requests']):
        by_model.setdefault(item['model'], []).append(item)
    return [{'model': model, 'tokens': sum_tokens([item['tokens'] for item in items]),
             'money': sum_money([item['money'] for item in items]),
             'completeness': 'partial' if any(item['tokens']['input'] is None or
                 item['tokens']['output'] is None or item['tokens']['total'] is None for item in items) else 'native_records'}
            for model, items in by_model.items()]


def account_task(case, agent=None, pricing_path=DEFAULT_PRICING, attempt=None):
    case = Path(case).resolve()
    manifest = json.loads((case / 'manifest.json').read_text(encoding='utf-8-sig')) if (case / 'manifest.json').exists() else {}
    agent = agent or manifest.get('agent')
    if agent not in AGENTS:
        raise ValueError('Specify a supported --agent or manifest.agent')
    pricing = load_pricing(pricing_path)
    charged = _Charged()
    directories = sorted((case / 'evidence').glob('attempt-*'), key=lambda p: int(p.name.split('-')[-1]) if p.name.split('-')[-1].isdigit() else 9999)
    attempts = [_account_attempt(case, agent, manifest, pricing, directories, directory,
                                 int(directory.name.split('-')[-1]), charged)
                for directory in directories if directory.name.split('-')[-1].isdigit()]
    if attempt is not None:
        attempts = [item for item in attempts if item['attempt'] == attempt]
    report = {'schema_version': 1, 'agent': agent, 'generated_at': datetime.now(timezone.utc).isoformat(),
              'scope': {'attempt': attempt, 'task_folder': str(case)},
              'token_semantics': 'input includes cache read/write; output includes reasoning when native counters do; null means unavailable',
              'tokens': sum_tokens([a['tokens'] for a in attempts]), 'money': sum_money([a['money'] for a in attempts]),
              'completeness': 'partial' if not attempts or any(a['completeness'] == 'partial' for a in attempts) else 'native_records',
              'attempts': attempts}
    report['models'] = _models_report(attempts)
    write_usage_file(case / 'usage.json', report)
    return reprice_usage_file(case / 'usage.json', pricing_path)


def write_usage_file(path, report):
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def reprice_usage_file(usage_file, pricing_path=DEFAULT_PRICING):
    """Update money from stored disjoint requests, without reading native evidence.

    Return the updated report; callers can print format_usage_summary(report).
    Evidence, counters, scope and evidence completeness remain unchanged.
    """
    path = Path(usage_file)
    report = json.loads(path.read_text(encoding='utf-8-sig'))
    if report.get('schema_version') != 1 or not isinstance(report.get('attempts'), list):
        raise ValueError('Repricing requires usage schema v1 with attempts and requests')
    pricing = load_pricing(pricing_path)
    by_model = {}
    for attempt in report['attempts']:
        if not isinstance(attempt.get('requests'), list):
            raise ValueError('Repricing requires stored request records')
        groups = {}
        for item in attempt['requests']:
            reported = item.get('money', {}).get('reported_credits')
            item['money'] = money(item['tokens'], item.get('model'), reported, pricing,
                                  item.get('granular', False), item.get('cache_write_1h_tokens'))
            key = tuple(item.get(field) for field in ('session_id', 'model', 'provider', 'channel', 'role'))
            groups.setdefault(key, []).append(item)
            by_model.setdefault(item.get('model'), []).append(item)
        # Refresh only exact missing-price warnings whose model is now priced.
        warnings = attempt.get('warnings', [])
        attempt['warnings'] = [warning for warning in warnings if not any(
            warning == f'{model}: No verified price for exact model'
            for model in (*pricing['models'], *pricing.get('aliases', {})))]
        details = {tuple(detail.get(field) for field in ('session_id', 'model', 'provider', 'channel', 'role')): detail
                   for detail in attempt.get('details', [])}
        attempt['details'] = []
        for key, items in groups.items():
            detail = details.get(key, dict(zip(('session_id', 'model', 'provider', 'channel', 'role'), key)))
            detail.setdefault('tokens', sum_tokens([item['tokens'] for item in items]))
            detail['money'] = sum_money([item['money'] for item in items])
            attempt['details'].append(detail)
        attempt['money'] = sum_money([item['money'] for item in attempt['requests']])
        if attempt.get('completeness') == 'partial':
            attempt['money'].update(usd=None, complete=False)
    report['money'] = sum_money([attempt['money'] for attempt in report['attempts']])
    if report.get('completeness') == 'partial':
        report['money'].update(usd=None, complete=False)
    models = {model.get('model'): model for model in report.get('models', [])}
    report['models'] = []
    for model, items in by_model.items():
        detail = models.get(model, {'model': model, 'tokens': sum_tokens([item['tokens'] for item in items]),
            'completeness': 'partial' if any(item['tokens']['input'] is None or item['tokens']['output'] is None or
                item['tokens']['total'] is None for item in items) else 'native_records'})
        detail['money'] = sum_money([item['money'] for item in items])
        report['models'].append(detail)
    write_usage_file(path, report)
    return report


def format_usage_summary(report):
    """Render offline accounting without implying missing counters/costs are zero."""
    def count(value):
        return f'{value:,}' if value is not None else 'unavailable'

    def cost(value):
        if value.get('complete') and value.get('usd') is not None:
            return f'API-equivalent estimate USD {value["usd"]:.6f}'
        if value.get('known_usd') is not None:
            return f'API-equivalent known subtotal USD {value["known_usd"]:.6f} (incomplete)'
        return 'API-equivalent cost unavailable (incomplete)'

    partial = report.get('completeness') == 'partial'
    usage = report['tokens']
    label = 'Known token subtotal' if partial else 'Total tokens'
    lines = [f'Usage ({report.get("agent", "unknown")}): {label} {count(usage.get("total"))}; '
             f'input {count(usage.get("input"))}, output {count(usage.get("output"))}',
             cost(report['money'])]
    for model in report.get('models', []):
        value = model['tokens']
        suffix = ' (known subtotal; incomplete)' if partial or model.get('completeness') == 'partial' else ''
        lines.append(f'  {model["model"] or "unknown model"}: tokens {count(value.get("total"))}{suffix}; '
                     f'input {count(value.get("input"))}, output {count(value.get("output"))}; {cost(model["money"])}')
    credits = report['money'].get('reported_credits')
    if credits is not None:
        lines.append(f'Native reported credits: {credits:g} (separate from USD estimate; may be incomplete)')
    if partial:
        lines.append('Usage incomplete: missing native/model evidence; totals are known subtotals, not full task totals.')
    return '\n'.join(lines)
