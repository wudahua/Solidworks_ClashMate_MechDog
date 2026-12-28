"""Explicit, restore-only linear trials. Never infer continuous clearance from samples."""
import math
import uuid

from . import core, motion_diagnosis
from ..native_grid import MINIMUM_INTERVALS


def settings(p):
    intervals = p['duration_s'] * p['output_fps']
    if (p['motion'] != 'linear' or not MINIMUM_INTERVALS <= round(intervals) <= 30
            or abs(intervals-round(intervals)) > 1e-8 or not .005 <= p['expected_travel'] <= 5):
        raise core.StopBatch('INVALID_MOTION_PARAMETERS', '直线双向试算限每方向 0.005 至 5 mm、10 至 30 个原生采样间隔。')
    return dict(directions=[-1, 1] if p['reverse_direction'] else [1, -1],
                frames=round(intervals)+1, maximum_runs=4, restore_between_runs=True,
                shorten_once_per_direction_on_clash=True, minimum_probe_mm=.005,
                maximum_per_direction_mm=p['expected_travel'], keep_result_allowed=False,
                two_part_spin_policy='single_unlocked_coaxial_with_fixed_reference_only',
                claim='discrete_interference_increment_only')


def measurements(run):
    fields = ('linear_guide_mode', 'signed_net_travel', 'measurement_reference_frame',
              'axis_tilt_deg', 'spin_signed_deg', 'spin_peak_abs_deg', 'spin_permitted',
              'spin_basis', 'guide_feature_id', 'anti_rotation_feature_id',
              'moving_global_orientation_peak_deg', 'reference_global_orientation_peak_deg',
              'radial_offset_mm', 'slide_rotation_deg', 'axial_travel_samples_mm')
    source=run
    if run.get('error_code')=='DRIVE_MEASUREMENT_OUT_OF_SCOPE':
        info=run.get('failure_diagnostics') or {}
        if info.get('kind')=='linear':
            source=dict(info,linear_guide_mode='unverified',measurement_reference_frame=info.get('reference_frame'),
                        radial_offset_mm=info.get('off_axis_travel'))
    return {k:source[k] for k in fields if k in source}


def require(condition):
    if not condition:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','试算的原生帧、方向、行程或干涉证据不完整，停止后续试算。')


def interval(run, sign, n, distance):
    t = run.get('trajectory_interference') or {}
    x = run.get('axial_travel_samples_mm') or []
    frames = t.get('frames') or []
    require(run.get('assertion') == 'pass' and run.get('native_time_axis_verified') is True
            and t.get('all_requested_frames_checked') is True and len(x) == len(frames) == n
            and t.get('checked_frame_indices') == list(range(n)))
    require(all(type(v) in (int,float) and math.isfinite(v) for v in x)
            and abs(x[0]) < 1e-7 and abs(x[-1]*sign-distance) <= max(1e-6,distance*.005)
            and all((b-a)*sign > 0 for a,b in zip(x,x[1:])))
    hits = []
    for i,frame in enumerate(frames):
        require(frame['frame'] == i and all(type(frame[k]) is int and frame[k]>=0
                for k in ('new_count','increased_count')))
        if frame['new_count'] or frame['increased_count']:
            hits.append(i)
    hit = hits[0] if hits else None
    require(hit != 0 and t.get('clash_detected') is bool(hits)
            and t['first_clash']['first_clash_frame'] == hit)
    last = n-1 if hit is None else hit-1
    affected = [] if hit is None else frames[hit]['new_interferences'] + frames[hit]['increased_interferences']
    require(bool(affected) == bool(hits))
    return dict(status='clash' if hits else 'sampled_clear', last_clean_frame=last,
                last_clean_mm=x[last], first_clash_frame=hit,
                first_clash_mm=x[hit] if hits else None, affected_pairs=affected,
                baseline_pairs=t['baseline_pair_count'], maximum_step_mm=max(abs(b-a) for a,b in zip(x,x[1:])),
                bracket_width_mm=abs(x[hit]-x[last]) if hits else None,
                continuous_collision_checked=False)


def _rebind(s,drive):
    """An import checkpoint predates discovery. Resolve the exact face again."""
    from . import mate_motion
    nested=any(c['component_id']==drive['component_id'] and c.get('parent_component_id')
               for c in s.initial_inspection['components'])
    rows=mate_motion.component_geometry(s,drive['component_id'],'planar_normal',linear_drive=nested)
    match=[x for x in rows if x['entity_id']==drive['entity_id'] and x['component_id']==drive['component_id']]
    if len(match)!=1 or any(math.dist(match[0][key],drive[key])>1e-7
                            for key in ('axis_global','reference_point_global_m','face_normal_global')):
        raise core.StopBatch('MOTION_AXIS_CHANGED_AFTER_RESET','恢复后原驱动面、轴线或面朝向不一致，不替换驱动。')
    return match[0]


def _trial(s, proposal, row, sign, distance, folder):
    from . import motion_tasks as mt
    from .coupled_motion import samples
    folder.mkdir()
    drive,ref = row['drive'],row['reference']
    initial = mt.pose_snapshot(s.initial_inspection['components'])
    def check(stage):
        current=s.call('inspect_model',model_id=s.model,detail_level='components')
        return mt.require_same_poses(initial,mt.pose_snapshot(current['components']),stage)
    gates=[check('before_create')]
    if s.import_restored:
        drive=_rebind(s,drive)
    duration=proposal['duration_s']
    fps=proposal['output_fps']
    n=round(duration*fps)+1
    study='Stroke_'+uuid.uuid4().hex[:10]
    binding=mt.motion_direction_binding(drive,dict(proposal,reverse_direction=sign<0))
    require(binding['native_reverse_direction']==(proposal['direction_binding']['native_reverse_direction']
            != (sign!=proposal['direction_binding']['expected_sign_about_selected_native_axis'])))
    root=core.read(s.folder/'导入.json').get('path')
    flex=mt.flexible_branch_snapshot(row,s.initial_inspection['components'],root) if row.get('axis_evidence') else None
    common=dict(model_id=s.model,study=study,component_id=drive['component_id'],entity_id=drive['entity_id'],
                reference_component_id=ref['component_id'],duration_s=duration,output_fps=fps)
    s.state('creating_drive',f'同初态直线试算 {sign*distance:+.6g} mm，逐帧核对干涉。')
    created=s.call('create_motion_study',**common,motor_type='linear',speed=distance/duration,
                   reverse_direction=binding['native_reverse_direction'])
    s.temporary_motion_created=True
    core.write(folder/'drive.json',created)
    gates.append(check('after_create'))
    run_id=uuid.uuid4().hex
    s.state('solving',f'正在试算 {sign*distance:+.6g} mm，核对 {n} 帧和驱动方向。')
    minimum=proposal['minimum_travel'] if distance==proposal['expected_travel'] else distance*.95
    run=s.call('verify_motion_preservation',**common,expected_motion='linear',
               minimum_travel=minimum,
               run_id=run_id,plan_id='',check_interference=True,scan_every_frame=True,capture_keyframes=True)
    core.write(folder/'verification.json',run)
    require(run.get('run_id')==run_id and run.get('restoration_status')=='restored'
            and run.get('source_files_unchanged') is True and not s.unknown)
    out=dict(run_id=run_id,requested_mm=sign*distance,minimum_mm=minimum,report=str(folder/'verification.json'),
             motion=measurements(run),diagnosis=motion_diagnosis.diagnose(
                 run,created,row.get('component_name'),row.get('reference_name')))
    if run.get('error_code')=='MOTION_RESULTS_INCOMPLETE':
        out.update(status='incomplete',error_code=run['error_code'],collision_conclusion='unknown',
                   stop_frame=run.get('stop_frame_observation'))
    elif run.get('error_code'):
        raise core.StopBatch(run['error_code'],run.get('failure') or '原生验证失败。',out)
    else:
        path=s.runtime/'runs'/run_id/'component-poses.csv'
        gates.append(mt.require_same_poses(initial,mt.frame_zero(path),'solved_frame_zero'))
        grid=samples(path,initial,n,fps)
        if (created.get('flexible_trial') or {}).get('mode')=='scoped_flexible_branch_linear_trial':
            require(flex is not None)
            try:
                core.write(folder/'branch.json',mt.flexible_branch_check(flex,grid,s.initial_inspection['components']))
            except core.StopBatch as error:
                motion_diagnosis.record_drift(out['diagnosis'],error.diagnostics)
                error.diagnostics=dict(error.diagnostics or {},diagnosis=out['diagnosis'])
                raise
        if proposal.get('declared_outputs'):
            out['outputs']=mt.verify_declared_outputs(proposal['declared_outputs'],grid)
            require(out['outputs']['all_declared_outputs_moved'] is True)
        out.update(interval(run,sign,n,distance))
    core.write(folder/'initial.json',gates)
    restored=s.restore()
    require(core.restored_ok(restored) and s.import_restored and not s.unknown)
    s.temporary_motion_created=False
    core.write(folder/'restored.json',restored)
    out['restored']=True
    return out


def run(s, proposal, row):
    spec=settings(proposal)
    require(spec==proposal['linear_exploration'])
    result=dict(scope='linear_bidirectional_samples',declared_scope_passed=False,
                continuous_collision_checked=False,whole_travel_certified=False,
                directions=[],trials=[],status='running')
    target=spec['maximum_per_direction_mm']
    def probe(sign, distance):
        result['active_request_mm']=sign*distance
        core.write(s.folder/'双向行程.json',result)
        item=_trial(s,proposal,row,sign,distance,s.folder/f"stroke-{len(result['trials'])+1}")
        require(item['restored'] and not s.unknown and s.import_restored)
        result['trials'].append(item)
        result.pop('active_request_mm')
        core.write(s.folder/'双向行程.json',result)
        return item
    # Always cover both requested directions before spending the extra budget.
    for sign in spec['directions']:
        item=probe(sign,target)
        result['directions'].append(dict(sign=sign,requested_status=item['status'],
            sampled_prefix_mm=item.get('last_clean_mm'),refinement='not_needed' if item['status']=='sampled_clear' else 'not_attempted'))
    for summary,item in zip(result['directions'],result['trials'][:2]):
        if item['status']!='clash':
            continue
        reduced=abs(item['last_clean_mm']) or abs(item['first_clash_mm'])/2
        if math.isclose(reduced,spec['minimum_probe_mm'],abs_tol=1e-10):
            reduced=spec['minimum_probe_mm']
        if reduced<spec['minimum_probe_mm'] or reduced>=target:
            summary['refinement']='outside_probe_budget'
            continue
        short=probe(summary['sign'],reduced)
        summary.update(refinement=short['status'],shortened_run_id=short['run_id'],
                       shortened_sampled_prefix_mm=short.get('last_clean_mm'))
    result.update(status='complete',declared_scope_passed=all(
        d['requested_status']=='sampled_clear' for d in result['directions']))
    core.write(s.folder/'双向行程.json',result)
    return result
