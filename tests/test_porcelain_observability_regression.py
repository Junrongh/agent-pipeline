"""Offline replay of actual 2026-12-02 judgments; no model or SAT dependency."""
import copy
import json
from pathlib import Path
import unittest

from pmg_agent.evaluator import open_rubric, rejudge, review
from pmg_agent.pipeline.runner import Attempt


FIXTURE = Path(__file__).parent / 'fixtures/porcelain-observability-regression.json'


class PorcelainObservabilityRegression(unittest.TestCase):
    def test_archived_collapse_is_worse_and_not_selected_for_delivery(self):
        fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
        before = copy.deepcopy(fixture)
        rows, previous = [], None
        for entry in fixture['rounds']:
            feedback = entry['feedback']
            result = review.derive({}, feedback, fixture['card'], previous,
                                  feedback['round'] == 2, entry['source_feedback_sha256'])
            rows.append({'round': feedback['round'], 'build': feedback['build'],
                         'review': result, 'stop_reason': result['stop_reason']})
            previous = result
        ranked = [r['review']['ranking_row'] for r in rows]
        self.assertEqual(fixture['original_delivered_build'], '004')
        self.assertEqual(fixture['rounds'][-1]['original_versus_previous']['overall'], 'better')
        # Reproduce the old policy before asserting its replacement.
        def old_key(row):
            severity = open_rubric.severity_counts(row)
            return (-(severity['major'] + severity['unknown']), -severity['major'],
                    -(row['uncertain'] + severity['minor']), -row['uncertain'])
        self.assertEqual(max(ranked, key=old_key)['build'], '004')
        self.assertEqual([open_rubric.round_key(r) for r in ranked],
                         [(-11, -2, -7, -7, -1), (-11, -2, -7, -7, -2), (-19, -16, -3, -3, 0)])
        last = rows[-1]['review']
        self.assertEqual(last['versus_previous']['overall'], 'worse')
        self.assertEqual(last['versus_previous']['improved'], [])
        self.assertIn('R06', last['versus_previous']['regressions'])
        self.assertEqual(last['next'], [])
        self.assertEqual(len(last['evidence_requests']), 0)
        self.assertEqual(open_rubric.best_round(ranked)['build'], '002')
        self.assertLess(rejudge.rank_key({'ranking_row': ranked[-1], 'counts': {}}),
                        rejudge.rank_key({'ranking_row': ranked[0], 'counts': {}}))
        task = Attempt.__new__(Attempt)
        task.snap = {'judged': True}
        task.s = {'rounds': rows}
        self.assertEqual(task.delivery_candidates()[0]['build'], '002')
        task.s['fallback'] = {'reason': 'repair_budget_exhausted'}
        self.assertEqual([r['build'] for r in task.delivery_candidates()], ['002', '003', '004'])
        # Replaying selection does not publish a replacement or grant acceptance.
        self.assertTrue(all(open_rubric.visual_status(r) == 'failed' for r in ranked))
        self.assertEqual(fixture, before)

    def test_blocked_cannot_improve_an_otherwise_identical_candidate(self):
        def row(major=0, minor=0, unknown=0, uncertain=0):
            return {'difference': major + minor + unknown, 'uncertain': uncertain,
                    'difference_severity': {'major': major, 'minor': minor, 'unknown': unknown}}
        for severity in ('major', 'minor', 'unknown'):
            with self.subTest(severity=severity):
                known = row(**{severity: 1})
                missing = {**row(uncertain=1), 'blocked': 1}
                self.assertLess(open_rubric.round_key(missing), open_rubric.round_key(known))
        self.assertGreater(open_rubric.round_key(row()), open_rubric.round_key(row(uncertain=1)))
        # A small evidence gap does not automatically lose to many confirmed major defects.
        self.assertGreater(open_rubric.round_key(row(uncertain=1)), open_rubric.round_key(row(major=5)))
        self.assertEqual(open_rubric.visual_status(row(uncertain=1)), 'not_checked')


if __name__ == '__main__':
    unittest.main()
