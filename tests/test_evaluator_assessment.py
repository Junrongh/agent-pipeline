"""Evidence, impact and difference must survive the judge-to-runner boundary independently."""
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pmg_agent.evaluator import config, open_judge, open_rubric, rejudge, review
from pmg_agent.rounds import judged


def criterion(name, status, severity=None, related=()):
    item = {'id': name, 'status': status, 'rule_id': 'S1.a', 'name': 'pattern',
            'candidate_observation': 'Visible pattern', 'difference': 'Reference comparison',
            'suggestion': 'Inspect the boundary' if status == 'uncertain' else 'Adjust the boundary',
            'related_check_ids': list(related)}
    if status != 'match':
        item.update(severity=severity, evidence='insufficient' if status == 'uncertain' else 'sufficient',
                    severity_reason='Visible organizational impact' if severity else 'The boundary is occluded')
    return item


def feedback(items):
    counts = open_rubric.counts(items)
    return {'round': 0, 'build': '001', 'protocol_version': open_rubric.EVALUATION_PROTOCOL,
            'library_version': open_rubric.VERSION, 'criteria': items, 'counts': counts,
            'decision': open_rubric.decision(counts), 'frozen_targets': {},
            'improvements': open_rubric.improvements(0, [i['id'] for i in items], items)}


def derive(items, last_round=False, **options):
    card = {'package': {'reference_card': {'checks': [
        {'check_id': i['id'], 'layer': 'structure'} for i in items]}}}
    return review.derive({}, feedback(items), card, None, last_round, 'hash', **options)


class Assessments(unittest.TestCase):
    def test_round_limit_clears_actions_but_retains_major_and_uncertain_evidence(self):
        items = [criterion('R1', 'difference', 'major'), criterion('R2', 'uncertain')]
        self.assertTrue(derive(items)['next'])
        result = derive(items, last_round=True)
        self.assertEqual(result['stop_reason'], 'round_limit')
        self.assertEqual(result['next'], [])
        self.assertEqual(len(result['observations']), 2)
        self.assertEqual(result['evidence_requests'][0]['criterion'], 'R2')

    def test_minor_difference_continues_but_delivery_acceptance_is_configurable(self):
        result = derive([criterion('R1', 'difference', 'minor')])
        self.assertEqual(result['observations'][0]['severity'], 'minor')
        self.assertEqual(result['observations'][0]['evidence'], 'sufficient')
        self.assertEqual(result['decision'], 'continue')
        self.assertEqual(open_rubric.visual_status(result['ranking_row'], accept_minor_max=3), 'passed')
        self.assertEqual(open_rubric.visual_status(result['ranking_row'], accept_minor_max=0), 'failed')

    def test_early_stop_requires_bounded_minor_only_evidence(self):
        minor = criterion('a', 'difference', 'minor')
        result = derive([minor], early_stop_minor_max=1)
        self.assertEqual(result['stop_reason'], 'only_minor_differences')
        self.assertEqual(result['next'], [])
        for items in ([minor, criterion('b', 'uncertain')],
                      [minor, criterion('b', 'difference', 'major')],
                      [minor, criterion('b', 'difference', 'unknown')],
                      [minor, criterion('b', 'difference', 'minor')]):
            with self.subTest(items=items):
                self.assertEqual(derive(items, early_stop_minor_max=1)['decision'], 'continue')
        self.assertEqual(derive([minor], early_stop_minor_max=1, accept_minor_max=0)['decision'], 'continue')
        self.assertEqual(derive([minor], early_stop_minor_max=0)['decision'], 'continue')

    def test_early_stop_config_validation(self):
        section = dict(match_mode='texture', max_retries=0, session_timeout_seconds=1,
                       wait_timeout_seconds=2, card_store=None)
        self.assertEqual(config._open_rubric(section, 'test').early_stop_minor_max, 0)
        self.assertEqual(config._open_rubric({**section, 'early_stop_minor_max': 1}, 'test').early_stop_minor_max, 1)
        for value in (-1, True, 1.5, '1', None, 4):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'early_stop_minor_max'):
                config._open_rubric({**section, 'early_stop_minor_max': value}, 'test')

    def test_uncertainty_resolution_and_regression_are_listed(self):
        previous = derive([criterion('a', 'uncertain'), criterion('b', 'uncertain'),
                           criterion('c', 'difference', 'minor'), criterion('d', 'difference', 'major')])
        current = derive([criterion('a', 'match'), criterion('b', 'difference', 'minor'),
                          criterion('c', 'uncertain'), criterion('d', 'uncertain')])
        result = review._versus(current['ranking_row'], current['statuses'], current['severities'], previous)
        self.assertEqual(result['improved'], ['a', 'b'])
        self.assertEqual(result['regressions'], ['c', 'd'])

    def test_transitive_upstream_major_defers_dependent_suggestions(self):
        items = [criterion('detail', 'difference', 'major'), criterion('middle', 'match'),
                 criterion('shape', 'difference', 'major')]
        checks = [{'check_id': 'detail', 'depends_on': ['middle']},
                  {'check_id': 'middle', 'depends_on': ['shape']}, {'check_id': 'shape', 'depends_on': []}]
        result = open_rubric.improvements(0, ['detail', 'middle', 'shape'], items, checks)
        self.assertEqual(result[0]['criterion_ids'], ['shape'])
        self.assertEqual(result[1]['upstream_major'], ['shape'])
        self.assertIn('upstream major active', result[1]['target'])
        items[2] = criterion('shape', 'match')
        result = open_rubric.improvements(1, ['detail', 'middle', 'shape'], items, checks)
        self.assertNotIn('upstream_major', result[0])

    def test_rank_prefers_three_minor_to_two_major(self):
        minor = derive([criterion(f'R{i}', 'difference', 'minor') for i in range(3)])
        major = derive([criterion(f'R{i}', 'difference', 'major') for i in range(2)])
        self.assertGreater(open_rubric.round_key(minor['ranking_row']), open_rubric.round_key(major['ranking_row']))

    def test_last_round_minor_threshold(self):
        for count, threshold, reason in ((3, 3, 'only_minor_differences'), (4, 3, 'round_limit'),
                                         (1, 0, 'round_limit')):
            with self.subTest(count=count, threshold=threshold):
                result = derive([criterion(f'R{i}', 'difference', 'minor') for i in range(count)],
                                last_round=True, accept_minor_max=threshold)
                self.assertEqual(result['stop_reason'], reason)
                self.assertEqual(result['decision'], 'stop')
                self.assertEqual(result['next'], [])
                self.assertEqual(len(result['observations']), count)

    def test_severity_transitions_and_legacy_observations(self):
        previous = derive([criterion('a', 'match'), criterion('b', 'difference', 'minor'),
                           criterion('c', 'difference', 'major'), criterion('d', 'match')])
        current = derive([criterion('a', 'difference', 'minor'), criterion('b', 'difference', 'major'),
                          criterion('c', 'difference', 'minor'), criterion('d', 'uncertain')])
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                if legacy:
                    previous.pop('severities')
                result = review._versus(current['ranking_row'], current['statuses'], current['severities'], previous)
                self.assertEqual(result['minor_shifts'], ['a'])
                self.assertEqual(result['regressions'], ['b', 'd'])
                self.assertEqual(result['improved'], ['c'])

    def test_missing_or_inconsistent_severities_cannot_accept(self):
        for severity in (None, {}, {'minor': 1}, {'minor': 4}, {'minor': -1}, {'minor': '3'}):
            row = {'difference': 3, 'uncertain': 0, 'difference_severity': severity}
            with self.subTest(severity=severity):
                self.assertEqual(open_rubric.visual_status(row), 'failed')
        result = derive([criterion('a', 'difference', 'minor'), criterion('b', 'uncertain')], last_round=True)
        self.assertEqual(open_rubric.visual_status(result['ranking_row']), 'failed')
        self.assertEqual(result['stop_reason'], 'round_limit')

    def test_accept_minor_configuration_validation(self):
        section = dict(match_mode='texture', max_retries=0, session_timeout_seconds=1,
                       wait_timeout_seconds=2, card_store=None)
        self.assertEqual(config._open_rubric(section, 'test').accept_minor_max, 3)
        self.assertEqual(config._open_rubric({**section, 'accept_minor_max': 0}, 'test').accept_minor_max, 0)
        for value in (-1, True, 1.5, '3', None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'accept_minor_max'):
                config._open_rubric({**section, 'accept_minor_max': value}, 'test')

    def test_independent_delivery_honors_configured_threshold(self):
        result = derive([criterion('R1', 'difference', 'minor')], last_round=True)
        entries = [{'round': 0, 'builds': ['001'], 'problems': [], 'review_state': 'ok', 'review': result}]
        for threshold, expected in ((0, 'failed'), (3, 'passed')):
            rules = SimpleNamespace(max_rounds=0, evaluator={'accept_minor_max': threshold})
            with patch.object(judged, 'load_records', return_value=(entries, {})):
                self.assertEqual(judged.verdict('unused', rules), (expected, 0))

    def test_rejudge_index_preserves_severity_and_saved_acceptance_policy(self):
        data = feedback([criterion(f'R{i}', 'difference', 'minor') for i in range(3)])
        data.update(source={'build': '001', 'kind': 'delivered'}, judge_model='test', accept_minor_max=3)
        row = rejudge.row_from_feedback('case', data)
        self.assertEqual(rejudge.side([row])['accepted'], 1)
        major = feedback([criterion(f'R{i}', 'difference', 'major') for i in range(2)])
        major.update(source=data['source'], judge_model='test', accept_minor_max=3)
        self.assertGreater(rejudge.rank_key(row), rejudge.rank_key(rejudge.row_from_feedback('case', major)))
        del data['accept_minor_max']
        self.assertEqual(rejudge.side([rejudge.row_from_feedback('case', data)])['accepted'], 0)

    def test_uncertainty_stops_without_acceptance_or_edit_request(self):
        result = derive([criterion('R1', 'uncertain')])
        self.assertIsNone(result['observations'][0]['severity'])
        self.assertEqual(result['observations'][0]['evidence'], 'insufficient')
        self.assertEqual((result['decision'], result['stop_reason']), ('stop', 'evidence_insufficient'))
        self.assertEqual(result['judge_decision'], 'needs_evidence')
        self.assertEqual(result['next'], [])
        self.assertEqual(result['evidence_requests'], [{'criterion': 'R1', 'request': 'Inspect the boundary'}])
        self.assertEqual(open_rubric.visual_status(result['ranking_row']), 'not_checked')

    def test_mixed_evidence_continues_only_confirmed_edits(self):
        result = derive([criterion('R1', 'uncertain'), criterion('R2', 'difference', 'major')])
        self.assertEqual(result['decision'], 'continue')
        self.assertEqual(result['next'][0]['criterion_ids'], ['R2'])
        self.assertEqual(len(result['evidence_requests']), 1)

    def test_all_matches_accept_and_historical_uncertainty_does_not(self):
        result = derive([criterion('R1', 'match')])
        self.assertEqual(result['stop_reason'], 'matches')
        self.assertEqual(open_rubric.visual_status(result['ranking_row']), 'passed')
        self.assertEqual(open_rubric.visual_status({'decision': 'no_difference_observed',
                                                   'difference': 0, 'uncertain': 1}), 'not_checked')

    def test_historical_difference_does_not_invent_impact(self):
        item = criterion('R1', 'difference', 'minor')
        for key in ('severity', 'severity_reason', 'evidence'):
            del item[key]
        result = derive([item])
        self.assertEqual(result['observations'][0]['severity'], 'unknown')

    def test_priority_merges_root_cause_before_truncation(self):
        items = [criterion(f'R{i}', 'difference', 'minor') for i in range(6)]
        items += [criterion('R6', 'difference', 'major', ['R0']), criterion('R7', 'difference', 'unknown')]
        result = feedback(items)['improvements']
        self.assertEqual(result[0]['criterion_ids'], ['R0', 'R6'])
        self.assertEqual(result[0]['severity'], 'major')
        self.assertEqual(result[0]['target'], 'Cluster R0, R6 (major): see linked observations')
        self.assertEqual(result[1]['target'], 'R7 (unknown): see observation')
        self.assertEqual(result[1]['criterion_ids'], ['R7'])
        self.assertEqual(len(result), open_rubric.MAX_IMPROVEMENTS)
        self.assertEqual(len({item['id'] for item in result}), len(result))

    def test_markdown_preserves_assessment_axes_and_reasons(self):
        text = open_judge.markdown(feedback([criterion('R1', 'difference', 'minor'), criterion('R2', 'uncertain')]))
        self.assertIn('| minor | sufficient | Visible organizational impact |', text)
        self.assertIn('| - | insufficient | The boundary is occluded |', text)

    def test_validation_rejects_missing_or_conflicting_assessments(self):
        item = {'check_id': 'R1', 'status': 'difference', 'candidate_evidence': 'lines',
                'comparison': 'too wide', 'inspection_scope': 'whole tile', 'suggestion': 'narrow lines',
                'related_check_ids': [], 'severity': 'minor', 'severity_reason': 'Arrangement preserved',
                'evidence': 'sufficient'}
        data = {'protocol_version': open_rubric.EVALUATION_PROTOCOL, 'rubric_version': open_rubric.RUBRIC_VERSION,
                'phase': 'evaluate_frozen', 'input_status': 'ok', 'assumptions': [], 'evidence_limitations': [],
                'evaluations': [item], 'render_analysis': dict.fromkeys(open_rubric.LAYER_NAMES, 'lines'),
                'layer_summaries': dict.fromkeys(open_rubric.LAYER_NAMES, 'lines')}
        card = {'checks': [{'check_id': 'R1'}]}
        self.assertEqual(open_rubric.evaluation_errors(data, card), [])
        for changes in ({'severity': None}, {'evidence': 'insufficient'}, {'severity_reason': ''},
                        {'status': 'uncertain', 'evidence': 'insufficient', 'severity': 'minor'}):
            invalid = copy.deepcopy(data)
            invalid['evaluations'][0].update(changes)
            with self.subTest(changes=changes):
                self.assertTrue(open_rubric.evaluation_errors(invalid, card))
        invalid = copy.deepcopy(data)
        del invalid['evaluations'][0]['severity']
        self.assertTrue(open_rubric.evaluation_errors(invalid, card))
        data['evaluations'][0].update(status='uncertain', evidence='insufficient', severity=None)
        self.assertTrue(open_rubric.evaluation_errors(data, card))
        self.assertEqual(open_rubric.evaluation_errors(data, card, require_uncertain_cause=False), [])
        data['evaluations'][0]['uncertain_cause'] = 'evidence_insufficient'
        self.assertEqual(open_rubric.evaluation_errors(data, card), [])
        data['protocol_version'] = open_rubric.PROTOCOL
        self.assertIn('protocol_version or phase mismatch', open_rubric.evaluation_errors(data, card))


if __name__ == '__main__':
    unittest.main()
