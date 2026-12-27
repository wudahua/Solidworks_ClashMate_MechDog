"""Explicit failure-record retirement, with no native recovery or process termination."""
import os
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from sw_mcp.conversation.task_engine import TaskEngine,HERE,core
from test_conversation_tasks import FakeSession


class OrphanCloseTests(unittest.TestCase):
    def setUp(self):
        self.root=HERE.parents[1]/'runs/dialogue-fixtures'/uuid.uuid4().hex[:8];self.root.mkdir(parents=True)
        self.source=self.root/'models/case.SLDASM';self.source.parent.mkdir();self.source.write_bytes(b'fixture source')
        self.env=patch.dict(os.environ,{'LOCALAPPDATA':str(HERE.parents[1]/'runs/l')});self.env.start()
        self.first=TaskEngine(self.root,self.root/'work',HERE.parents[1]/'runs/cr',FakeSession)
        tid=self.first.prepare(str(self.source))['task_id']
        for _ in range(100):
            state=self.first.get(tid)
            if not state['busy']:break
            time.sleep(.01)
        self.tid=tid;state=self.first.tasks[tid];state.update(phase='awaiting_confirmation',plan_token='one-use')
        self.first.save(state)
        self.runtime=self.root/'old-runtime';self.folder=Path(state['directory'])/'session'
        self.ownership={'owner':{'pid':state['server_pid'],'created':'100'},'CAD':{'pid':101,'created':'101'},
            'executor':{'pid':102,'created':'102'},'runtime':str(self.runtime),'model_id':state['model_id'],
            'native_unknown':False,'in_flight':{},'committed':False}
        core.write(self.folder/'活会话归属.json',self.ownership)
        self.journal=self.runtime/'runs/executor-state.json'
        core.write(self.journal,{'status':'idle','recovery_required':False,'executor_pid':102,'solidworks_pid':101})
        self.other=TaskEngine(self.root,self.root/'work',HERE.parents[1]/'runs/cr',FakeSession)
        self.observer=patch('sw_mcp.conversation.orphan_close.same_process',return_value={'status':'exited'});self.observer.start()
        self.gate=patch('sw_mcp.conversation.startup_gate.observe',return_value={'status':'available'});self.gate.start()
    def tearDown(self):
        self.observer.stop();self.gate.stop();self.first.shutdown();self.other.shutdown();self.env.stop()

    def test_requires_explicit_unrestored_close_confirmation(self):
        with self.assertRaises(core.StopBatch) as e:self.other.finish(self.tid)
        self.assertEqual(e.exception.code,'ORPHAN_CLOSE_CONFIRMATION_REQUIRED')
        self.assertFalse(self.other.get(self.tid)['closed'])

    def test_terminal_record_stays_open_and_mcp_recovery_tools_are_available_with_real_held_lease(self):
        import motion_server
        from sw_mcp.bridge import Bridge, CadError
        from sw_mcp.conversation.formal_engine import FormalEngine
        from sw_mcp.conversation.motion_tasks import MotionTaskEngine

        previous=self.other.tasks[self.tid]
        previous.update(phase='failed',busy=False,error={'code':'CONNECTION_EVIDENCE_FAILED'})
        self.other.save(previous)
        contender,holder=Bridge(self.root),Bridge(self.root)
        self.addCleanup(holder.close)
        self.addCleanup(contender.close)
        holder._acquire_lease()
        with (patch.object(motion_server,'bridge',contender),
              patch.object(motion_server,'_task_engine',None),
              patch.object(motion_server,'_formal_engine',None)):
            restarted=FormalEngine(self.root,self.root/'work',HERE.parents[1]/'runs/cr')
            try:
                self.assertIsInstance(restarted.tasks,MotionTaskEngine)
                self.assertFalse(restarted.tasks.tasks[self.tid]['closed'])
                self.assertIsNone(contender._lease)
                def tool(name,**args):
                    return restarted.tool(name,args)['structuredContent']
                read=tool('get_mechanism_task',task_id=self.tid,full_record=True)['result']
                self.assertEqual(read['historical_recovery_access']['scope'],'read_and_proof_based_archive_only')
                self.assertTrue(read['orphan_review']['archive_eligible'])
                with self.assertRaisesRegex(core.StopBatch,'PRIOR_TASK_UNCONFIRMED'):
                    tool('prepare_mechanism_task',assembly_path=str(self.source))
                with self.assertRaisesRegex(core.StopBatch,'PRIOR_TASK_UNCONFIRMED'):
                    tool('get_environment')
                self.assertFalse(tool('finish_mechanism_task',task_id=self.tid)['ok'])
                with patch('sw_mcp.conversation.orphan_close.same_process',
                           side_effect=lambda identity:{'status':'same' if identity['pid']==101 else 'exited'}):
                    refused=tool('finish_mechanism_task',task_id=self.tid,close_unrestored=True)
                    self.assertEqual(refused['error']['code'],'ORPHAN_RESOURCE_NOT_CONFIRMED_EXITED')
                self.assertFalse(restarted.tasks.tasks[self.tid]['closed'])
                archived=tool('finish_mechanism_task',task_id=self.tid,close_unrestored=True)['result']
                self.assertTrue(archived['closed'])
                self.assertEqual(archived['result']['restoration_status'],'not_verified')
                self.assertEqual(archived['result']['CAD_calls'],0)
                self.assertTrue((Path(previous['directory'])/'关闭前原任务状态.json').is_file())
                with self.assertRaises(CadError) as held:
                    tool('prepare_mechanism_task',assembly_path=str(self.source))
                self.assertEqual(held.exception.code,'MCP_OWNER_ALREADY_RUNNING')
                self.assertIsNotNone(holder._lease)
            finally:
                restarted.shutdown()

    def test_safe_exit_closes_failed_record_without_claiming_restore(self):
        with patch.object(FakeSession,'restore') as restore:
            value=self.other.finish(self.tid,True)
            restore.assert_not_called()
        self.assertTrue(value['closed'])
        state=self.other.get(self.tid)
        self.assertEqual(state['phase'],'closed_unverified');self.assertTrue(state['plan_token_revoked'])
        self.assertIsNone(state['finish']['restoration']);self.assertFalse(state['finish']['previous_task_passed'])
        self.assertIsNone(state['finish']['native_exit']['exit_code']);self.assertFalse(self.other.prior_unfinished)
        self.assertTrue((Path(state['directory'])/'关闭前原任务状态.json').is_file())
        self.assertTrue(self.other.finish(self.tid)['closed'])
        fresh=self.other.prepare(str(self.source))['task_id'];self.assertNotEqual(fresh,self.tid)

    def test_live_or_unknown_resource_remains_blocked(self):
        for status in ['same','unknown']:
            with patch('sw_mcp.conversation.orphan_close.same_process',return_value={'status':status}):
                with self.assertRaises(core.StopBatch) as e:self.other.finish(self.tid,True)
            self.assertEqual(e.exception.code,'ORPHAN_RESOURCE_NOT_CONFIRMED_EXITED')
        self.assertFalse(self.other.get(self.tid)['closed'])

    def test_unexecuted_alignment_choice_can_retire_only_after_original_resources_exit(self):
        self.other.tasks[self.tid]['phase']='alignment_choice_required'
        with patch.object(FakeSession,'restore') as restore:
            result=self.other.finish(self.tid,True);restore.assert_not_called()
        self.assertTrue(result['closed']);self.assertFalse(result['result']['previous_task_passed'])

    def test_unexecuted_stationary_scope_review_can_retire_without_restore_claim(self):
        self.other.tasks[self.tid]['phase']='scope_review_required'
        result=self.other.finish(self.tid,True)
        self.assertTrue(result['closed']);self.assertFalse(result['result']['previous_task_passed'])
        self.assertIsNone(result['result']['restoration'])

    def test_stale_pending_and_executed_work_can_only_retire_after_all_resources_end(self):
        self.ownership.update(in_flight={'operation':'inspect_model'},native_unknown=True,committed=True)
        core.write(self.folder/'活会话归属.json',self.ownership)
        self.other.tasks[self.tid].update(execution_consumed=True,phase='failed',error={'code':'CAD_TIMEOUT'})
        self.other.save(self.other.tasks[self.tid])
        core.write(self.journal,{'status':'active','recovery_required':True,'executor_pid':102,'solidworks_pid':101})
        journal_hash=core.digest(self.journal)
        with patch.object(FakeSession,'restore') as restore,patch.object(FakeSession,'close') as close:
            result=self.other.finish(self.tid,True)
            restore.assert_not_called();close.assert_not_called()
        self.assertTrue(result['closed']);self.assertEqual(core.digest(self.journal),journal_hash)
        state=self.other.get(self.tid);self.assertEqual(state['phase'],'closed_unverified')
        self.assertEqual(state['original_failure']['code'],'CAD_TIMEOUT')
        self.assertFalse(state['finish']['previous_task_passed']);self.assertIsNone(state['finish']['restoration'])
        self.assertTrue(state['execution_consumed']);self.assertTrue(state['plan_token_revoked'])
        self.assertNotEqual(self.other.prepare(str(self.source))['task_id'],self.tid)

    def test_source_change_does_not_erase_resource_close_or_claim_pass(self):
        self.source.write_bytes(b'changed')
        result=self.other.finish(self.tid,True)
        self.assertTrue(result['closed']);state=self.other.get(self.tid)
        self.assertEqual(state['phase'],'closed_source_changed');self.assertEqual(state['error']['code'],'SOURCE_CHANGED')
        self.assertFalse(state['finish']['source_files_unchanged']);self.assertFalse(state['finish']['next_round_allowed'])
        self.assertFalse(self.other.prior_unfinished)

    def test_historical_unknown_journal_can_retire_but_wrong_binding_cannot(self):
        core.write(self.journal,{'status':'unknown','recovery_required':True,'executor_pid':999,'solidworks_pid':101})
        with self.assertRaises(core.StopBatch):self.other.finish(self.tid,True)
        self.assertFalse(self.other.get(self.tid)['closed'])
        core.write(self.journal,{'status':'unknown','recovery_required':True,'executor_pid':102,'solidworks_pid':101})
        self.assertTrue(self.other.finish(self.tid,True)['closed'])

    def test_each_live_or_unknown_resource_blocks_even_when_CAD_exited(self):
        for role,pid in [('owner',self.ownership['owner']['pid']),('CAD',101),('executor',102)]:
            for status in ('same','unknown'):
                with self.subTest(role=role,status=status),patch('sw_mcp.conversation.orphan_close.same_process',
                        side_effect=lambda identity,pid=pid,status=status:{'status':status if identity['pid']==pid else 'exited'}):
                    with self.assertRaises(core.StopBatch) as error:self.other.finish(self.tid,True)
                    self.assertEqual(error.exception.code,'ORPHAN_RESOURCE_NOT_CONFIRMED_EXITED')
                    self.assertFalse(self.other.tasks[self.tid]['closed'])

    def test_owner_model_and_creation_identity_must_be_bound(self):
        for field,value in [('owner',{'pid':-1,'created':'100'}),('model_id','foreign'),('CAD',{'pid':101,'created':True})]:
            with self.subTest(field=field):
                bad={**self.ownership,field:value};core.write(self.folder/'活会话归属.json',bad)
                with self.assertRaises(core.StopBatch):self.other.finish(self.tid,True)
                self.assertFalse(self.other.tasks[self.tid]['closed'])

    def test_missing_or_malformed_proof_get_returns_actionable_read_only_review(self):
        (self.folder/'活会话归属.json').write_text('{bad',encoding='utf8')
        state=self.other.get(self.tid)
        self.assertFalse(state['orphan_review']['archive_eligible'])
        self.assertTrue(state['next_action']['arguments']['collect_evidence'])
        self.assertEqual(state['orphan_review']['CAD_calls'],0)
        with self.assertRaises(core.StopBatch):self.other.finish(self.tid,True)

    def test_historical_error_is_labeled_without_mutating_snapshot(self):
        task=self.other.tasks[self.tid]
        task.update(phase='failed',native_stage='restored',error={'code':'CAD_TIMEOUT','native_unknown':True,
            'next_action':{'tool':'get_recovery_state'}})
        self.other.save(task);before=core.digest(Path(task['directory'])/'任务状态.json')
        state=self.other.get(self.tid)
        self.assertEqual(state['error']['code'],'CAD_TIMEOUT')
        self.assertFalse(state['error_context']['current_get_request_failed'])
        self.assertEqual(state['historical_errors'][0]['error']['code'],'CAD_TIMEOUT')
        self.assertEqual(state['next_action']['tool'],'finish_mechanism_task')
        self.assertFalse(state['next_action']['arguments']['keep_result'])
        self.assertEqual(core.digest(Path(task['directory'])/'任务状态.json'),before)
        self.assertFalse(self.other.tasks[self.tid]['closed'])

    def test_restored_stage_alone_is_not_completed_close_proof(self):
        self.other.tasks[self.tid].update(native_stage='restored')
        self.assertTrue(self.other.finish(self.tid,True)['closed'])
        state=self.other.get(self.tid)
        self.assertIsNone(state['finish']['restoration']);self.assertFalse(state['finish']['session']['import_checkpoint_restored'])

    def test_prior_task_refusal_names_blocker_and_archive_route(self):
        from sw_mcp.task_errors import task_failure
        with self.assertRaises(core.StopBatch) as error:self.other.prepare(str(self.source))
        proof=error.exception.diagnostics
        self.assertEqual(proof['blocking_tasks'][0]['task_id'],self.tid)
        failure=task_failure(error.exception.code,str(error.exception),proof)
        self.assertEqual(failure['next_action']['arguments']['task_id'],self.tid)
        self.assertEqual(failure['next_action']['recovery_state_query']['tool'],'get_mechanism_task')
        self.assertFalse(failure['next_action']['archive_confirmation']['arguments']['keep_result'])

    def test_evidence_includes_only_bound_external_runtime_journal(self):
        from sw_mcp.conversation.evidence_bundle import collect
        import zipfile,json
        result=collect(self.other.work,self.tid)
        label='tasks/task-'+self.tid+'/external-runtime/旧执行器日志.json'
        with zipfile.ZipFile(result['zip_path']) as z:
            self.assertEqual(z.read(label),self.journal.read_bytes())
            manifest=json.loads(z.read('证据文件校验.json'))
            self.assertTrue(manifest['bound_runtime_journal_captures'][0]['binding_verified'])
            self.assertIn('tasks/task-'+self.tid+'/采集时资源核对.json',z.namelist())
        core.write(self.journal,{'status':'idle','executor_pid':999,'solidworks_pid':101})
        result=collect(self.other.work,self.tid)
        with zipfile.ZipFile(result['zip_path']) as z:self.assertNotIn(label,z.namelist())

    def test_stale_busy_snapshot_does_not_leave_closed_record_busy(self):
        self.other.tasks[self.tid].update(busy=True,phase='running',execution_consumed=True)
        self.other.save(self.other.tasks[self.tid])
        self.assertTrue(self.other.finish(self.tid,True)['closed'])
        self.assertFalse(self.other.tasks[self.tid]['busy'])

    def test_clean_never_started_native_case_requires_dead_owner_and_clean_history(self):
        t=self.other.tasks[self.tid];t['model_id']=None;self.other.save(t)
        self.ownership.update(model_id=None,CAD=None,executor=None)
        core.write(self.folder/'活会话归属.json',self.ownership)
        self.assertTrue(self.other.finish(self.tid,True)['closed'])
        self.assertFalse(self.other.get(self.tid)['finish']['native_exit']['native_started'])

    def test_no_native_record_does_not_bypass_unbound_executor_gate(self):
        t=self.other.tasks[self.tid];t['model_id']=None;self.other.save(t)
        self.ownership.update(model_id=None,CAD=None,executor=None)
        core.write(self.folder/'活会话归属.json',self.ownership)
        with patch('sw_mcp.conversation.startup_gate.observe',return_value={'status':'occupied'}):
            with self.assertRaises(core.StopBatch) as error:self.other.finish(self.tid,True)
        self.assertEqual(error.exception.code,'ORPHAN_EXECUTOR_GATE_NOT_IDLE');self.assertFalse(t['closed'])

    def test_unknown_bootstrap_missing_native_identity_stays_blocked(self):
        t=self.other.tasks[self.tid];t['model_id']=None;self.other.save(t)
        self.ownership.update(model_id=None,CAD=None,executor=None,native_unknown=True,in_flight={'operation':'boot'})
        core.write(self.folder/'活会话归属.json',self.ownership)
        with self.assertRaises(core.StopBatch) as error:self.other.finish(self.tid,True)
        self.assertEqual(error.exception.code,'ORPHAN_RESOURCE_IDENTITY_MISSING')
        self.assertFalse(t['closed'])

    def test_pid_reuse_does_not_unlock_foreign_executor(self):
        with patch('sw_mcp.conversation.orphan_close.same_process',return_value={'status':'pid_reused'}),patch('sw_mcp.conversation.startup_gate.observe',return_value={'status':'occupied'}):
            value=self.other.finish(self.tid,True)
        self.assertTrue(value['closed'])
        proof=core.read(Path(self.other.tasks[self.tid]['directory'])/'异常收尾核对.json')
        self.assertFalse(proof['processes_terminated']);self.assertFalse(proof['restoration_verified'])
        self.assertEqual(proof['executor_gate']['status'],'occupied')

    def partial_start(self):
        t=self.other.tasks[self.tid];t['model_id']=None;self.other.save(t)
        self.ownership.update(model_id=None,executor=None,in_flight=None,pending_native_response={})
        core.write(self.folder/'活会话归属.json',self.ownership)
        self.journal.unlink()
        core.write(self.folder/'CAD会话状态.json',{'status':'starting','owned_pid':101,'runtime':str(self.runtime),
            'model_id':None,'checkpoint_id':None,'committed':False})
        return t

    def test_partial_preimport_start_closes_only_with_bound_producer_record_and_idle_gate(self):
        self.partial_start()
        before=core.digest(self.folder/'活会话归属.json')
        result=self.other.finish(self.tid,True)
        self.assertTrue(result['closed']);self.assertFalse(result['result']['previous_task_passed'])
        self.assertIsNone(result['result']['restoration'])
        self.assertEqual(before,core.digest(self.folder/'活会话归属.json'))
        self.assertFalse(self.other.prior_unfinished)

    def test_partial_start_nulls_alone_do_not_prove_archive_eligibility(self):
        t=self.partial_start();(self.folder/'CAD会话状态.json').unlink()
        with self.assertRaises(core.StopBatch) as error:self.other.finish(self.tid,True)
        self.assertEqual(error.exception.code,'ORPHAN_RESOURCE_IDENTITY_MISSING');self.assertFalse(t['closed'])

    def test_partial_start_contradictory_import_or_live_known_identity_blocks(self):
        t=self.partial_start();core.write(self.folder/'导入.json',{'model_id':'old-model'})
        with self.assertRaises(core.StopBatch):self.other.finish(self.tid,True)
        self.assertFalse(t['closed'])
        (self.folder/'导入.json').unlink()
        with patch('sw_mcp.conversation.orphan_close.same_process',return_value={'status':'same'}):
            with self.assertRaises(core.StopBatch) as error:self.other.finish(self.tid,True)
        self.assertEqual(error.exception.code,'ORPHAN_RESOURCE_NOT_CONFIRMED_EXITED')

    def test_partial_unbound_executor_still_requires_gate_no_archive_or_CAD_call(self):
        self.partial_start()
        with patch('sw_mcp.conversation.startup_gate.observe',return_value={'status':'occupied'}):
            state=self.other.get(self.tid)
            self.assertFalse(state['orphan_review']['archive_eligible'])
            self.assertEqual(state['next_action']['tool'],'finish_mechanism_task')
            self.assertTrue(state['next_action']['requires_explicit_confirmation'])
            with self.assertRaises(core.StopBatch) as error:self.other.finish(self.tid,True)
        self.assertEqual(error.exception.code,'ORPHAN_EXECUTOR_GATE_NOT_IDLE')

    def test_formal_finish_archives_partial_history_after_verified_own_idle_EOF(self):
        import subprocess,sys
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from sw_mcp.bridge import Bridge
        from sw_mcp.validation import packed
        from sw_mcp.conversation.formal_engine import FormalEngine
        self.partial_start()
        current=self.root/'current-install';current.mkdir()
        bridge=Bridge(current)
        child=subprocess.Popen([sys.executable,'-c','import sys;sys.stdin.buffer.read()'],stdin=subprocess.PIPE,stdout=subprocess.PIPE)
        self.addCleanup(child.stdout.close)
        def clean_child():
            if not child.stdin.closed:child.stdin.close()
            child.wait(timeout=10)
        self.addCleanup(clean_child);self.addCleanup(bridge.close)
        bridge._process=child;bridge._startup.set_result({'protocol_version':1,'ready':True,'process_id':999})
        bridge._ever_dispatched=True;bridge._acquire_lease()
        bridge._journal({'status':'idle','owner_id':bridge._owner_id,'executor_pid':child.pid,'solidworks_pid':999})
        async def call(name,args):
            self.assertEqual(name,'finish_mechanism_task')
            return packed({'ok':True,'result':self.other.finish(args['task_id'],args['close_unrestored'])})
        engine=FormalEngine.__new__(FormalEngine);engine.tasks=self.other;engine.managed_upgrade_guard=False
        engine.product=SimpleNamespace(ROOT=current,bridge=bridge,jobs=SimpleNamespace(_jobs={},bridge=bridge),
            artifacts=object(),mcp=SimpleNamespace(call_tool=AsyncMock(side_effect=call)))
        self.addCleanup(lambda:engine.product.bridge.close())
        with patch('sw_mcp.conversation.startup_gate.observe',side_effect=lambda:{'status':'occupied' if child.poll() is None else 'available'}):
            value=engine.tool('finish_mechanism_task',{'task_id':self.tid,'close_unrestored':True,'keep_result':False})['structuredContent']
        self.assertTrue(value['result']['closed']);self.assertFalse(self.other.prior_unfinished)
        self.assertEqual(child.poll(),0);self.assertFalse(value['legacy_session_handoff']['CAD_exit_requested'])
        self.assertFalse(value['legacy_session_handoff']['force_kill'])

    def test_dead_cad_legacy_recovery_eof_retire_and_guidance(self):
        import asyncio,subprocess,sys,json
        from types import SimpleNamespace
        from sw_mcp.bridge import Bridge,CadError
        from sw_mcp.conversation.formal_engine import FormalEngine
        import motion_server

        install=self.root/'dead-cad-install';install.mkdir()
        # Register a model + checkpoint on disk for get_recovery_state discovery
        mid='user_'+'a'*32;cid='b'*32
        cp_dir=install/'experiments/user_assemblies'/('a'*32)/'checkpoints'/cid
        cp_dir.mkdir(parents=True)
        (cp_dir/'checkpoint.json').write_text(json.dumps({'model_id':mid,'checkpoint_id':cid}),encoding='utf-8')

        bridge=Bridge(install)
        child=subprocess.Popen([sys.executable,'-c','import sys;sys.stdin.buffer.read()'],stdin=subprocess.PIPE,stdout=subprocess.PIPE)
        self.addCleanup(lambda: child.stdout.close() if child.stdout and not child.stdout.closed else None)
        def clean_child():
            if child.stdin and not child.stdin.closed:child.stdin.close()
            try:child.wait(timeout=5)
            except Exception:pass
        self.addCleanup(clean_child);self.addCleanup(bridge.close)
        bridge._process=child
        bridge._startup.set_result({'protocol_version':1,'ready':True,'process_id':19260})
        bridge._ever_dispatched=True;bridge._acquire_lease()
        bridge._journal({'status':'unknown','recovery_required':True,'owner_id':bridge._owner_id,
            'executor_pid':child.pid,'solidworks_pid':19260,'model_id':mid,'operation':'list_motion_studies',
            'request_id':'1'*32,'dispatch_state':'unconfirmed'})
        journal_hash=core.digest(bridge._journal_path)

        # F-1c: get_recovery_state returns explicit next_action and checkpoint without COM (and --solidworks-pid when unique)
        with patch.object(motion_server,'bridge',bridge),patch.object(motion_server,'ROOT',install),patch.object(bridge,'_pid_alive',return_value=False),patch('sw_mcp.conversation.process_identity.list_running_solidworks_pids',return_value=[19260,17616]):
            rec=asyncio.run(motion_server.get_recovery_state()).structured_content
        self.assertEqual(rec['registered_checkpoints'],[cid])
        self.assertIs(rec['previous_solidworks_alive'],False)
        self.assertEqual(rec['replacement_solidworks_candidates'],[17616])
        self.assertEqual(rec['next_action']['tool'],'restore_model_checkpoint')
        self.assertTrue(rec['next_action']['allow_replacement_session'])
        self.assertEqual(rec['next_action']['available_checkpoint_ids'],[cid])
        self.assertEqual(rec['next_action']['optional_lease_release_tool'],'finish_motion_session')
        self.assertIn('--solidworks-pid 17616',rec['next_action']['cli_fallback'])
        self.assertIn('--solidworks-pid 17616',rec['next_action']['instruction'])

        # Ambiguous/zero running SolidWorks uses placeholder instead of guessing PID
        with patch.object(motion_server,'bridge',bridge),patch.object(motion_server,'ROOT',install),patch.object(bridge,'_pid_alive',return_value=False),patch('sw_mcp.conversation.process_identity.list_running_solidworks_pids',return_value=[]):
            rec_empty=asyncio.run(motion_server.get_recovery_state()).structured_content
        self.assertIn('--solidworks-pid <当前健康SLDWORKS_PID>',rec_empty['next_action']['cli_fallback'])

        # F-1b: finish_legacy refuses when SolidWorks is still alive
        engine=FormalEngine.__new__(FormalEngine);engine.tasks=self.other;engine.managed_upgrade_guard=False
        engine.product=SimpleNamespace(ROOT=install,bridge=bridge,jobs=SimpleNamespace(_jobs={},bridge=bridge))
        with patch.object(bridge,'_pid_alive',return_value=True):
            with self.assertRaises(core.StopBatch) as err:
                engine.finish_legacy()
            self.assertEqual(err.exception.code,'NATIVE_STATE_UNKNOWN')
        self.assertEqual(child.poll(),None)

        # F-1b: finish_legacy allows pure-EOF release when SolidWorks PID is dead, WITHOUT altering unknown journal
        with patch.object(bridge,'_pid_alive',return_value=False),patch('sw_mcp.conversation.process_identity.list_running_solidworks_pids',return_value=[17616]):
            rel=engine.finish_legacy()
        self.assertEqual(child.poll(),0)
        self.assertTrue(rel['executor_released_only_not_restored'])
        self.assertTrue(rel['recovery_required'])
        self.assertFalse(rel['journal_modified'])
        self.assertFalse(rel['next_round_allowed'])
        self.assertFalse(rel['force_kill'])
        self.assertEqual(rel['restoration_status'],'unknown')
        self.assertEqual(core.digest(bridge._journal_path),journal_hash)
        self.assertEqual(rel['next_action']['tool'],'restore_model_checkpoint')
        self.assertIn('--solidworks-pid 17616',rel['next_action']['cli_fallback'])

        # A: OwnerClient.connect refreshes an idle owner when SW_MCP_PROCESS_ID changes, and keeps busy owner
        from sw_mcp.conversation.owner_transport import OwnerClient,fingerprint
        ow_work=install/'ow_work';ow_work.mkdir(parents=True,exist_ok=True)
        oc=OwnerClient.__new__(OwnerClient)
        oc.project=install;oc.work=ow_work;oc.runtime=install/'rt';oc.timeout=2;oc.info=None
        old_info={'generation':'a'*32,'secret':'s'*64,'project':str(install),'runtime':str(install/'rt'),
                  'source_fingerprint':fingerprint(),'environment':{},'identity':{'pid':9999,'created':'1'}}
        core.write(ow_work/'owner.json',old_info)
        with patch.dict(os.environ,{'SW_MCP_PROCESS_ID':'auto'},clear=False), \
             patch('sw_mcp.conversation.owner_transport.same_process',return_value={'status':'same'}), \
             patch.object(oc,'_verify_context'), \
             patch.object(oc,'_call_bound',side_effect=core.StopBatch('TASK_SESSION_ACTIVE','busy')):
            kept=oc.connect()
        self.assertEqual(kept['generation'],'a'*32)
        calls=[]
        def fake_bound(info,method,args,kwargs):
            calls.append(method)
            return {'stopped_when_idle':True}
        status_seq=[{'status':'same'},{'status':'exited'}]
        with patch.dict(os.environ,{'SW_MCP_PROCESS_ID':'auto'},clear=False), \
             patch('sw_mcp.conversation.owner_transport.same_process',side_effect=lambda _:status_seq.pop(0) if status_seq else {'status':'exited'}), \
             patch.object(oc,'_verify_context'), \
             patch.object(oc,'_call_bound',side_effect=fake_bound), \
             patch('sw_mcp.conversation.host_scheduler.register_host'), \
             patch('sw_mcp.conversation.owner_transport.start_host',return_value={'ok':True}):
            oc.info=None
            with self.assertRaises(core.StopBatch) as start_err:
                oc.connect()
        self.assertEqual(start_err.exception.code,'TASK_OWNER_START_UNCONFIRMED')
        self.assertEqual(calls,['shutdown_idle'])
        launched=list((ow_work/'ipc').glob('*/launch.json'))
        self.assertEqual(len(launched),1)
        self.assertEqual(core.read(launched[0])['environment'].get('SW_MCP_PROCESS_ID'),'auto')

        # F-1a: Bridge._retire_dead_cad_executor_for_replacement EOF-retires dead-CAD child and spawns replacement
        b2=Bridge(install);self.addCleanup(b2.close)
        c2=subprocess.Popen([sys.executable,'-c','import sys;sys.stdin.buffer.read()'],stdin=subprocess.PIPE,stdout=subprocess.PIPE)
        self.addCleanup(lambda: c2.stdout.close() if c2.stdout and not c2.stdout.closed else None)
        self.addCleanup(lambda: (c2.stdin.close() if c2.stdin and not c2.stdin.closed else None, c2.wait(timeout=5) if c2.poll() is None else None))
        b2._process=c2;b2._startup.set_result({'protocol_version':1,'ready':True,'process_id':19260})
        b2._journal({'status':'unknown','recovery_required':True,'owner_id':b2._owner_id,
            'executor_pid':c2.pid,'solidworks_pid':19260,'model_id':mid,'operation':'list_motion_studies',
            'request_id':'2'*32,'dispatch_state':'unconfirmed'})
        before_hash=core.digest(b2._journal_path)
        def fake_start():
            b2._startup.set_result({'protocol_version':1,'ready':True,'process_id':33772})
            raise CadError('SYNTHETIC_STOP_AFTER_START','ok','unknown')
        with patch.object(b2,'_pid_alive',side_effect=lambda p: False if p==19260 else False),patch.object(b2,'_start',side_effect=fake_start) as mocked_start:
            with self.assertRaises(CadError) as stop_err:
                b2.request('restore_model_checkpoint',model_id=mid,checkpoint_id=cid,allow_replacement_session=True)
        self.assertEqual(stop_err.exception.code,'SYNTHETIC_STOP_AFTER_START')
        self.assertEqual(c2.poll(),0)
        self.assertIsNone(b2._process)
        mocked_start.assert_called_once()
        self.assertEqual(core.digest(b2._journal_path),before_hash)


if __name__=='__main__':unittest.main(verbosity=2)
