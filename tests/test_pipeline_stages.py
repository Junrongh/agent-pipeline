import json
from dataclasses import replace
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PIL import Image

from pmg_agent.evaluator import open_rubric
from pmg_agent.evaluator.config import OpenRubricConfig
from pmg_agent.pipeline import stages
from pmg_agent.pipeline.state import read
from pmg_agent.sbs import tools as sbs


def base_answer(phase):
    protocol = open_rubric.EVALUATION_PROTOCOL if phase == 'evaluate_frozen' else open_rubric.PROTOCOL
    return {'protocol_version': protocol, 'rubric_version': open_rubric.RUBRIC_VERSION,
            'phase': phase, 'match_mode': 'texture', 'input_status': 'ok',
            'assumptions': [], 'evidence_limitations': []}


def card_answer():
    summaries = dict.fromkeys(open_rubric.LAYER_NAMES, 'parallel lines')
    check = dict(check_id='R01', rule_id='S1.a', entry='S1', layer='structure', target_ids=['a'],
                 target='stripes', reference_evidence='parallel lines', required='parallel lines',
                 allowed_variation=[], evidence_scope='whole', depends_on=[])
    groups = {entry: {'check_ids': ['R01'] if entry == 'S1' else [], 'rationale': 'one visible layer'}
              for entry in open_rubric.ENTRIES}
    return {**base_answer('reference_only'), 'observation_scope': 'whole image',
            'reference_card': {'objects': [{'id': 'a', 'description': 'surface'}], 'checks': [check],
                               'summaries': summaries, 'groups': groups, 'pending_checks': [], 'library_gaps': []}}


class PipelineStages(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.attempt = self.root / 'attempt-1'
        self.script = self.root / 'input.py'
        self.script.write_text('first', encoding='utf-8')
        self.reference = self.root / 'stripes.png'
        Image.new('RGB', (4, 4)).save(self.reference)
        self.settings = OpenRubricConfig(max_retries=1)

    def fake_build(self, number):
        def run(toolchain, script, directory, package, *, environment):
            self.assertNotIn('OPENROUTER_API_KEY', environment)
            package.write_text('<package><graph><identifier v="test"/><graphOutputs><graphoutput>'
                               '<identifier v="base"/><usages><usage><name v="baseColor"/></usage></usages>'
                               '</graphoutput></graphOutputs></graph></package>', encoding='utf-8')
            return {'exit_code': 0}

        def render(toolchain, archive, work, graph, output):
            png = work / 'render.png'
            Image.new('RGB', (512, 512), 'red').save(png)
            return {}, png

        with patch.object(sbs, 'run_script', side_effect=run), patch.object(sbs, 'cook', return_value=({}, 'unused')), \
                patch.object(sbs, 'render', side_effect=render):
            tools = sbs.Toolchain(('cooker',), ('render',), self.root, 5)
            return stages.build_candidate(self.attempt, number, self.script, 'stripes', tools)

    def test_build_commit_failure_repeat_and_recovery(self):
        with patch.object(sbs, 'run_script', side_effect=sbs.BuildError('script', 'bad script')):
            failed = stages.build_candidate(self.attempt, '001', self.script, 'stripes', object())
        self.assertEqual((failed['status'], failed['failed_step'], failed['round']), ('failed', 'script', None))
        first = self.fake_build('002')
        self.assertEqual(first['round'], 0)
        self.assertEqual(self.fake_build('002'), first)
        repeat = self.fake_build('003')
        self.assertEqual((repeat['repeat_of'], repeat['round']), ('002', 0))
        self.assertFalse(any(self.attempt.rglob('evaluation-trigger.json')))
        self.assertFalse(any(self.attempt.rglob('*.sbsar')))
        self.script.write_text('second', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.fake_build('002')
        self.assertEqual(self.fake_build('004')['round'], 1)
        self.script.write_text('first', encoding='utf-8')
        self.assertEqual(self.fake_build('005')['round'], 2)

    def test_dynamic_selection_two_images_no_cache_and_restart_integrity(self):
        self.fake_build('001')
        answer = {**card_answer(), 'protocol_version': open_rubric.DYNAMIC_PROTOCOL,
                  'phase': 'evaluate_dynamic', 'evaluations': [{'check_id': 'R01', 'status': 'match'}],
                  'render_analysis': dict.fromkeys(open_rubric.LAYER_NAMES, 'lines'),
                  'layer_summaries': dict.fromkeys(open_rubric.LAYER_NAMES, 'lines')}
        seen = []
        def session(prompt, images, cwd, timeout, out, err):
            seen.append(images)
            print(json.dumps({'type': 'thread.started', 'thread_id': 'dynamic-test'}), file=out)
            self.assertEqual(len(images), 2)
            self.assertIn('Complete generic rubric:', prompt)
            print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message',
                              'text': json.dumps(answer)}}), file=out)
            return 0
        def evaluate():
            return stages.evaluate_build(self.attempt, '001', 0, self.reference, 'codex', 'model',
                                         self.settings, session, None, None, 6, root=self.root)
        result = evaluate()
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(result['selection_mode'], 'dynamic')
        self.assertFalse((self.attempt / 'card.json').exists())
        path = self.attempt / 'builds/001/evaluation/card.json'
        card = read(path)
        self.assertTrue(card['candidate_visible_during_card_creation'])
        self.assertEqual(evaluate(), result)
        self.assertEqual(len(seen), 1)
        card['package']['reference_card']['checks'][0]['required'] = 'tampered'
        path.write_text(json.dumps(card))
        with self.assertRaisesRegex(ValueError, 'edited'):
            evaluate()
        bad = {**answer, 'evaluations': []}
        self.assertTrue(open_rubric.dynamic_errors(bad, 'texture'))
        self.assertTrue(open_rubric.dynamic_errors(answer, 'layout'))

    def test_frozen_card_reuse_judge_retry_publish_and_unavailable(self):
        self.fake_build('001')
        self.script.write_text('second', encoding='utf-8')
        self.fake_build('002')
        layers = dict.fromkeys(open_rubric.LAYER_NAMES, 'lines')
        evaluation = {**base_answer('evaluate_frozen'), 'evaluations': [{'check_id': 'R01', 'status': 'match'}],
                      'layer_summaries': layers, 'render_analysis': layers}
        answers = iter([card_answer(), {}, evaluation, {}, {}])
        seen = []

        def session(prompt, images, cwd, timeout, out, err):
            if 'frozen_reference_package:' in prompt:
                sent = json.loads(prompt.split('frozen_reference_package:\n', 1)[1].split('\n\nImages:', 1)[0])
                self.assertEqual(set(sent['reference_card']), {'summaries', 'objects', 'checks'})
            seen.append((cwd, [path.name for path in images]))
            self.assertEqual(set(path.name for path in cwd.iterdir()), set(seen[-1][1]))
            out.write(json.dumps({'type': 'thread.started', 'thread_id': f'native-{len(seen)}'}) + '\n')
            out.write(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message',
                                  'text': json.dumps(next(answers))}}) + '\n')
            return 0

        args = (self.reference, 'codex', 'model', self.settings, session)
        save = stages._save
        def crash_after_shared_card(path, value):
            if path.name == 'card-source.json':
                raise KeyboardInterrupt
            save(path, value)
        with patch.object(stages, '_save', side_effect=crash_after_shared_card), self.assertRaises(KeyboardInterrupt):
            stages.prepare_card(self.attempt, *args, root=self.root)
        card = stages.prepare_card(self.attempt, *args, root=self.root)
        self.assertEqual(read(self.attempt / 'card-source.json')['action'], 'create')
        self.assertEqual(stages.prepare_card(self.attempt, *args, root=self.root), card)
        cache = self.root / 'attempt-2'
        self.assertEqual(stages.prepare_card(cache, *args, root=self.root), card)
        self.assertEqual(read(next(cache.glob('calls/*/call.json')))['status'], 'reused')
        # Simulate a process loss between receiving the model events and committing the review.
        with patch.object(stages.review, 'derive', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                stages.evaluate_build(self.attempt, '001', 0, *args, card, None, 6, root=self.root)
        self.assertEqual(len(seen), 3)
        clock = [time.monotonic()]
        judge = stages.open_judge.judge
        def judge_then_slow_postprocessing(*values, **kwargs):
            feedback = judge(*values, **kwargs)
            clock[0] += self.settings.wait_timeout_seconds + 1
            return feedback
        with patch.object(stages, 'time') as timer, \
                patch.object(stages.open_judge, 'judge', side_effect=judge_then_slow_postprocessing):
            timer.monotonic.side_effect = lambda: clock[0]
            result = stages.evaluate_build(self.attempt, '001', 0, *args, card, None, 6, root=self.root)
        self.assertEqual((result['status'], result['stop_reason']), ('ok', 'matches'))
        self.assertEqual(stages.evaluate_build(self.attempt, '001', 0, *args, card, None, 6, root=self.root), result)
        self.assertEqual(len(seen), 3)
        self.assertEqual(seen[0][1], ['reference.png'])
        self.assertEqual(seen[1][1], ['reference.png', 'candidate.png'])
        unavailable = stages.evaluate_build(self.attempt, '002', 1, *args, card, result, 6, root=self.root)
        self.assertEqual(unavailable['status'], 'unavailable')
        self.assertEqual(len(seen), len({cwd for cwd, _ in seen}))
        calls = [read(path) for path in self.attempt.glob('calls/*/call.json')]
        self.assertCountEqual([c['status'] for c in calls], ['ok', 'ok', 'failed', 'failed', 'failed'])
        self.assertEqual({c['session_id'] for c in calls}, {f'native-{n}' for n in range(1, 6)})
        self.assertFalse(any(self.root.glob('.runtime/work/*')))
        with self.assertRaisesRegex(ValueError, 'changed before'):
            (self.attempt / 'builds/001/build.py').write_text('bad', encoding='utf-8')
            stages.evaluate_build(self.attempt, '001', 0, *args, card, None, 6, root=self.root)

    def test_uncertain_judge_preserves_evidence_through_publication(self):
        self.fake_build('001')
        layers = dict.fromkeys(open_rubric.LAYER_NAMES, 'Boundary obscured')
        evaluation = {**base_answer('evaluate_frozen'), 'evaluations': [
            {'check_id': 'R01', 'status': 'uncertain', 'uncertain_cause': 'evidence_insufficient', 'candidate_evidence': 'Boundary obscured',
             'comparison': 'Cannot determine continuity', 'inspection_scope': 'Whole tile',
             'suggestion': 'Provide a comparable boundary crop', 'related_check_ids': [],
             'evidence': 'insufficient', 'severity': None, 'severity_reason': 'The boundary is not visible'}],
            'layer_summaries': layers, 'render_analysis': layers}
        answers = iter([card_answer(), evaluation])

        def session(prompt, images, cwd, timeout, out, err):
            out.write(json.dumps({'type': 'thread.started', 'thread_id': f'evidence-{len(images)}'}) + '\n')
            out.write(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message',
                                  'text': json.dumps(next(answers))}}) + '\n')
            return 0

        args = (self.reference, 'codex', 'model', self.settings, session)
        card = stages.prepare_card(self.attempt, *args, root=self.root)
        original_hash = card['frozen_sha256']
        result = stages.evaluate_build(self.attempt, '001', 0, *args, card, None, 6, root=self.root)
        directory = self.attempt / 'builds/001/evaluation'
        saved = read(directory / 'feedback.json')
        self.assertEqual(saved['protocol_version'], open_rubric.EVALUATION_PROTOCOL)
        self.assertEqual(saved['decision'], 'needs_evidence')
        self.assertIsNone(saved['criteria'][0]['severity'])
        self.assertEqual(saved['criteria'][0]['evidence'], 'insufficient')
        self.assertEqual(result['stop_reason'], 'evidence_insufficient')
        self.assertEqual(result['evidence_requests'][0]['request'], 'Provide a comparable boundary crop')
        self.assertEqual(open_rubric.visual_status(result['ranking_row']), 'not_checked')
        self.assertEqual(stages.evaluate_build(self.attempt, '001', 0, *args, card, None, 6, root=self.root), result)
        self.assertEqual(card['frozen_sha256'], original_hash)
        self.assertEqual(card['protocol_version'], open_rubric.PROTOCOL)

    def test_minor_threshold_is_recorded_and_invalidates_review_cache(self):
        self.fake_build('001')
        layers = dict.fromkeys(open_rubric.LAYER_NAMES, 'A slight boundary difference')
        evaluation = {**base_answer('evaluate_frozen'), 'evaluations': [
            {'check_id': 'R01', 'status': 'difference', 'candidate_evidence': 'Slightly wider lines',
             'comparison': 'Small width difference', 'inspection_scope': 'Whole tile',
             'suggestion': 'Slightly narrow lines', 'related_check_ids': [],
             'evidence': 'sufficient', 'severity': 'minor', 'severity_reason': 'Overall structure preserved'}],
            'layer_summaries': layers, 'render_analysis': layers}
        answers = iter([card_answer(), evaluation])

        def session(prompt, images, cwd, timeout, out, err):
            out.write(json.dumps({'type': 'thread.started', 'thread_id': f'minor-{len(images)}'}) + '\n')
            out.write(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message',
                                  'text': json.dumps(next(answers))}}) + '\n')
            return 0

        self.settings = replace(self.settings, early_stop_minor_max=1)
        args = (self.reference, 'codex', 'model', self.settings, session)
        with patch.object(open_rubric, 'prompt', wraps=open_rubric.prompt) as prompts:
            card = stages.prepare_card(self.attempt, *args, root=self.root)
            result = stages.evaluate_build(self.attempt, '001', 0, *args, card, None, 6, root=self.root)
        self.assertEqual([call.kwargs['image_access_mode'] for call in prompts.call_args_list], ['mcp', 'mcp'])
        self.assertEqual(result['stop_reason'], 'only_minor_differences')
        self.assertEqual(result['next'], [])
        self.assertEqual(result['accept_minor_max'], 3)
        done = read(self.attempt / 'builds/001/evaluation/done.json')
        self.assertEqual(done['inputs']['accept_minor_max'], 3)
        self.assertEqual(done['inputs']['early_stop_minor_max'], 1)
        self.assertEqual(result['early_stop_minor_max'], 1)
        with self.assertRaisesRegex(ValueError, 'no longer matches its inputs'):
            stages.evaluate_build(self.attempt, '001', 0, self.reference, 'codex', 'model',
                                  replace(self.settings, early_stop_minor_max=0), session, card, None, 6, root=self.root)
        with self.assertRaisesRegex(ValueError, 'no longer matches its inputs'):
            stages.evaluate_build(self.attempt, '001', 0, self.reference, 'codex', 'model',
                                  replace(self.settings, accept_minor_max=0), session, card, None, 6, root=self.root)

    def test_non_codex_card_and_judge_receive_only_mcp_image_instructions(self):
        layers = dict.fromkeys(open_rubric.LAYER_NAMES, 'lines')
        evaluation = {**base_answer('evaluate_frozen'), 'evaluations': [{'check_id': 'R01', 'status': 'match'}],
                      'layer_summaries': layers, 'render_analysis': layers}
        for agent in ('claude', 'gemini'):
            with self.subTest(agent=agent):
                self.attempt = self.root / agent / 'attempt-1'
                self.fake_build('001')
                answers = iter([card_answer(), evaluation])
                seen = []

                def session(prompt, images, cwd, timeout, out, err):
                    seen.append(prompt)
                    self.assertEqual(prompt.count('pmg read_image'), 1)
                    self.assertIn('reference: `reference.png`', prompt)
                    self.assertNotIn(cwd.as_posix(), prompt)
                    self.assertNotIn('{{listing}}', prompt)
                    if len(images) == 2:
                        self.assertIn('; render: `candidate.png`', prompt)
                    answer = json.dumps(next(answers))
                    if agent == 'claude':
                        rows = [{'type': 'result', 'subtype': 'success', 'is_error': False,
                                 'session_id': f'{agent}-{len(seen)}', 'result': answer}]
                    else:
                        rows = [{'type': 'init', 'session_id': f'{agent}-{len(seen)}'},
                                {'type': 'message', 'role': 'assistant', 'content': answer},
                                {'type': 'result', 'status': 'success'}]
                    for row in rows:
                        out.write(json.dumps(row) + '\n')
                    return 0

                settings = replace(self.settings, card_store=self.root / agent / 'cards', max_retries=0)
                args = (self.reference, agent, 'model', settings, session)
                card = stages.prepare_card(self.attempt, *args, root=self.root)
                result = stages.evaluate_build(self.attempt, '001', 0, *args, card, None, 0, root=self.root)
                self.assertEqual(result['stop_reason'], 'matches')
                self.assertEqual(len(seen), 2)

    def test_failed_recertification_preserves_current_delivery(self):
        self.fake_build('001')
        case = self.root
        Image.new('RGB', (8, 8)).save(case / 'reference.png')
        old = case / 'render.png'
        old.write_bytes(b'old')
        with patch.object(sbs, 'certify_delivery', return_value={'status': 'failed', 'error': 'mismatch'}):
            outcome = stages.publish_delivery(case, self.attempt, 'stripes', '001', object())
        self.assertEqual(outcome['status'], 'failed')
        self.assertEqual(old.read_bytes(), b'old')
        self.assertTrue((self.attempt / 'material/build.py').is_file())


if __name__ == '__main__':
    unittest.main()
