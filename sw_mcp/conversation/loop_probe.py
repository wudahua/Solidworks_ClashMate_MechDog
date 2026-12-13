"""Bounded differential tests. A clean open chain alone never becomes a deliverable."""
import json
import uuid
from . import core, loop_hinges, task_execution

ID = 'loop-hinge-probe'
REPLACE = 'loop-hinge-replace'


def candidates(survey):
    summary, rows = loop_hinges.review(survey)
    group = [r for r in rows if r['first_probe_group']]
    if not 1 <= len(group) <= 4 or any(len(r['name']) >= 240 for r in group):
        raise core.StopBatch('MATE_CHANGE_REVIEW_REQUIRED', '没有适用的闭环候选，或并列候选超过四项。保持原有配合。')
    changes = [dict(native_feature_id=r['native_feature_id'], name=r['name'], type=0,
                    action='set_suppressed', before=False, after=True) for r in group]
    return group, dict(loop_probe=True, reference_state_signature=survey['reference_state_signature'], mate_changes=changes)


def require(ok):
    if not ok:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED', '闭环试验回执与确认范围不一致，停止后续操作。')


def propose(engine, task):
    tid=task['task_id']
    engine._require_session(tid)
    session=engine.sessions[tid]
    if (task['phase']!='constraint_review_ready' or task.get('execution_consumed') or
            task.get('connection_batch_history') or task.get('assembly_sequence_id') or
            getattr(session,'selected_assembly_layer',None) or session.committed or
            task['assembly_brief'].get('write_scope_allowed') is not True):
        raise core.StopBatch('TASK_NOT_READY_FOR_PLAN','仅适用于新建的根装配完整体检。')
    rows,request=candidates(session.connection_survey)
    def operation():
        plan=session.call('_preview_assembly_repair',model_id=session.model,
                          proposal_json=json.dumps(request,ensure_ascii=False),independentize_mirrors=False)
        require(plan.get('model_id')==session.model and plan.get('mate_changes')==request['mate_changes']
                and plan.get('write_dispatched') is False and plan.get('plan_id'))
        task.update(phase='awaiting_confirmation',plan_token=uuid.uuid4().hex,plan_token_revoked=False,
                    proposal=dict(task_operation=ID,plan_id=plan['plan_id'],joints=rows,temporary_only=True),
                    next_action=dict(tool='execute_mechanism_task',arguments=dict(task_id=tid),
                        instruction='确认在副本逐项临时压缩、重建和还原所列配合。本次不保留改造。'))
    return engine._submit(task,'planning_assembly_repair',operation)


def match(note,rows):
    trials=note.get('trials') or []
    require(note.get('restored') is True and note.get('added_mates')==0 and len(trials)==len(rows))
    passed=[]
    for row,trial in zip(rows,trials):
        require(trial.get('native_feature_id')==row['native_feature_id'] and trial.get('restored') is True
                and type(trial.get('rebuilt')) is bool and all(type(trial.get(k)) is int and trial[k]>=0
                    for k in ('remaining_issues','invalid_components')))
        if trial['rebuilt'] and not trial['remaining_issues'] and not trial['invalid_components']:
            passed.append(row)
    if len(passed)!=1:
        require(not note.get('replacement_plan_id') and note.get('replacement_feature_id') is None)
        return None
    require(note.get('replacement_plan_id') and note.get('replacement_feature_id')==passed[0]['native_feature_id'])
    return passed[0]


def execute(engine,task,token,confirmed,scope_confirmed,alignment_confirmed):
    tid=task['task_id']
    engine._require_session(tid)
    if confirmed is not True or scope_confirmed is not True or alignment_confirmed is not False:
        raise core.StopBatch('CONFIRMATION_REQUIRED','临时对照与替换须分别确认范围。')
    task_execution.require_plan_token(task,token)
    proposal=task['proposal']
    task.update(execution_consumed=True,confirmation=dict(confirmed=True,scope_confirmed=True))
    engine.save(task)
    def operation():
        s=engine.sessions[tid]
        raw=s.call('_apply_assembly_repair',plan_id=proposal['plan_id'],confirmed=True)
        core.write(s.folder/(proposal['task_operation']+'.json'),raw)
        require(raw.get('source_files_unchanged') is True and raw.get('model_id')==s.model
                and raw.get('motion_verified') is False and raw.get('checkpoint_id'))
        note=raw['loop_result']
        if proposal['task_operation']==ID:
            winner=match(note,proposal['joints'])
            task['loop_trials']=note['trials']
            if not winner:
                task.update(phase='constraint_review_ready',plan_token_revoked=True,
                    next_action=dict(tool='finish_mechanism_task',arguments=dict(task_id=tid),
                        instruction='对照已恢复，没有唯一消警候选。请收尾，不保留断链状态。'))
                return
            task.update(phase='awaiting_confirmation',execution_consumed=False,plan_token=uuid.uuid4().hex,
                proposal=dict(task_operation=REPLACE,plan_id=note['replacement_plan_id'],joints=[winner],temporary_only=False),
                next_action=dict(tool='execute_mechanism_task',arguments=dict(task_id=tid),
                    instruction='原状态已恢复。单独确认仅在副本压缩这一项并在原两圆边新增未锁转同心，保存重开后仍须独立验证运动。'))
            task.pop('confirmation',None)
            return
        require(note.get('inactive_id')==proposal['joints'][0]['native_feature_id'] and
                note.get('added_mates')==1 and type(note.get('active_id')) is int and note['active_id']>0 and
                all(note.get(k) is True for k in ('same_edges','rotation_unlocked','reopened_verified',
                                                   'original_inventory_verified','poses_verified')))
        s.capture_applied_result()
        links=list(loop_hinges._witnesses(s.result_inspection,loop_hinges._inventory(s.result_inspection) or {}))
        require(any(a==note['inactive_id'] and b==note['active_id'] for a,b,_ in links))
        s.committed=True
        s.import_restored=False
        task.update(phase='verified',verification=dict(declared_scope_passed=True,scope='loop_joint_structure_only',
            motion_verified=False,**note),next_action=dict(tool='finish_mechanism_task',arguments=dict(task_id=tid),
                instruction='仅通过重开后的结构核对。经授权保留副本后另建运动任务复核相对转动、滑移和目标输出。'))
    return engine._submit(task,'applying_assembly_repair',operation)
