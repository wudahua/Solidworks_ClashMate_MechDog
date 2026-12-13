"""Synthetic, nameless planar loops. No CAD inputs, no write operations."""
import copy
import csv
import math
from pathlib import Path
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import Mock

from sw_mcp.conversation import assembly_snapshot, core, loop_hinges as loops, loop_probe
from sw_mcp.conversation.motion_tasks import MotionTaskEngine
from sw_mcp.conversation.task_views import kept_result_scope, conclusions


def pose(angle=0, tilt=False):
    c, s = math.cos(angle), math.sin(angle)
    return [1,0,0,0,c,s,0,-s,c] if tilt else [c,s,0,-s,c,0,0,0,1]


def circle(k, n, center):
    return dict(instance=k, component_id=k, geometry_status='resolved_circular_edge',
                geometry=dict(kind='circular_edge', entity_id=k+str(n), instance=k, component_id=k,
                              reference_point_global_m=center, axis_global=[0,0,1],
                              circle_radius_m=.01, native_reference_roundtrip_verified=True, full_circle=True))


def fixture():
    cs = [dict(component_id=k, instance=k, fixed_component=False, transform=pose()+[0,0,0],
               constraint_state=dict(status='observed', native_name='swInvalidSolution')) for k in 'ABCD']
    mates = []
    for n,(a,b,x,y) in enumerate([('A','B',0,0), ('B','C',1,0), ('C','D',1,1), ('D','A',0,1)],1):
        mates.append(dict(native_feature_id=n, name='X'+str(n), type=0,type_name='swMateCOINCIDENT',
                     suppressed=False, warning=n==1, error=int(n==1),
                     entities=[circle(k,n,[x,y,0]) for k in (a,b)]))
    members = [dict(instance=k, component_id=k, is_pattern_instance=False, native_feature_type='Reference') for k in 'ABCD']
    return dict(components=cs, mates=mates, skipped=[], inventory_complete=True,
                reference_state_signature='frozen', source_files_unchanged=True, model_id='M', configuration='Z',
                structural_relations=dict(components=members, issues=[], mirrors=[], feature_inventory_truncated=False))


class LoopTests(unittest.TestCase):
    def test_ring_is_only_a_hypothesis(self):
        s=fixture()
        before=copy.deepcopy(s)
        summary,rows=loops.review(s)
        self.assertEqual(rows[0]['parallel_axis_alternate_path_ids'],[4,3,2])
        self.assertFalse(summary['cause_proven'] or rows[0]['write_authorized'])
        self.assertFalse(summary['native_trials_run'])
        self.assertEqual(s,before)
        s['mates'].reverse()
        for m in s['mates']:m['entities'].reverse()
        self.assertEqual(loops.review(s),(summary,rows))

    def test_no_diagnosis_for_clean_mates(self):
        s=fixture()
        s['mates'][0].update(error=0,warning=False)
        self.assertEqual(loops.review(s),(None,[]))

    def test_reject_unsafe_inference(self):
        for label,mutate in [
            ('broken_path',lambda s:s['mates'].pop()),
            ('disabled',lambda s:s['mates'][1].update(suppressed=True)),
            ('partial',lambda s:s.update(inventory_complete=False)),
            ('invalid_endpoint',lambda s:s['mates'][0].update(entities=[None,None])),
            ('partial_inventory',lambda s:s.update(observed_mate_feature_count=6)),
            ('source',lambda s:s.update(source_files_unchanged=False)),
            ('unsigned',lambda s:s.update(reference_state_signature=None)),
            ('hard_error',lambda s:s['mates'][0].update(warning=False)),
            ('duplicate_id',lambda s:s['mates'][2].update(native_feature_id=2)),
            ('parallel_constraint',lambda s:s['mates'].append(dict(s['mates'][0],native_feature_id=5))),
            ('pattern',lambda s:s['structural_relations']['components'][1].update(is_pattern_instance=True)),
            ('pattern_seed',lambda s:s['structural_relations'].update(patterns=[dict(seed_component_ids=['A'])])),
            ('mixed',lambda s:s.update(in_place_mates=[{}])),
            ('grounded',lambda s:s['components'][0].update(fixed_component=True)),
            ('axis_only',lambda s:s['mates'][1].update(type=1,type_name='swMateCONCENTRIC')),
            ('unbound',lambda s:s['mates'][0]['entities'][0].update(instance='X')),
            ('missing_identity',lambda s:s['mates'][0]['entities'][0]['geometry'].update(native_reference_roundtrip_verified=False)),
            ('arc',lambda s:s['mates'][1]['entities'][0]['geometry'].update(full_circle=False)),
            ('skew',lambda s:[e['geometry'].update(axis_global=[1,0,0]) for e in s['mates'][2]['entities']]),
            ('offset',lambda s:s['mates'][0]['entities'][0]['geometry'].update(reference_point_global_m=[.1,0,0])),
            ('nonfinite',lambda s:s['mates'][1]['entities'][0]['geometry'].update(axis_global=[0,math.nan,1])),
            ('radius',lambda s:s['mates'][1]['entities'][0]['geometry'].update(circle_radius_m=.1)),
            ('repeated_axis',lambda s:[e['geometry'].update(reference_point_global_m=[0,0,0]) for e in s['mates'][1]['entities']])
        ]:
            with self.subTest(label=label):
                s=fixture()
                mutate(s)
                self.assertEqual(loops.review(s)[1],[])

    def test_summary_query_and_tampering(self):
        folder=Path(__file__).resolve().parents[1]/'runs/hinge-tests'/uuid.uuid4().hex
        session=SimpleNamespace(folder=folder/'session',model='M',connection_survey=fixture(),bridge=Mock())
        session.folder.mkdir(parents=True)
        src=session.folder/'通用配合原生调查.json'
        core.write(src,session.connection_survey)
        task=dict(task_id=uuid.uuid4().hex,directory=str(folder),next_action={},connection_review={})
        assembly_snapshot.publish_prepare(task,session)
        brief=assembly_snapshot.summary(task)['assembly_brief']['loop_hinge_review']
        cursor=brief['query']['arguments']['snapshot_cursor']
        page=assembly_snapshot.page(task,cursor,True)['snapshot_page']
        self.assertEqual(page['rows'][0]['name'],'X1')
        self.assertFalse(page['native_calls'])
        self.assertNotIn('plan_token',task)
        src.write_bytes(b'{}')
        with self.assertRaises(core.StopBatch):assembly_snapshot.page(task,cursor,True)
        session.bridge.assert_not_called()


class ProbeTests(unittest.TestCase):
    def test_healthy_and_broken_excluded(self):
        s=fixture()
        s['mates'][0].update(error=0,warning=False)
        with self.assertRaises(core.StopBatch):loop_probe.candidates(s)
        s=fixture();s['mates'].pop()
        with self.assertRaises(core.StopBatch):loop_probe.candidates(s)

    def test_same_authorization_cannot_commit(self):
        tid=uuid.uuid4().hex
        task=dict(task_id=tid,task_kind='assembly_constraints',phase='constraint_review_ready',
                  assembly_brief=dict(write_scope_allowed=True))
        s=SimpleNamespace(model='M',connection_survey=fixture(),committed=False,call=Mock(),
            folder=Path(__file__).resolve().parents[1]/'runs/hinge-tests'/tid)
        engine=SimpleNamespace(tasks={tid:task},sessions={tid:s},save=lambda _:None,
            _require_session=lambda _:None,_submit=lambda t,phase,op:op())
        changes=loop_probe.candidates(s.connection_survey)[1]['mate_changes']
        s.call.return_value=dict(plan_id='a',model_id='M',write_dispatched=False,mate_changes=changes)
        MotionTaskEngine.plan(engine,tid,candidate_id=loop_probe.ID)
        token=task['plan_token']
        with self.assertRaises(core.StopBatch):MotionTaskEngine.execute(engine,tid,token,True,False)
        s.call.return_value=dict(model_id='M',checkpoint_id='cp',source_files_unchanged=True,motion_verified=False,
            loop_result=dict(trials=[dict(native_feature_id=1,rebuilt=True,invalid_components=0,remaining_issues=0,restored=True)],
                restored=True,added_mates=0,replacement_plan_id='b',replacement_feature_id=1))
        MotionTaskEngine.execute(engine,tid,token,True,True)
        self.assertNotEqual(task['plan_token'],token)
        self.assertEqual(task['phase'],'awaiting_confirmation')
        self.assertEqual(assembly_snapshot.summary(task)['loop_plan']['task_operation'],loop_probe.REPLACE)
        with self.assertRaises(core.StopBatch):MotionTaskEngine.execute(engine,tid,token,True,True)
        self.assertEqual(s.call.call_count,2)
        self.assertFalse(s.committed)

    def test_refuse_unrestored_or_ambiguous(self):
        rows=[dict(native_feature_id=i) for i in (1,2)]
        trials=[dict(r,restored=True,rebuilt=True,remaining_issues=0,invalid_components=0) for r in rows]
        note=dict(restored=True,added_mates=0,trials=trials)
        self.assertIsNone(loop_probe.match(note,rows))
        with self.assertRaises(core.StopBatch):loop_probe.match(dict(note,replacement_plan_id='x'),rows)
        trials[0]['restored']=False
        with self.assertRaises(core.StopBatch):loop_probe.match(note,rows)

class MotionTests(unittest.TestCase):
    def setUp(self):
        self.s=fixture()
        old=self.s['mates'][0]
        old.update(error=0,warning=False,suppressed=True)
        self.s['mates'].append(dict(copy.deepcopy(old),native_feature_id=8,type=1,type_name='swMateCONCENTRIC',
             suppressed=False,rotation_lock_observation=dict(status='observed',locked=False)))
        self.folder=Path(__file__).resolve().parents[1]/'runs/hinge-tests'/uuid.uuid4().hex
        self.folder.mkdir(parents=True)
        self.path=self.folder/'component-poses.csv'

    def test_replacement_needs_reopened_and_independent_edge_evidence(self):
        for mode in ('no_reopen', 'swapped_edge', 'locked', 'unrelated_new_id', 'ok'):
            with self.subTest(mode=mode):
                tid=uuid.uuid4().hex
                task=dict(task_id=tid,task_kind='assembly_constraints',phase='awaiting_confirmation',
                          plan_token='second',proposal=dict(task_operation=loop_probe.REPLACE,
                          plan_id='replacement',joints=[dict(native_feature_id=1)]))
                proof=dict(inactive_id=1,active_id=8,added_mates=1,same_edges=True,rotation_unlocked=True,
                           reopened_verified=mode!='no_reopen',original_inventory_verified=True,poses_verified=True)
                result=copy.deepcopy(self.s)
                new=result['mates'][-1]
                if mode=='swapped_edge':
                    new['entities'][0]['geometry']['entity_id']='different'
                if mode=='locked':
                    new['rotation_lock_observation']['locked']=True
                if mode=='unrelated_new_id':
                    new['native_feature_id']=9
                response=dict(model_id='M',checkpoint_id='cp',source_files_unchanged=True,
                              motion_verified=False,loop_result=proof)
                session=SimpleNamespace(model='M',folder=self.folder/mode,call=Mock(return_value=response),
                    capture_applied_result=Mock(),result_inspection=result,committed=False,import_restored=True)
                engine=SimpleNamespace(tasks={tid:task},sessions={tid:session},save=lambda _:None,
                    _require_session=lambda _:None,_submit=lambda t,phase,op:op())
                def execute():
                    MotionTaskEngine.execute(engine,tid,'second',True,True)
                if mode=='ok':
                    execute()
                    self.assertEqual(task['verification']['scope'],'loop_joint_structure_only')
                    self.assertEqual(kept_result_scope(task),'loop_joint_structure_only')
                    self.assertEqual(conclusions(task)['mechanism_output_validation'],'not_verified')
                    self.assertFalse(task['verification']['motion_verified'])
                    self.assertFalse(session.import_restored)
                else:
                    with self.assertRaises(core.StopBatch):
                        execute()
                self.assertEqual(session.committed,mode=='ok')
                self.assertEqual(session.capture_applied_result.call_count,int(mode!='no_reopen'))
                with self.assertRaises(core.StopBatch):
                    execute()
                session.call.assert_called_once_with('_apply_assembly_repair',plan_id='replacement',confirmed=True)

    def simulate(self,x=0,z=0,turn=.2,tilt=False,omit=False,invalid=False,wrong_name=False):
        with self.path.open('w',encoding='utf-8-sig',newline='') as stream:
            w=csv.writer(stream)
            w.writerow('frame time_s component_id instance x_m y_m z_m r00 r01 r02 r10 r11 r12 r20 r21 r22'.split())
            for i in range(3):
                for k in 'ABCD':
                    test=k=='B' and i==1
                    if test and omit:continue
                    mat=pose(turn,tilt) if test else pose()
                    if test and invalid:mat[0]=2.
                    w.writerow([i,i*.1,k,'other' if test and wrong_name else k,
                                i+(x if test else 0),i,z if test else 0,*mat])
        core.write(self.folder/'solve.json',dict(model_id='M',configuration='Z',run_id='ok',frames=3,
            native_time_axis_verified=True,interpolation_used=False,result_validity='verified',restoration_status='restored',
            output_fps=10,duration_s=.2,poses_sha256=core.digest(self.path)))
        return loops.motion_observation(self.s,self.path,'ok',10,.2)

    def test_relative_rotation_only_and_no_global_claim(self):
        result=self.simulate()
        self.assertEqual(result['status'],'within_tolerance')
        self.assertAlmostEqual(result['observations'][0]['peak_relative_twist_deg'],math.degrees(.2))
        self.assertFalse(result['design_intent_proven'])
        self.assertEqual(self.simulate(turn=0)['status'],'rotation_not_observed')

    def test_transient_errors_despite_identical_endpoints(self):
        for kwargs in [dict(x=.0001),dict(z=-.0001),dict(tilt=True)]:
            with self.subTest(kwargs=kwargs):
                result=self.simulate(**kwargs)
                self.assertEqual(result['status'],'drift')
                self.assertEqual(result['observations'][0]['first_out_of_tolerance_frame'],1)

    def test_summary_prioritizes_drift_without_changing_driver_scope(self):
        good=self.simulate()
        bad=self.simulate(z=.0001)
        bad['observations'][:0]=good['observations']*3
        task=dict(task_id=uuid.uuid4().hex,task_kind='motion',phase='verified',verification=dict(declared_scope_passed=True,hinge_observation=bad))
        view=assembly_snapshot.summary(task)['verification']
        self.assertTrue(view['declared_scope_passed'])
        self.assertTrue(view['hinge_observation']['more_in_full_task'])
        self.assertEqual(view['hinge_observation']['observations'][0]['status'],'drift')
        self.assertEqual(len(view['hinge_observation']['observations']),2)
        self.assertEqual(len(bad['observations']),4)

    def test_grid_or_configuration_untrusted(self):
        self.simulate()
        for key,value in [('configuration','other'),('native_time_axis_verified',False),
                          ('interpolation_used',True),('restoration_status','unknown'),('frames',4)]:
            path=self.folder/'solve.json'
            original=core.read(path)
            core.write(path,{**original,key:value})
            self.assertEqual(loops.motion_observation(self.s,self.path,'ok',10,.2)['status'],'inconclusive')
            core.write(path,original)

    def test_evidence_incomplete(self):
        for kwargs in [dict(omit=True),dict(invalid=True),dict(wrong_name=True)]:
            self.assertEqual(self.simulate(**kwargs)['status'],'inconclusive')
        self.simulate()
        self.assertEqual(loops.motion_observation(self.s,self.path,'other',10,.2)['status'],'inconclusive')
        self.path.write_bytes(b'')
        self.assertEqual(loops.motion_observation(self.s,self.path,'ok',10,.2)['status'],'inconclusive')

    def test_no_inference_from_coaxial_other_edges_or_lock(self):
        m=self.s['mates'][-1]
        m['rotation_lock_observation']['locked']=True
        self.assertIsNone(self.simulate())
        m['rotation_lock_observation']['locked']=False
        m['entities'][0]['geometry']['entity_id']='other'
        self.assertIsNone(self.simulate())
