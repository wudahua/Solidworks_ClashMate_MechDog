import asyncio
import json
import os
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import motion_server
from sw_mcp.bridge import CadError
from sw_mcp.conversation import assembly_repair, assembly_snapshot, core, task_progress
from sw_mcp.conversation.motion_tasks import MotionTaskEngine


class AssemblyRepairTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='nt','Windows .NET Framework required')
    def test_assembly_write_guards_without_solidworks(self):
        root=Path(__file__).resolve().parents[1]
        csc=Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        names=('AssemblyWriteEvidence','CadFault','PoseValidation','OwnedAssemblyOpen','PlaybackParts',
               'ComponentInventoryRead','NativeRestorationGate','NativeCommandBatch')
        with tempfile.TemporaryDirectory() as tmp:
            exe=Path(tmp)/'guards.exe'
            subprocess.run([csc,'/nologo','/codepage:65001','/nowarn:0649','/main:Cad','/out:'+str(exe),
                *(root/'executor'/(n+'.cs') for n in names),root/'tests/AssemblyWriteTests.cs'],check=True)
            self.assertEqual(subprocess.check_output([exe],encoding='utf8').strip(),'assembly-write-evidence-ok')

    @unittest.skipUnless(os.name=='nt','Windows .NET Framework required')
    def test_compiled_production_assembly_write_guards(self):
        root=Path(__file__).resolve().parents[1]
        api=Path(os.environ.get('SW_INSTALL_DIR') or r'C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS')/'api/redist'
        if not api.is_dir():self.skipTest('local SOLIDWORKS interop libraries required, no CAD connection')
        csc=Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            exe=Path(tmp)/'guards.exe'
            refs=['System.Web.Extensions.dll','System.Windows.Forms.dll','Microsoft.CSharp.dll']
            for name in ('sldworks','swconst','swmotionstudy'):
                refs.append(shutil.copyfile(api/f'SolidWorks.Interop.{name}.dll',Path(tmp)/f'SolidWorks.Interop.{name}.dll'))
            subprocess.run([csc,'/nologo','/platform:x64','/codepage:65001','/nowarn:0649','/main:Cad','/out:'+str(exe),
                *('/reference:'+str(d) for d in refs),*sorted((root/'executor').glob('*.cs')),
                root/'tests/AssemblyWriteTests.cs'],check=True)
            self.assertEqual(subprocess.check_output([exe],encoding='utf8').strip(),'assembly-write-evidence-ok')

    @unittest.skipUnless(os.name=='nt','Windows .NET Framework required')
    def test_native_repair_differences_and_allowed_replacements(self):
        root=Path(__file__).resolve().parents[1]
        csc=Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        sources=['executor/AssemblyRepairEvidence.cs','executor/LoopPlan.cs','executor/CadFault.cs','executor/PoseValidation.cs',
                 'executor/ConnectionSignatureDiff.cs','tests/AssemblyRepairEvidenceTests.cs']
        with tempfile.TemporaryDirectory() as tmp:
            exe=Path(tmp)/'repair.exe'
            subprocess.run([csc,'/nologo','/codepage:65001','/reference:System.Web.Extensions.dll','/out:'+str(exe),
                            *(root/p for p in sources)],check=True)
            subprocess.run([exe],check=True)

    def setUp(self):
        self.task = {'task_id': 'a' * 32, 'task_kind': 'assembly_constraints', 'phase': 'constraint_review_ready'}
        self.session = SimpleNamespace(model='copy', folder=Path('fixture'), unknown=False,
            call=Mock(), capture_applied_result=Mock(), connection_survey={'inventory_complete': True,
                'components': [{'component_id': 'p', 'instance': 'slider'}, {'component_id': 'q', 'instance': 'base'}],
                'mates': [{'native_feature_id': 12, 'name': 'distance', 'type': 5, 'error': 0, 'suppressed': False,
                           'entities': [{'component_id': 'p'}, {'component_id': 'q'}]}]})
        self.engine = MotionTaskEngine.__new__(MotionTaskEngine)
        self.engine.tasks = {self.task['task_id']: self.task}
        self.engine.sessions = {self.task['task_id']: self.session}
        self.engine._require_session = Mock()
        self.engine._submit = Mock(side_effect=lambda task, stage, operation: operation())
        self.engine.save = Mock()
        self.requests = [{'native_feature_id': 12, 'suppressed': True}]
        self.native_plan = {'plan_id': 'native-plan', 'mate_changes': [{'native_feature_id': 12, 'name': 'distance',
            'type': 5, 'before': False, 'after': True, 'action': 'set_suppressed'}], 'mirror_features': [],
            'independent_occurrences': [], 'expected_added_mates': 0, 'motion_verified': False, 'write_dispatched': False}

    def test_standalone_mate_plan_needs_no_connection_intent_and_names_the_pair(self):
        self.session.call.return_value = self.native_plan
        with patch.object(core, 'write'):
            self.engine.plan(self.task['task_id'], mate_changes=self.requests)
        operation, = self.session.call.call_args.args
        self.assertEqual(operation, '_preview_assembly_repair')
        self.assertEqual(json.loads(self.session.call.call_args.kwargs['proposal_json']), {'mate_changes': self.native_plan['mate_changes']})
        self.assertEqual(self.task['proposal']['affected_component_pairs'][0]['components'], ['slider', 'base'])
        self.assertEqual(self.task['proposal']['expected_added_mates'], 0)
        self.assertEqual(self.task['phase'], 'awaiting_confirmation')

    def test_mirror_preview_is_separate_and_publicly_advertised(self):
        properties = next(t for t in asyncio.run(motion_server.mcp.list_tools()) if t.name == 'plan_mechanism_task').input_schema['properties']
        self.assertEqual(properties['independentize_mirrors']['type'], 'boolean')
        with self.assertRaisesRegex(core.StopBatch, 'PARAMETER_NOT_APPLICABLE'):
            self.engine.plan(self.task['task_id'], mate_changes=self.requests, independentize_mirrors=True)
        self.session.call.assert_not_called()
        self.session.call.return_value = {**self.native_plan, 'mate_changes': []}
        with patch.object(core, 'write'):
            self.engine.plan(self.task['task_id'], independentize_mirrors=True)
        self.assertTrue(self.session.call.call_args.kwargs['independentize_mirrors'])
        self.assertEqual(self.task['proposal']['task_operation'], 'independentize_mirrors')

    def test_component_setup_requires_concrete_independent_targets(self):
        from pydantic import ValidationError
        ground, leg = ('component_'+'1'*24, 'component_'+'2'*24)
        schema = motion_server.ComponentSetupIntent
        with self.assertRaises(ValidationError):
            schema()
        with self.assertRaises(ValidationError):
            schema(ground_component_id=ground, flexible_subassembly_ids=[ground])
        with self.assertRaises(ValidationError):
            schema(flexible_subassembly_ids=[leg,leg])
        request=schema(ground_component_id=ground,flexible_subassembly_ids=[leg]).model_dump()
        with self.assertRaisesRegex(core.StopBatch,'PARAMETER_NOT_APPLICABLE'):
            self.engine.plan(self.task['task_id'],component_setup=request,mate_changes=self.requests)
        self.session.call.assert_not_called()
        self.session.call.side_effect=CadError('COMPONENT_SETUP_UNVERIFIED','not an eligible top-level occurrence')
        self.engine.plan(self.task['task_id'],component_setup=request)
        self.session.call.assert_called_once_with('_preview_component_setup',model_id='copy',**request)
        self.assertEqual(self.task['phase'],'constraint_review_ready')
        self.assertFalse(self.task['assembly_repair_review']['write_dispatched'])

    def test_component_setup_requires_confirmation_and_independent_state_readback(self):
        ground, leg = ('component_'+'1'*24, 'component_'+'2'*24)
        request=dict(ground_component_id=ground,flexible_subassembly_ids=[leg])
        changes=[{'component_id':ground,'instance':'base','action':'ground'},
                 {'component_id':leg,'instance':'leg','action':'make_flexible'}]
        self.session.call.return_value={'plan_id':'native-plan','component_changes':changes,
            'expected_added_mates':0,'write_dispatched':False,'motion_verified':False}
        with patch.object(core,'write'):
            self.engine.plan(self.task['task_id'],component_setup=request)
        self.assertEqual(assembly_snapshot.summary(self.task)['component_setup_plan']['component_changes'],changes)
        token=self.task['plan_token']
        self.session.call.reset_mock()
        with self.assertRaisesRegex(core.StopBatch,'CONFIRMATION_REQUIRED'):
            self.engine.execute(self.task['task_id'],token,confirmed=True)
        self.session.call.assert_not_called()
        note=dict(component_setup_verified=True,mate_inventory_verified=True,reopened_verified=True,
                  source_files_unchanged=True,dependent_files_unchanged=True,added_mates=0,
                  component_changes=changes,motion_verified=False)
        self.session.call.return_value=note
        self.session.result_inspection={'components':[{'component_id':ground,'instance':'base','fixed_component':True},
                                                     {'component_id':leg,'instance':'leg','subassembly_solving':1}]}
        with patch.object(core,'write'):
            self.engine.execute(self.task['task_id'],token,confirmed=True,scope_confirmed=True)
        self.session.call.assert_called_once_with('_apply_component_setup',plan_id='native-plan',confirmed=True)
        self.session.capture_applied_result.assert_called_once()
        self.assertEqual(self.task['verification']['scope'],'component_setup')
        self.assertFalse(self.task['verification']['motion_verified'])
        self.session.result_inspection['components'][1]['subassembly_solving']=0
        with self.assertRaisesRegex(core.StopBatch,'CONNECTION_EVIDENCE_FAILED'):
            assembly_repair.require_component_setup_readback(changes,self.session.result_inspection['components'])

    def test_unverified_mirror_scope_preserves_the_preexisting_plan(self):
        self.task.update(phase='awaiting_confirmation', plan_token='accepted-token', proposal={'plan_id': 'previous'})
        self.session.call.side_effect = CadError('ASSEMBLY_REPAIR_SCOPE_UNVERIFIED', 'mixed pattern')
        self.engine.plan(self.task['task_id'], independentize_mirrors=True)
        self.assertEqual(self.task['plan_token'], 'accepted-token')
        self.assertEqual(self.task['proposal']['plan_id'], 'previous')
        self.assertFalse(self.task['assembly_repair_review']['write_dispatched'])

    def test_component_setup_cannot_certify_a_different_configuration(self):
        ground = 'component_'+'1'*24
        changes = [{'component_id':ground, 'instance':'base', 'action':'ground'}]
        self.session.call.return_value = {'plan_id':'native-plan', 'component_changes':changes,
            'expected_added_mates':0, 'write_dispatched':False, 'motion_verified':False,
            'configuration':'Default', 'protected_configurations':['UP']}
        with patch.object(core,'write'):
            self.engine.plan(self.task['task_id'], component_setup={'ground_component_id':ground,'flexible_subassembly_ids':[]})
            summary = assembly_snapshot.summary(self.task)['component_setup_plan']
            self.assertEqual(summary['protected_configurations'], ['UP'])
            self.session.call.return_value = {'component_setup_verified':True, 'configuration':'UP',
                'protected_configurations':['Default'], 'other_configurations_verified':True}
            with self.assertRaisesRegex(core.StopBatch,'CONNECTION_EVIDENCE_FAILED'):
                self.engine.execute(self.task['task_id'],self.task['plan_token'],confirmed=True,scope_confirmed=True)
        self.session.capture_applied_result.assert_not_called()

    def test_confirmed_edit_captures_result_without_claiming_motion_verification(self):
        self.task.update(phase='awaiting_confirmation', plan_token='token',
                         proposal={**self.native_plan, 'task_operation': 'change_existing_mates'})
        with self.assertRaisesRegex(core.StopBatch, 'CONFIRMATION_REQUIRED'):
            self.engine.execute(self.task['task_id'], 'token', confirmed=True)
        self.session.call.assert_not_called()
        self.session.call.return_value = {k: True for k in ('mate_inventory_verified', 'poses_references_fixed_flags_verified',
                                                          'reopened_verified', 'source_files_unchanged')}
        self.session.call.return_value.update(added_mates=0, motion_verified=False, mate_changes=self.native_plan['mate_changes'],
                                              mirror_feature_ids=[], independent_occurrences=[])
        with patch.object(core, 'write'):
            self.engine.execute(self.task['task_id'], 'token', confirmed=True, scope_confirmed=True)
        self.session.call.assert_called_once_with('_apply_assembly_repair', plan_id='native-plan', confirmed=True)
        self.session.capture_applied_result.assert_called_once()
        self.assertFalse(self.task['verification']['motion_verified'])

    def test_unresolved_pair_is_refused_before_dispatch(self):
        self.session.connection_survey['mates'][0]['entities'][0]['component_id'] = None
        with self.assertRaisesRegex(core.StopBatch, 'MATE_CHANGE_REVIEW_REQUIRED'):
            assembly_repair.propose(self.engine, self.task, self.requests, False)
        self.session.call.assert_not_called()

    def test_standalone_concentric_lock_maps_replacement_and_keeps_motion_unverified(self):
        mate = self.session.connection_survey['mates'][0]
        mate.update(type=1,name='concentric',rotation_lock_observation={'status':'observed','locked':False})
        change={'native_feature_id':12,'name':'concentric','type':1,'before':False,'after':True,'action':'set_lock_rotation'}
        self.session.call.return_value={**self.native_plan,'mate_changes':[change]}
        with patch.object(core,'write'):
            self.engine.plan(self.task['task_id'],mate_changes=[{'native_feature_id':12,'lock_rotation':True}])
        self.assertEqual(self.task['proposal']['affected_component_pairs'][0]['after_lock_rotation'],True)
        self.assertEqual(json.loads(self.session.call.call_args.kwargs['proposal_json']),{'mate_changes':[change]})
        self.session.call.return_value={**{k:True for k in ('mate_inventory_verified','poses_references_fixed_flags_verified',
            'reopened_verified','source_files_unchanged')}, 'added_mates':0,'motion_verified':False,'mate_changes':[change],
            'mirror_feature_ids':[],'independent_occurrences':[],'replaced_native_feature_ids':[{'requested':12,'replacement':19}]}
        readback={**mate,'native_feature_id':19,'rotation_lock_observation':{'status':'observed','locked':True}}
        self.session.result_inspection={'mates':[readback]}
        with patch.object(core,'write'):
            self.engine.execute(self.task['task_id'],self.task['plan_token'],confirmed=True,scope_confirmed=True)
        self.assertFalse(self.task['verification']['motion_verified'])
        self.assertTrue(self.session.committed)
        for replacements,mates in (([{'requested':12,'replacement':19}],[mate,readback]),([], [readback]),
                                   ([{'requested':12,'replacement':19}],[{**readback,'suppressed':True}])):
            with self.assertRaisesRegex(core.StopBatch,'CONNECTION_EVIDENCE_FAILED'):
                assembly_repair.require_lock_readback([change],replacements,mates)

    def test_lock_rotation_is_strict_and_standalone(self):
        from pydantic import ValidationError
        from sw_mcp.connection_mate_changes import prepare
        for args in ({},{'suppressed':True,'lock_rotation':False},{'suppressed':None,'lock_rotation':True},
                     {'lock_rotation':1},{'lock_rotation':'true'}):
            with self.subTest(args=args), self.assertRaises(ValidationError):
                motion_server.MateChangeIntent(native_feature_id=12,**args)
        self.assertEqual(motion_server.MateChangeIntent(native_feature_id=12,lock_rotation=False).model_dump(exclude_none=True),
                         {'native_feature_id':12,'lock_rotation':False})
        request=[{'native_feature_id':12,'lock_rotation':True}]
        survey=self.session.connection_survey
        with self.assertRaisesRegex(ValueError,'standalone'):
            prepare(survey,request)
        with self.assertRaisesRegex(ValueError,'active_concentric'):
            prepare(survey,request,allow_lock_rotation=True)

    def test_virtual_import_file_progress_keeps_labels_and_copy_counts(self):
        runtime=Path(__file__).resolve().parents[1]/'runs/virtual-progress-tests'/uuid.uuid4().hex
        job='b'*32
        path=runtime/'runs/progress'/f'{job}.json'
        self.task.update(busy=True,server_instance_id='owner')
        observer=SimpleNamespace(lock=threading.Lock(),save=Mock())
        session=SimpleNamespace(runtime=runtime,on_progress=lambda value: task_progress.observe_call(observer,self.task,value))
        stages=(('scan_dependencies',0,0),('copy_files',0,3),('copy_files',3,3),('redirect_references',0,0),
                ('native_virtual_classification',0,0),('externalize_virtual_part',0,1),
                ('save_externalized_assembly',0,0),('verify_mate_reference_migration',0,0),
                ('reopen_verify_externalized_copy',0,0),('import_complete',0,0))
        for stage,completed,total in stages:
            with self.subTest(stage=stage,completed=completed):
                stamp=time.time()
                core.write(path,{'job_id':job,'run_id':None,'stage':stage,'completed':completed,'total':total,
                                 'updated_at':stamp,'stage_started_at':stamp})
                session.current_call_for_observation={'operation':'import_assembly','started':stamp}
                with task_progress.watch_call(session,'import_assembly',{'job_id':job}):
                    progress=task_progress.compact_status(self.task,session,'owner')
                    self.assertEqual(progress['stage'],stage)
                    self.assertTrue(progress['native_progress_observed'])
                    self.assertIn(progress['stage_label'],self.task['message'])
                    self.assertNotIn('等待本次原生调用返回',self.task['message'])
                    self.assertEqual(progress.get('completed_files'),completed if total else None)
                    self.assertEqual(progress.get('total_files'),total or None)

    def test_batch_controls_return_separate_entry_points(self):
        task_id = self.task['task_id']
        with self.assertRaises(core.StopBatch) as raised:
            self.engine.plan(task_id, continue_verified_batch=True, assembly_sequence='continue',
                             connection_intent=[], completion_scope='whole_assembly', initial_translation_limit_mm=.002)
        self.assertEqual(raised.exception.code, 'CONNECTION_INTENT_INVALID')
        review = raised.exception.diagnostics
        self.assertEqual(set(review['conflicting_fields']), {'connection_intent','completion_scope',
            'initial_translation_limit_mm','continue_verified_batch','assembly_sequence'})
        same, layered = review['control_call_options']
        self.assertEqual(same['arguments'], {'task_id':task_id,'continue_verified_batch':True})
        self.assertIn('constraint_review_ready', same['instruction'])
        self.assertEqual(layered['arguments'], {'task_id':task_id,'assembly_sequence':'continue'})
        self.assertIn('新 task_id', layered['instruction'])
        self.session.call.assert_not_called()
        self.engine._submit.assert_not_called()

    def test_material_name_mismatch_keeps_exact_name_candidates_in_summary(self):
        details = {'requested_database':'base.sldmat','requested_material':'6061 Alloy',
                   'material_status':'no_exact_match','candidate_materials':['6061-T6 (SS)']}
        self.session.call.side_effect = CadError('PARAMETER_NOT_APPLICABLE', 'material mismatch', diagnostics={'details':details})
        assignment = {'part_file':'part.sldprt','configuration':'Default','database':'base.sldmat','material':'6061 Alloy'}
        self.engine.plan(self.task['task_id'], material_assignments=[assignment])
        self.assertEqual(self.task['phase'], 'constraint_review_ready')
        self.assertFalse(self.task.get('plan_token'))
        self.assertEqual(assembly_snapshot.summary(self.task)['material_input_review']['candidate_materials'],
                         ['6061-T6 (SS)'])

    def test_material_write_requires_confirmation_and_verified_native_readback(self):
        assignment={'part_file':'part.sldprt','configuration':'Default','database':'base.sldmat','material':'AISI 304'}
        self.task.update(phase='awaiting_confirmation',plan_token='token',
            proposal={'task_operation':'assign_part_materials','plan_id':'native','assignments':[assignment]})
        with self.assertRaisesRegex(core.StopBatch,'CONFIRMATION_REQUIRED'):
            self.engine.execute(self.task['task_id'],'token',confirmed=True)
        self.session.call.assert_not_called()
        self.session.call.return_value={'assignments':[assignment],'materials_verified':True,
            'mates_and_poses_unchanged':True,'source_files_unchanged':True}
        with patch.object(core,'write'):
            self.engine.execute(self.task['task_id'],'token',confirmed=True,scope_confirmed=True)
        self.session.call.assert_called_once_with('_apply_part_materials',plan_id='native',confirmed=True)
        self.session.capture_applied_result.assert_called_once()
        self.assertEqual(self.task['verification']['scope'],'verified_material_assignment_only')
        self.assertTrue(self.session.committed)

    def test_local_joint_validation_does_not_imply_whole_assembly_failed(self):
        joint={'goal_index':0,'kind':'revolute','component_a':'p','component_b':'q'}
        self.task.update(proposal={'completion_scope':'declared'},verification={
            'declared_scope_passed':False,'whole_assembly_declared_targets_passed':False,
            'trials':[{'passed':False,'joint':joint,'trial':'allowed','actual_travel':0,'requested_travel':.01}]})
        result=assembly_snapshot.summary(self.task)
        self.assertEqual(result['validation_conclusions']['declared_scope_validation'],'fail')
        self.assertEqual(result['validation_conclusions']['whole_assembly_declared_joints'],'not_verified')
        self.assertEqual(result['verification']['failed_joint_trials'][0]['actual_travel'],0)
        self.assertEqual(result['verification']['failed_joint_trials'][0]['joint'],joint)
        self.task['proposal']['completion_scope']='whole_assembly'
        self.assertEqual(assembly_snapshot.summary(self.task)['validation_conclusions']['whole_assembly_declared_joints'],'fail')

    def test_stale_motion_keeps_solver_observations_in_poll_and_summary(self):
        self.session.motion_candidate = {'component_id':'p','entity_id':'axis'}
        self.session.motion_candidates = [{'drive':self.session.motion_candidate,'reference':{'component_id':'q'}}]
        self.session.motion_signature = 'original'
        self.session.initial_inspection = {'components':[]}
        self.session.state = Mock()
        self.session.call.side_effect = lambda operation, **kwargs: {
            '_circular_reference_state': {'signature':'original'}, 'inspect_model': {'components':[]},
            'create_motion_study': {}, 'verify_motion_preservation': {'error_code':'RESULTS_STALE',
                'assertion':'inconclusive','solver_messages_status':'not_available_from_verified_native_interface'}}[operation]
        self.task.update(task_kind='motion', phase='awaiting_confirmation', plan_token='token', selected_index=0,
            motion_parameters={'motion':'linear','speed':1,'duration_s':1,'output_fps':30,'minimum_travel':.001},
            proposal={'reset_studies_before_drive':[],'direction_binding':{'native_reverse_direction':False},
                      'initial_state':'saved','pre_solve_constraint_review':{'reference_link_observed':False,
                          'reference_path_appears_only_with_observed_mirror_dependencies':True,
                          'driven_mate_island_size':12,'omitted_constraint_count':3}})
        with (patch.object(core, 'write'),
              patch('sw_mcp.conversation.motion_tasks.motion_direction_binding',
                    return_value={'native_reverse_direction':False,'expected_sign_about_selected_native_axis':1}),
              self.assertRaises(core.StopBatch) as raised):
            self.engine.execute(self.task['task_id'], 'token', confirmed=True, scope_confirmed=True)
        failure = raised.exception
        self.assertEqual(failure.code, 'RESULTS_STALE')
        self.assertEqual(failure.diagnostics['native_verification']['solver_messages_status'],
                         'not_available_from_verified_native_interface')
        context = failure.diagnostics['solver_context']
        self.assertFalse(context['solver_root_cause_proven'])
        self.assertFalse(context['automatic_constraint_change_allowed'])
        self.assertEqual(context['observations'], ['DRIVE_REFERENCE_MATE_PATH_NOT_OBSERVED',
            'REFERENCE_PATH_OBSERVED_ONLY_WITH_MIRROR_DEPENDENCIES'])
        self.assertEqual(context['omitted_constraint_count'], 3)
        self.task.update(phase='failed',error={'code':failure.code,'diagnostics':failure.diagnostics})
        self.assertEqual(assembly_snapshot.summary(self.task)['error']['solver_context'], context)
        self.assertEqual(task_progress.compact_status(self.task, None, 'test')['solver_context'], context)

    def test_progress_only_keeps_nonzero_native_exit_warning(self):
        self.task.update(phase='closed_with_cleanup_warning',closed=True,
            finish={'cleanup_status':'warning_nonzero_native_exit','native_exit':{
                'native_process_exited':True,'normal_zero_exit':False,'exit_code':1}})
        warning = task_progress.compact_status(self.task, None, 'test')['cleanup_warning']
        self.assertEqual(warning, {'cleanup_status':'warning_nonzero_native_exit',
            'native_process_exited':True,'normal_zero_exit':False,'exit_code':1})
