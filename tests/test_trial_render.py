import base64
import hashlib
import json
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from pmg_agent.pipeline import calls, catalog, trial_render
from pmg_agent.pipeline.calls import _prompt
from pmg_agent.pipeline.state import read


class TrialRenderTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.script = self.root / 'build.py'
        self.script.write_text('original')
        self.directory = self.root / 'trials/round-1'
        self.settings = {'images': {}, 'catalog': True, 'edit_build': str(self.script),
                         'trial_render': {'directory': str(self.directory), 'stem': 'tile', 'limit': 2},
                         'query_log': str(self.root / 'tools.jsonl')}
        self.sources = []

    def fake_build(self, directory, number, source, stem, toolchain):
        self.sources.append(source.read_text())
        image = directory / 'builds' / number / 'render-rgb.png'
        image.parent.mkdir(parents=True)
        Image.new('RGB', (4, 4), 'blue' if source.read_text() == 'original' else 'red').save(image)
        return {'status': 'passed', 'render_sha256': hashlib.sha256(image.read_bytes()).hexdigest()}

    def test_current_edits_return_new_image_and_budget_survives_tool_restart(self):
        with patch.object(trial_render, 'build_candidate', self.fake_build), \
                patch.object(trial_render, 'load_toolchain'):
            first = catalog.logged_query(self.settings, 'trial_render', {})
            cached = catalog.logged_query(dict(self.settings), 'trial_render', {})
            self.assertTrue(json.loads(cached['content'][0]['text'])['cached'])
            catalog.query(self.settings, 'edit_build', {'old_text': 'original', 'new_text': 'edited'})
            second = catalog.logged_query(self.settings, 'trial_render', {})
            report = json.loads(second['content'][0]['text'])
            self.assertEqual(report['remaining'], 0)
            self.assertEqual(report['script_sha256'], hashlib.sha256(b'edited').hexdigest())
            self.assertEqual(base64.b64decode(second['content'][1]['data']), Path(report['image']).read_bytes())
            self.assertNotEqual(first['content'][1]['data'], second['content'][1]['data'])
            self.script.write_text('third version')
            denied = catalog.logged_query(dict(self.settings), 'trial_render', {})
            self.assertTrue(denied['isError'])
            self.assertIn('budget exhausted', denied['content'][0]['text'])
            self.script.write_text('original')
            reverted = catalog.logged_query(self.settings, 'trial_render', {})
            self.assertTrue(json.loads(reverted['content'][0]['text'])['cached'])
            self.assertEqual(json.loads(reverted['content'][0]['text'])['remaining'], 0)
        self.assertEqual(self.sources, ['original', 'edited'])
        self.assertFalse((self.root / 'builds').exists())
        self.assertFalse((self.root / 'rounds.json').exists())
        entries = [json.loads(line) for line in (self.root / 'tools.jsonl').read_text().splitlines()]
        self.assertEqual(entries[2]['trial_render']['script_sha256'], report['script_sha256'])

    def test_trial_metrics_use_call_base_and_survive_cache(self):
        reference, base = self.root / 'reference.png', self.root / 'base.png'
        Image.new('RGB', (4, 4), 'red').save(reference)
        Image.new('RGB', (4, 4), 'blue').save(base)
        self.settings['trial_render'].update(reference=str(reference), base_render=str(base), base_build='003')
        with patch.object(trial_render, 'build_candidate', self.fake_build), patch.object(trial_render, 'load_toolchain'):
            first = catalog.query(self.settings, 'trial_render', {})
            metrics = json.loads(first[0]['text'])['color_metrics']
            self.assertEqual(metrics['delta']['palette_lab_emd'], 0)
            self.script.write_text('edited')
            second = catalog.query(self.settings, 'trial_render', {})
            metrics = json.loads(second[0]['text'])['color_metrics']
            self.assertEqual(metrics['base_build'], '003')
            self.assertEqual(metrics['values']['palette_lab_emd'], 0)
            self.assertLess(metrics['delta']['palette_lab_emd'], 0)
            self.assertTrue(all(r['ratio_to_reference'] is None and r['delta'] is None for r in metrics['texture_scales']))
            cached = json.loads(catalog.query(self.settings, 'trial_render', {})[0]['text'])
            self.assertTrue(cached['cached'])
            self.assertEqual(cached['color_metrics'], metrics)
            reference.unlink()
            unavailable = catalog.logged_query(self.settings, 'trial_render', {})
            self.assertNotIn('isError', unavailable)
            self.assertEqual(unavailable['content'][1]['type'], 'image')
            self.assertEqual(json.loads(unavailable['content'][0]['text'])['color_metrics']['status'], 'unavailable')

    def test_texture_ratios_and_deltas_preserve_scale(self):
        reference, base, image = [self.root / name for name in ('ref.png', 'base.png', 'trial.png')]
        patterned = Image.new('RGB', (32, 32))
        patterned.putdata([(50, 50, 50) if (x + y) % 2 else (200, 200, 200)
                          for y in range(32) for x in range(32)])
        patterned.save(reference)
        patterned.save(image)
        Image.new('RGB', (32, 32), (100, 100, 100)).save(base)
        result = trial_render.trial_metrics(reference, image, base, '002')
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(len(result['texture_scales']), 3)
        for row in result['texture_scales']:
            self.assertEqual(row['ratio_to_reference'], 1.0)
            self.assertEqual(row['delta'], 1.0)

    def test_preview_node_listing_is_scoped_and_read_only(self):
        settings = {**self.settings, 'preview_package': 'base.sbs'}
        with patch('pmg_agent.pipeline.node_preview.ports', return_value={'123': {'type': 'blend'}}) as ports:
            result = catalog.query(settings, 'list_preview_nodes', {})
            self.assertEqual(json.loads(result[0]['text']), {'123': {'type': 'blend'}})
            ports.assert_called_once_with('base.sbs')
        with self.assertRaises(ValueError):
            catalog.query(self.settings, 'list_preview_nodes', {})
        with self.assertRaises(ValueError):
            catalog.query(settings, 'list_preview_nodes', {'package': 'other.sbs'})

    def test_failures_and_interruptions_consume_budget(self):
        with patch.object(trial_render, 'load_toolchain'), \
                patch.object(trial_render, 'build_candidate', return_value={
                    'status': 'failed', 'failed_step': 'script', 'error': 'bad script'}) as build:
            result = catalog.logged_query(self.settings, 'trial_render', {})
            self.assertTrue(result['isError'])
            self.assertEqual(json.loads(result['content'][0]['text'])['used'], 1)
            catalog.logged_query(self.settings, 'trial_render', {})
            self.assertEqual(build.call_count, 1)
            self.script.write_text('interrupted')
            build.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                trial_render.render_trial(self.script, self.directory, 'tile', 2)
            self.assertEqual(len(read(self.directory / 'budget.json')['trials']), 2)
            with self.assertRaisesRegex(ValueError, 'budget exhausted'):
                trial_render.render_trial(self.script, self.directory, 'tile', 2)

    def test_limit_changes_and_corrupted_cache_are_rejected(self):
        with patch.object(trial_render, 'build_candidate', self.fake_build), \
                patch.object(trial_render, 'load_toolchain'):
            result = trial_render.render_trial(self.script, self.directory, 'tile', 2)
            with self.assertRaisesRegex(ValueError, 'persisted limit'):
                trial_render.render_trial(self.script, self.directory, 'tile', 3)
            Path(result['image']).write_bytes(b'corrupted')
            with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                trial_render.render_trial(self.script, self.directory, 'tile', 2)

    def test_tool_scope_and_prompt_distinguish_base_and_edited_images(self):
        self.assertIn('trial_render', [t['name'] for t in catalog.tools_for(self.settings)])
        for key in ('edit_build', 'trial_render'):
            settings = dict(self.settings)
            settings.pop(key)
            self.assertNotIn('trial_render', [t['name'] for t in catalog.tools_for(settings)])
        with self.assertRaises(ValueError):
            catalog.query(self.settings, 'trial_render', {'script': 'other.py'})
        prompt = _prompt('revise', 'codex', '', [], {}, 'base', workspace=True,
                         trial_budget={'limit': 3, 'used': 1})
        self.assertIn('1 of 3 trial slots', prompt)
        self.assertIn('CURRENT edited script', prompt)
        self.assertIn('script_sha256', prompt)

    def test_codex_transport_enables_the_trial_tool_and_passes_scoped_settings(self):
        config = {'openai': {}, '_workspace_edit': True, '_trial_render': self.settings['trial_render']}
        with patch.object(calls, 'resolve_cli', return_value=['codex']), \
                patch.object(calls.cli, 'run_codex', return_value=0) as launch:
            calls.launch_session('codex', config, 'prompt', [], self.root, 30,
                                 io.StringIO(), io.StringIO(), catalog=True)
        settings = read(self.root / 'tool-inputs.json')
        self.assertEqual(settings['trial_render'], self.settings['trial_render'])
        self.assertEqual(settings['edit_build'], str(self.script))
        arguments = launch.call_args.args[0]['_codex_arguments']
        enabled = next(a for a in arguments if a.startswith('mcp_servers.pmg.enabled_tools='))
        self.assertIn('trial_render', json.loads(enabled.split('=', 1)[1]))


class WarpTrialIntegration(unittest.TestCase):
    def test_archived_warp_can_be_edited_and_rendered_within_one_round(self):
        from tests.test_pipeline_integration import real_toolchain
        real_toolchain(self)
        fixture = Path(__file__).parent / 'fixtures/porcelain-warp-build.py'
        original = fixture.read_bytes()
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            script = root / 'build.py'
            script.write_bytes(original)
            settings = {'images': {}, 'catalog': True, 'edit_build': str(script),
                        'trial_render': {'directory': str(root / 'trials/round-2'),
                                         'stem': 'porcelain', 'limit': 3}}
            images = []
            for old, new in [(None, None), ('0.30', '0.0'), ('0.0', '0.003')]:
                if old is not None:
                    catalog.query(settings, 'edit_build', {
                        'old_text': "sbsenum.FilterEnum.WARP, {'intensity': " + old + "}",
                        'new_text': "sbsenum.FilterEnum.WARP, {'intensity': " + new + "}"})
                result = catalog.logged_query(settings, 'trial_render', {})
                self.assertNotIn('isError', result, result)
                record = json.loads(result['content'][0]['text'])
                self.assertEqual(record['script_sha256'], hashlib.sha256(script.read_bytes()).hexdigest())
                images.append(record['render_sha256'])
            self.assertEqual(len(set(images)), 3)
            self.assertEqual(record['remaining'], 0)
            self.assertFalse((root / 'rounds.json').exists())
            self.assertFalse((root / 'builds').exists())
        self.assertEqual(fixture.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
