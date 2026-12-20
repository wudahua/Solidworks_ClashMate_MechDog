"""Resume one verified pivot repair in its original root assembly and checkpoint."""
import math
from pathlib import Path
from . import core


def restored_layer_failure(session,audit,receipt,error):
    """Permit normal cleanup only. Never authorize another write or certify recovery."""
    from ..bridge import CadError
    if (not isinstance(error,CadError) or error.code!='CONNECTION_EVIDENCE_FAILED'
            or not (session.selected_assembly_layer or {}).get('limited_pivot_only')
            or not audit['passed'] or session.unknown or session.committed or not session.import_restored
            or not core.restored_ok(receipt) or receipt.get('source_files_unchanged') is not True
            or receipt.get('model_id')!=session.model or receipt.get('checkpoint_id')!=session.checkpoint):
        return None
    details=(error.diagnostics or {}).get('details') or {}
    if (details.get('root_poses_preserved') is not True or details.get('part_files_preserved') is not True
            or details.get('non_target_assembly_parameters_preserved') is not False):
        return None
    imported=core.read(session.folder/'导入.json')
    files=core.no_links(Path(imported['path'])).parent
    files.relative_to(session.runtime.resolve())
    cpdir=core.no_links(files.parent/'checkpoints'/session.checkpoint)
    info=core.read(core.no_links(cpdir/'checkpoint.json'))
    hashes=info['files']
    if (info['model_id']!=session.model or info['checkpoint_id']!=session.checkpoint
            or not hashes or len(hashes)!=imported['file_count'] or set(hashes)!=set(info['model']['Files'])
            or imported['path'] not in hashes):
        return None
    for name,h in hashes.items():
        path=core.no_links(Path(name))
        if (path.parent!=files or core.digest(path)!=h.replace('-','').lower()
                or core.digest(core.no_links(cpdir/path.name))!=core.digest(path)):
            return None
    return dict(failed_layer_close_only=True,restoration_status='unverified',previous_task_passed=False,
                file_hashes_verified=len(hashes),outer_verification_passed=False,outer_error=details)


def bind(spec,components,trial,instance):
    if not isinstance(spec,dict) or set(spec)!={'relative_degrees','output_component','output_axis','minimum_signed_mm','stationary_component'}:
        raise core.StopBatch('CONNECTION_INTENT_INVALID','回装复验需要相对转角、输出件和轴向位移、静止件。')
    travel=spec['relative_degrees']
    minimum=spec['minimum_signed_mm']
    if (type(travel) not in (float,int) or not .01<=abs(travel)<=6 or type(minimum) not in (float,int)
            or not .001<=abs(minimum)<=50 or spec['output_axis'] not in ('x','y','z')):
        raise core.StopBatch('CONNECTION_INTENT_INVALID','必须给出有符号的相对转角 0.01° 至 6° 和输出位移 0.001 至 50 mm。')
    def component(name):
        matches=[v for v in components if v['instance']==name and v.get('document_type')==1]
        if len(matches)!=1:raise core.StopBatch('CONNECTION_INTENT_INVALID','需给出唯一、完整的零件实例路径。')
        return matches[0]['component_id']
    output=component(spec['output_component'])
    held=component(spec['stationary_component'])
    moving=instance+'/'+trial['moving_component_hint']
    reference=instance+'/'+trial['reference_component_hint']
    base=component(instance+'/'+trial['support'])
    if output in (held,base,component(moving),component(reference)) or held in (component(moving),component(reference)):
        raise core.StopBatch('CONNECTION_INTENT_INVALID','输出应独立于马达两端和机架。')
    return dict(**spec,output_id=output,held_ids=sorted({base,held}),moving=moving,reference=reference)


def resume(engine,t,spec):
    from .motion_tasks import parameters,pose_snapshot,require_same_poses
    engine._require_session(t['task_id'])
    s=engine.sessions[t['task_id']]
    layer=getattr(s,'selected_assembly_layer',None) or {}
    verified=t.get('verification') or {}
    trial=verified.get('limit_pivot_trial')
    if (t.get('task_kind')!='assembly_constraints' or t.get('phase')!='verified'
            or not layer.get('limited_pivot_only') or not trial or not verified.get('declared_scope_passed')
            or not (verified.get('assembly_layer_guard') or {}).get('root_rebuilt')
            or not t.get('execution_consumed') or not getattr(s,'root_import_checkpoint',None)):
        raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','需要同一活任务中已补齐、双向验证和重建通过的唯一柔性限位层。')
    root=s.root_connection_survey
    card=bind(spec,root['components'],trial,layer['selected_instance'])
    travel=spec['relative_degrees']
    settings=parameters('rotary',abs(travel)/6,1.,30,travel<0,0)
    def operation():
        guard=s.call('_verify_connection_layer',model_id=s.model,rebuild_root=True,return_to_root=True)
        if not guard.get('returned_to_root') or not guard.get('passed'):
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','回装总装守卫未通过。')
        s.selected_assembly_layer=None
        s.checkpoint=s.root_import_checkpoint
        s.initial_inspection=root
        s.result_checkpoint=None
        s.import_restored=False
        s.persist_ownership()
        s.task_kind='motion'
        s.motion_parameters=settings
        s.moving_hint=card['moving']
        s.reference_hint=card['reference']
        core.write(s.folder/'回装前配合验收.json',dict(proposal=t['proposal'],verification=verified,guard=guard,card=card))
        for key in ('proposal','plan_token','confirmation','verification','plan_token_revoked','selected_assembly_layer'):
            t.pop(key,None)
        t.update(task_kind='motion',execution_consumed=False,motion_parameters=settings,
                 moving_component_hint=s.moving_hint,reference_component_hint=s.reference_hint,
                 reassembled_motion=card,prior_repair=dict(verified=True,scope=layer['selected_instance'],added_mates=1))
        engine.save(t)
        proposal=s.rescan()
        require_same_poses(pose_snapshot(root['components']),pose_snapshot(s.motion_inspection['components']),'reassembled_root')
        engine._proposals(t,proposal)
        if not t.get('suggested_candidate_id'):
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','回装后没有唯一的双面同轴候选。')
        t['next_action']['instruction']='复核回装后的相对轴、输出方向和静止基准，另行确认总装 Motion。'
    return engine._submit(t,'preparing',operation)


def audit(card,grid):
    i=9+('x','y','z').index(card['output_axis'])
    required=card['minimum_signed_mm']
    k=card['output_id']
    displacements=[1000*(f[k][i]-grid[0][k][i]) for f in grid]
    worst_mm=worst_deg=0.
    for f in grid:
        for cid in card['held_ids']:
            a,b=grid[0][cid],f[cid]
            worst_mm=max(worst_mm,math.dist(a[9:12],b[9:12])*1000)
            cosine=(sum(x*y for x,y in zip(a[:9],b[:9]))-1)/2
            worst_deg=max(worst_deg,math.degrees(math.acos(min(1,max(-1,cosine)))))
    result=dict(frames=len(grid),signed_output_mm=displacements[-1],maximum_held_translation_mm=worst_mm,
        maximum_held_rotation_deg=worst_deg,**card)
    if not (len(grid)==31 and displacements[-1]/required>=1 and worst_mm<=.01 and worst_deg<=.01):
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','回装后输出未达到目标或机架、静止件漂移。',result)
    return dict(result,passed=True)
