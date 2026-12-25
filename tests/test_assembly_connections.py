import copy
import hashlib
import json
import math
import unittest
import asyncio
import subprocess
import sys
import tempfile
import uuid
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import Mock,patch
from sw_mcp import assembly_connections as joint
from tests.test_assembly_constraints import component, mate
from sw_mcp import connection_trials as trial


def survey(mates=()):
    cs=[component('body', True), component('moving')]
    for c in cs:
        c['cylinders']=[dict(native_reference=c['component_id']+'c',reference_kind='cylindrical_face',
            axis_global=[0,0,1],reference_point_global_m=[0,0,0])]
        c['completion_planes']=[dict(native_reference=c['component_id']+str(i),reference_kind='datum_plane',
            axis_global=n,reference_point_global_m=[0,0,0]) for i,n in enumerate(([1,0,0],[0,1,0],[0,0,1]))]
    return dict(components=cs,mates=list(mates),inventory_complete=True)


class ConnectionTests(unittest.TestCase):
    def test_trial_budget_evidence_reaches_mcp_after_transaction_rollback(self):
        from sw_mcp.bridge import CadError
        from sw_mcp.conversation import connection_batch_task, connection_task, core, task_progress
        from sw_mcp.task_errors import task_failure
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            probe_id='b'*32
            wire=json.dumps([1,0,0,0,1,0,0,0,1,0,0,.0001,1,0,0,0])
            evidence={'model_id':'model','probe_id':probe_id,'component_id':'moving',
                'request_target_sha256':hashlib.sha256(wire.encode()).hexdigest(),
                'before':{'moving':[],'link':[]},'after':{'moving':[],'link':[]}}
            path=root/'runtime'/'runs'/'connection-probes'/(probe_id+'.json')
            core.write(path,evidence)
            session=SimpleNamespace(unknown=False,runtime=root/'runtime',folder=root/'task',model='model',
                result_inspection={'components':[{'component_id':'moving','instance':'导向轴'},{'component_id':'link','instance':'连杆'}]},
                restore=Mock(return_value={'restoration_status':'restored'}))
            details={'probe_id':probe_id,'goal_index':0,'pose_budget':{
                'reason':'connection_trial_observed_pose_budget_failed','exceeded_components':[
                    {'component_id':'link','translation_mm':6.0,'rotation_deg':0.0}]}}
            error=CadError('CONNECTION_CREATE_FAILED','试验越界','restored',{'details':details})
            test_trial={'label':'allowed_translation_1','allowed':True}
            connection_task.capture_trial_budget_failure(session,error,probe_id,test_trial,'moving',wire)
            proof=error.diagnostics['connection_trial_pose_budget']
            self.assertEqual(proof['trial'],test_trial['label'])
            self.assertEqual(proof['exceeded_components'][0]['instance'],'连杆')
            self.assertEqual(proof['trial_restoration_status'],'restored')
            self.assertEqual(core.read(proof['artifact_path'])['native_evidence'],evidence)
            with patch.object(core,'restored_ok',return_value=True):
                connection_batch_task.restore_failed_transaction(session,{},error)
            task_id='a'*32
            envelope=task_failure(error.code,str(error),error.diagnostics,task_id=task_id,asynchronous=True)
            status=task_progress.compact_status({'task_id':task_id,'phase':'failed','error':envelope},None,'owner')
            self.assertEqual(status['connection_trial_pose_budget'],proof)
            self.assertFalse(proof['retry_write_allowed'])

            wrong=CadError('CONNECTION_CREATE_FAILED','试验越界','unknown',{'details':details})
            connection_task.capture_trial_budget_failure(session,wrong,probe_id,test_trial,'moving',wire+' ')
            rejected=wrong.diagnostics['connection_trial_pose_budget']
            self.assertEqual(rejected['artifact_status'],'identity_mismatch')
            self.assertNotIn('artifact_path',rejected)
            self.assertEqual(rejected['trial_restoration_status'],'unknown')

    def test_rollback_status_preserves_verified_native_recovery_scope(self):
        from sw_mcp.task_errors import task_failure
        code='CONNECTION_APPLY_ROLLED_BACK'
        details={'checkpoint_id':'b'*32,'rollback_verified':True}
        envelope=task_failure(code,'rollback',{'details':details},asynchronous=True)
        self.assertEqual(envelope['restoration_status'],'restored')
        self.assertEqual(envelope['diagnostics']['restoration_scope'],'verified_pre_apply_checkpoint')
        for unproved in ({**details,'rollback_verified':False},{**details,'checkpoint_id':'invalid'}):
            failed=task_failure(code,'rollback',{'details':unproved},asynchronous=True)
            self.assertEqual(failed['restoration_status'],'unknown')
        self.assertEqual(task_failure(code,'rollback',{'details':details})['restoration_status'],'unknown')

    @staticmethod
    def coaxial_fixture():
        s=survey()
        extra=copy.deepcopy(s['components'][1])
        extra.update(component_id='lower',instance='lower')
        for face in extra['cylinders']+extra['completion_planes']:
            face['native_reference']='lower-'+face['native_reference']
        s['components'].append(extra)
        return s, {'name':'shaft', 'axis_component':'body',
                   'members':[{'component':'moving','axial':'located'},{'component':'lower','axial':'free'}]}

    def test_one_material_axis_allows_distinct_axial_roles(self):
        from sw_mcp import coaxial_groups
        s,group=self.coaxial_fixture()
        goals,bindings,question=coaxial_groups.expand(s,[group])
        self.assertIsNone(question)
        plan=joint.plan(s,goals)
        self.assertEqual(plan['status'],'plan_ready')
        self.assertEqual([g['kind'] for g in plan['goals']],['revolute','cylindrical'])
        self.assertEqual([g['added_action_count'] for g in plan['goals']],[2,1])
        self.assertEqual([m['axial'] for m in bindings[0]['members']],['located','free'])

    def test_parallel_distinct_lines_cannot_form_a_shared_axis(self):
        from sw_mcp import coaxial_groups
        s,group=self.coaxial_fixture()
        offset=[.004,0,0]
        s['components'][2]['cylinders'][0]['reference_point_global_m']=offset
        s['components'][0]['cylinders'].append({**s['components'][0]['cylinders'][0],
            'native_reference':'second-axis','reference_point_global_m':offset})
        self.assertEqual(coaxial_groups.expand(s,[group])[2]['status'],'coaxial_group_axis_unavailable')
        self.assertEqual(coaxial_groups.expand(s,[group],.001)[2]['status'],'coaxial_group_axis_unavailable')

    def test_shared_material_axis_survives_bounded_translation_candidate_rebinding(self):
        from sw_mcp import coaxial_groups, initial_translation
        s,group=self.coaxial_fixture()
        s['components'][2]['cylinders'][0]['reference_point_global_m']=[2e-7,0,0]
        goals,bindings,question=coaxial_groups.expand(s,[group],.001)
        self.assertIsNone(question)
        aligned,proof=initial_translation.propose(s,goals,.001)
        self.assertTrue(proof['requires_alignment_confirmation'])
        coaxial_groups.rebind(aligned,goals,bindings,proof)
        self.assertEqual(joint.plan(aligned,goals)['status'],'plan_ready')

    def test_new_batch_cannot_lock_previously_verified_rotation(self):
        s,_=self.coaxial_fixture()
        s['mates']=[mate(1,'body','moving','cylindrical_axis'),mate(2,'body','moving','planar_normal'),
                    {'native_feature_id':3,'type':16,'name':'grounded branch','suppressed':False,
                     'error':0,'warning':False,'entities':[{'component_id':'body'},{'component_id':'lower'}]}]
        preserved=[{'component_a':'moving','component_b':'body','kind':'revolute',
                    'axis_global':[0,0,1],'reference_point_global_m':[0,0,0]}]
        with self.assertRaisesRegex(ValueError,'proposed_batch_conflicts_with_previously_verified_goal'):
            joint.plan(s,[{'component_a':'moving','component_b':'lower','kind':'rigid'}],preserved_goals=preserved)

    def test_revolute_trial_automatically_selects_non_singular_datum_angle(self):
        s=survey([mate(1,'body','moving','cylindrical_axis'),mate(2,'body','moving','planar_normal')])
        p=joint.plan(s,[dict(component_a='moving',component_b='body',kind='revolute')])
        d=p['goals'][0]['rotary_trial_driver']
        self.assertEqual(p['actions'],[])
        self.assertEqual((d['kind'],d['component_a'],d['component_b']),('angle','moving','body'))
        self.assertAlmostEqual(d['value'],math.pi/2)
        self.assertTrue(d['temporary_only'] and d['removed_by_verified_result_checkpoint_after_each_trial'])
        # Its angle must change with the allowed axis, rather than measuring tilt.
        from sw_mcp import assembly_constraints as ac
        sensitivity=abs(ac.dot(ac.cross(p['goals'][0]['axis_global'],d['normal_a_global']),d['normal_b_global']))
        self.assertGreaterEqual(sensitivity,.5)

    def test_rotary_driver_does_not_choose_axis_normal_or_parallel_planes(self):
        a=survey()['components'][1];b=survey()['components'][0]
        a['completion_planes']=a['completion_planes'][2:];b['completion_planes']=b['completion_planes'][2:]
        self.assertIsNone(joint.rotary_trial_driver(joint._candidates(a,b,[0,0,0],1),[0,0,1],'moving','body'))

    def test_rotary_driver_does_not_invent_missing_datum_reference(self):
        a,b=survey()['components']
        for c in (a,b):
            c['planes']=c.pop('completion_planes')
            for f in c['planes']:f['reference_kind']='planar_face'
        self.assertIsNone(joint.rotary_trial_driver(joint._candidates(a,b,[0,0,0],1),[0,0,1],'moving','body'))

    def test_rotary_driver_selection_is_stable_when_reference_order_changes(self):
        a,b=survey()['components'];x=joint.rotary_trial_driver(joint._candidates(a,b,[0,0,0],1),[0,0,1],'body','moving')
        a['completion_planes'].reverse();b['completion_planes'].reverse()
        self.assertEqual(x,joint.rotary_trial_driver(joint._candidates(a,b,[0,0,0],1),[0,0,1],'body','moving'))

    def test_no_rotary_trial_driver_for_rigid_goal(self):
        p=joint.plan(survey(),[dict(component_a='moving',component_b='body',kind='rigid')])
        self.assertIsNone(p['goals'][0]['rotary_trial_driver'])

    def test_targets_preserve_distinct_freedoms_at_offset_axis(self):
        for kind, rank in [('rigid',6),('revolute',5),('prismatic',5)]:
            rows=joint.target_rows(kind,[0,0,1],[.2,.3,0],[0,0,0],.01)
            self.assertEqual(len(joint.ac.basis(rows)),rank)
            hint=joint.mobility(rows,[0,0,0],.01)
            self.assertEqual(hint['recommended_joint_type'],kind)
            if kind=='revolute':
                self.assertLess(math.dist(hint['axis_point_global_m'],[.2,.3,0]),1e-9)

    def test_all_three_goals_plan_with_no_legacy_mates(self):
        for kind in joint.KINDS:
            r=joint.plan(survey(),[dict(component_a='moving',component_b='body',kind=kind)])
            self.assertEqual(r['status'],'plan_ready',r)
            self.assertNotIn('rigid_lock',[a['kind'] for a in r['actions']])
            self.assertFalse(r['motion_verified'])
            self.assertEqual(r['fixed_state_changes'],[])

    def test_revolute_adds_axial_location_without_locking_rotation(self):
        s=survey([mate(1,'body','moving','cylindrical_axis')])
        r=joint.plan(s,[dict(component_a='moving',component_b='body',kind='revolute')])
        self.assertEqual(r['status'],'plan_ready')
        self.assertEqual(len(r['actions']),1)
        self.assertEqual(r['actions'][0]['kind'],'distance')

    def test_existing_lock_cannot_be_called_healthy_revolute(self):
        with self.assertRaisesRegex(ValueError,'conflict'):
            joint.plan(survey([mate(1,'body','moving','lock')]),[dict(component_a='moving',component_b='body',kind='revolute')])

    def test_native_full_state_stops_mobile_goal_despite_local_slide_hint(self):
        s=survey([mate(1,'body','moving','planar_normal',axis=[0,1,0]),mate(2,'body','moving','planar_normal',axis=[1,0,0])])
        s['components'][1]['constraint_state']={'status':'observed','fully_constrained':True,'native_name':'swFullyConstrained'}
        self.assertEqual(joint.review(s)['connections'][0]['recommended_joint_type'],'prismatic')
        with self.assertRaisesRegex(ValueError,'native_fully_constrained_mobile_goal'):
            joint.plan(s,[dict(component_a='moving',component_b='body',kind='prismatic')])

    def test_no_missing_supplement_for_complete_revolute(self):
        s=survey([mate(1,'body','moving','cylindrical_axis'),mate(2,'body','moving','planar_normal')])
        r=joint.plan(s,[dict(component_a='moving',component_b='body',kind='revolute')])
        self.assertEqual(r['status'],'plan_ready')
        self.assertEqual(r['actions'],[])

    def test_direction_does_not_manufacture_rotation_axis(self):
        s=survey()
        for c in s['components']:c['cylinders']=[]
        r=joint.plan(s,[dict(component_a='moving',component_b='body',kind='revolute',axis_hint=[0,0,1])])
        self.assertEqual(r['status'],'axis_reference_unavailable')
        self.assertFalse(r['write_dispatched'])

    def test_bad_candidate_never_rebinds(self):
        with self.assertRaisesRegex(ValueError,'invalid_axis_candidate'):
            joint.plan(survey(),[dict(component_a='moving',component_b='body',kind='revolute',candidate_id='axis-99')])

    def test_unknown_native_constraints_remain_visible(self):
        s=survey([mate(17,'body','moving','lock',t=99)])
        r=joint.review(s)
        self.assertEqual(r['omitted_native_feature_ids'],[17])
        self.assertIsNone(r['all_mates_sufficient'])
        self.assertIsNone(r['global_DOF'])

    def test_limit_distance_is_not_misread_as_axial_equality(self):
        m=mate(3,'body','moving','planar_normal',t=5);m['native_feature_type']='MateLimitDistanceDim'
        r=joint.review(survey([mate(1,'body','moving','cylindrical_axis'),m]))
        self.assertEqual(r['connections'][0]['supported_local_rank'],4)
        self.assertIn(3,r['omitted_native_feature_ids'])

    def test_geometry_absence_does_not_lead_to_partial_write_plan(self):
        s=survey([mate(1,'body','moving','cylindrical_axis')])
        for c in s['components']:c['completion_planes']=[]
        r=joint.plan(s,[dict(component_a='moving',component_b='body',kind='rigid')])
        self.assertEqual(r['status'],'unsupported_references')
        self.assertFalse(r['write_dispatched'])

    def test_native_lock_is_read_only_not_replaced_with_new_constraints(self):
        s=survey([mate(1,'body','moving','lock')])
        old=copy.deepcopy(s)
        p=joint.plan(s,[dict(component_a='moving',component_b='body',kind='rigid')])
        self.assertEqual(p['status'],'unsupported_native_lock_trial')
        self.assertEqual(p['actions'],[]);self.assertEqual(s,old)

    def test_names_and_order_do_not_change_needed_rank(self):
        s=survey(); goal=[dict(component_a='moving',component_b='body',kind='prismatic')]
        a=joint.plan(s,goal)
        s['components'].reverse()
        for c in s['components']:c['instance']='arbitrary_'+c['component_id']
        b=joint.plan(s,goal)
        self.assertEqual(a['actions'],b['actions'])


class TrialAuditTests(unittest.TestCase):
    def goal(self,kind):
        return dict(component_a='moving',component_b='body',kind=kind,axis_global=[0,0,1],reference_point_global_m=[.2,0,0])

    def poses(self):
        return {c['component_id']:c['transform'] for c in survey()['components']}

    def test_rotation_uses_material_axis_not_component_origin(self):
        poses=self.poses();b=trial.bind(self.goal('revolute'),poses)
        for sign in (1,-1):
            p=copy.deepcopy(poses);p['moving']=trial.target(p['moving'],[0,0,1],sign*.001,True,[.2,0,0])
            m=trial.measure(b,p)
            self.assertTrue(m['passed'],m)
            self.assertAlmostEqual(m['signed_twist_rad'],sign*.001)
            self.assertGreater(math.dist(p['moving'][9:12],poses['moving'][9:12]),1e-5)

    def test_prismatic_rejects_tilt_and_transverse_displacement(self):
        poses=self.poses();b=trial.bind(self.goal('prismatic'),poses)
        for axis,angular,expected in [([0,0,1],False,True),([1,0,0],False,False),([0,0,1],True,False)]:
            moved=copy.deepcopy(poses);moved['moving']=trial.target(moved['moving'],axis,.001,angular)
            self.assertEqual(trial.measure(b,moved)['passed'],expected)

    def test_native_true_does_not_override_failed_travel_or_restore(self):
        poses=self.poses();goal=self.goal('prismatic');b=trial.bind(goal,poses);t=trial.trials(goal,poses)[0]
        e=dict(before=poses,after=poses,restored=poses,fixed_states={'body':True,'moving':False},
            original_mates_parameters_unchanged=True,restoration_status='restored',native_set_transform_return=True)
        self.assertFalse(trial.audit(e,[b],0,t)['passed'])
        e['after']=copy.deepcopy(poses);e['after']['moving']=t['target'];e['restored']=e['after']
        self.assertFalse(trial.audit(e,[b],0,t)['passed'])
        e['restored']=poses
        self.assertTrue(trial.audit(e,[b],0,t)['passed'])

    def test_fixed_peer_cannot_drift_to_fake_relative_motion(self):
        poses=self.poses();goal=self.goal('prismatic');b=trial.bind(goal,poses);t=trial.trials(goal,poses)[0]
        moved=copy.deepcopy(poses);moved['moving']=t['target'];moved['body']=trial.target(moved['body'],[1,0,0],.001)
        e=dict(before=poses,after=moved,restored=poses,fixed_states={'body':True,'moving':False},original_mates_parameters_unchanged=True,restoration_status='restored')
        self.assertFalse(trial.audit(e,[b],0,t)['passed'])

    def test_malformed_or_scaled_transforms_are_rejected(self):
        for index in (0,12,15):
            p=self.poses()['moving'];p[index]=2
            with self.assertRaises(ValueError):trial.validate(p)


class ConnectionContractTests(unittest.TestCase):
    def test_new_ambiguous_goal_revokes_previous_confirmation_without_native_call(self):
        from sw_mcp.conversation import connection_task as task,task_execution
        from sw_mcp.conversation.core import StopBatch
        s=SimpleNamespace(connection_survey=survey())
        t=dict(task_id='a'*32,phase='awaiting_confirmation',plan_token='old',proposal={'plan_id':'old-native'})
        engine=SimpleNamespace(sessions={t['task_id']:s},_require_session=Mock(),save=Mock())
        result=task.propose(engine,t,[dict(component_a='不存在',component_b='body',kind='rigid')])
        self.assertTrue(result['needs_mechanical_clarification'])
        self.assertNotIn('plan_token',t);self.assertEqual(t['phase'],'constraint_review_ready')
        with self.assertRaises(StopBatch) as e:task_execution.require_plan_token(t,'old')
        self.assertEqual(e.exception.code,'TASK_NOT_READY_FOR_EXECUTION')

    def test_existing_constraint_conflict_is_mechanical_not_parameter_correction(self):
        from sw_mcp.conversation import connection_task as task
        from sw_mcp.conversation.core import StopBatch
        s=SimpleNamespace(connection_survey=survey([mate(1,'body','moving','lock')]),folder=Path('unused'))
        t=dict(task_id='a'*32,phase='constraint_review_ready')
        engine=SimpleNamespace(sessions={t['task_id']:s},_require_session=Mock())
        with self.assertRaises(StopBatch) as e:task.propose(engine,t,[dict(component_a='moving',component_b='body',kind='revolute')])
        self.assertEqual(e.exception.code,'CONNECTION_GOAL_CONFLICT')

    def test_no_extra_public_tool_and_nested_schema_is_closed(self):
        import motion_server as server
        tools=asyncio.run(server.mcp.list_tools())
        self.assertEqual(len(tools),30)
        p=next(t.input_schema for t in tools if t.name=='plan_mechanism_task')
        self.assertFalse(p['$defs']['ConnectionIntent']['additionalProperties'])
        prepare=next(t.input_schema for t in tools if t.name=='prepare_mechanism_task')
        self.assertIn('assembly_constraints',prepare['properties']['task_kind']['enum'])

    def test_nested_bad_keys_types_and_kind_rejected_before_dispatch(self):
        import motion_server as server
        for field,value in [('unknown',1),('kind','gear'),('axis_hint',[True,0,1]),('component_a',False)]:
            goal=dict(component_a='滑块',component_b='导轨',kind='prismatic');goal[field]=value
            engine=SimpleNamespace(tasks={'a'*32:{}},plan=Mock())
            with patch.object(server,'_task_engine',engine):
                result=asyncio.run(server.mcp.call_tool('plan_mechanism_task',{'task_id':'a'*32,'connection_intent':[goal]}))
            self.assertTrue(result.is_error,(field,result));engine.plan.assert_not_called()

    def test_optional_goal_defaults_and_valid_names_preserved(self):
        import motion_server as server
        engine=SimpleNamespace(tasks={'a'*32:{}},plan=Mock(return_value={'accepted':True}))
        with patch.object(server,'_task_engine',engine):
            result=asyncio.run(server.mcp.call_tool('plan_mechanism_task',{'task_id':'a'*32}))
        self.assertFalse(result.is_error,result);self.assertIsNone(engine.plan.call_args.args[-4])
        engine.plan.reset_mock()
        with patch.object(server,'_task_engine',engine):
            result=asyncio.run(server.mcp.call_tool('plan_mechanism_task',{'task_id':'a'*32,'connection_intent':[
                dict(component_a='滑块2-1',component_b='导轨-1',kind='prismatic')]}))
        self.assertFalse(result.is_error,result)
        self.assertEqual(engine.plan.call_args.args[-4][0]['component_a'],'滑块2-1')


class DeveloperAcceptanceWaitTests(unittest.TestCase):
    def setUp(self):
        from tests.transport_cleanup import remove_test_root
        self.root=Path(__file__).resolve().parents[1]
        base=self.root/'runs/native-acceptance-cli-tests';self.folder=base/uuid.uuid4().hex
        self.folder.mkdir(parents=True);self.addCleanup(remove_test_root,self.folder,base)

    def invoke(self,value):
        return subprocess.run([sys.executable,'-X','utf8',str(self.root/'tests/basic_connections_native.py'),
            '--cards',str(self.folder/'not_read.json'),'--output',str(self.folder/'out'),
            '--runtime-base',str(self.folder/'runtime'),'--wait-seconds',value],
            capture_output=True,text=True,encoding='utf8',timeout=30)

    def test_out_of_range_observation_wait_is_refused_before_files_or_cad(self):
        for value in ('0','29','14401'):
            result=self.invoke(value);self.assertEqual(result.returncode,2)
            self.assertIn('--wait-seconds must be an integer from 30 to 14400',result.stderr)
            self.assertFalse((self.folder/'out').exists());self.assertFalse((self.folder/'runtime').exists())

    def test_noninteger_observation_wait_is_not_coerced(self):
        for value in ('true','nan','3.5'):
            result=self.invoke(value);self.assertEqual(result.returncode,2)
            self.assertIn('invalid int value',result.stderr)
            self.assertFalse((self.folder/'out').exists());self.assertFalse((self.folder/'runtime').exists())

    def test_help_distinguishes_wait_window_from_native_retry_budget(self):
        result=subprocess.run([sys.executable,'-X','utf8',str(self.root/'tests/basic_connections_native.py'),'--help'],
            capture_output=True,text=True,encoding='utf8',timeout=30)
        self.assertEqual(result.returncode,0)
        self.assertIn('never a native retry or solver budget',' '.join(result.stdout.split()))


class BoundaryLimitTrialTests(unittest.TestCase):
    def _survey_with_limits(self,nonlinear,mates=None):
        s=survey(mates or [])
        s['components'].append(dict(component_id='arm',instance='arm-1',fixed_component=False,
            transform=[1,0,0,0,1,0,0,0,1,0,0,0,1,0,0,0],
            cylinders=[],planes=[],completion_planes=[],geometry_complete=True))
        s['components'][0]['instance']='body-1'
        s['components'][1]['instance']='moving-1'
        s['nonlinear_constraints']=nonlinear
        return s

    def test_boundary_limits_extracts_active_upper_lower_angle_and_distance_stops_only(self):
        base=dict(status='observed',parameters_in_input_signature=True,suppressed=False,components=['arm-1','body-1'])
        rows=[
            dict(base,native_feature_id=10,kind='limit_angle',minimum_angle_rad=math.radians(32),current_angle_rad=math.radians(90),maximum_angle_rad=math.radians(90)),
            dict(base,native_feature_id=11,kind='limit_angle',minimum_angle_rad=0.0,current_angle_rad=0.0,maximum_angle_rad=math.radians(155)),
            dict(base,native_feature_id=12,kind='limit_angle',minimum_angle_rad=0.0,current_angle_rad=math.radians(60),maximum_angle_rad=math.radians(155)),
            dict(base,native_feature_id=13,kind='limit_angle',minimum_angle_rad=1.0,current_angle_rad=1.0,maximum_angle_rad=1.0),
            dict(base,native_feature_id=14,kind='limit_angle',minimum_angle_rad=0.0,current_angle_rad=0.0,maximum_angle_rad=1.0,suppressed=True),
            dict(base,native_feature_id=15,kind='limit_distance',minimum_distance_m=0.0,distance_m=0.0,maximum_distance_m=0.05),
            dict(base,native_feature_id=16,kind='limit_distance',minimum_distance_m=0.0,distance_m=0.02,maximum_distance_m=0.05),
        ]
        found=trial.boundary_limits(self._survey_with_limits(rows))
        self.assertEqual([(r['native_feature_id'],r['kind'],r['position']) for r in found],
                         [(10,'limit_angle','upper'),(11,'limit_angle','lower'),(15,'limit_distance','lower')])

    def _run_execute(self,*,blocked_signs,nonlinear,arm_moves=True,restoration_status='restored'):
        import hashlib,tempfile
        from sw_mcp.bridge import CadError
        from sw_mcp.conversation import connection_task as task, core
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name);folder=root/'task';runtime=root/'rt';folder.mkdir();runtime.mkdir()
        s_data=self._survey_with_limits(nonlinear)
        poses={c['component_id']:c['transform'] for c in s_data['components']}
        goal=dict(component_a='moving',component_b='body',kind='revolute',
                  axis_global=[0,0,1],reference_point_global_m=[0.2,0,0])
        probes=[]
        def call(op,**kw):
            if op=='_apply_assembly_connections':
                return {'checkpoint_id':'cp0','added_mates':1}
            if op=='_probe_assembly_connection_pose':
                probes.append((kw['allowed_trial'],kw['probe_id']))
                target=json.loads(kw['target_json'])
                req_hash=hashlib.sha256(kw['target_json'].encode('utf8')).hexdigest()
                out=runtime/'runs/connection-probes'/(kw['probe_id']+'.json')
                out.parent.mkdir(parents=True,exist_ok=True)
                sign=1 if target[1]<0 else -1
                if kw['allowed_trial'] and sign in blocked_signs:
                    ev={'model_id':'copy','probe_id':kw['probe_id'],'component_id':'moving',
                        'request_target_sha256':req_hash,'target':target,'before':poses,'after':None,'restored':poses,
                        'failure':{'code':'CONNECTION_CREATE_FAILED','details':{'kind':'angle','native_error':5,'native_error_name':'swAddMateError_OverDefinedAssembly'}},
                        'restoration_status':restoration_status}
                    core.write(out,ev)
                    raise CadError('CONNECTION_CREATE_FAILED','原生新增约束未成功。',restoration_status,
                                   {'details':{'kind':'angle','native_error':5,'native_error_name':'swAddMateError_OverDefinedAssembly'}})
                after=copy.deepcopy(poses)
                if kw['allowed_trial']:
                    after['moving']=target
                    if arm_moves:
                        after['arm']=trial.target(poses['arm'],[0,0,1],sign*.0004,True,[0,0,0])
                ev={'model_id':'copy','probe_id':kw['probe_id'],'component_id':'moving',
                    'request_target_sha256':req_hash,'target':target,'before':poses,'after':after,'restored':poses,
                    'fixed_states':{'body':True,'moving':False,'arm':False},
                    'original_mates_parameters_unchanged':True,'restoration_status':'restored',
                    'native_trial_return':bool(kw['allowed_trial'])}
                core.write(out,ev)
                return {'probe_id':kw['probe_id'],'artifact_path':str(out),'sha256':core.digest(out),
                        'restoration_status':'restored','native_motion_study_solved':False}
            raise AssertionError(op)
        session=SimpleNamespace(model='copy',folder=folder,runtime=runtime,result_checkpoint='cp1',
            connection_survey=s_data,initial_inspection=s_data,result_inspection=s_data,
            call=call,capture_applied_result=lambda:s_data,state=lambda *a,**k:None,committed=False)
        t=dict(task_id='a'*32,phase='awaiting_confirmation',plan_token='tok',plan_token_revoked=False,
               proposal=dict(plan_id='p'*32,goals=[goal],actions=[dict(kind='concentric')],
                             completion_scope='declared',fixed_state_changes=[],mate_changes=[]))
        engine=SimpleNamespace(sessions={t['task_id']:session},_require_session=Mock(),
                               _submit=lambda task_obj,stage,work:work(),save=Mock())
        task.execute(engine,t,'tok',True,True,False)
        return t,probes

    def test_execute_accepts_one_sided_motion_at_boundary_limit_stop_in_either_direction_order(self):
        limit=[dict(native_feature_id=74,kind='limit_angle',status='observed',parameters_in_input_signature=True,
                    suppressed=False,components=['arm-1','body-1'],
                    minimum_angle_rad=math.radians(32),current_angle_rad=math.radians(90),maximum_angle_rad=math.radians(90))]
        for blocked in ({-1},{1}):
            with self.subTest(blocked_signs=blocked):
                t,probes=self._run_execute(blocked_signs=blocked,nonlinear=limit,arm_moves=True)
                self.assertEqual(t['phase'],'verified')
                self.assertEqual(len(probes),7)  # 2 allowed (1 passed + 1 boundary stop) + 5 forbidden
                v=t['verification']
                self.assertTrue(v['declared_scope_passed'])
                self.assertTrue(v['boundary_limit_stop_observed'])
                self.assertFalse(v['bidirectional_allowed_travel_verified'])
                stops=[a for a in v['trials'] if a.get('boundary_limit_stop_observed')]
                self.assertEqual(len(stops),1)
                self.assertFalse(stops[0]['allowed_travel_verified'])
                self.assertEqual(stops[0]['blocking_limit_mates'][0]['native_feature_id'],74)
                self.assertGreater(stops[0]['blocking_limit_mates'][0]['coupled_relative_rotation_rad'],1e-4)

    def test_execute_rejects_overdefined_when_limit_unrelated_interior_unrestored_or_both_blocked(self):
        from sw_mcp.bridge import CadError
        boundary=[dict(native_feature_id=74,kind='limit_angle',status='observed',parameters_in_input_signature=True,
                       suppressed=False,components=['arm-1','body-1'],
                       minimum_angle_rad=math.radians(32),current_angle_rad=math.radians(90),maximum_angle_rad=math.radians(90))]
        interior=[{**boundary[0],'current_angle_rad':math.radians(60)}]
        cases=[
            ('unrelated_limit_did_not_move',dict(blocked_signs={-1},nonlinear=boundary,arm_moves=False)),
            ('limit_in_interior',dict(blocked_signs={-1},nonlinear=interior,arm_moves=True)),
            ('restoration_unknown',dict(blocked_signs={-1},nonlinear=boundary,arm_moves=True,restoration_status='unknown')),
            ('both_directions_blocked',dict(blocked_signs={1,-1},nonlinear=boundary,arm_moves=True)),
            ('no_boundary_limit',dict(blocked_signs={-1},nonlinear=[],arm_moves=True)),
        ]
        for label,kwargs in cases:
            with self.subTest(case=label):
                with self.assertRaises(CadError) as caught:
                    self._run_execute(**kwargs)
                self.assertEqual(caught.exception.code,'CONNECTION_CREATE_FAILED')


if __name__=='__main__':unittest.main()
