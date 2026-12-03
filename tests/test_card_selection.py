from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import importlib.util
import sys
import unittest
from unittest.mock import patch

import yaml

from pmg_agent.__main__ import main
from pmg_agent.evaluator import config
from pmg_agent.paths import ROOT


class CardSelectionTests(unittest.TestCase):
    def test_evaluator_yaml_card_selection_defaults_and_validation(self):
        self.assertEqual(config.OpenRubricConfig().card_selection, 'dynamic')
        self.assertEqual(config.load().open_rubric.card_selection, 'dynamic')
        document = yaml.safe_load(config.CONFIG.read_bytes())
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'evaluator.yaml'
            section = document['open_rubric']
            del section['card_selection']
            path.write_text(yaml.safe_dump(document), encoding='utf-8')
            self.assertEqual(config.load(path).open_rubric.card_selection, 'dynamic')
            for mode in ('dynamic', 'frozen', 'other', None, False, []):
                with self.subTest(mode=mode):
                    section['card_selection'] = mode
                    path.write_text(yaml.safe_dump(document), encoding='utf-8')
                    if mode in ('dynamic', 'frozen'):
                        self.assertEqual(config.load(path).open_rubric.card_selection, mode)
                    else:
                        with self.assertRaisesRegex(ValueError, r'open_rubric\.card_selection must be dynamic or frozen'):
                            config.load(path)

    def test_run_rejects_card_selection_without_evaluator(self):
        command = ['pmg_agent', 'run', 'codex', '--reference', 'image.png', '--prompt', 'brief',
                   '--evaluator', '0', '--card-selection', 'frozen']
        with patch.object(sys, 'argv', command), redirect_stderr(StringIO()) as stderr:
            with self.assertRaises(SystemExit) as error:
                main()
        self.assertEqual(error.exception.code, 2)
        self.assertIn('--card-selection requires --evaluator 1', stderr.getvalue())

    def test_batch_dry_run_forwards_only_an_explicit_mode(self):
        spec = importlib.util.spec_from_file_location('pipeline_batch', ROOT / 'scripts/pipeline_batch.py')
        batch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(batch)
        with TemporaryDirectory() as folder, patch.object(batch, 'ROOT', Path(folder)), \
                patch('pmg_agent.task.run.configured_model', return_value='test-model'):
            (batch.ROOT / 'data').mkdir()
            (batch.ROOT / 'data/image.png').touch()
            (batch.ROOT / 'brief.md').touch()
            command = ['codex', '--reference-dir', 'data', '--prompt-file', 'brief.md',
                       '--output-version', 'test', '--dry-run', '--evaluator']
            for mode in (None, 'dynamic', 'frozen'):
                with self.subTest(mode=mode), redirect_stdout(StringIO()) as stdout:
                    option = ['--card-selection', mode] if mode else []
                    self.assertEqual(batch.main([*command, '1', *option]), 0)
                    if mode:
                        self.assertIn(f'--card-selection {mode}', stdout.getvalue())
                    else:
                        self.assertNotIn('--card-selection', stdout.getvalue())
            with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as error:
                batch.main([*command, '0', '--card-selection', 'frozen'])
            self.assertEqual(error.exception.code, 2)
            self.assertIn('--card-selection requires --evaluator 1', stderr.getvalue())
            self.assertFalse((batch.ROOT / 'output').exists())
