"""Complete an already requested close by observing its retained process handle.

No process lookup, COM call, restore, exit request, or termination is performed.
The original helper must succeed and the owned CAD process must actually exit.
"""
from pathlib import Path
import time
from . import core
from .task_views import kept_result_scope


def read(folder,name):
    return core.read(core.no_links(folder/name))


def motion_binding(t,s,result_path):
    """Bind a verified ordinary motion to its saved copy before releasing CAD."""
    v=t.get('verification') or {}
    p=t.get('proposal') or {}
    if (t.get('task_kind')!='motion' or p.get('task_operation') or p.get('aperture_validation')
            or v.get('scope')!='selected_motion_only_not_all_DOF'
            or v.get('declared_scope_passed') is not True or not v.get('run_id')
            or v.get('direction_verified_about_selected_native_axis') is not True):
        return None
    imported=read(s.folder,'导入.json')
    registered=imported.get('path')
    if (imported.get('model_id')!=s.model or t.get('model_id')!=s.model
            or not isinstance(registered,str) or not Path(registered).is_absolute()
            or not result_path.is_absolute()):
        return None
    # TEMP can use an 8.3 alias. Check links before resolving either spelling.
    result_path=core.no_links(result_path)
    if (core.no_links(registered)!=result_path or not result_path.is_relative_to(core.no_links(s.runtime))
            or not result_path.is_file()):
        return None
    receipt=core.no_links(s.folder/'运动验证.json')
    run=core.read(receipt)
    if (run.get('model_id')!=s.model or run.get('run_id')!=v['run_id']
            or run.get('assertion')!='pass' or run.get('source_files_unchanged') is not True
            or run.get('restoration_status')!='restored' or run.get('expected_motion') not in ('rotary','linear')
            or run.get('expected_motion')!=p.get('motion')):
        return None
    return (t['task_id'],s.model,v['run_id'],str(result_path),core.digest(result_path),core.digest(receipt))


def reconcile(engine,t,s):
    pending=getattr(s,'pending_owned_close',None)
    original_error = (t.get('error') or {}).get('code')
    if (not pending or t.get('busy') or t.get('closed') or
            original_error not in {'OWNED_CAD_EXIT_PENDING_NO_TERMINATION', 'CONTROL_PENDING_NO_TERMINATION'} or
            original_error != pending.get('error_code', 'OWNED_CAD_EXIT_PENDING_NO_TERMINATION')):
        return False
    proc=getattr(s,'proc',None)
    if (proc is None or proc is not getattr(s,'pending_close_process',None) or proc.pid!=pending['pid'] or
            s.bridge is not None or getattr(s,'pending_native_response',None) or
            not s.unknown or s.ended or pending['model_id']!=s.model or pending['checkpoint_id']!=s.checkpoint or
            pending['import_restored']!=s.import_restored or pending['committed']!=s.committed or
            t.get('server_instance_id')!=engine.server_instance_id):
        return False
    folder=s.folder
    ownership=read(folder,'活会话归属.json')
    executor=read(folder,'执行器收尾.json')
    helper=read(folder,'exit-control-exit.json')
    helper_code = helper.get('helper_exit_code')
    helper_was_pending = original_error == 'CONTROL_PENDING_NO_TERMINATION'
    if helper_was_pending:
        controller = getattr(s, 'pending_close_control', None)
        if (controller is None or controller.pid != pending.get('control_pid') or
                controller.pid != helper.get('helper_pid') or helper_code not in (None, 0) or controller.poll() != 0):
            return False
        launch = read(folder, 'exit-control-process.json')
        if launch.get('pid') != controller.pid or launch.get('expected_sw_pid') != proc.pid:
            return False
        helper_code = 0
    control=read(folder,'exit-control.json')
    if (ownership.get('in_flight') or ownership.get('pending_native_response') or
            (ownership.get('CAD') or {}).get('pid')!=proc.pid or
            ownership.get('model_id')!=s.model or ownership.get('checkpoint_id')!=s.checkpoint or
            executor.get('confirmed') is not True or executor.get('executor_exit_code')!=0 or
            executor.get('executor_pid')!=(ownership.get('executor') or {}).get('pid') or
            executor.get('force_kill') is not False or helper.get('expected_sw_pid')!=proc.pid or
            helper_code!=0 or helper.get('termination_performed') is not False or
            control.get('ok') is not True or control.get('result',{}).get('pid')!=proc.pid or
            control.get('result',{}).get('exit_requested') is not True):
        return False
    finish=dict(t.get('finish') or {})
    kept=s.committed and not s.import_restored
    if kept:
        # Paired motion is saved at its verified zero frame and bound by file hash.
        paired=(t.get('proposal') or {}).get('task_operation')=='paired_rotary_cycle'
        if (t.get('task_kind') not in {'concentric','gear_transmission','external_gear_pair','assembly_constraints','motion'} or
                t.get('verification',{}).get('declared_scope_passed') is not True or
                finish.get('restoration_status')!='not_requested_result_preserved'):
            return False
        result_path=core.no_links(Path(read(folder,'导入.json')['path']))
        result_path.relative_to(core.no_links(s.runtime))
        digest=None
        if t.get('task_kind')=='motion':
            # Never compare a file being written or synthesize missing pre-close evidence.
            if proc.poll() is None:return False
            proof=getattr(s,'motion_close_binding',None)
            if not proof or proof!=motion_binding(t,s,result_path):return False
            digest=proof[4]
            finish['saved_motion_binding_verified']=True
        elif paired:
            digest=core.digest(result_path)
            v=t['verification']
            if (t['task_kind']!='assembly_constraints' or v.get('study_saved') is not True or
                    v.get('model_id')!=s.model or v.get('plan_id')!=t['proposal'].get('plan_id') or
                    v.get('saved_assembly_sha256')!=digest or read(folder,'双驱动核对.json')!=v):
                return False
        elif (not core.restored_ok(finish.get('result_checkpoint_restore') or {}) or
                read(folder,'保留成果核对.json').get('passed') is not True):
            return False
        finish.update(result_assembly_path=str(result_path),result_assembly_sha256=digest or core.digest(result_path),
            includes_test_motion_study=paired or t.get('task_kind')!='assembly_constraints',
            result_scope=kept_result_scope(t))
    elif (not s.import_restored or s.committed or not core.restored_ok(finish.get('restoration') or {}) or
            read(folder,'恢复独立核对.json').get('passed') is not True):
        return False
    # Poll only the exact Popen retained when this close timed out. A recycled PID
    # or a new owner cannot satisfy this in-memory object identity requirement.
    code=proc.poll()
    if code is None:return False
    native={'owned_pid':proc.pid,'exit_code':code,'normal_zero_exit':code==0,'native_process_exited':True,
        'exit_code_process':'owned_SLDWORKS_not_control_helper','helper_exit_code':helper_code,
        'force_kill':False,'native_exit_observed_by':'retained_Popen_after_original_close_wait',
        'late_exit_observation':True,'CAD_calls':0,'restore_repeated':False,'exit_request_repeated':False}
    if helper_was_pending:
        observation = {'helper_pid':controller.pid,'expected_sw_pid':proc.pid,'helper_exit_code':helper_code,
                       'native_exit_code':code,'observed_by':'retained_close_process_handles','termination_performed':False}
        core.write(folder/'exit-control-late-observation.json',observation)
        native['close_helper_late_observation'] = observation
    core.write(folder/'exit.json',native)
    s.cleanup_warning=native if code else None
    if s.cleanup_warning:core.write(folder/'清理警告.json',native)
    receipt={'ended':True,'committed_copy_preserved':s.committed,'import_checkpoint_restored':s.import_restored,
        'finish_mode':'kept_committed_copy' if kept else 'restored_then_closed','model_id':s.model,
        'checkpoint_id':s.checkpoint,'runtime':str(s.runtime),'cleanup_warning':s.cleanup_warning,
        'late_exit_observation':True}
    core.write(folder/'会话收尾.json',receipt)
    s.unknown=False;s.ended=True;s.persist_ownership({})
    finish.update(session=receipt,native_exit=native,executor_exit=executor,late_exit_observation=True,
        cleanup_status='warning_nonzero_native_exit' if code else 'pass')
    observed_at = time.time()
    t.update(native_stage='closed', message='原辅助进程和专用 SolidWorks 的退出均已核验。',
             stage_started_at=observed_at, stage_observed_at=observed_at)
    if isinstance(t.get('progress'), dict):
        t['progress'].update(stage='closed', stage_started_at=observed_at, stage_elapsed_s=0,
                             current_native_call=False, operation=None, original_request_wait={})
    engine._settle_closed(t,finish,engine._source_review(t,s))
    return True
