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
        self.assertEqual(blocked, {'related', 'fallback', 'explicit', 'child'})
        self.assertEqual((checks, items), original)
        self.assertEqual(open_rubric.classify_uncertainty(result, checks), result)
        count = open_rubric.counts(result)
        self.assertEqual(count['blocked'], 4)
        self.assertEqual(count['evidence_uncertain'], 3)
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

    def test_preserve_explicit_visual_advice_and_replace_only_fallback(self):
        checks = [{'check_id': 'root'}, {'check_id': 'explicit'},
                  {'check_id': 'fallback', 'depends_on': ['root']}]
        items = [criterion('root', 'difference', 'major'), criterion('explicit', 'uncertain'),
                 criterion('fallback', 'uncertain')]
        items[1].update(uncertain_cause='dependency_blocked', suggestion='Restore the missing fan-shaped arcs.')
        items[2].update(uncertain_cause='evidence_insufficient', suggestion='Provide a higher resolution image.')
        original = copy.deepcopy(items)
        result = open_rubric.classify_uncertainty(items, checks)
        self.assertEqual(result[1]['suggestion'], items[1]['suggestion'])
        self.assertIn('Restore the missing host', result[2]['suggestion'])
        self.assertEqual(open_rubric.classify_uncertainty(result, checks), result)
        self.assertEqual(items, original)
        for check in checks:
            check['layer'] = 'structure'
        derived = review.derive({}, feedback(result), {'package': {'reference_card': {'checks': checks}}},
                                None, False, 'hash')
        observation = next(i for i in derived['observations'] if i['criterion'] == 'explicit')
        self.assertEqual(observation['suggestion'], items[1]['suggestion'])

    def test_observable_intermediate_stops_but_blocked_intermediate_propagates(self):
        checks = [{'check_id': 'leaf', 'depends_on': ['middle']},
                  {'check_id': 'middle', 'depends_on': ['root']}, {'check_id': 'root'}]
        for state, severity, expected in [('match', None, 'evidence_insufficient'),
                                          ('difference', 'minor', 'evidence_insufficient'),
                                          ('uncertain', None, 'dependency_blocked'),
                                          ('difference', 'unknown', 'dependency_blocked')]:
            with self.subTest(state=state, severity=severity):
                leaf = criterion('leaf', 'uncertain')
                leaf.update(uncertain_cause='evidence_insufficient', suggestion='Provide 1024px detail for micro-grains.')
                result = open_rubric.classify_uncertainty(
                    [leaf, criterion('middle', state, severity), criterion('root', 'difference', 'major')], checks)
                self.assertEqual(result[0]['uncertain_cause'], expected)
                if expected == 'evidence_insufficient':
                    self.assertEqual(result[0]['suggestion'], leaf['suggestion'])

    def test_fold_blocked_fanout_before_five_item_limit(self):
        for route in ('dependency', 'anchor', 'related', 'transitive_unknown'):
            with self.subTest(route=route):
                items = [criterion(f'b{i}', 'uncertain') for i in range(6)]
                for item in items:
                    item['uncertain_cause'] = 'dependency_blocked'
                    if route == 'related':
                        item['related_check_ids'] = ['root']
                items += [criterion('root', 'difference', 'unknown' if route == 'transitive_unknown' else 'major')]
                items += [criterion(f'm{i}', 'difference', 'minor') for i in range(4)]
                checks = [{'check_id': item['id']} for item in items]
                checks[6].update(rule_id='S1.a', target_ids=['host'])
                for i in range(6):
                    if route == 'anchor':
                        checks[i]['target_ids'] = ['host']
                    elif route in ('dependency', 'transitive_unknown'):
                        checks[i]['depends_on'] = ['b0' if route == 'transitive_unknown' and i else 'root']
                original = copy.deepcopy((items, checks))
                result = open_rubric.improvements(0, [i['id'] for i in items], items, checks)
                self.assertEqual(len(result), 5)
                self.assertEqual(set(result[0]['criterion_ids']), {'root'} | {f'b{i}' for i in range(6)})
                self.assertIn('[unblocks 6 blocked check(s)]', result[0]['target'])
                self.assertEqual([r['criterion_ids'] for r in result[1:]], [[f'm{i}'] for i in range(4)])
                self.assertEqual((items, checks), original)

    def test_orphan_blocked_is_retained_and_match_is_not_a_repair_path(self):
        items = [criterion('root', 'difference', 'major'), criterion('middle', 'match'),
                 criterion('blocked', 'uncertain'), criterion('minor', 'difference', 'minor')]
        items[2]['uncertain_cause'] = 'dependency_blocked'
        checks = [{'check_id': 'root'}, {'check_id': 'middle', 'depends_on': ['root']},
                  {'check_id': 'blocked', 'depends_on': ['middle']}, {'check_id': 'minor'}]
        result = open_rubric.improvements(0, [i['id'] for i in items], items, checks)
        isolated = next(r for r in result if r['criterion_ids'] == ['blocked'])
        self.assertIn('restore', isolated['target'])
        self.assertNotIn('unblocks', isolated['target'])
        self.assertEqual(len(result), 3)

    def test_shared_blocked_does_not_merge_or_defer_independent_repairs(self):
        for linked in (False, True):
            with self.subTest(linked=linked):
                items = [criterion('blocked', 'uncertain'), criterion('first', 'difference', 'major'),
                         criterion('second', 'difference', 'major'), criterion('minor', 'difference', 'minor')]
                items[0]['uncertain_cause'] = 'dependency_blocked'
                if linked:
                    items[0]['related_check_ids'] = ['first', 'second']
                checks = [{'check_id': 'blocked', 'depends_on': ['first', 'second']},
                          {'check_id': 'first'}, {'check_id': 'second'}, {'check_id': 'minor'}]
                result = open_rubric.improvements(0, [i['id'] for i in items], items, checks)
                self.assertEqual([r['criterion_ids'] for r in result],
                                 [['blocked', 'first'], ['second'], ['minor']])
                self.assertIn('also requires repairs: second', result[0]['target'])
                self.assertNotIn('upstream_major', result[0])
                self.assertEqual(sum('blocked' in r['criterion_ids'] for r in result), 1)
