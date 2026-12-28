"""Retire a retained, exited CAD task by EOF to its idle owned executor only.

This never reconnects COM, restores a model, rewrites an unknown journal or
terminates a process. A completed response and all original identities matter.
"""
import os
import re
from . import core
from .process_identity import same_process
from ..bridge import CadError


def _failed_import_bound(task, session, state, record):
    """A named copy is reserved before import; the live model is assigned only on success."""
    op = state.get('operation')
    late = getattr(session, 'late_response_reconciled', None) or {}
    task_code = (task.get('error') or {}).get('code')
    # A response received inside the managed wait propagates the native code,
    # while the original on-disk call still records the transport timeout.
    reply_code = ((record.get('response') or {}).get('error') or {}).get('code')
    propagated_failure = (task_code and task_code == reply_code and late.get('same_retained_handles') is True
                          and late.get('response_sha256') == record.get('response_sha256')
                          and late.get('operation') == op and late.get('additional_native_dispatches') == 0)
    late_timeout_failure = ((task_code == 'CAD_TIMEOUT' or propagated_failure) and late.get('request_id') == state.get('request_id')
                            and late.get('response_ok') is False and late.get('cad_exited_during_wait') is True)
    if (op not in ('_import_constraint_assembly', '_import_gear_assembly')
            or session.model is not None or session.checkpoint is not None or task.get('checkpoint_id')
            or state.get('status') not in ({'unknown', 'idle'} if late_timeout_failure else {'unknown'})):
        return False
    params = state.get('params')
    if not isinstance(params, dict) or params != record.get('params'):
        return False
    token = params.get('import_id')
    if not isinstance(token, str) or not re.fullmatch('[0-9a-f]{32}', token):
        return False
    mid = 'user_' + token
    reply = record.get('response') or {}
    code = (reply.get('error') or {}).get('code')
    if (state.get('model_id') != mid or record.get('model_id') != mid
            or not task.get('source') or params.get('path') != task['source']
            or reply.get('id') != state['request_id'] or reply.get('ok') is not False
            or not code or (not late_timeout_failure and code != task_code)):
        return False
    # Require both the task-local failed call and the original incomplete registration.
    calls = list((session.folder/'calls').glob('*-'+op+'.json'))
    if len(calls) != 1:
        return False
    call = core.read(core.no_links(calls[0]))
    if (call.get('operation') != op or call.get('arguments') != params
            or call.get('ok') is not False or call.get('code') != ('CAD_TIMEOUT' if late_timeout_failure else code)):
        return False
    model = core.read(core.no_links(session.runtime/'experiments'/'user_assemblies'/token/'model.json'))
    expected = (task.get('source_hashes') or {}).get(os.path.basename(task['source']))
    observed = (model.get('SourceHashes') or {}).get(task['source'])
    return (model.get('Id') == mid and model.get('ImportState') == 'incomplete'
            and isinstance(expected,str) and re.fullmatch('[0-9a-f]{64}',expected) is not None
            and isinstance(observed,str) and observed.replace('-','').lower() == expected)


def review(task,session,allow_busy=False):
    result={'eligible':False,'CAD_calls':0,'processes_terminated':False,'restoration_verified':False,'blockers':[]}
    def block(reason):result['blockers'].append(reason);return result
    try:
        if task.get('busy') and not allow_busy:return block('task_still_busy')
        controller = getattr(session, 'pending_close_control', None)
        if controller is not None and controller.poll() is None:
            return block('original_close_control_still_running')
        proc=getattr(session,'proc',None);bridge=getattr(session,'bridge',None)
        already_released=bridge is None
        if already_released:bridge=getattr(session,'released_executor_bridge',None)
        if not proc or proc.poll() is None:return block('retained_CAD_exit_not_observed')
        if not bridge or not bridge._process:return block('retained_executor_handle_missing')
        if already_released:
            receipt_path=core.no_links(session.folder/'执行器收尾.json')
            receipt=core.read(receipt_path)
            if (bridge._process.poll()!=0 or receipt.get('executor_pid')!=bridge._process.pid
                    or receipt.get('ownership')!='retained_Bridge_Popen' or receipt.get('confirmed') is not True
                    or receipt.get('executor_exit_code')!=0 or receipt.get('force_kill') is not False):
                return block('previous_normal_executor_exit_not_proven')
            result['executor_receipt_sha256']=core.digest(receipt_path)
        ownership=core.read(core.no_links(session.folder/'活会话归属.json'))
        if not str(ownership.get('owner',{}).get('created','')).isdecimal() or same_process(ownership['owner'])['status']!='same':return block('owner_creation_identity_unconfirmed')
        if (ownership.get('owner',{}).get('pid')!=os.getpid() or task.get('server_pid')!=os.getpid()
                or ownership.get('model_id')!=task.get('model_id') or task.get('model_id')!=session.model
                or ownership.get('runtime')!=str(session.runtime) or ownership.get('in_flight')!={}
                or getattr(session,'current_call_for_observation',None)!={} or getattr(session,'pending_native_response',None)):
            return block('task_ownership_or_dispatch_not_settled')
        for role,child in (('CAD',proc),('executor',bridge._process)):
            identity=ownership.get(role) or {}
            if identity.get('pid')!=child.pid or not str(identity.get('created','')).isdecimal():return block('bound_resource_identity_missing')
            state=same_process(identity)
            if role=='CAD' and state['status'] not in {'exited','pid_reused'}:return block('CAD_exit_identity_unconfirmed')
            if role=='executor' and already_released and state['status'] not in {'exited','pid_reused'}:return block('released_executor_exit_identity_unconfirmed')
            if role=='executor' and state['status'] not in {'same','exited','pid_reused'}:return block('executor_identity_unconfirmed')
            if role=='executor' and child.poll() is None and state['status']!='same':return block('live_executor_identity_changed')
        with bridge._state_lock:
            if bridge._pending or bridge._quarantined_request is not None:return block('native_request_pending_or_quarantined')
        state=bridge.recovery_state();request=state.get('request_id')
        if (not request or state.get('last_response_request_id')!=request or state.get('executor_pid')!=bridge._process.pid
                or state.get('solidworks_pid')!=proc.pid or state.get('owner_id')!=bridge._owner_id
                or state.get('journal_derived_fields_consistent') is not True):
            return block('completed_bound_native_response_not_proven')
        response=bridge.get_request_result(request)
        if (not response or response.get('request_id')!=request or response.get('owner_id')!=bridge._owner_id
                or response.get('model_id')!=state.get('model_id') or response.get('operation')!=state.get('operation')
                or not response.get('response_sha256')):return block('native_response_artifact_not_bound')
        if state.get('model_id')!=session.model or (session.model is None and state.get('operation') in
                                                    ('_import_constraint_assembly','_import_gear_assembly')):
            if not _failed_import_bound(task,session,state,response):
                return block('completed_bound_native_response_not_proven')
            result['failed_import_model_id']=state['model_id']
        result.update(eligible=True,CAD_pid=proc.pid,CAD_exit_code=proc.poll(),executor_pid=bridge._process.pid,
            native_request_id=request,native_response_sha256=response['response_sha256'],
            original_native_status=state.get('status'),same_retained_handles=True,
            copy_preserved_without_saving=True,journal_rewritten=False,executor_already_released=already_released,
            executor_close_method='previous_normal_EOF_exit_retained_handle' if already_released else 'stdin_EOF_and_observed_exit')
        return result
    except (core.StopBatch,CadError,OSError,ValueError,TypeError,KeyError,AttributeError) as error:
        return block('retirement_evidence_unavailable:'+str(error)[:160])



def release_failed_import(task, session):
    """Preparation worker only. An executor EOF is not an archive or a CAD exit request."""
    if (task.get('phase')!='failed' or task.get('closed') or task.get('busy') is not True
            or not getattr(session,'import_dispatched',False) or getattr(session,'committed',True)
            or session.model is not None or session.checkpoint is not None
            or not session.bridge or not session.proc or session.proc.poll() is None):
        return
    proof=review(task,session,allow_busy=True)
    if not proof.get('eligible') or not proof.get('failed_import_model_id'):
        return
    bridge=session.bridge
    record={'status':'awaiting_eof','request_id':proof['native_request_id'],
            'CAD_pid':proof['CAD_pid'],'executor_pid':proof['executor_pid'],
            'failed_import_model_id':proof['failed_import_model_id'],
            'restoration_verified':False,'automatic_archive':False,'force_kill':False,'CAD_calls':0}
    task['failed_import_cleanup']=record
    core.write(session.folder/'失败导入释放前核对.json',proof)
    from .task_engine import release_executor
    try:
        receipt=release_executor(bridge,session.folder)
    except (core.StopBatch,OSError) as failure:
        record.update(status='executor_exit_unconfirmed',error=getattr(failure,'code',type(failure).__name__))
        return
    if (receipt.get('confirmed') is not True or receipt.get('executor_exit_code')!=0
            or receipt.get('executor_pid')!=proof['executor_pid'] or receipt.get('force_kill') is not False
            or bridge._process.poll()!=0):
        record.update(status='executor_exit_unconfirmed')
        return
    session.released_executor_bridge=bridge
    session.bridge=None
    record.update(status='executor_released',archive_confirmation_required=True)
    core.write(session.folder/'失败导入执行器释放.json',record)


def finish(engine,task,session):
    proof=review(task,session,allow_busy=True)
    if not proof['eligible']:raise core.StopBatch('ORPHAN_NATIVE_OUTCOME_UNCONFIRMED','原请求或退出身份未确认；未关闭执行器、未恢复CAD。',proof)
    from .task_engine import release_executor
    core.write(session.folder/'CAD退出后资源核对.json',proof)
    native={'owned_pid':proof['CAD_pid'],'native_process_exited':True,'exit_code':proof['CAD_exit_code'],
            'normal_zero_exit':proof['CAD_exit_code']==0,'force_kill':False,'native_exit_observed_by':'retained_Popen'}
    core.write(session.folder/'exit.json',native)
    if proof['executor_already_released']:
        executor=core.read(core.no_links(session.folder/'执行器收尾.json'))
    else:executor=release_executor(session.bridge,session.folder)
    session.bridge=None;session.released_executor_bridge=None
    session.proc=None;session.ended=True;session.import_restored=False;session.persist_ownership({})
    receipt={'ended':True,'model_id':session.model,'checkpoint_id':session.checkpoint,'runtime':str(session.runtime),
             'import_checkpoint_restored':False,'finish_mode':'failed_native_exited_copy_preserved_without_restore'}
    core.write(session.folder/'会话收尾.json',receipt)
    if task.get('error'):task['original_failure']=task['error']
    integrity=engine._source_review(task,session)
    engine._settle_closed(task,{'session':receipt,'native_exit':native,'executor_exit':executor,'restoration':None,
        'restoration_status':'not_verified','cleanup_status':'owned_resources_released_native_outcome_unverified',
        'previous_task_passed':False,'CAD_calls':0,'processes_terminated':False,'retirement_proof':proof},integrity)
    if integrity['unchanged']:task.update(phase='closed_unverified',task_outcome='failed_native_exited_resources_released')
    engine.save(task)
