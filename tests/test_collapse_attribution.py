"""Collapse attribution, frozen-card integrity and ranking invariants."""
import copy
import itertools
import unittest

from pmg_agent.evaluator import open_rubric, review
from test_evaluator_assessment import criterion, feedback


class CollapseAttribution(unittest.TestCase):
    def test_union_transitive_dependencies_related_and_exact_target_fallback(self):
        checks = [
            {'check_id': 'leaf', 'depends_on': ['middle']},
            {'check_id': 'middle', 'depends_on': ['root']},
            {'check_id': 'root', 'rule_id': 'S1.a', 'target_ids': ['a', 'b']},
            {'check_id': 'related'},
            {'check_id': 'fallback', 'target_ids': ['b', 'a']},
            {'check_id': 'partial', 'target_ids': ['a']},
            {'check_id': 'explicit'},
            {'check_id': 'child', 'depends_on': ['explicit']},
            {'check_id': 'external'},
        ]
        items = [criterion(c['check_id'], 'uncertain') for c in checks]
        items[1] = criterion('middle', 'match')
        items[2] = criterion('root', 'difference', 'major')
        items[3]['related_check_ids'] = ['root']
        items[6]['uncertain_cause'] = 'dependency_blocked'
        original = copy.deepcopy((checks, items))
        result = open_rubric.classify_uncertainty(items, checks)
        blocked = {i['id'] for i in result if i.get('uncertain_cause') == 'dependency_blocked'}
        self.assertEqual(blocked, {'leaf', 'related', 'fallback', 'explicit', 'child'})
        self.assertEqual((checks, items), original)
        self.assertEqual(open_rubric.classify_uncertainty(result, checks), result)
        count = open_rubric.counts(result)
        self.assertEqual(count['blocked'], 5)
        self.assertEqual(count['evidence_uncertain'], 2)
        self.assertEqual(count['match'] + count['difference'] + count['blocked'] + count['evidence_uncertain'], len(checks))

    def test_unknown_blocks_but_minor_does_not_and_color_anchor_works(self):
        checks = [{'check_id': 'root', 'rule_id': 'C2.a', 'target_ids': ['a']},
                  {'check_id': 'dependent', 'depends_on': ['root']},
                  {'check_id': 'fallback', 'target_ids': ['a']}]
        for severity, expected in [('major', 2), ('unknown', 1), ('minor', 0)]:
            items = [criterion('root', 'difference', severity), criterion('dependent', 'uncertain'),
                     criterion('fallback', 'uncertain')]
            result = open_rubric.classify_uncertainty(items, checks)
            self.assertEqual(open_rubric.counts(result)['blocked'], expected)

    def test_explicit_blocked_alone_requests_repair_and_fails_acceptance(self):
        item = criterion('a', 'uncertain')
        item['uncertain_cause'] = 'dependency_blocked'
        card = {'package': {'reference_card': {'checks': [{'check_id': 'a', 'layer': 'structure'}]}}}
        result = review.derive({}, feedback([item]), card, None, False, 'hash')
        self.assertEqual(result['decision'], 'continue')
        self.assertEqual(result['evidence_requests'], [])
        self.assertTrue(result['next'])
        self.assertIn('restore', result['next'][0]['target'])
        self.assertEqual(result['observations'][0]['status'], 'blocked')
        self.assertEqual(open_rubric.visual_status(result['ranking_row']), 'failed')
        restored = criterion('a', 'difference', 'major')
        current = review.derive({}, {**feedback([restored]), 'round': 1}, card, result, False, 'hash')
        self.assertEqual(current['versus_previous']['improved'], ['a'])

    def test_monotonicity_for_every_single_check_collapse_in_small_states(self):
        def row(states):
            return {'difference': sum(s in ('major', 'minor', 'unknown') for s in states),
                    'uncertain': sum(s in ('blocked', 'external') for s in states),
                    'blocked': states.count('blocked'),
                    'difference_severity': {s: states.count(s) for s in ('major', 'minor', 'unknown')}}
        for states in itertools.product(('match', 'minor', 'major', 'unknown', 'blocked', 'external'), repeat=4):
            for index, state in enumerate(states):
                if state in ('match', 'minor', 'major', 'unknown'):
                    collapsed = list(states)
                    collapsed[index] = 'blocked'
                    self.assertLess(open_rubric.round_key(row(collapsed)), open_rubric.round_key(row(states)))
        self.assertGreater(open_rubric.round_key(row(['minor'] * 4)),
                           open_rubric.round_key(row(['major', 'match', 'match', 'match'])))
        self.assertGreater(open_rubric.round_key(row(['external'])), open_rubric.round_key(row(['major'])))
