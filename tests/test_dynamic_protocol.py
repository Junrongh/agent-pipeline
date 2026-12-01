"""Dynamic response contract and uncertainty routing regressions."""
import copy
import json
import unittest

from pmg_agent.evaluator import open_rubric, review
from test_evaluator_assessment import criterion, feedback


class DynamicProtocol(unittest.TestCase):
    def setUp(self):
        self.prompt = open_rubric.prompt('dynamic', 'codex', [('reference', 'ref.png'), ('render', 'render.png')], 'texture')
        start = self.prompt.index('\n{') + 1
        self.answer, end = json.JSONDecoder().raw_decode(self.prompt[start:])
        self.tail = self.prompt[start + end:]

    def test_single_complete_template_passes_live_validator(self):
        self.assertNotIn('\n{', self.tail)
        self.assertEqual(open_rubric.dynamic_errors(self.answer, 'texture'), [])
        self.assertEqual({i.get('uncertain_cause') for i in self.answer['evaluations'] if i['status'] == 'uncertain'},
                         {'dependency_blocked', 'evidence_insufficient'})

    def test_missing_and_invalid_uncertain_cause_rejected(self):
        for value in (None, '', 'unknown'):
            with self.subTest(value=value):
                answer = copy.deepcopy(self.answer)
                item = answer['evaluations'][2]
                if value is None:
                    item.pop('uncertain_cause')
                else:
                    item['uncertain_cause'] = value
                self.assertTrue(any('uncertain_cause' in e for e in open_rubric.dynamic_errors(answer, 'texture')))

    def test_input_failures_are_reported_and_rejected(self):
        for status in ('missing_input', 'unreadable_input'):
            self.assertIn(status, self.prompt)
            answer = {k: self.answer[k] for k in ('protocol_version', 'rubric_version', 'phase', 'match_mode')}
            answer.update(input_status=status, assumptions=[], evidence_limitations=['Image unavailable'])
            self.assertTrue(any('input_status' in e for e in open_rubric.dynamic_errors(answer, 'texture')))

    def test_explicit_cause_routes_without_dependency_links(self):
        for cause in ('dependency_blocked', 'evidence_insufficient'):
            with self.subTest(cause=cause):
                answer = copy.deepcopy(self.answer)
                check = answer['reference_card']['checks'][0]
                item = {**answer['evaluations'][2], 'check_id': check['check_id'], 'uncertain_cause': cause}
                answer['evaluations'] = [item] + [{'check_id': c['check_id'], 'status': 'match'} for c in answer['reference_card']['checks'][1:]]
                self.assertEqual(check['depends_on'], [])
                self.assertEqual(open_rubric.dynamic_errors(answer, 'texture'), [])
                observed = criterion(check['check_id'], 'uncertain')
                observed.update(open_rubric.assessment(item))
                criteria = open_rubric.classify_uncertainty([observed], [check])
                result = review.derive({}, feedback(criteria), {'package': {'reference_card': {'checks': [check]}}}, None, False, 'hash')
                if cause == 'dependency_blocked':
                    self.assertEqual(result['decision'], 'continue')
                    self.assertEqual(result['evidence_requests'], [])
                    self.assertTrue(result['next'])
                else:
                    self.assertEqual(result['stop_reason'], 'evidence_insufficient')
                    self.assertEqual(len(result['evidence_requests']), 1)
