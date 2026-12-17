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

def indirect_gap(y=0):
    s = gap()
    # Place the two remaining neighboring pivots on either side of the missing one.
    s['mates'] = [m for m in s['mates'] if m['native_feature_id'] not in (901, 11, 12)]
    s['components'].pop(1)
    for m in s['mates']:
        if m['native_feature_id']==701:
            m['entities'][0]['component_id'] = 'frame'
            m['rotation_lock_observation'] = {'status':'observed','locked':False}
        if m['native_feature_id']==703:
            for e in m['entities']:
                e['geometry']['reference_point_global_m'] = [.06,y,0]
    return s


class ConcentricRepairTests(unittest.TestCase):
    def test_indirect_near_alignment_reports_affected_joint_only(self):
        s = indirect_gap()
        original = copy.deepcopy(s)
        result = evaluate(s)[2]['concentric_repair']
        self.assertEqual(s, original)
        self.assertEqual(result['status'], 'review_required')
        self.assertEqual(result['suspected_missing_kind'], 'concentric')
        self.assertFalse(result['missing_connection_proven'])
        self.assertEqual({result['instance_a'],result['instance_b']}, {'joint','lever'})
        affected = result['affected_joint']
        self.assertEqual({affected['instance_a'],affected['instance_b']}, {'tip','frame'})
        self.assertEqual((affected['before_rank'],affected['projected_rank']), (5,6))
        self.assertTrue(result['projected_alignment']['within_line_tolerance'])
        self.assertFalse(result['projected_alignment']['dead_center_proven'])
        self.assertNotIn('plan_arguments', result)
        self.assertFalse(result['write_dispatched'])

    def test_indirect_off_center_still_requires_native_review(self):
        result = evaluate(indirect_gap(.02))[2]['concentric_repair']
        self.assertEqual(result['reason'], 'indirect_pivot_requires_native_review')
        self.assertFalse(result['projected_alignment']['within_line_tolerance'])
        self.assertNotIn('affected_joint', result)
        self.assertNotIn('plan_arguments', result)

    def test_indirect_requires_observed_unlocked_pivot_and_matching_radii(self):
        for flag in [None, True]:
            s = indirect_gap()
            next(m for m in s['mates'] if m['native_feature_id']==701)['rotation_lock_observation'] = {'locked':flag}
            self.assertNotIn('concentric_repair', evaluate(s)[2])
        s = indirect_gap()
        s['components'][1]['cylinders'][1]['cylinder_radius_m'] = .009
        self.assertNotIn('concentric_repair', evaluate(s)[2])

    def test_shape_heuristic_does_not_outrank_pivot(self):
        s = gap()
        for c in s['components']:
            c['box'] = [-.2,-.03,-.02,.2,.03,.02]
        row, = [r for r in connection_recommendations.draft(s)['candidates']
                if {r['instance_a'],r['instance_b']}=={'joint','lever'}]
        self.assertIn('elongated_global_bounding_box_heuristic',[o['source'] for o in row['options']])
        self.assertIn('revolute',[o['kind'] for o in row['options']])
        self.assertIsNone(row['preferred_option_index'])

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
