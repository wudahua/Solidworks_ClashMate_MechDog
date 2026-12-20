"""Synthetic evidence only. No model names or measured poses required."""
import unittest
from types import SimpleNamespace
from sw_mcp.conversation import roller_guide as guide, mate_motion, core
from sw_mcp.conversation.constraint_inventory import flexible_review


class GuideTests(unittest.TestCase):
    def survey(self):
        def component(k,parent=None):
            return dict(component_id=k,instance=k,parent_component_id=parent,document_type=1 if parent else 2,
                        native_hierarchy_observed=True,subassembly_solving=0 if not parent else None,
                        fixed_component=k=='base',parent_document_fixed_component=k in ('table','bed'))
        cs=[component('base'),component('slide'),component('table','slide'),component('bed','base')]
        mates=[]
        for i in range(4):
            name='wheel'+str(i)
            cs.append(component(name,'slide'))
            n,a=([0,0,1],[0,-1,0]) if i<2 else ([0,-1,0],[0,0,-1])
            plane=dict(component_id='bed',geometry=dict(kind='planar_normal',axis_global=n,reference_point_global_m=[0]*3))
            roller=dict(component_id=name,geometry=dict(kind='cylindrical_axis',axis_global=a,
                reference_point_global_m=[.1*i,n[1]*.01,n[2]*.01],cylinder_radius_m=.01))
            mates.append(dict(native_feature_id=i+10,suppressed=False,error=0,warning=False,
                type_name='swMateTANGENT',entities=[plane,roller] if i%2 else [roller,plane]))
        mates.append(dict(native_feature_id=77,native_feature_type='MateLimitDistanceDim',error=0,warning=False,
            suppressed=False,entities=[dict(component_id='table'),dict(component_id='bed',
                geometry=dict(kind='planar_normal',axis_global=[-1,0,0]))]))
        return dict(source_files_unchanged=True,components=cs,mates=mates)

    def test_guide_is_unsigned_and_read_only(self):
        s=self.survey()
        s['nonlinear_constraints']=[dict(native_feature_id=77,status='observed',kind='limit_distance',
            minimum_distance_m=.01,distance_m=.02,maximum_distance_m=.11)]
        g=guide.review(s)
        self.assertEqual(g['limit_mm'],dict(minimum=10,current=20,maximum=110))
        self.assertEqual(g['moving_component_hint'],'table')
        self.assertFalse(g['allowed_direction_verified'] or g['write_authorized'] or g['motion_verified'])
        rows=[dict(component_name='table',reference_name='bed',axis_global=a,reason='') for a in [[-1,0,0],[0,1,0]]]
        guide.annotate(rows,s)
        self.assertTrue(rows[0]['recommended_from_native_mate_axis'])
        self.assertNotIn('axis_evidence',rows[1])

    def test_no_inference_on_partial_or_conflicting_evidence(self):
        for change in [lambda s:s['mates'].pop(1),lambda s:s['mates'].pop(),
                       lambda s:s.update(source_files_unchanged=False),lambda s:s['mates'][0].update(warning=True),
                       lambda s:s['components'][1].update(subassembly_solving=1),
                       lambda s:s['components'][4].update(parent_document_fixed_component=True),
                       lambda s:s['mates'][0]['entities'][0]['geometry'].update(cylinder_radius_m=.011),
                       lambda s:s['mates'][1]['entities'][1].update(component_id='wheel0'),
                       lambda s:s['mates'][1]['entities'][1]['geometry'].update(reference_point_global_m=[0,0,.01]),
                       lambda s:s['mates'][-1]['entities'][1]['geometry'].update(axis_global=[0,0,1])]:
            s=self.survey()
            change(s)
            self.assertIsNone(guide.review(s))

    def test_multiple_axes_or_wrong_pair_never_override(self):
        for reference,axes,hints in [('bed',2,[]),('other',1,[]),('bed',1,[1])]:
            rows=[dict(component_name='table',reference_name=reference,axis_global=[1,0,0],reason='',
                       axis_evidence=dict(native_mate_axes=hints)) for _ in range(axes)]
            guide.annotate(rows,self.survey())
            self.assertFalse(any(r.get('recommended_from_native_mate_axis') for r in rows))

    def test_nested_planar_lookup_uses_drive_registry_and_checks_identity(self):
        calls=[]
        def call(tool,**args):
            calls.append((tool,args))
            return dict(entities=[dict(entity_id='e',component_id='part',kind='planar_normal')],
                        scope_geometry_complete=True,next_cursor='')
        session=SimpleNamespace(model='m',call=call)
        self.assertEqual(mate_motion.component_geometry(session,'part','planar_normal',linear_drive=True)[0]['entity_id'],'e')
        self.assertEqual(calls[0][0],'list_drive_candidates')
        self.assertFalse(calls[0][1]['group_faces'])
        with self.assertRaises(core.StopBatch):mate_motion.component_geometry(session,'other','planar_normal',linear_drive=True)
        with self.assertRaises(core.StopBatch):mate_motion.component_geometry(session,'part','cylindrical_axis',linear_drive=True)

    def branch(self,**change):
        item=dict(kind='limit_distance',native_feature_id=12,components=['datum','jaw'],assembly_root_indices=[0],
            status='observed',suppressed=False,warning=False,error=0,minimum_distance_m=0,distance_m=.005,maximum_distance_m=.02)
        item.update(change)
        d=dict(status='document_observation',distance_limits=[item])
        if item['kind']=='limit_angle':d=dict(status='document_observation',angle_limits=[item])
        parent=dict(component_id='A',instance='tool',configuration='c',subassembly_solving=1)
        child=dict(component_id='B',parent_component_id='A',instance='tool/jaw',document_type=1)
        row=dict(**parent,configuration_matched=True,native_rigid=False,solving_mode=1,flexible_definition=d)
        return flexible_review(dict(layers=[row],inventory_complete=True),[parent,child])['branches'][0]

    def test_root_is_never_reclassified_as_fixed_part(self):
        b=self.branch()
        self.assertEqual(b['definition_limits'][0]['instances'],['tool','tool/jaw'])
        self.assertFalse(b['write_allowed'] or b['occurrence_pose_verified'])
        b=self.branch(kind='limit_angle',minimum_angle_rad=0,current_angle_rad=0,maximum_angle_rad=3.14)
        self.assertEqual(b['bound_angle_limit_count'],0)
        self.assertEqual(b['definition_limit_count'],1)

    def test_unlocked_pin_is_only_a_clue_until_both_surfaces_match(self):
        from sw_mcp.conversation.constraint_inventory import _definition_review
        pin=dict(components=['p','q'],native_feature_id=19,error=0,warning=False,locked=False,
                 occurrence_axes=[])
        def observed():
            evidence=_definition_review(dict(concentric=[pin]),'tool/',{'tool/p','tool/q'})
            return evidence.get('local_concentric_pairs',[{}])[0].get('coaxial_surfaces_observed')
        self.assertFalse(observed())
        pin['occurrence_axes']=[dict(instance='tool/'+k,axis_global=[1,0,0],
                                     reference_point_global_m=[i,0,0]) for i,k in enumerate(('p','q'))]
        self.assertTrue(observed())
        pin['occurrence_axes'][1]['instance']='other/q'
        self.assertFalse(observed())
        pin.update(locked=True)
        self.assertIsNone(observed())

    def test_unbound_and_unhealthy_never_create_routes(self):
        for change in [dict(assembly_root_indices=[]),dict(assembly_root_indices=[1]),dict(distance_m=.05),
                       dict(suppressed=True),dict(error=1),dict(warning=True),dict(distance_m=float('nan'))]:
            b=self.branch(**change)
            self.assertNotIn('definition_limits',b)
            self.assertEqual(b['unbound_or_unreadable_limits'],1)
