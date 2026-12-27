"""Conditional review only. Feature identifiers and instance names are arbitrary."""
import copy
import unittest

from sw_mcp import assembly_connections as joints, width_support
from tests.test_assembly_constraints import component, mate


def width(mid,a,b,cylinder=False):
    m=mate(mid,a,b,'planar_normal',t=11)
    m['width_observation']=dict(status='observed',constraint_type=0,centered=True)
    m['entities']=[]
    for cid,half in ((a,.009),(b,.004)):
        for z in (-half,half):
            m['entities'].append(dict(component_id=cid,geometry=dict(kind='planar_normal',
                axis_global=[0,0,1],reference_point_global_m=[.02,0,z])))
    if cylinder:
        m['entities'][2:]=[dict(component_id=b,geometry=dict(kind='cylindrical_axis',
            axis_global=[1,0,0],reference_point_global_m=[.03,0,0]))]
    return m


def datum(mid,a,b,x):
    m=mate(mid,a,b,'reference_axis',point=[x,0,0],t=0)
    for e in m['entities']:
        e['constraint_geometry']=e.pop('geometry')
    m['entities'][1]['constraint_geometry'].update(axis_global=[0,0,-1],reference_point_global_m=[x,0,.1])
    return m


def specimen(cut=()):
    s=dict(components=[component(k,k=='A') for k in 'ABCD'],inventory_complete=True,
           mates=[width(i,'A',k) for i,k in enumerate('BCD',1)])
    candidates=[]
    for i,(a,b) in enumerate(zip('ABCD','BCDA'),10):
        m=datum(i,a,b,i*.001)
        if i not in cut:
            s['mates'].append(m)
        line=m['entities'][0]['constraint_geometry']
        candidates.append(dict(component_a=a,component_b=b,candidate_id=str(i),options_complete=True,
            evidence=dict(single_material_axis=line),options=[dict(kind='revolute',
            axis_global=line['axis_global'],axis_point_global_m=line['reference_point_global_m'])]))
    return s,candidates


def review(s,c):
    return width_support.review(s,c,search_complete=True)


class WidthSupportTests(unittest.TestCase):
    def test_datum_does_not_lock_rotation_or_slide(self):
        s,c=specimen()
        s['mates'][-1]['rotation_lock_observation']=dict(status='observed',locked=True)
        pairs,omitted,o,scale=joints.observed_rows(s)
        self.assertEqual(len(pairs),4)
        self.assertEqual(omitted,[1,2,3])
        for row in pairs.values():
            self.assertEqual(joints.mobility(row['rows'],o,scale)['recommended_joint_type'],'cylindrical')
        self.assertEqual(review(s,c)['loop_review']['suspected_gaps'],[])

    def test_offset_or_skew_is_not_a_datum_match(self):
        for prop,value in [('axis_global',[0,.00001,1]),('reference_point_global_m',[0,.01,0]),
                           ('reference_point_global_m',[float('nan'),0,0])]:
            s,c=specimen()
            s['mates'][-1]['entities'][1]['constraint_geometry'][prop]=value
            self.assertIn(13,joints.observed_rows(s)[1])
            self.assertNotIn('loop_review',review(s,c))

    def test_cylinder_tab_requires_in_plane_axis(self):
        s,c=specimen()
        m=s['mates'][0]=width(1,'A','B',True)
        self.assertEqual(review(s,c)['width_count'],3)
        m['entities'][-1]['geometry']['axis_global']=[0,0,1]
        self.assertEqual(review(s,c)['width_count'],2)

    def test_free_percent_dimension_missing_and_unhealthy(self):
        for mode in [1,2,3,None,True]:
            s,c=specimen([10])
            s['mates'][0]['width_observation']=dict(status='observed',constraint_type=mode,centered=False)
            self.assertNotIn('loop_review',review(s,c))
        for props in [dict(error=1),dict(warning=True),dict(suppressed=True),dict(width_observation=None)]:
            s,c=specimen([10])
            s['mates'][0].update(props)
            self.assertNotIn('loop_review',review(s,c))

    def test_mode_alone_does_not_prove_alignment(self):
        s,c=specimen([10])
        s['mates'][0]['entities'][0]['geometry']['reference_point_global_m'][2]+=.00001
        self.assertEqual(review(s,c)['rows'][0]['reason'],'width_midplane_gap')

    def test_one_or_two_unique_axes_review_only(self):
        for cut in [(10,),(11,13)]:
            s,c=specimen(cut)
            before=copy.deepcopy(s)
            r=review(s,c)
            self.assertEqual(sorted(int(x['candidate_id']) for x in r['loop_review']['suspected_gaps']),list(cut))
            self.assertFalse(r['missing_connection_proven'] or r['write_dispatched'] or r['motion_verified'])
            self.assertEqual(s,before)

    def test_no_guesses_on_ambiguous_incomplete_or_suppressed(self):
        s,c=specimen([10])
        self.assertNotIn('loop_review',width_support.review(s,c))
        self.assertNotIn('loop_review',review(s,c+c))
        self.assertNotIn('loop_review',review(*specimen([10,11,12])))
        s['mates'].append({**datum(99,'A','B',.01),'suppressed':True})
        self.assertNotIn('loop_review',review(s,c))

    def test_transverse_bridge_must_be_retained(self):
        s,c=specimen([12])
        s['mates'][:3]=[width(1,'A','D'),width(2,'C','B',True)]
        for e in s['mates'][2]['entities']:
            e['constraint_geometry'].update(axis_global=[1,0,0],reference_point_global_m=[0,0,0])
        self.assertEqual(review(s,c)['loop_review']['topology'],'three_parallel_one_transverse')
        s['mates'].pop(2)
        c[0]['evidence']['single_material_axis']=None
        self.assertNotIn('loop_review',review(s,c))


def draft_fixture(cut):
    s,c=specimen(cut)
    s.update(model_id='copy',reference_state_signature='first')
    rows=[]
    for part in s['components']:
        name=part['instance']
        part['cylinders']=[]
        for edge in c:
            if name in (edge['component_a'],edge['component_b']):
                row=dict(edge['evidence']['single_material_axis'],reference_kind='cylindrical_face',
                         kind='cylindrical_axis',instance=name,component_id=name)
                rows.append(row)
                part['cylinders'].append(dict(row,native_reference=name+edge['candidate_id']))
    a=dict(model_id='copy',reference_state_signature='first',rows=rows,
           analytic_geometry_complete=True,invalid_faces=0,omitted_faces=0)
    t=dict(task_id='t',next_action=dict(tool='plan_mechanism_task',arguments=dict(task_id='t')),
           assembly_brief=dict(axial_support_review=review(s,c),write_scope_allowed=True,
                               candidate_pair_search_complete=True),connection_review=dict(complete=True))
    return t,s,a


class CenteredPivotPreviewTests(unittest.TestCase):
    def offer(self,t,s,a):
        from sw_mcp.conversation import assembly_snapshot
        assembly_snapshot._offer_centered_pivots(t,s,a)
        return t['next_action']['arguments'].get('connection_intent')

    def test_one_or_two_gaps_resolve_through_generic_planner_without_write(self):
        from sw_mcp.conversation.assembly_snapshot import build_planning_guidance
        for cut in [(11,),(11,12)]:
            t,s,a=draft_fixture(cut)
            before=copy.deepcopy((s,a))
            intents=self.offer(t,s,a)
            self.assertEqual(len(intents),len(cut))
            self.assertEqual(t['next_action']['arguments']['completion_scope'],'declared')
            self.assertEqual([i['kind'] for i in intents],['revolute']*len(cut))
            self.assertEqual([r['kind'] for r in joints.plan(s,intents)['actions']],['concentric']*len(cut))
            guidance=build_planning_guidance(t['assembly_brief'],[])
            self.assertEqual(guidance['minimal_change_order'][0]['estimated_added_mates'],len(cut))
            self.assertFalse(guidance['write_authorized'])
            self.assertNotIn('plan_token',t)
            self.assertEqual((s,a),before)

    def test_intact_and_partial_or_stale_geometry_do_not_offer(self):
        self.assertIsNone(self.offer(*draft_fixture(())))
        for changed in [dict(analytic_geometry_complete=False),dict(invalid_faces=1),dict(omitted_faces=1),
                        dict(reference_state_signature='stale'),dict(model_id='wrong'),dict(rows=[])]:
            t,s,a=draft_fixture((11,))
            self.assertIsNone(self.offer(t,s,{**a,**changed}))

    def test_second_common_axis_hidden_outside_writable_subset_blocks_whole_set(self):
        t,s,a=draft_fixture((11,12))
        for name in 'CD':
            a['rows'].append(dict(component_id=name,instance=name,kind='cylindrical_axis',
                axis_global=[0,0,1],reference_point_global_m=[.08,0,0]))
        self.assertIsNone(self.offer(t,s,a))

    def test_existing_route_or_ineligible_scope_wins(self):
        for change in [dict(selected_assembly_layer={'id':1}),dict(assembly_sequence_id='seq'),
                       dict(connection_batch_history=[{}]),dict(connection_review=dict(complete=True,in_place_review=True)),
                       dict(next_action=dict(tool='plan_mechanism_task',arguments=dict(task_id='t',auto_plan=True)))]:
            t,s,a=draft_fixture((11,))
            t.update(change)
            before=copy.deepcopy(t)
            self.assertIsNone(self.offer(t,s,a))
            self.assertEqual(t,before)
        for k in ('write_scope_allowed','candidate_pair_search_complete'):
            t,s,a=draft_fixture((11,))
            t['assembly_brief'][k]=False
            self.assertIsNone(self.offer(t,s,a))

    def test_changed_identity_or_reference_is_not_a_repair(self):
        t,s,a=draft_fixture((11,))
        s['components'][1]['instance']='a'
        self.assertIsNone(self.offer(t,s,a))
        t,s,a=draft_fixture((11,))
        s['components'][1]['cylinders']=[]
        self.assertIsNone(self.offer(t,s,a))


class AxialStopTests(unittest.TestCase):
    def test_direct_centering_needs_only_radial_alignment(self):
        from tests.test_assembly_connections import survey
        s=survey([width(21,'moving','body')])
        result=joints.plan(s,[dict(component_a='moving',component_b='body',kind='revolute')])
        self.assertEqual(result['status'],'plan_ready')
        self.assertEqual([a['kind'] for a in result['actions']],['concentric'])
        self.assertEqual(result['goals'][0]['centered_width_feature_ids'],[21])

    def test_two_centered_links_require_same_stationary_carrier(self):
        s,c=specimen()
        self.assertEqual(width_support.axial_stop(s,'B','D',[0,0,-1]),[1,3])
        s['components'][0]['fixed_component']=False
        self.assertFalse(width_support.axial_stop(s,'B','D',[0,0,1]))

    def test_no_stop_from_unrelated_or_unverified_width(self):
        s,c=specimen()
        self.assertFalse(width_support.axial_stop(s,'A','B',[1,0,0]))
        s['mates'][0]=width(1,'A','B',True)
        self.assertFalse(width_support.axial_stop(s,'A','B',[0,0,1]))
        s['mates'][0]=width(1,'A','B')
        s['mates'][0]['width_observation']=None
        self.assertFalse(width_support.axial_stop(s,'A','B',[0,0,1]))

    def test_ambiguous_width_does_not_choose_a_path(self):
        s,c=specimen()
        s['mates'].append(width(4,'B','C'))
        with self.assertRaisesRegex(ValueError,'ambiguous_centered_width'):
            width_support.axial_stop(s,'B','C',[0,0,1])
