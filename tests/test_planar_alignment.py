"""A planar slider with two pin references, independent of private model names."""
import copy
import math
import unittest
import hashlib
import json
from tests.test_assembly_constraints import component
from sw_mcp import planar_alignment as planar, connection_groups, connection_batches


def linkage(turn=5e-5):
    frame,slide,link=component('frame',True),component('slide'),component('link')
    def cylinder(p,axis=(0,0,1)):
        return dict(axis_global=list(axis),reference_point_global_m=list(p),cylinder_radius_m=.002,reference_kind='cylindrical_face')
    for c in (frame,slide,link):c['box']=[-.002,-.002,-.002,.022,.002,.002]
    guide=cylinder([0,0,0],[1,0,0])
    frame['cylinders']=[guide,cylinder([0,0,0])]
    slide['cylinders']=[copy.deepcopy(guide),cylinder([.02,0,0])]
    link['cylinders']=[cylinder([0,0,0]),cylinder([.02*math.cos(turn),.02*math.sin(turn),0])]
    goals=[dict(component_a='slide',component_b='frame',kind='prismatic',axis_hint=[1,0,0])]
    goals.extend(dict(component_a='link',component_b=b,kind='revolute',axis_hint=[0,0,1]) for b in ['frame','slide'])
    return dict(components=[frame,slide,link],inventory_complete=True,mates=[]),goals


class PlanarTests(unittest.TestCase):
    def test_no_tolerance_relaxation_or_source_mutation(self):
        s,g=linkage();old=copy.deepcopy(s)
        v,p=planar.propose(s,g,.01)
        self.assertEqual(old,s)
        self.assertAlmostEqual(p['maximum_rotation_rad'],5e-5,places=11)
        self.assertTrue(p['requires_alignment_confirmation'])
        self.assertFalse(p['native_pose_verified'] or p['coaxial_tolerance_relaxed'])
        self.assertLess(math.dist(v['components'][2]['cylinders'][1]['reference_point_global_m'],[.02,0,0]),1e-12)

    def test_complete_leaf_sleeve_keeps_clocking_but_remains_rigid_after_lock(self):
        from sw_mcp.initial_translation import verify_native
        from sw_mcp import connection_trials
        s,g=linkage();pos=[.01,0,0];axis=[0,0,1]
        leaf=component('sleeve',point=pos)
        def face(z,area,radius=None):
            return dict(reference_owner_component_id='sleeve',axis_global=axis,area_m2=area,
                        cylinder_radius_m=radius,reference_point_global_m=[.01,0,z])
        area=math.pi*(.003**2-.002**2)
        leaf.update(geometry_complete=True,geometry_status='resolved_solid',solid_face_count=4,
            cylinders=[face(0,2*math.pi*r*.004,r) for r in (.002,.003)],
            planes=[face(0,area),face(.004,area)],box=[.007,-.003,0,.013,.003,.004])
        s['components'].append(leaf)
        g.append(dict(component_a='sleeve',component_b='link',kind='rigid'))
        v,p=planar.propose(s,g,.01)
        self.assertEqual(p['preserved_sleeve_orientations'],['sleeve'])
        self.assertEqual(v['components'][-1]['transform'][:9],leaf['transform'][:9])
        self.assertAlmostEqual(v['components'][-1]['transform'][10],-5e-7,places=12)
        verify_native(p,s['components'],v['components'],solver_readback=True)
        poses={c['component_id']:c['transform'] for c in v['components']}
        bound=connection_trials.bind(g[-1],poses)
        poses['sleeve']=connection_trials.target(poses['sleeve'],axis,1.4e-5,True)
        self.assertFalse(connection_trials.measure(bound,poses)['passed'])
        for mutate in (lambda c:c.update(solid_face_count=5),lambda c:c.update(geometry_complete=False),
                       lambda c:c['planes'][0].update(area_m2=area/2),lambda c:c.update(geometry_status='unknown'),
                       lambda c:c['cylinders'][0]['reference_point_global_m'].__setitem__(1,.001)):
            other=copy.deepcopy(leaf);mutate(other)
            self.assertFalse(planar._plain_sleeve(other,axis,g))
        self.assertFalse(planar._plain_sleeve(leaf,axis,g+[g[0]|dict(component_b='sleeve')]))

    def test_releases_and_solver_residual_share_original_limits(self):
        from sw_mcp.initial_translation import verify_native
        s,g=linkage();v,p=planar.propose(s,g,.01)
        for row in p['entries']:row['initially_fixed']=True
        for c in s['components']:c['fixed_component']=True
        result=verify_native(p,s['components'],v['components'],solver_readback=True)
        self.assertTrue(result['initialization_rotation_authorized'] and result['expected_fixed_flags_verified'])
        self.assertFalse(result['fixed_flags_preserved'])
        p['entries'][-1]['material_bound_m']=planar.MAX_SURFACE_M
        v['components'][-1]['transform'][9]+=1.e-9
        with self.assertRaisesRegex(ValueError,'native_readback_budget'):
            verify_native(p,s['components'],v['components'],solver_readback=True)

    def test_unsafe_or_ambiguous_inputs(self):
        s,g=linkage(.0003)
        with self.assertRaisesRegex(ValueError,'angle_budget'):planar.propose(s,g,.01)
        s,g=linkage();s['components'][-1]['box'][3]=1
        with self.assertRaisesRegex(ValueError,'material_budget'):planar.propose(s,g,.01)
        s,g=linkage()
        with self.assertRaisesRegex(ValueError,'underconstrained'):planar.propose(s,g[:2],.01)
        g[1]['candidate_id']='not-an-axis'
        with self.assertRaisesRegex(ValueError,'selection_required'):planar.propose(s,g,.01)

    def test_planar_rigid_action_preserves_primary_mobility_only_in_explicit_whole_loop(self):
        from tests.test_assembly_connections import survey
        from sw_mcp import assembly_connections as joints
        s=survey();s['components'].append(component('output'))
        primary=dict(component_a='moving',component_b='body',kind='prismatic')
        goals=[dict(component_a='output',component_b='moving',kind='rigid'),dict(primary,axis_hint=[0,0,1])]
        review=dict(primary=primary,outputs=['output'])
        p=joints.plan(s,goals,whole_assembly=True,driven_loop=review,planar_locks=True)
        self.assertEqual(p['status'],'plan_ready')
        self.assertTrue(p['driven_loop_review']['target_action_spans_equal'])
        lock,=[a for a in p['actions'] if a['kind']=='rigid_lock']
        self.assertEqual((lock['reference_a'],lock['reference_b']),('output','moving'))
        with self.assertRaisesRegex(ValueError,'planar_lock_requires'):
            joints.plan(s,goals,whole_assembly=True,planar_locks=True)

    def test_explicit_target_required_for_named_release(self):
        from tests.test_assembly_connections import survey
        s=survey();s['components'].append(component('other',True))
        goal=dict(component_a='moving',component_b='body',kind='revolute')
        with self.assertRaises(connection_groups.GroupIntentError) as raised:
            connection_groups.expand(s,[goal],None,['other'],True)
        self.assertEqual(raised.exception.diagnostics['unbound_instances'],['other'])

    def test_early_release_requires_every_target_and_binds_future_payloads(self):
        cs=[component(str(i),True) for i in range(44)]
        s=dict(components=cs,inventory_complete=True,mates=[])
        release=[str(i) for i in range(1,37)]
        goals=[dict(component_a=x,component_b='0',kind='rigid') for x in release]
        with self.assertRaisesRegex(ValueError,'16_explicit'):connection_groups.expand(s,goals,None,release)
        e=connection_groups.expand(s,goals,None,release,True)
        self.assertEqual(e['status'],'group_expanded')
        p=dict(goals=e['goals'],actions=[],fixed_state_changes=e['fixed_state_changes'],initial_translation={'mode':'bounded_planar'})
        tx=connection_batches.prepare(p)
        first=json.loads(tx['payloads'][0])
        self.assertEqual(len(first['fixed_state_changes']),36)
        self.assertEqual([hashlib.sha256(t.encode()).hexdigest() for t in first['initial_translation']['future_payloads']],tx['payload_hashes'][1:])
        self.assertTrue(all(not json.loads(t)['fixed_state_changes'] for t in tx['payloads'][1:]))
        p['goals'].pop()
        with self.assertRaisesRegex(ValueError,'without_executable'):connection_batches.prepare(p)
