import asyncio
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pydantic import ValidationError

import motion_server as server
from sw_mcp.conversation.core import StopBatch
from sw_mcp.conversation.source_backup import backup_folder
from sw_mcp.conversation import core, radial_cycle


class RadialSlotRequestTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='nt','Windows .NET Framework required')
    def test_native_travel_and_return_evidence(self):
        root=Path(__file__).resolve().parents[1]
        csc=Path(os.environ['WINDIR'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        with tempfile.TemporaryDirectory() as tmp:
            exe=Path(tmp)/'radial.exe'
            subprocess.run([csc,'/nologo','/out:'+str(exe),root/'executor/RadialMotionEvidence.cs',
                            root/'tests/RadialMotionEvidenceTests.cs'],check=True)
            subprocess.run([exe],check=True)

    def test_scissor_survey_and_drive_are_distinct(self):
        self.assertEqual(server.ScissorLiftRequest(assembly_path='lift.SLDASM').platform,'')
        roles=dict(assembly_path='lift.SLDASM',platform='deck',base='frame',upper_mm=50)
        for changes in ({'up':[0,0,0]}, {'base':'deck'}, {'actuator_moving':'piston'}):
            with self.subTest(changes=changes),self.assertRaises(ValidationError):
                server.ScissorLiftRequest(**{**roles,**changes})
        with self.assertRaises(server.InputRefusal):
            asyncio.run(server.run_motion_study(study='existing',scissor_lift=server.ScissorLiftRequest(**roles)))

    def test_scissor_requires_independent_rigid_groups_and_unique_joint_sources(self):
        graph=dict(hinge_mates=['pivot'],rail_mates=['rail'],planar_components=['arm'],
                   rigid_followers={'brace':'arm'},hinge_axis=[0,1,0])
        self.assertEqual(server.ScissorRebuild(**graph).hinge_mates,['pivot'])
        for changes in ({'rigid_followers':{'brace':'arm','arm':'brace'}}, {'rail_mates':['pivot']},
                        {'hinge_axis':[0,2,0]}):
            with self.subTest(changes=changes),self.assertRaises(ValidationError):
                server.ScissorRebuild(**{**graph,**changes})

    def test_scissor_native_refusal_preserves_failure_reason_and_evidence(self):
        request=server.ScissorLiftRequest(assembly_path='lift.SLDASM',platform='deck',base='frame',upper_mm=50)
        with patch('sw_mcp.conversation.radial_cycle.solve',
                   side_effect=StopBatch('SCISSOR_CYCLE_UNVERIFIED','Unknown source joint: pivot',{'directory':'evidence'})):
            response=asyncio.run(server.run_motion_study(scissor_lift=request)).structured_content
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'],'SCISSOR_CYCLE_UNVERIFIED')
        self.assertIn('Unknown source joint',str(response))
        self.assertIn('evidence',str(response))

    def test_radial_branch_rejects_duplicate_roles_before_cad(self):
        request = server.RadialSlotRequest(assembly_path='assembly.SLDASM', pinion='gear',
            cam='wheel', support='support', rods=['rod1', 'rod1'])
        with self.assertRaises(server.InputRefusal):
            asyncio.run(server.run_motion_study(radial_slot_cycle=request))

    def test_radial_branch_rejects_mixed_regular_study(self):
        request = server.RadialSlotRequest(assembly_path='assembly.SLDASM', pinion='gear',
            cam='wheel', support='support', rods=['rod1','rod2'])
        with self.assertRaises(server.InputRefusal):
            asyncio.run(server.run_motion_study(study='existing',radial_slot_cycle=request))

    def test_backup_keeps_saved_siblings_and_omits_native_lock_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/'sample.SLDASM'
            source.write_bytes(b'assembly')
            (root/'part.SLDPRT').write_bytes(b'part')
            (root/'~$part.SLDPRT').write_bytes(b'lock')
            result=backup_folder(source,root/'backups')
            self.assertEqual(set(result['sha256']),{'sample.SLDASM','part.SLDPRT'})
            self.assertEqual(Path(result['assembly_path']).read_bytes(),source.read_bytes())


class RadialOrchestrationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Production receipts contain canonical paths, including on runners
        # whose TEMP starts with an 8.3 user directory alias.
        self.root=Path(tmp.name).resolve()
        self.work=self.root/'work'
        self.work.mkdir()
        self.pending=self.work/'playback-pending.json'
        self.source=self.root/'test.SLDASM'
        self.source.write_bytes(b'source')
        self.engine=Mock()
        self.engine.tasks=SimpleNamespace(project=self.root,work=self.work,runtime_base=self.root/'rt',
                                          active=False,prior_unfinished=False)

    def retained(self):
        folder=self.work/'radial-123'
        runtime=self.engine.tasks.runtime_base/'123'
        records={
            self.pending:{'cad':{'pid':10,'created':'111'},'directory':str(folder)},
            folder/'owned-instance.json':{'pid':10,'root':str(runtime),'started_by_suite':True,'no_user_pid_accepted':True},
            folder/'radial_cycle-control-process.json':{'pid':20,'expected_sw_pid':10},
            folder/'radial_cycle-control-exit.json':{'helper_pid':20,'expected_sw_pid':10,'helper_exit_code':1},
            folder/'radial_cycle-control.json':{'ok':False,'error':'System.Exception: PLAYBACK_CLOCK_MISMATCH {"stage":"reopen_mid"}\nstack'}
        }
        for path, record in records.items():
            core.write(path,record)
        return folder,runtime

    def test_only_confirmed_retained_read_failure_allows_exit(self):
        folder,runtime=self.retained()
        with patch.object(radial_cycle,'same_process',side_effect=[{'status':'same'},{'status':'exited'}]), patch.object(core,'control') as control:
            radial_cycle.finish_checked_read_failure(self.engine.tasks,self.work)
        control.assert_called_once_with(runtime,10,'exit',folder,timeout=60)
        self.assertFalse(self.pending.exists())

    def test_missing_or_conflicting_provenance_never_closes(self):
        folder,_=self.retained()
        for filename,change in [
            ('radial_cycle-control.json',{'error':'unrelated PLAYBACK_CLOCK_MISMATCH reopen_mid'}),
            ('radial_cycle-control.json',{'error':'System.Exception: PLAYBACK_CLOCK_MISMATCH {"stage":"export","message":"reopen_mid"}'}),
            ('radial_cycle-control-process.json',{'pid':21}),('radial_cycle-control-exit.json',{'helper_exit_code':0}),
            ('radial_cycle-control-exit.json',{'expected_sw_pid':9}),('owned-instance.json',{'pid':12}),
            ('owned-instance.json',{'root':str(self.root/'other')}),('owned-instance.json',{'started_by_suite':False}),
            ('exit-control-process.json',{'pid':9})]:
            with self.subTest(filename=filename,change=change):
                path=folder/filename
                original=core.read(path) if path.exists() else {}
                core.write(path,{**original,**change})
                with patch.object(radial_cycle,'same_process',return_value={'status':'same'}),patch.object(core,'control') as control:
                    radial_cycle.finish_checked_read_failure(self.engine.tasks,self.work)
                control.assert_not_called()
                self.assertTrue(self.pending.exists())
                if original:core.write(path,original)
                else:path.unlink()
        for status in ('unknown','pid_reused','exited'):
            with patch.object(radial_cycle,'same_process',return_value={'status':status}),patch.object(core,'control') as control:
                radial_cycle.finish_checked_read_failure(self.engine.tasks,self.work)
            control.assert_not_called()
        self.assertTrue(self.pending.exists())

    def test_active_gate_precedes_lease_and_cad(self):
        self.engine.tasks.active=True
        with self.assertRaisesRegex(StopBatch,'MANAGED_TASK_ACTIVE'):
            radial_cycle.solve(self.engine,str(self.source),{})
        self.engine.handoff_legacy.assert_not_called()

    def solve_fixture(self, *, reject=None, exit_code=0, timeout=False, mutate=False, missing_frame=False, action='radial_cycle'):
        process=Mock(pid=42)
        process.wait.return_value=exit_code
        if timeout:process.wait.side_effect=subprocess.TimeoutExpired('cad',60)
        def launch(runtime,install,folder,on_started):
            on_started(process)
            return process
        def control(runtime,pid,native_action,folder,timeout):
            self.assertEqual((pid,native_action),(42,action))
            self.assertEqual((runtime/'assembly'/self.source.name).read_bytes(),b'source')
            frames=runtime/'frames'
            frames.mkdir()
            frame=bytearray.fromhex('47494638396101000100800000000000ffffff2c00000000010001000002024401003b')
            for i in range(1 if missing_frame else 2):
                frame[13]=i
                (frames/f'{i:04d}.gif').write_bytes(frame)
            if mutate:self.source.write_bytes(b'changed')
            return {'result':{'exit':{'exit_requested':True},'rejection':reject,
                              'cycle':{'animation_frames':2,'duration_s':1,'study':'fixture'}}}
        with patch.object(radial_cycle.sw_install,'resolve',return_value={'resolved_directory':str(self.root)}), \
             patch.object(radial_cycle.mate_worker,'stage',side_effect=lambda runtime:runtime.mkdir(parents=True)), \
             patch.object(radial_cycle.mate_worker,'compile_runtime'),patch.object(radial_cycle,'observe',return_value={'pid':42,'created':'12'}), \
             patch.object(core,'launch',side_effect=launch),patch.object(core,'control',side_effect=control):
            return radial_cycle.solve(self.engine,str(self.source),{},action)

    def test_completed_motion_carries_actual_animation_and_exit(self):
        result=self.solve_fixture(exit_code=930)
        self.assertEqual(result['cleanup_status'],'exited_nonzero')
        self.assertTrue(Path(result['animation_path']).is_file())
        self.assertEqual(core.read(Path(result['directory'])/'exit.json')['exit_code'],930)
        self.assertFalse(self.pending.exists())

    def test_timeout_retains_pending_and_native_rejection_preserves_exit(self):
        with self.assertRaisesRegex(StopBatch,'PLAYBACK_EXIT_UNCONFIRMED') as error:
            self.solve_fixture(timeout=True)
        self.assertEqual(Path(error.exception.diagnostics['pending_record_path']),self.pending)
        self.assertTrue(self.pending.exists())

    def test_rejection_hash_change_and_missing_frame_are_not_motion_success(self):
        for fields,code in [
            ({'reject':'joint missing'},'RADIAL_CYCLE_UNVERIFIED'),({'reject':'joint missing','action':'scissor_cycle'},'SCISSOR_CYCLE_UNVERIFIED'),
            ({'mutate':True},'RADIAL_FINISH_UNVERIFIED'),({'mutate':True,'action':'scissor_cycle'},'SCISSOR_SOURCE_CHANGED'),
            ({'missing_frame':True},'PLAYBACK_IMAGE_INVALID')]:
            self.source.write_bytes(b'source')
            with self.subTest(fields=fields),self.assertRaises(StopBatch) as raised:self.solve_fixture(**fields)
            self.assertEqual(raised.exception.code,code)
            self.assertTrue(Path(raised.exception.diagnostics['exit_record_path']).is_file())
            self.assertFalse(self.pending.exists())

    def test_sdk_failure_shapes_are_distinct_from_completed_motion(self):
        with patch.object(server,'_formal_engine',self.engine):
            result=asyncio.run(server.mcp.call_tool('replay_motion_frame',{'delivery_package':'relative.zip'}))
            error=result.structured_content['error']
            self.assertEqual(error['code'],'PLAYBACK_PACKAGE_INVALID')
            self.assertFalse(error['diagnostics']['cad_dispatched'])
            self.assertEqual(error['assertion'],'not_applicable')
            for arguments,code in [({'scissor_lift':{'assembly_path':'lift.SLDASM'}},'SCISSOR_CYCLE_FAILED'),
                    ({'radial_slot_cycle':dict(assembly_path='m.SLDASM',pinion='p',cam='c',support='s',rods=['a','b'])},'RADIAL_CYCLE_FAILED')]:
                with patch.object(radial_cycle,'solve',side_effect=RuntimeError('injected failure')):
                    result=asyncio.run(server.mcp.call_tool('run_motion_study',arguments))
                error=result.structured_content['error']
                self.assertEqual(error['code'],code)
                self.assertIsNone(error['diagnostics']['cad_dispatched'])
                self.assertEqual(error['restoration_status'],'unknown')
                self.assertFalse(error['next_action']['automatic_retry'])
