"""Native transcript and token parsing. Offline; no provider requests."""
import math

TOKEN_KEYS = ('input', 'output', 'cache_read', 'cache_write', 'reasoning', 'total')
ALIASES = {
    'input': ('input_tokens', 'inputTokens', 'prompt_tokens', 'prompt', 'input'),
    'output': ('output_tokens', 'outputTokens', 'completion_tokens', 'candidates', 'output'),
    'cache_read': ('cached_input_tokens', 'cache_read_input_tokens', 'cacheReadTokens', 'cached', 'cachedContentTokenCount'),
    'cache_write': ('cache_write_input_tokens', 'cache_creation_input_tokens', 'cacheWriteTokens'),
    'reasoning': ('reasoning_output_tokens', 'reasoning_tokens', 'reasoningTokens', 'thoughts'),
    'total': ('total_tokens', 'totalTokens', 'total'),
}


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0 else None


def tokens(usage, agent):
    result = {key: next((number(usage[name]) for name in names if number(usage.get(name)) is not None), None)
              for key, names in ALIASES.items()}
    details = usage.get('prompt_tokens_details', usage.get('input_tokens_details', {})) or {}
    result['cache_read'] = result['cache_read'] if result['cache_read'] is not None else number(details.get('cached_tokens'))
    result['cache_write'] = result['cache_write'] if result['cache_write'] is not None else number(details.get('cache_write_tokens'))
    details = usage.get('completion_tokens_details', usage.get('output_tokens_details', {})) or {}
    result['reasoning'] = result['reasoning'] if result['reasoning'] is not None else number(details.get('reasoning_tokens'))
    # DSH adapters omit zero cache fields. Infer zero only from an exact total.
    if agent == 'dsh' and 'inputTokens' in usage:
        total = number(usage.get('totalTokens'))
        if result['input'] is not None and result['output'] is not None and total is not None:
            known = result['input'] + result['output'] + (result['cache_read'] or 0) + (result['cache_write'] or 0)
            if total == known:
                for key in ('cache_read', 'cache_write'):
                    if result[key] is None:
                        result[key] = 0
    # Anthropic/DSH input excludes both cache categories; missing categories
    # leave a known input lower bound, not a verified inclusive total.
    exclusive_input = agent == 'claude' or (agent == 'dsh' and 'inputTokens' in usage)
    missing_cache = exclusive_input and any(result[key] is None for key in ('cache_read', 'cache_write'))
    if exclusive_input and result['input'] is not None:
        result['input'] += (result['cache_read'] or 0) + (result['cache_write'] or 0)
    if missing_cache:
        # DSH's explicit adapter total includes the disjoint cache counters.
        # Recover inclusive input, but never invent the missing cache split.
        total = number(usage.get('totalTokens')) if agent == 'dsh' else None
        if (total is not None and result['input'] is not None and result['output'] is not None
                and total >= result['input'] + result['output']):
            result['input'] = total - result['output']
        else:
            # Claude has no verified adapter total with these DSH semantics.
            result['total'] = None
    # Gemini CLI persists candidates and thoughts separately; API output includes both.
    if agent == 'gemini' and result['output'] is not None and result['reasoning'] is not None:
        result['output'] += result['reasoning']
    if result['total'] is None and not missing_cache and result['input'] is not None and result['output'] is not None:
        result['total'] = result['input'] + result['output']
    return result


def sum_tokens(items):
    return {key: sum(item[key] for item in items if item[key] is not None)
            if any(item[key] is not None for item in items) else None for key in TOKEN_KEYS}


def snapshot_exceeds_native(snapshot, entries):
    matching = [item for item in entries if item['model'] == snapshot['model']]
    known = sum_tokens([item['tokens'] for item in matching])
    return (any(snapshot['tokens'][key] is not None and known[key] is not None and
                snapshot['tokens'][key] > known[key] for key in ('input', 'output', 'total')) or
            (snapshot.get('api_requests') is not None and snapshot['api_requests'] > len(matching)))


def parse_native(agent, rows, session_id, fallback_model=None):
    """Return disjoint request records; cumulative fallback replaces, never adds."""
    entries, seen, snapshots = [], set(), {}
    model, channel = fallback_model, 'main'
    provider = None
    for line, row in enumerate(rows, 1):
        kind = row.get('type')
        data = row.get('payload', row.get('data', row))
        if kind == 'turn_context':
            model = data.get('model', model)
        elif kind == 'session_meta':
            provider = data.get('model_provider')
        elif kind == 'request/header':
            config = data.get('header', {}).get('config', {})
            model, provider = config.get('model', model), config.get('provider', provider)
        usage, identity, cumulative = None, None, False
        if agent == 'dsh' and kind == 'session/title-llm-request':
            route = data.get('route', {})
            entries.append({'model': route.get('model'), 'provider': route.get('provider'),
                            'channel': 'session-title', 'session_id': session_id,
                            'tokens': {key: None for key in TOKEN_KEYS}, 'reported_usd': None,
                            'line': line, 'granular': False})
            continue
        if agent == 'codex':
            if kind == 'token_usage_record':
                usage = data.get('usage'); identity = data.get('response_id') or (data.get('turn_id'), line)
            elif kind == 'event_msg' and data.get('type') == 'token_count':
                usage = (data.get('info') or {}).get('total_token_usage'); cumulative = True
            elif kind == 'turn.completed':
                usage = row.get('usage'); cumulative = True
        elif agent == 'dsh' and kind in ('assistant/message', 'assistant/attempt'):
            usage = data.get('usage'); identity = data.get('message', {}).get('id') or row.get('seq') or line
            source = data.get('message', {}).get('source', {})
            model, provider = source.get('model', model), source.get('provider', provider)
            # Some versions retain provider cost only in the terminal stream usage chunk.
            for event in data.get('stream', []) or []:
                chunk = event.get('chunk', {}) if isinstance(event, dict) else {}
                raw = chunk.get('usage') if isinstance(chunk, dict) else None
                if isinstance(raw, dict):
                    usage = {**(usage or {}), **raw}
        elif agent == 'claude' and kind == 'assistant':
            message = row.get('message', {})
            usage, model = message.get('usage'), message.get('model', model)
            identity = message.get('id') or row.get('uuid')
        elif agent == 'gemini' and row.get('type') == 'gemini':
            usage, model, identity = row.get('tokens'), row.get('model', model), row.get('id')
        elif agent == 'gemini' and kind == 'result':
            stats = row.get('stats') or {}
            models = stats.get('models')
            if isinstance(models, dict) and models:
                for name, counters in models.items():
                    counters = counters if isinstance(counters, dict) else {}
                    raw = counters.get('tokens', counters)
                    normalized = tokens(raw if isinstance(raw, dict) else {}, agent)
                    # A registered model with zero aggregate counters is not evidence
                    # that hidden routing/classification calls were free or absent.
                    if not any(value for value in normalized.values()):
                        normalized = {key: None for key in TOKEN_KEYS}
                    snapshots[(name, channel)] = {
                        'model': name, 'provider': provider, 'channel': channel, 'session_id': session_id,
                        'tokens': normalized, 'reported_usd': None, 'line': line,
                        'granular': False, 'request_id': None,
                        'api_requests': number((counters.get('api') or {}).get('totalRequests'))}
                continue
            usage = stats; cumulative = True
        if not isinstance(usage, dict):
            request = ((agent == 'dsh' and kind in ('assistant/attempt', 'assistant/message')) or
                       (agent == 'gemini' and kind == 'gemini') or
                       (agent == 'claude' and kind == 'assistant') or
                       (agent == 'codex' and kind == 'token_usage_record'))
            if not request:
                continue
            usage = {}
        normalized = tokens(usage, agent)
        reported = number(usage.get('cost'))
        entry = {'model': model, 'provider': provider, 'channel': channel, 'session_id': session_id,
                 'tokens': normalized, 'reported_usd': reported, 'line': line, 'granular': not cumulative,
                 'request_id': str(identity or line) if not cumulative else None}
        if agent == 'claude':
            cache_creation = usage.get('cache_creation') or {}
            one_hour = number(cache_creation.get('ephemeral_1h_input_tokens'))
            if one_hour is not None:
                entry['cache_write_1h_tokens'] = one_hour
        if cumulative:
            snapshots[(model, channel)] = entry
        else:
            identity = identity or line
            key = (session_id, str(identity))
            if key not in seen:
                seen.add(key); entries.append(entry)
    if entries:
        if agent == 'gemini':
            native_models = {entry['model'] for entry in entries}
            for snapshot in snapshots.values():
                if snapshot['model'] not in native_models or snapshot_exceeds_native(snapshot, entries):
                    snapshot['tokens'] = {key: None for key in TOKEN_KEYS}
                    snapshot['usage_warning'] = 'CLI model stats include usage not covered by native requests'
                    entries.append(snapshot)
        return entries
    return list(snapshots.values())


def root_ids(agent, rows):
    if agent == 'codex':
        return {r['thread_id'] for r in rows if r.get('type') == 'thread.started' and r.get('thread_id')}
    if agent == 'dsh':
        return {r['sessionId'] for r in rows if r.get('type') == 'session' and r.get('sessionId')}
    return {r['session_id'] for r in rows if r.get('session_id') and
            (agent == 'claude' or r.get('type') == 'init')}


def session_info(agent, rows, default):
    sid, parent = default, None
    for row in rows:
        if row.get('type') == 'session':
            sid, parent = row.get('id', sid), row.get('parentSession')
        elif row.get('type') == 'session_meta':
            data = row.get('payload', {})
            sid = data.get('id', sid)
            source = data.get('source', {})
            if isinstance(source, dict):
                sub = source.get('subagent', {})
                if isinstance(sub, dict):
                    parent = sub.get('thread_spawn', {}).get('parent_thread_id')
    return sid, parent
