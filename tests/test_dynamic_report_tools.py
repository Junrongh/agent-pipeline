"""Audit non-default attempts and active runs without false failure reports."""
import importlib.util
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/audit_dynamic_batch.py'
SPEC = importlib.util.spec_from_file_location('audit_dynamic_batch', SCRIPT)
audit_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit_module)


class DynamicReportAuditTests(unittest.TestCase):
    def exercise(self, phase, mode):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, export, report = (root / name for name in ('source', 'export', 'report'))
            case = source / 'sample'
            attempt = case / 'evidence/attempt-2'
            report.mkdir()

            def write(path, value):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(value), encoding='utf-8')

            write(report / 'plan.json', dict(source_root=str(source), export=str(export),
                  worktree=str(root), version='test', commit='abc', max_trial_renders=1,
                  cases=[{'stem': 'sample'}, {'stem': 'queued'}]))
            write(case / 'manifest.json', dict(run={'attempts': 2}, delivered_build='001',
                  validation={key: {'status': 'passed' if phase == 'done' else 'not_checked'}
                              for key in ('files', 'compile', 'render')}))
            write(attempt / 'state.json', {'phase': phase})
            snapshot = {'judged': True, 'max_trial_renders': 1, 'git_commit': 'abc'}
            if mode == 'dynamic':
                snapshot['card_selection'] = mode
            write(attempt / 'config.snapshot.json', snapshot)
            write(attempt / 'rounds.json', {'rounds': []})
            write(attempt / 'calls/001/call.json', {'status': 'running'})
            write(attempt / 'builds/001/build.json', {'status': 'running'})
            write(attempt / 'builds/001/evaluation/feedback.json', {'selection_mode': mode})
            (case / 'render.png').write_bytes(b'render')
            (case / 'sample.sbs').write_bytes(b'package')
            shutil.copytree(case, export / 'sample')
            with patch.dict(sys.modules, {'psutil': None}), patch('builtins.print'):
                result = audit_module.audit(report)
            self.assertEqual(result['wrong_trial_budget'], [])
            self.assertEqual(result['wrong_commit'], [])
            self.assertEqual(result['failed_calls'], 0)
            self.assertEqual(result['failed_builds'], 0)
            self.assertEqual(result['technical_delivery_failures'], [])
            sample = result['rows'][0]
            self.assertEqual(sample['card_selection'], mode)
            self.assertEqual(result['dynamic_rounds'], int(mode == 'dynamic'))
            self.assertEqual(result['non_dynamic_feedback'], 0)
            self.assertEqual(sample['missing_export'], [])
            self.assertEqual(sample['changed_export'], [])

    def test_export_checks_use_selected_attempt_and_planned_budget(self):
        self.exercise('done', 'dynamic')

    def test_running_and_queued_cases_are_not_technical_failures(self):
        self.exercise('creator', 'frozen')
