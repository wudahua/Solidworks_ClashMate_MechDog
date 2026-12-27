"""One owner for the existing public tools and managed dialogue sessions."""
import asyncio
import sys
from sw_mcp.bridge import CadError
from .task_engine import core,release_executor
from .motion_tasks import MotionTaskEngine,validate_prepare_arguments


class _ManagedRecoveryBridge:
    """Keep SDK validation, but wait on the session's one original request."""
    def __init__(self,session):self.session=session
    def __getattr__(self,name):return getattr(self.session.bridge,name)
    def request(self,operation,**arguments):
        if operation=='restore_model_checkpoint':return self.session.call(operation,**arguments)
        return self.session.bridge.request(operation,**arguments)


class FormalEngine:
    def __init__(self,project,work,runtime):
        import motion_server as product
        self.product=product
        from .owner_transport import fingerprint
        self.source_fingerprint=fingerprint()
        self.tasks=MotionTaskEngine(project,work,runtime)
        self.tasks.continuation_gate=self.continuation_gate
        product._task_engine=self.tasks
        product._formal_engine=self
        self.server_instance_id=self.tasks.server_instance_id
        self.managed_upgrade_guard=False
        self.historical_lease_issue=None
        if self.tasks.prior_unfinished:
            try:
                product.bridge._acquire_lease()
            except CadError as error:
                if error.code not in {'MCP_OWNER_ALREADY_RUNNING','MCP_LEASE_UNAVAILABLE'}:
                    raise
                self.historical_lease_issue={'code':error.code,'message':str(error),'diagnostics':error.diagnostics}
            else:
                self.managed_upgrade_guard=True

    def continuation_gate(self):
        # Invoked only after sequence parameters and saved input bindings pass.
        # Reacquire the same installation lease as ordinary prepare, before a
        # new child task/native instance is created through plan(continue).
        self.handoff_legacy()
        self.product.bridge._acquire_lease()
        self.managed_upgrade_guard=True

    @property
    def active(self):
        if self.managed_upgrade_guard and not self.tasks.active and not self.tasks.prior_unfinished:
            from .delivery_playback import require_previous_exit
            try:
                require_previous_exit(self.tasks.work)
            except core.StopBatch as error:
                if error.code != 'PLAYBACK_EXIT_UNCONFIRMED':
                    raise
                return 'delivery_playback_pending'
            self.product.bridge.close()
            self.managed_upgrade_guard=False
        busy=any(j['status'] in {'queued','running'} for j in self.product.jobs._jobs.values())
        process=self.product.bridge._process
        return self.tasks.active or ('legacy_session' if busy or (process and process.poll() is None) else None)

    @property
    def prior_unfinished(self):return self.tasks.prior_unfinished

    def tool(self,name,arguments):
        managed={'prepare_mechanism_task','get_mechanism_task','plan_mechanism_task','execute_mechanism_task','finish_mechanism_task'}
        offline={'get_job','get_motion_summary','get_run_artifacts','read_run_poses','export_motion_curve'}
        from .owner_transport import fingerprint
        managed_recovery=name=='restore_model_checkpoint' and bool(self.tasks.active)
        if name not in offline|{'get_mechanism_task','finish_mechanism_task','finish_motion_session','get_recovery_state'} and not managed_recovery and fingerprint()!=self.source_fingerprint:
            raise core.StopBatch('HOST_SOURCE_CHANGED','源码已变化；先读取和收尾原任务，空闲后重连接入新宿主，不在旧任务中混用新源码。')
        if name=='prepare_mechanism_task':
            # Input errors are independent of service occupancy. Keep source
            # identity admission above, and every lease/native gate below.
            validate_prepare_arguments(arguments)
            from .delivery_playback import require_previous_exit
            require_previous_exit(self.tasks.work)
            if self.tasks.prior_unfinished:
                raise core.StopBatch('PRIOR_TASK_UNCONFIRMED','先查询并核对上次任务的收尾证据。',self.tasks.prior_task_diagnostics())
        recovery_session=self.tasks.sessions.get(self.tasks.active) if self.tasks.active and name in {'get_recovery_state','restore_model_checkpoint'} else None
        material_session=None
        if self.tasks.active and name=='inspect_model' and arguments.get('detail_level','summary') in {'materials','material_names','mass_properties','summary'}:
            self.tasks._require_session(self.tasks.active)
            session=self.tasks.sessions[self.tasks.active]
            if (not session.bridge or not session.model or arguments.get('model_id')!=session.model
                    or arguments.get('wait_for_completion',True) is not True):
                raise core.StopBatch('MANAGED_TASK_ACTIVE','当前仅可同步盘点受管任务同一副本，请用该任务返回的model_id。')
            material_session=session
        if self.tasks.prior_unfinished and name in {'get_recovery_state','restore_model_checkpoint'}:
            raise core.StopBatch('ORPHAN_NATIVE_SESSION_UNAVAILABLE','原活会话丢失；get_mechanism_task读取旧归属记录，不能用主安装日志冒充该任务状态。',
                {'tasks':self.tasks.get(),'native_calls':False})
        recovery_only = getattr(self,'historical_lease_issue',None) if self.tasks.prior_unfinished else None
        if recovery_only and name not in offline|{'get_mechanism_task','finish_mechanism_task'}:
            raise core.StopBatch('PRIOR_TASK_UNCONFIRMED','宿主只能读取旧任务和按证据归档，CAD 工作仍被阻断。',
                {**self.tasks.prior_task_diagnostics(),'installation_lease':recovery_only})
        binding=self.artifact_binding(arguments) if name in offline|{'replay_motion_frame'} else None
        handoff=self.handoff_legacy() if name=='prepare_mechanism_task' else None
        if not recovery_only and name=='finish_mechanism_task' and arguments.get('close_unrestored') is True and not arguments.get('keep_result'):
            task=self.tasks.tasks.get(arguments.get('task_id'),{})
            if task and not task.get('closed') and task.get('server_instance_id')!=self.tasks.server_instance_id:
                from .orphan_close import review
                proof=review(task)
                if proof.get('owned_idle_executor_handoff_may_allow_retirement'):
                    handoff=self.handoff_legacy(retire_history=True)
        if name=='prepare_mechanism_task':
            # Reuse the upgrade/install lease while a managed CAD task owns its native copy.
            self.product.bridge._acquire_lease();self.managed_upgrade_guard=True
        inspection_page=name=='inspect_model' and arguments.get('detail_level')=='page'
        if name not in managed|offline and not (name=='replay_motion_frame' and binding) and not recovery_session and not material_session and not inspection_page and self.tasks.active:
            raise core.StopBatch('MANAGED_TASK_ACTIVE','已有受管任务；使用get_mechanism_task读取，不向另一实例派发。',{'task_id':self.tasks.active})
        original_artifacts=self.product.artifacts;original_bridge=self.product.bridge
        bridge_override=False
        try:
            if material_session:
                self.product.bridge=material_session.bridge;bridge_override=True
            if recovery_session:
                if not recovery_session.bridge:raise core.StopBatch('MANAGED_RUNTIME_NOT_READY','任务没有可用的原生连接；读取该任务收尾记录，不改查主安装日志。',
                    {'task_id':self.tasks.active,'phase':self.tasks.tasks.get(self.tasks.active,{}).get('phase'),
                     'next_tool':'get_mechanism_task','arguments':{'task_id':self.tasks.active},'native_calls':False})
                if name=='restore_model_checkpoint':
                    if self.tasks.tasks[self.tasks.active].get('busy'):raise core.StopBatch('TASK_BUSY')
                    recovery_session.admit_owned_recovery(arguments.get('model_id'),arguments.get('checkpoint_id'),arguments.get('allow_replacement_session',False))
                self.product.bridge=(_ManagedRecoveryBridge(recovery_session) if name=='restore_model_checkpoint' else recovery_session.bridge);bridge_override=True
            if binding:
                from sw_mcp.artifacts import Artifacts
                runtime,task,session=binding
                self.product.artifacts=Artifacts(runtime)
                if name=='replay_motion_frame' and not arguments.get('saved_image_only',False):
                    if not session or task.get('closed') or task.get('busy') or arguments.get('wait_for_completion',True) is not True or arguments.get('use_input_snapshot'):
                        raise core.StopBatch('MANAGED_REPLAY_REQUIRES_LIVE_IDLE_TASK','受管任务原生回放须为本次未关闭空闲任务，使用同步回放；已关闭任务只能读已有截图。')
                    session.require_live_idle();self.product.bridge=session.bridge;bridge_override=True
            result=asyncio.run(self.product.mcp.call_tool(name,arguments))
            if recovery_only and name=='get_mechanism_task' and not result.is_error:
                from sw_mcp.validation import packed
                payload=result.structured_content
                result=packed({**payload,'result':{**payload['result'],'historical_recovery_access':{
                    'scope':'read_and_proof_based_archive_only','installation_lease_code':recovery_only['code'],'CAD_dispatched':False}}})
            if handoff:
                from sw_mcp.validation import packed
                result=packed({**result.structured_content,'legacy_session_handoff':handoff},result.is_error)
            if recovery_session and name=='restore_model_checkpoint' and (result.structured_content or {}).get('ok') is True:
                recovery_session.accept_owned_recovery(result.structured_content['result'])
                self.tasks.mark_recovered(self.tasks.active,result.structured_content['result'])
        finally:
            self.product.artifacts=original_artifacts
            # Restore only temporary managed-session bindings. finish_legacy
            # intentionally replaces the default bridge after verified EOF.
            if bridge_override:self.product.bridge=original_bridge
        _=self.active  # Release only after every managed task has closed, never on MCP EOF.
        # The owner records outcomes independently of the short-lived MCP frontend.
        try:
            import time,uuid
            core.write(self.tasks.work/'mcp-calls'/(uuid.uuid4().hex+'.json'),{'tool':name,'arguments':arguments,
                'structured_result':result.structured_content,'at':time.time(),
                'scope':'owner_tool_handler_result_not_complete_JSONRPC_wire'})
        except (OSError,ValueError,TypeError) as error:
            print('Diagnostic recording failed: '+type(error).__name__,file=sys.stderr,flush=True)
        return result.model_dump(mode='json',by_alias=True)

    def handoff_legacy(self,retire_history=False):
        """Retire only this owner's provably idle retained executor, before task creation.

        The owner serializes tool handlers; the Bridge lock additionally excludes
        a retained background job. A completed journal alone proves no process
        ownership. No historic journal is deleted or rewritten by this handoff.
        """
        if self.tasks.active or (self.tasks.prior_unfinished and not retire_history):return None
        bridge=self.product.bridge
        busy=[j['job_id'] for j in self.product.jobs._jobs.values() if j['status'] in {'queued','running'}]
        state=bridge.recovery_state();facts=bridge.session_admission(state)
        facts.update(running_job_ids=busy,request_status=state.get('status'),recovery_required=state.get('recovery_required'),
                     journal_derived_fields_consistent=state.get('journal_derived_fields_consistent',True),
                     journal_lease_retained=bridge._lease is not None)
        if busy:
            raise core.StopBatch('LEGACY_SESSION_REQUIRES_FINISH','旧工具任务仍在执行；先读取原job_id等待结果，不关闭执行器或创建新任务。',facts)
        if state.get('status')!='idle' or state.get('recovery_required') or facts['journal_derived_fields_consistent'] is not True or facts['pending_requests'] or facts['quarantined_request']:
            raise core.StopBatch('NATIVE_STATE_UNKNOWN','旧工具请求未确认空闲或日志不一致；保留现场，不自动交接。',facts)
        if bridge._process is None:return None
        if not bridge._lock.acquire(blocking=False):
            raise core.StopBatch('LEGACY_SESSION_REQUIRES_FINISH','旧连接仍在处理请求，未释放执行器；先读取原请求结果。',facts)
        try:
            # A successful handshake plus the exact retained Popen are required.
            # If requests were dispatched, the final journal must belong to both.
            try:hello=bridge._startup.result() if bridge._startup.done() and not bridge._startup.cancelled() else None
            except Exception:hello=None
            ready=isinstance(hello,dict) and hello.get('protocol_version')==1 and hello.get('ready') is True and type(hello.get('process_id')) is int and hello['process_id']>0
            facts['journal_solidworks_matches']=ready and state.get('solidworks_pid')==hello['process_id']
            # A failed startup never owns the previous request's journal. Only
            # the retained, exited, never-dispatched child can take this path.
            failed_start=(bridge._process.poll() is not None and bridge._retryable_startup_failure()
                          and facts['startup_selection_allowed'] and not bridge._ever_dispatched)
            facts['retiring_failed_startup_only']=failed_start
            if failed_start:
                facts['startup_failure_code']=hello['error']['code']
                if bridge._reader_thread is not None:
                    bridge._reader_thread.join(timeout=1)
                    if bridge._reader_thread.is_alive():
                        raise core.StopBatch('LEGACY_SESSION_REQUIRES_FINISH','旧启动读取尚未完成，保留现场。',facts)
            if (not ready and not failed_start) or not facts['journal_lease_retained'] or (bridge._ever_dispatched and (facts['journal_owner_matches'] is not True or facts['journal_executor_matches'] is not True or facts['journal_solidworks_matches'] is not True)):
                raise core.StopBatch('NATIVE_STATE_UNKNOWN','无法核实旧连接握手及本宿主归属，不依据空闲日志清理执行器。',facts)
            import uuid
            folder=self.tasks.work/'legacy-handoffs'/uuid.uuid4().hex
            core.write(folder/'交接核对.json',facts)
            receipt=release_executor(bridge,folder)
            from sw_mcp.bridge import Bridge
            prev_selected=bridge._selected_startup_pid
            self.product.bridge=Bridge(self.product.ROOT)
            if prev_selected is not None:self.product.bridge._selected_startup_pid=prev_selected
            self.product.jobs.bridge=self.product.bridge
            receipt={**receipt,'admission':facts,'receipt_directory':str(folder),
                     'automatic_idle_handoff':True,'journal_deleted':False,'model_restoration':'not_requested_legacy_copies_retained'}
            core.write(folder/'交接结果.json',receipt)
            return receipt
        finally:bridge._lock.release()

    def artifact_binding(self,arguments):
        run=arguments.get('run_id');model=arguments.get('model_id')
        for tid,t in self.tasks.tasks.items():
            proof=t.get('verification',{})
            known={proof.get(k) for k in ('run_id','baseline_run_id','after_run_id')}-{None,''}
            if not ((run and run in known) or (model and model==t.get('model_id'))):continue
            session=self.tasks.sessions.get(tid)
            runtime=getattr(session,'runtime',None)
            if runtime is None:
                path=core.no_links(__import__('pathlib').Path(t['directory'])/'session/活会话归属.json')
                if not path.is_file():raise core.StopBatch('TASK_ARTIFACT_BINDING_MISSING')
                runtime=__import__('pathlib').Path(core.read(path)['runtime'])
            return core.no_links(runtime),t,session
        return None

    def finish_legacy(self):
        if self.tasks.active:raise core.StopBatch('MANAGED_TASK_ACTIVE')
        if any(j['status'] in {'queued','running'} for j in self.product.jobs._jobs.values()):
            raise core.StopBatch('LEGACY_JOBS_ACTIVE','旧任务仍在执行，不释放执行器。')
        bridge=self.product.bridge
        state=bridge.recovery_state()
        if state.get('recovery_required'):
            prev_pid=state.get('solidworks_pid')
            can_release_dead_cad=(
                state.get('journal_derived_fields_consistent',True) is True
                and not bridge._pending
                and bridge._quarantined_request is None
                and type(prev_pid) is int and prev_pid>0
                and not bridge._pid_alive(prev_pid)
            )
            if not can_release_dead_cad:
                raise core.StopBatch('NATIVE_STATE_UNKNOWN')
            receipt=release_executor(bridge,self.tasks.work/'legacy-finish')
            from sw_mcp.bridge import Bridge
            prev_selected=bridge._selected_startup_pid
            self.product.bridge=Bridge(self.product.ROOT)
            if prev_selected is not None:self.product.bridge._selected_startup_pid=prev_selected
            self.product.jobs.bridge=self.product.bridge
            from .process_identity import recovery_cli_fallback
            cli_fallback,running_sw,replacement_sw=recovery_cli_fallback(prev_pid)
            return {**receipt,'CAD_exit_requested':False,
                'executor_released_only_not_restored':True,
                'restoration_status':'unknown','recovery_required':True,
                'journal_modified':False,'previous_solidworks_pid':prev_pid,
                'previous_solidworks_alive':False,'next_round_allowed':False,
                'running_solidworks_pids':running_sw,
                'replacement_solidworks_candidates':replacement_sw,
                'model_restoration':'not_restored_unknown_journal_preserved',
                'next_action':{
                    'tool':'restore_model_checkpoint',
                    'cli_fallback':cli_fallback,
                    'instruction':f'旧执行器已通过 EOF 退出并释放安装租约，unknown 日志保持不变；请启动健康 SolidWorks 后调用 restore_model_checkpoint(..., allow_replacement_session=True) 或运行 {cli_fallback} 完成检查点恢复。'}}
        if state.get('journal_derived_fields_consistent') is False or bridge._pending or bridge._quarantined_request:
            raise core.StopBatch('NATIVE_STATE_UNKNOWN')
        receipt=release_executor(bridge,self.tasks.work/'legacy-finish')
        from sw_mcp.bridge import Bridge
        prev_selected=bridge._selected_startup_pid
        self.product.bridge=Bridge(self.product.ROOT)
        if prev_selected is not None:self.product.bridge._selected_startup_pid=prev_selected
        self.product.jobs.bridge=self.product.bridge
        return {**receipt,'CAD_exit_requested':False,'model_restoration':'not_requested_legacy_copies_retained',
            'next_round_allowed':True}

    def shutdown(self):
        self.tasks.shutdown()
        self.product.bridge.close()
