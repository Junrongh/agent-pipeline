"""Usage pricing: load rate tables and estimate API-equivalent money."""
import json
from pathlib import Path

from ..paths import ROOT
from .native import TOKEN_KEYS, number

DEFAULT_PRICING = ROOT / 'config/model-pricing.json'


def load_pricing(path):
    if path is None or not Path(path).exists():
        return {'schema_version': 1, 'models': {}}
    value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict) or value.get('schema_version') != 1 or not isinstance(value.get('models'), dict):
        raise ValueError('Invalid usage pricing schema')
    aliases = value.get('aliases', {})
    if not isinstance(aliases, dict):
        raise ValueError('Pricing aliases must be an object')
    for alias, target in aliases.items():
        if (not isinstance(alias, str) or not alias.strip() or not isinstance(target, str) or not target.strip()
                or alias in value['models']):
            raise ValueError('Pricing aliases require distinct nonempty names and string targets')
    for alias in aliases:
        resolve_pricing_model(value, alias)
    for model, rate in value['models'].items():
        if not isinstance(model, str) or not model.strip() or not isinstance(rate, dict) or not rate.get('source') or not rate.get('verified_at'):
            raise ValueError('Pricing requires exact model, source and verified_at')
        for rates in (rate, rate.get('long_context_rates', {})):
            if not isinstance(rates, dict):
                raise ValueError('Invalid long context rates')
            for key in TOKEN_KEYS:
                if key in rates and number(rates[key]) is None:
                    raise ValueError('Pricing rates must be finite nonnegative USD per million tokens')
    return value


def resolve_pricing_model(pricing, model):
    """Resolve explicit aliases only; unknown native names remain unpriced."""
    aliases = pricing.get('aliases', {})
    seen = set()
    while model in aliases:
        if model in seen:
            raise ValueError(f'Pricing alias cycle: {model}')
        seen.add(model)
        model = aliases[model]
    if seen and model not in pricing['models']:
        raise ValueError(f'Pricing alias target missing: {model}')
    return model


def money(usage, model, reported, pricing, granular=True, cache_write_1h_tokens=None):
    result = estimate_money(usage, model, pricing, granular, cache_write_1h_tokens)
    if reported is not None:
        result.update(reported_credits=reported, reported_source='OpenRouter native usage.cost')
        result['assumptions'].append('Native OpenRouter charge in credits; no implicit USD conversion')
    return result


def estimate_money(usage, model, pricing, granular=True, cache_write_1h_tokens=None):
    rate = pricing['models'].get(resolve_pricing_model(pricing, model))
    if not rate:
        return {'status': 'unavailable', 'usd': None, 'known_usd': None, 'source': None,
                'assumptions': ['No verified price for exact model']}
    assumptions = ['API equivalent estimate; not subscription charges', rate.get('assumption', 'Configured API rates')]
    counts = dict(usage)
    # Catalog overrides use raw USD/token fields and strict prompt thresholds.
    # Time/day conditions need request timestamps not retained in usage v1.
    overrides = rate.get('pricing_overrides', [])
    fields = {'prompt': 'input', 'completion': 'output',
              'input_cache_read': 'cache_read', 'input_cache_write': 'cache_write'}
    effective_overrides = {}
    for override in overrides:
        unsupported = set(override) - set(fields) - {'min_prompt_tokens'}
        if unsupported:
            return {'status': 'unavailable', 'usd': None, 'known_usd': None, 'source': rate['source'],
                    'assumptions': assumptions + ['Unsupported pricing override conditions; request timestamp/conditions unavailable',
                                                  override.get('reason', ', '.join(sorted(unsupported)))]}
        threshold = override.get('min_prompt_tokens')
        if threshold is not None and (not granular or counts['input'] is None):
            return {'status': 'unavailable', 'usd': None, 'known_usd': None, 'source': rate['source'],
                    'assumptions': assumptions + ['Per-request input unavailable for context pricing']}
        if threshold is None or counts['input'] > threshold:
            for raw_key, key in fields.items():
                if raw_key in override:
                    value = number(float(override[raw_key]))
                    if value is None:
                        raise ValueError('Invalid catalog override price')
                    effective_overrides[key] = value * 1_000_000
    rate = {**rate, **effective_overrides}
    if rate.get('cache_write_semantics') == 'same_as_input':
        rate['cache_write'] = rate.get('input')
    if counts['input'] is None or counts['output'] is None:
        return {'status': 'unavailable', 'usd': None, 'known_usd': None, 'source': rate['source'], 'assumptions': ['Missing input/output tokens']}
    threshold = rate.get('long_context_threshold')
    if threshold and not granular:
        return {'status': 'unavailable', 'usd': None, 'known_usd': None, 'source': rate['source'],
                'assumptions': ['Per-request input unavailable for context pricing']}
    long = threshold is not None and (counts['input'] >= threshold if rate.get('long_context_threshold_inclusive')
                                      else counts['input'] > threshold)
    output_rate = rate.get('output')
    if long:
        output_rate = rate.get('long_context_rates', {}).get(
            'output', output_rate * rate.get('long_context_output_multiplier', 1) if output_rate is not None else None)
    output_subtotal = counts['output'] * output_rate / 1_000_000 if output_rate is not None else None
    # Missing cache counters cannot safely be treated as zero at differential rates.
    for key in ('cache_read', 'cache_write'):
        if counts[key] is None:
            if rate.get(key) == rate.get('input'):
                counts[key] = 0
                assumptions.append(f'{key} unavailable; same rate as input')
            else:
                return {'status': 'unavailable', 'usd': None, 'known_usd': output_subtotal, 'source': rate['source'],
                        'assumptions': [f'Missing {key} breakdown; known subtotal includes output only']}
    if counts['cache_read'] + counts['cache_write'] > counts['input']:
        return {'status': 'unavailable', 'usd': None, 'known_usd': None, 'source': rate['source'], 'assumptions': ['Invalid cache/input breakdown']}
    bill = {'input': counts['input'] - counts['cache_read'] - counts['cache_write'],
            'cache_read': counts['cache_read'], 'cache_write': counts['cache_write'], 'output': counts['output']}
    effective = dict(rate)
    if long:
        if 'long_context_rates' in rate:
            effective.update(rate['long_context_rates'])
        else:
            for key in bill:
                if key not in rate:
                    continue
                effective[key] = rate[key] * rate.get(
                    'long_context_output_multiplier' if key == 'output' else 'long_context_input_multiplier', 1)
    storage_unknown = bool(counts['cache_write']) and rate.get('cache_write_semantics') in ('storage_surcharge', 'input_plus_storage', 'unverified_storage')
    if storage_unknown:
        # Written tokens still incur normal input charges. The catalog storage
        # surcharge needs duration, which token counters alone cannot establish.
        effective['cache_write'] = effective.get('input', 0)
        assumptions.append('Cache storage duration unavailable; known subtotal includes normal write input only')
    missing = [key for key, count in bill.items() if count and key not in effective]
    if storage_unknown:
        missing.append('cache_storage')
    if cache_write_1h_tokens is not None:
        if number(cache_write_1h_tokens) is None or cache_write_1h_tokens > bill['cache_write']:
            return {'status': 'unavailable', 'usd': None, 'known_usd': None, 'source': rate['source'],
                    'assumptions': ['Invalid native cache TTL breakdown']}
        bill['cache_write'] -= cache_write_1h_tokens
        bill['cache_write_1h'] = cache_write_1h_tokens
        if cache_write_1h_tokens and 'cache_write_1h' not in effective:
            missing.append('cache_write_1h')
        assumptions.append('Native cache TTL breakdown overrides configured 5-minute write assumption')
    known = [count * effective[key] / 1_000_000 for key, count in bill.items() if key in effective]
    value = sum(known) if known else None
    if missing:
        assumptions.append('Missing category rate: ' + ', '.join(missing) + '; known subtotal excludes these categories')
    return {'status': 'unavailable' if missing else 'estimated', 'usd': None if missing else value,
            'known_usd': value, 'source': rate['source'],
            'verified_at': rate['verified_at'], 'rates_usd_per_million': rate,
            'assumptions': assumptions + ['Reasoning included in output; not charged twice']}


def sum_money(items):
    known = [item['known_usd'] for item in items if item['known_usd'] is not None]
    complete = bool(items) and all(item['usd'] is not None for item in items)
    statuses = {item['status'] for item in items}
    return {'status': ('reported' if statuses == {'reported'} else 'estimated' if statuses and statuses <= {'reported', 'estimated'} else 'unavailable'),
            'usd': sum(known) if complete else None, 'known_usd': sum(known) if known else None,
            'reported_credits': sum(item.get('reported_credits') or 0 for item in items)
            if any(item.get('reported_credits') is not None for item in items) else None,
            'complete': complete}
