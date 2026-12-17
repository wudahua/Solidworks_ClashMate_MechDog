import copy
import unittest

from sw_mcp import concentric_repair, connection_recommendations
from tests.test_axial_repair import support_chain, evaluate, mate

def gap(stop=True,peer=True):
    s = support_chain()
    s['mates'] = [m for m in s['mates'] if m['native_feature_id'] != 702]
    if stop:
        s['mates'].append(mate(902, 'joint', 'lever', 'planar_normal'))
    for c in s['components']:
        for f in c['cylinders']:
            f.update(cylinder_radius_m=.003, area_m2=.0002)
    if peer:
        for m in s['mates']:
            if m['native_feature_id']==13:
                for e in m['entities']:
                    e['geometry'].update(cylinder_radius_m=.003, area_m2=.0002)
    return s

class ConcentricRepairTests(unittest.TestCase):
    def test_recommend_only_missing_actions(self):
        for stop in (True, False):
            with self.subTest(stop=stop):
                s = gap(stop)
                before = copy.deepcopy(s)
                result = evaluate(s)[2]['concentric_repair']
                self.assertEqual(s, before)
                self.assertEqual(result['status'], 'conditional_preview_available')
                self.assertFalse(result['write_dispatched'])
                self.assertFalse(result['design_intent_proven'])
                self.assertFalse(result['native_verified'])
                self.assertEqual(result['expected_added_mates'], 1 if stop else 2)
                self.assertEqual([a['kind'] for a in result['actions']],
                                 ['concentric'] if stop else ['concentric','distance'])
                self.assertEqual(result['existing_feature_ids'], [902] if stop else [])
                goal, = result['plan_arguments']['connection_intent']
                self.assertEqual({goal['component_a'],goal['component_b']}, {'joint','lever'})
                self.assertEqual(goal['kind'], 'revolute')
                if not stop:
                    self.assertTrue(result['indirect_support_effects'][0]['requires_stationary_support_intent'])

    def test_healthy_and_only_axial_gap(self):
        s = support_chain()
        self.assertNotIn('concentric_repair',evaluate(s)[2])
        s['mates'].append(mate(902,'joint','lever','planar_normal'))
        self.assertNotIn('concentric_repair',evaluate(s)[2])

    def test_missing_context_or_fit_does_not_plan(self):
        s = gap(False, False)
        r = evaluate(s)[2]['concentric_repair']
        self.assertEqual(r['reason'], 'pivot_use_requires_clarification')
        self.assertNotIn('plan_arguments', r)
        for field, value in [('cylinder_radius_m', .004), ('reference_point_global_m',[.041,0,0])]:
            s = gap()
            s['components'][2]['cylinders'][1][field] = value
            self.assertNotIn('plan_arguments', evaluate(s)[2].get('concentric_repair',{}))

    def test_ambiguous_incomplete_and_disconnected_do_not_plan(self):
        s = gap(False)
        review, layout, assessment = evaluate(s)
        rows = connection_recommendations.draft(s, review, binding='unit')['candidates']

        def result(r=review, a=assessment, l=layout, c=rows):
            return concentric_repair.recommend(s, r, l, a, c) or {}

        self.assertIn('plan_arguments', result())
        self.assertNotIn('plan_arguments', result(r=dict(review, suppressed_mates=[42])))
        self.assertNotIn('plan_arguments', result(r=dict(review, write_scope_allowed=False)))
        self.assertNotIn('plan_arguments', result(a=dict(assessment, candidate_search={'all_pair_ranges_read':False})))
        duplicate = result(c=rows+rows)
        self.assertEqual(duplicate['reason'], 'multiple_material_pivots_require_review')
        self.assertNotIn('plan_arguments', duplicate)
        ends = [e for e in layout['links'] if {e['instance_a'], e['instance_b']} & {'joint','lever'}]
        disconnected = result(l=dict(layout, links=ends))
        self.assertEqual(disconnected['reason'], 'unconfirmed_chain_closure')
        self.assertNotIn('plan_arguments', disconnected)

    def test_incomplete_geometry_is_disclosed_and_preview_only(self):
        s = gap()
        s['components'][2]['geometry_complete'] = False
        r = evaluate(s)[2]['concentric_repair']
        self.assertFalse(r['geometry_complete_for_pair'])
        self.assertIn('覆盖有限', r['instruction'])
        self.assertFalse(r['write_dispatched'])

    def test_role_independent_of_names_and_order(self):
        s = gap(False)
        for i,c in enumerate(s['components']):
            c['instance'] = f'part-{99-i}'
        s['components'].reverse()
        s['mates'].reverse()
        r = evaluate(s)[2]['concentric_repair']
        self.assertEqual({r['instance_a'],r['instance_b']}, {'part-97','part-96'})
        self.assertEqual(r['expected_added_mates'],2)
