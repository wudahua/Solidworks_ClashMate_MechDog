"""Closed chains with two conditional hinge omissions, independent of CAD filenames."""
import copy
import unittest

from tests.test_axial_repair import chain, evaluate, mate


def specimen(cut=(701, 702), bent=True):
    s = chain()
    for c in s['components']:
        for f in c['cylinders']:
            f['cylinder_radius_m'] = .003
            if bent and f['reference_point_global_m'][0] > .035:
                f['reference_point_global_m'][1] = .03
    for m in s['mates']:
        if bent and m['native_feature_id'] in [702,703]:
            for e in m['entities']:
                e['geometry']['reference_point_global_m'][1] = .03
    s['mates'] += [mate(10,'tip','frame','cylindrical_axis',point=[0,.02,0]),
                   mate(11,'tip','frame','planar_normal')]
    s['mates'] = [m for m in s['mates'] if m['native_feature_id'] not in cut]
    return s


def advice(s):
    return evaluate(s)[2].get('concentric_repair') or {}


class TwoHingeTests(unittest.TestCase):
    def test_adjacent_and_separate(self):
        for second, end in [(702,'joint'),(703,'tip')]:
            s = specimen((701,second))
            old = copy.deepcopy(s)
            v = advice(s)
            self.assertEqual(s,old)
            self.assertEqual(v['scope'],'two_distinct_linkage_pivots')
            self.assertEqual(v['expected_added_mates'],2)
            self.assertEqual([a['kind'] for a in v['actions']],['concentric']*2)
            self.assertFalse(v['native_verified'] or v['write_dispatched'] or v['design_intent_proven'])
            intents = v['plan_arguments']['connection_intent']
            self.assertTrue(all(it['kind']=='revolute' for it in intents))
            self.assertEqual({frozenset((g['component_a'],g['component_b'])) for g in intents},
                             {frozenset(('coupler','joint')),frozenset(('lever',end))})

    def test_previously_movable_joint_cannot_be_locked(self):
        v = advice(specimen(bent=False))
        self.assertEqual(v['reason'],'proposed_batch_conflicts_with_previously_verified_goal')
        self.assertNotIn('plan_arguments',v)

    def test_open_or_incomplete_paths_not_claimed_as_two(self):
        for cut in [(),(701,),(701,702,10,11),(701,702,901),(701,702,703)]:
            v = advice(specimen(cut))
            self.assertFalse(v.get('expected_added_mates') == 2 and v.get('scope') == 'two_distinct_linkage_pivots')

    def test_unmatched_radius_no_combined_plan(self):
        s = specimen()
        for f in s['components'][2]['cylinders']:
            f['cylinder_radius_m'] = .004
        self.assertNotIn('plan_arguments',advice(s))

    def test_fixed_component_no_paired_inference(self):
        s = specimen()
        s['components'][2]['fixed_component'] = True
        self.assertNotEqual(advice(s).get('scope'),'two_distinct_linkage_pivots')

    def test_permutation_keeps_both_pairs(self):
        s = specimen()
        a = advice(s)
        s['components'].reverse()
        s['mates'].reverse()
        for m in s['mates']:
            m['entities'].reverse()
        b = advice(s)
        pairs = lambda v:{frozenset([r['instance_a'],r['instance_b']]) for r in v['actions']}
        self.assertEqual(pairs(a),pairs(b))
