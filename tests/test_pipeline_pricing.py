import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pmg_agent.pipeline import archive
from pmg_agent.pipeline.state import read, write
from pmg_agent.usage.native import tokens


class PipelinePricing(unittest.TestCase):
    def test_price_each_request_and_reconcile_with_call_total(self):
        with TemporaryDirectory() as tmp, patch.object(archive, 'ROOT', Path(tmp)):
            root = Path(tmp)
            case = root / 'case'
            attempt = case / 'evidence/attempt-1'
            call = attempt / 'calls/0001-draft'
            store = root / 'agent-state/codex/sessions'
            store.mkdir(parents=True)
            source = store / 'rollout-test-id.jsonl'
            usage = lambda n: dict(input_tokens=n, output_tokens=1, cached_input_tokens=0,
                                   cache_write_input_tokens=0)
            rows = [{'type': 'session_meta', 'payload': {'id': 'test-id'}},
                    {'type': 'turn_context', 'payload': {'model': 'test-model'}}]
            for response, n in [('a', 100), ('a', 100), ('b', 101)]:
                rows.append({'type': 'token_usage_record', 'payload': {
                    'response_id': response, 'usage': usage(n)}})
            source.write_text('\n'.join(map(json.dumps, rows)), encoding='utf-8')
            pricing = root / 'pricing.json'
            write(pricing, {'schema_version': 1, 'models': {'test-model': {
                'source': 'fixture', 'verified_at': 'test', 'input': 1, 'output': 2,
                'pricing_overrides': [{'min_prompt_tokens': 100, 'prompt': '0.000003'}]}}})
            totals = tokens({**usage(201), 'output_tokens': 2}, 'codex')
            meta = dict(agent='codex', session_id='test-id', tokens=totals)
            write(call / 'call.json', meta)

            def summarize():
                archive.summarize_calls(case, attempt, pricing, 'test-model')
                return read(case / 'usage.json')['money']['usd']

            self.assertAlmostEqual(summarize(), (100 + 101 * 3 + 2 * 2) / 1_000_000)
            source.unlink()
            self.assertAlmostEqual(summarize(), 0.000407)
            totals['input'] += 1
            write(call / 'call.json', meta)
            self.assertIsNone(summarize())
            write(call / 'call.json', {**meta, 'status': 'timeout', 'tokens': None})
            self.assertIsNone(summarize())
            money = read(case / 'usage.json')['money']
            self.assertFalse(money['complete'])
            self.assertAlmostEqual(money['known_usd'], 0.000407)
