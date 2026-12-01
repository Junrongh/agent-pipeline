"""Evidence, impact and difference must survive the judge-to-runner boundary independently."""
import copy
import unittest

from pmg_agent.evaluator import open_judge, open_rubric, review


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


def derive(items):
    card = {'package': {'reference_card': {'checks': [
        {'check_id': i['id'], 'layer': 'structure'} for i in items]}}}
    return review.derive({}, feedback(items), card, None, False, 'hash')


class Assessments(unittest.TestCase):
    def test_minor_difference_is_not_promoted_to_major_or_accepted(self):
        result = derive([criterion('R1', 'difference', 'minor')])
        self.assertEqual(result['observations'][0]['severity'], 'minor')
        self.assertEqual(result['observations'][0]['evidence'], 'sufficient')
        self.assertEqual(result['decision'], 'continue')
        self.assertEqual(open_rubric.visual_status(result['ranking_row']), 'failed')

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
        self.assertEqual(open_rubric.evaluation_errors(data, card), [])
        data['protocol_version'] = open_rubric.PROTOCOL
        self.assertIn('protocol_version or phase mismatch', open_rubric.evaluation_errors(data, card))


if __name__ == '__main__':
    unittest.main()
