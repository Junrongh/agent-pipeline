"""An unchanged creator reply ends the loop without inventing a new review or acceptance."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pmg_agent.pipeline import runner
from pmg_agent.pipeline.state import read


class UnchangedRevisionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.task = runner.Attempt.__new__(runner.Attempt)
        self.task.directory = self.directory
        self.task.case = self.directory / 'case'
        self.task.toolchain = None
        self.task.settings = SimpleNamespace(accept_minor_max=3)
        self.task.snap = {'input': {'path': 'case.png'}, 'max_rounds': 6, 'max_repairs': 2, 'judged': True}
        self.task.s = {'phase': 'creator', 'action': 'revise', 'build': '001', 'repairs': 0,
                       'expected': [{'id': 'r0-s0'}], 'retry': 1, 'rounds': [{
                           'round': 0, 'build': '001', 'render': 'builds/001/render.png',
                           'changes': [], 'addressed': [], 'stop_reason': None,
                           'review': {'status': 'ok', 'ranking_row': {
                               'difference': 1, 'uncertain': 0,
                               'difference_severity': {'major': 1, 'minor': 0, 'unknown': 0}}}}]}
        self.base = self.directory / 'builds/001/build.py'
        self.base.parent.mkdir(parents=True)
        self.base.write_bytes(b'\xef\xbb\xbfpass\r\n')
        self.candidate = self.directory / 'calls/0002-revise/build.py'
        self.candidate.parent.mkdir(parents=True)
        self.candidate.write_bytes(self.base.read_bytes())
        self.addressed = [{'suggestion': 'r0-s0', 'status': 'skipped', 'note': 'No justified change.'}]

    def reply(self, action, context, **attachments):
        self.task.s['pending'] = '0002-revise'
        return {'script': 'build.py', 'summary': 'Retain current candidate.',
                'changes': [], 'addressed': self.addressed}

    def test_unchanged_reply_stops_and_survives_resume_without_another_build(self):
        with patch.object(self.task, 'model_call', side_effect=self.reply), patch.object(runner, 'build_candidate') as build:
            self.task.creator()
        build.assert_not_called()
        state = read(self.directory / 'state.json')
        self.assertEqual((state['phase'], state['build'], state['pending'], state['retry']),
                         ('delivery', '001', None, 0))
        self.assertEqual(len(state['rounds']), 1)
        stopped = read(self.directory / 'rounds.json')['unchanged_revision']
        self.assertEqual(stopped['stop_reason'], 'unchanged_revision')
        self.assertEqual(stopped['addressed'], self.addressed)
        self.assertEqual(stopped['base_build'], '001')
        self.task.s = state  # resume directly at delivery, preserving the reviewed verdict
        chosen, = self.task.delivery_candidates()
        self.assertEqual(runner.open_rubric.visual_status(chosen['review']['ranking_row']), 'failed')

    def test_unchanged_reply_still_must_address_pending_suggestions(self):
        self.addressed = []
        with patch.object(self.task, 'model_call', side_effect=self.reply), self.assertRaisesRegex(ValueError, 'exactly once'):
            self.task.creator()
        self.assertEqual(self.task.s['phase'], 'creator')

    def test_changed_revision_builds_normally(self):
        self.candidate.write_bytes(b'print(1)\n')
        with patch.object(self.task, 'model_call', side_effect=self.reply):
            self.task.creator()
        self.assertEqual((self.task.s['phase'], self.task.s['build']), ('build', '002'))
        self.assertNotIn('unchanged_revision', self.task.s)

    def test_repeated_repaired_build_stops_instead_of_retrying_revision(self):
        self.task.s.update(phase='build', action='repair', build='002',
                           candidate='calls/0002-revise/build.py', creator_call='0003-repair',
                           work={'changes': [], 'addressed': self.addressed})
        with patch.object(runner, 'build_candidate', return_value={'status': 'passed', 'repeat_of': '001'}):
            self.task.build()
        self.assertEqual(self.task.s['phase'], 'delivery')
        self.assertEqual(read(self.directory / 'rounds.json')['unchanged_revision']['build'], '002')
        self.task.s['rounds'] = []
        with patch.object(runner, 'build_candidate', return_value={'status': 'passed', 'repeat_of': '001'}), \
                self.assertRaisesRegex(ValueError, 'without prior rounds'):
            self.task.build()


if __name__ == '__main__':
    unittest.main()
