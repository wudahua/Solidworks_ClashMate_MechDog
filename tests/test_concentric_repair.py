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


class AngleLimitTests(unittest.TestCase):
    @staticmethod
    def toggle():
        def pin(a,b,x,y):
            return dict(type=1,error=0,warning=False,suppressed=False,
                        rotation_lock_observation=dict(locked=False),entities=[
                dict(geometry=dict(kind='cylindrical_axis',instance=n,axis_global=[0,0,1],
                                   reference_point_global_m=[x,y,0])) for n in (a,b)])
        return dict(components=[dict(component_id=n,instance=n,fixed_component=n=='base')
                                for n in ('base','bar','handle','rocker')],
            mates=[pin('base','bar',0,0),pin('base','rocker',.02,0),pin('rocker','handle',.02,.02)],
            nonlinear_constraints=[dict(kind='limit_angle',suppressed=False,status='observed',
                parameters_in_input_signature=True,components=['rocker','handle'],native_feature_id=37,
                minimum_angle_rad=.5,current_angle_rad=3,maximum_angle_rad=3)])

    def test_minimal_near_toggle_pivot_with_observed_limit_only(self):
        from sw_mcp.angle_limits import supplemental_trial
        survey=self.toggle()
        goal=dict(kind='revolute',remaining_supported_constraints=0,axis_global=[0,0,1],
                  reference_point_global_m=[.01,.01,0],instance_a='handle',instance_b='bar')
        proposal=dict(actions=[dict(kind='concentric')],goals=[goal])
        t=supplemental_trial(survey,proposal)
        self.assertEqual(t['limit']['position'],'upper')
        self.assertEqual(t['moving_component_hint'],'handle')
        self.assertEqual(t['reference_component_hint'],'rocker')
        self.assertFalse(t['independent_joint_actuation_certified'])
        self.assertIsNone(supplemental_trial(survey,dict(proposal,initial_translation={'x':1})))
        self.assertIsNone(supplemental_trial(survey,dict(proposal,actions=[dict(kind='distance')])))
        goal['reference_point_global_m'][1]=.011
        self.assertIsNone(supplemental_trial(survey,proposal))
        goal['reference_point_global_m'][1]=.01
        survey['mates'][0]['rotation_lock_observation']['locked']=True
        self.assertIsNone(supplemental_trial(survey,proposal))

    def test_angle_ranges_require_valid_active_observation(self):
        from sw_mcp.angle_limits import review
        s=self.toggle()
        lim=s['nonlinear_constraints'][0]
        for angle,state in ((.5,'lower'),(2,'interior'),(3,'upper'),(float('nan'),None),(3.1,None)):
            lim['current_angle_rad']=angle
            self.assertEqual(review(s)['limits'][0].get('position'),state)
        lim.update(current_angle_rad=3,parameters_in_input_signature=False)
        self.assertEqual(review(s)['limits'][0]['status'],'requires_review')
        lim['suppressed']=True
        self.assertIsNone(review(s))

    def test_adjacent_and_opposite_limit_routes(self):
        from sw_mcp.conversation.constraint_inventory import _limit_routes
        children=[dict(instance='L/'+n,document_type=1,parent_document_fixed_component=n=='base')
                  for n in ['base','link','handle','arm']]
        pins=[frozenset(p) for p in (('base','link'),('link','handle'),('handle','arm'),('arm','base'))]
        direct=_limit_routes('L/',['arm','handle'],children,pins)
        self.assertEqual(direct['moving_component_hint'],'L/handle')
        self.assertEqual(direct['reference_component_hint'],'L/arm')
        self.assertFalse(direct['direct_drive_axis_proven'])
        indirect=_limit_routes('L/',['base','handle'],children,pins)
        self.assertEqual(indirect['adjacent_reference_choices'],['L/arm','L/link'])
        self.assertNotIn('reference_component_hint',indirect)
        self.assertFalse(_limit_routes('L/',['base','handle'],children,pins[:-1]))
        self.assertFalse(_limit_routes('L/',['arm','handle'],children,pins+pins[-1:]))
        children[2]['parent_document_fixed_component']=True
        self.assertFalse(_limit_routes('L/',['base','handle'],children,pins))

    def test_flexible_axis_selection_uses_both_cylinders_and_full_occurrence(self):
        from sw_mcp.conversation.axis_guidance import annotate_flexible_axes
        def axis(x):return dict(axis_global=[0,0,1],reference_point_global_m=[x,0,0])
        pin=dict(locked=False,error=0,warning=False,components=['a','b'],native_feature_id=12,
                 occurrence_axes=[dict(axis(1),instance='L/'+n) for n in ('a','b')])
        layer=dict(instance='L',configuration_matched=True,solving_mode=1,shared_document_instances=2,
                   flexible_definition=dict(status='document_observation',concentric=[pin]))
        def flags():
            rows=[dict(component_name=branch+'/a',reference_name=branch+'/b',drive=axis(x),reason='')
                  for branch,x in [('L',0),('L',1),('R',1)]]
            annotate_flexible_axes(rows,dict(inventory_complete=True,source_files_unchanged=True,layers=[layer]))
            return [r.get('recommended_from_native_mate_axis',False) for r in rows]
        self.assertEqual(flags(),[False,True,False])
        pin['locked']=True
        self.assertFalse(any(flags()))
        pin['locked']=False
        pin['occurrence_axes'][1].update(axis(0))
        self.assertFalse(any(flags()))

    def test_nested_rotation_reads_drive_geometry_in_exact_scope(self):
        from sw_mcp.conversation import mate_motion, core
        from unittest.mock import Mock
        s=Mock(model='a')
        def response(owner,cursor=None):
            return dict(entities=[dict(entity_id='face',component_id=owner,kind='cylindrical_axis')],
                        next_cursor=cursor,scope_geometry_complete=True)
        s.call.side_effect=[response('left','more'),response('left')]
        self.assertEqual(len(mate_motion.component_geometry(s,'left',rotary_drive=True)),1)
        for call in s.call.call_args_list:
            self.assertEqual(call.args,('list_drive_candidates',))
            self.assertFalse(call.kwargs['group_faces'])
            self.assertEqual(call.kwargs['component_id'],'left')
        s.call.side_effect=[response('right')]
        with self.assertRaises(core.StopBatch):
            mate_motion.component_geometry(s,'left',rotary_drive=True)

    def test_shared_flexible_definitions_remain_occurrence_bound(self):
        from sw_mcp.conversation.constraint_inventory import flexible_review
        c=[];rows=[]
        for branch in ('left','right'):
            c.append(dict(instance=branch,component_id=branch,configuration='a',subassembly_solving=1))
            for part in ('handle','rocker'):
                c.append(dict(instance=branch+'/'+part,component_id=branch+part,parent_component_id=branch,document_type=1))
            rows.append(dict(instance=branch,component_id=branch,native_rigid=False,solving_mode=1,
                configuration='a',configuration_matched=True,shared_document_instances=2,
                flexible_definition=dict(status='document_observation',angle_limits=self.toggle()['nonlinear_constraints'],
                    concentric=[dict(components=['handle','rocker'],locked=False)])))
        inventory=dict(inventory_complete=True,layers=rows)
        info=flexible_review(inventory,c)
        self.assertEqual(info['shared_occurrence_count'],2)
        for item in info['branches']:
            self.assertFalse(item['write_allowed'] or item['occurrence_pose_verified'])
            pair=item['bound_angle_limits'][0]
            self.assertEqual(pair['instances'][0],item['instance']+'/rocker')
            self.assertTrue(pair['unique_unlocked_concentric'])
        rows[0]['configuration_matched']=False
        c.pop()
        a,b=flexible_review(inventory,c)['branches']
        self.assertNotIn('bound_angle_limits',a)
        self.assertEqual(b['bound_angle_limit_count'],0)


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
