"""Synthetic geometry and mocked native receipts. No customer parts required."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sw_mcp.conversation import core, jaw_cycle as cycle, jaw_mounts as mounts
from sw_mcp.conversation.motion_tasks import MotionTaskEngine


def component(name, y, z, copies=1):
    # Slide along Y, row depth along X, gap along Z.
    box=[-.002,y-.02,z-.001,.002,y+.02,z+.001]
    cylinders = [dict(component_id=name,entity_id=f'{i}-{j}',axis_global=[(-1)**j,0,0],
                      reference_point_global_m=[.007,y+i*.006,z],cylinder_radius_m=.0008)
                 for i in range(3) for j in range(copies)]
    return dict(component_id=name,instance=name,box=box,cylinders=cylinders)


def fixture():
    parts=[component('A',.03,.005),component('B',.03,-.005),component('C',.03,.005,2),
           component('D',.03,-.005,2),component('S',0,0)]
    groups=[dict(name='north',members=['A']),dict(name='south',members=['B'])]
    return dict(components=parts,mates=[]),groups


def review(survey,groups,release=('C','D')):
    return mounts.review(survey,groups,release,['A','B'],[])


def pose(z):
    return [1,0,0,0,1,0,0,0,1,0,.03,z,1,0,0,0]


def sample():
    survey,groups=fixture()
    assigned,_=review(survey,groups)
    q=dict(rigid_groups=[dict(name=r['name'],instances=r['members']) for r in assigned],
           driven_loop_review=dict(output_components=['A','B'],primary=dict(component_a='S')),
           fixed_state_changes=[dict(instance=k) for k in 'CD'],goals=[])
    v=dict(poses={k:pose(.005 if k=='C' else -.005) for k in 'ABCDS'},
           review=dict(axis_global=[0,1,0],output_components=['A','B']),
           bounds=[dict(component_a=a,component_b=b,kind='rigid') for a,b in ('AC','BD')],
           native_import_identity=dict(components=[dict(component_id=k,original_component_id=k,instance=k) for k in 'ABCDS']))
    vertices=[dict(component_id=k,instance=k,local_points_m=[[0,i*.002,z] for i in range(4) for z in (-.001,.001)])
              for k in 'CD']
    return v,dict(proposal=q),survey,vertices


def frames():
    def output(d):
        return dict(upper_mm=1+d,lower_mm=-1-d,front_gap_mm=2+2*d,minimum_projected_mm=1+2*d)
    return [dict(frame=i,input_mm=d,outputs=[output(d),output(d)],hits={},max_translation_mm=2,max_angle_deg=5)
            for i,d in [(0,0),(20,1),(40,0)]]


class Mounts(unittest.TestCase):
    def test_automatic_assignment_and_release_scope(self):
        survey,groups=fixture()
        assigned,rows=review(survey,groups,['C'])
        self.assertEqual([r['status'] for r in rows],['proposed'])
        self.assertEqual(assigned[0]['members'],['A','C'])
        self.assertEqual(groups[0]['members'],['A'])
        self.assertEqual(assigned[1]['members'],['B'])

    def test_declared_conflict_not_reassigned(self):
        survey,groups=fixture()
        groups[1]['members'].append('C')
        assigned,rows=review(survey,groups)
        self.assertEqual(rows[0]['status'],'conflict')
        self.assertEqual(rows[0]['suggested_group'],'north')
        self.assertIn('C',assigned[1]['members'])

    def test_second_host_and_wrong_depth(self):
        survey,groups=fixture()
        second=component('other',.03,.005)
        survey['components'].append(second)
        self.assertEqual(review(survey,groups)[1][0]['status'],'ambiguous')
        second['box'][0]+=.001
        self.assertEqual(review(survey,groups)[1][0]['status'],'proposed')

    def test_no_duplicate_faces_or_foreign_references(self):
        part=component('cover',.03,.005,2)
        part['cylinders'][0]['entity_id']=part['cylinders'][1]['entity_id']
        self.assertIsNone(mounts.mounting_row(part))
        part=component('cover',.03,.005,2)
        part['cylinders'][0]['component_id']='different'
        self.assertIsNone(mounts.mounting_row(part))

    def test_existing_mates_and_non_collinear(self):
        survey,groups=fixture()
        survey['mates']=[{}]
        self.assertFalse(review(survey,groups)[1])
        part=survey['components'][2]
        for c in part['cylinders'][:2]:
            c['reference_point_global_m'][2]+=.001
        self.assertIsNone(mounts.mounting_row(part))


class JawCycle(unittest.TestCase):
    def test_rotated_axes_material_points(self):
        v,old,survey,vertices=sample()
        data=cycle.geometry(v,old,survey,vertices)
        self.assertEqual(data['front_axis'],[0,1,0])
        gap=cycle.measure(v['poses'],data)[0]
        self.assertAlmostEqual(gap['front_gap_mm'],8.)
        v['poses']['C']=pose(.009)
        self.assertAlmostEqual(cycle.measure(v['poses'],data)[0]['front_gap_mm'],12.)

    def test_reject_swapped_roles_and_wrong_instance(self):
        v,old,survey,vertices=sample()
        v['bounds'][0]['component_a']='B'
        with self.assertRaises(core.StopBatch):
            cycle.geometry(v,old,survey,vertices)
        v,old,survey,vertices=sample()
        vertices[0]['instance']='X'
        with self.assertRaises(core.StopBatch):
            cycle.geometry(v,old,survey,vertices)

    def test_reject_irregular_support_plane(self):
        v,old,survey,vertices=sample()
        vertices[0]['local_points_m'][2][1]+=.0005
        with self.assertRaises(core.StopBatch):
            cycle.geometry(v,old,survey,vertices)

    def test_native_stroke_echo_precision(self):
        self.assertTrue(cycle.same_stroke(.11,1.1*.1))
        for other in (.110000001,0.,None,True,float('nan'),float('inf')):
            self.assertFalse(cycle.same_stroke(other,1.1*.1))

    def test_two_outputs_must_each_move(self):
        rows=frames()
        self.assertIsNone(cycle.first_failure(rows))
        rows[1]['outputs'][0]['lower_mm']=-1.
        self.assertEqual(cycle.first_failure(rows)['reason'],'non_monotonic_or_stationary_output')

    def test_independent_limits(self):
        for key,value,reason in [('max_angle_deg',15.1,'component_envelope_exceeded'),
                                 ('hits',{'a-b':.02},'new_or_increased_interference')]:
            rows=frames()
            rows[1][key]=value
            self.assertEqual(cycle.first_failure(rows)['reason'],reason)
        rows=frames()
        rows[1]['outputs'][1]['front_gap_mm']+=.06
        self.assertEqual(cycle.first_failure(rows)['reason'],'opening_changes_out_of_sync')
        rows=frames()
        rows[2]['outputs'][0]['upper_mm']+=.002
        self.assertEqual(cycle.first_failure(rows)['reason'],'crest_return_failed')

    def test_interference_shrinks_then_dense_check(self):
        calls=[]
        def probe(dx,keep):
            calls.append((dx,keep))
            return dict(first={'reason':'new_or_increased_interference'} if dx>.71 else None)
        cycle.search(1.,probe)
        self.assertEqual(calls,[(.1,False),(.5,False),(1.,False),(.75,False),(.625,False),(.625,True)])

    def test_no_retry_on_unknown_or_output_failure(self):
        with self.assertRaises(TimeoutError):
            cycle.search(1.,lambda *_: (_ for _ in ()).throw(TimeoutError()))
        calls=[]
        def probe(dx,keep):
            calls.append(keep)
            return dict(first={'reason':'non_monotonic_or_stationary_output'})
        self.assertIsNone(cycle.search(1.,probe))
        self.assertEqual(calls,[False])

    def test_dense_interference_discard(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'binding.json'
            core.write(path,{})
            saved=[]
            def call(op,**kw):
                if op=='_finish_aperture_cycle':
                    saved.append(kw['keep'])
                    return dict(saved=False)
                return dict(run_id=kw['run_id'],Study='mock',stroke_mm=kw['stroke_mm'])
            def audit(s,n,v,data,dx,step):
                return dict(native=n,baseline={},rows=[{'outputs':[{'front_gap_mm':1.}]} for _ in range(41)],
                            first=dict(reason='new_or_increased_interference') if step==1 else None)
            session=SimpleNamespace(folder=Path(d),state=lambda *_:None,model='x',call=call)
            card=dict(teeth_path=str(path),sha256=core.digest(path),scope='test',pairs=[],stroke_mm=1.)
            proposal=dict(aperture_validation=card,working_stroke_validation={},direction_binding=dict(native_reverse_direction=False))
            with patch.object(cycle.ws,'load',return_value=dict(requested_input_m=.002,bounds=[])),patch.object(cycle,'audit',audit),patch.object(cycle,'table',return_value='table'):
                result=cycle.run(session,proposal,dict(component_id='a',entity_id='e'),dict(component_id='b'))
            self.assertEqual(saved,[False])
            self.assertFalse(result['native_study_saved'])
            self.assertFalse(result['declared_scope_passed'])

    def test_option_rejects_unbound_task_before_cad(self):
        engine=SimpleNamespace(tasks={'a':dict(task_kind='motion')})
        with self.assertRaises(core.StopBatch):
            MotionTaskEngine.plan(engine,'a',verify_jaw_cycle=True)
