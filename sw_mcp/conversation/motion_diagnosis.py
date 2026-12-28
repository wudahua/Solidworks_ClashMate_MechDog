"""Evidence-only triage. Never edit a mate, retry a solve, or authorize a repair."""
import math


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _peak(value):
    return _number(value) and 0 <= value <= 180.000001


def _rows(items):
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


def _parts(row):
    names = row.get('parts')
    if (isinstance(names, list) and len(names) == 2 and names[0] != names[1]
            and all(isinstance(s, str) and s.strip() for s in names)):
        return tuple(sorted(names))


def _contacts(frame, moving, reference, branch):
    changes = []
    for kind in ('new', 'increased'):
        for row in _rows(frame.get(kind+'_interferences')):
            pair = _parts(row)
            if not pair:
                continue
            involved = 'drive' if moving in pair else 'reference' if reference in pair else (
                'same_branch' if branch and any(n.startswith(branch+'/') for n in pair) else 'other')
            changes.append(dict(parts=list(pair), change=kind, involved=involved,
                                volume_mm3=row.get('volume_mm3'), delta_mm3=row.get('delta_mm3')))
    priority = ['drive', 'reference', 'same_branch', 'other']
    changes.sort(key=lambda x: (priority.index(x['involved']), x['parts']))
    return dict(new_count=frame.get('new_count'), increased_count=frame.get('increased_count'),
                pairs=changes[:5], omitted_pairs=max(0, len(changes)-5))


def _clash(frame):
    return any(type(frame.get(k)) is int and frame[k] > 0 for k in ('new_count', 'increased_count'))


def diagnose(run, created, drive_name='', reference_name=''):
    """Keep native observations independent of guesses about solver termination."""
    trial = created.get('flexible_trial') or {}
    fd = run.get('failure_diagnostics') or {}
    stop = run.get('stop_frame_observation') or fd.get('stop_frame_observation') or {}
    dc = stop.get('driven_component') or {}
    moving = trial.get('moving') or drive_name or dc.get('instance')
    ref = trial.get('reference') or reference_name or dc.get('reference_instance')
    branch = trial.get('instance')
    failed = run.get('error_code')
    flags = []
    plan = []
    result = dict(run_id=run.get('run_id'), findings=flags, repair_plan=plan,
                  root_cause_proven=False, automatic_write_allowed=False, automatic_retry=False,
                  interference_status='not_verified', drive=moving, reference=ref, branch=branch)
    def note(code, text):
        flags.append(code)
        plan.append(dict(reason=code, recommendation=text))
    # A partial native grid is neither a collision test nor an endpoint.
    if failed == 'MOTION_RESULTS_INCOMPLETE':
        result['stop'] = dict(frame=stop.get('last_solved_frame'), time_s=stop.get('last_solved_time_s'),
                              signed_travel=dc.get('signed_travel'), unit=dc.get('travel_unit'))
        note('incomplete_grid', '保留最后实测位置，先检查支链和碰撞证据。不能把缺失末帧当成机械限位。')
    health = stop.get('stop_frame_mate_health') or {}
    if health:
        result['mate_health'] = {k:health.get(k) for k in ('checked_mate_count','error_count','warning_count')}
        result['mate_health']['issues'] = _rows(health.get('issues'))[:3]
        if any(type(health.get(k)) is int and health[k]>0 for k in ('error_count','warning_count')):
            note('native_mate_issues', '在副本复核列出的配合和引用，先预演单项修复，保留原约束直至复验通过。')
    # Difference of two angular distances to the initial poses is a lower
    # bound on the relative orientation change, not a signed twist.
    measured = fd if failed == 'DRIVE_MEASUREMENT_OUT_OF_SCOPE' else run
    angle = measured.get('slide_rotation_deg')
    origin = 'relative_peak'
    motion = measured.get('moving_global_orientation_peak_deg')
    reference = measured.get('reference_global_orientation_peak_deg')
    if stop:
        rows = _rows(stop.get('top_moving_components'))
        refs = [r for r in rows if ref and r.get('instance') == ref]
        if (dc.get('found_in_poses') is True and moving and moving == dc.get('instance')
                and ref == dc.get('reference_instance') and len(refs) == 1):
            motion, reference = dc.get('rotation_deg'), refs[0].get('rotation_deg')
            if _peak(motion) and _peak(reference):
                angle = max(0., abs(motion-reference)-.000002)
                origin = 'stop_relative_lower_bound'
    if _peak(motion) and _peak(reference):
        result['orientation_deg'] = dict(moving=motion, reference=reference,
                                         scope='stop_frame' if stop else 'separate_global_peaks')
    evidence = trial or measured
    if evidence.get('guide_feature_id') is not None:
        result['guide'] = {k:evidence.get(k) for k in (
            'guide_feature_id','anti_rotation_feature_id','spin_basis','spin_permitted')}
    if evidence.get('spin_permitted') is False and _peak(angle) and angle > .1:
        result['rotation_evidence'] = dict(deg=angle, basis=origin, strict_tolerance_deg=.1)
        if trial.get('spin_basis')=='parallel_to_assembly_datum' and trial.get('anti_rotation_feature_id') is not None:
            note('anti_rotation_mismatch', '保留防转平行配合，复核子装配基准、参考轴局部固定及上层支承，核对父子层是否共同转动。')
        else:
            note('strict_translation_rotation', '核对相对参考件与导向约束，缺少自由自转证据时保持严格平移。')
    if trial and branch and _peak(reference) and reference > .1 and _peak(motion) and reference-motion > .1:
        result['carrier_motion'] = next((r for r in _rows(stop.get('top_moving_components'))
                                          if r.get('instance') == branch), None)
        note('reference_rotation_observed', '核对参考件与载体的相对姿态。若载体应静止，检查其到机架的连接路径，不直接固定整条支链。')
    trajectory = run.get('trajectory_interference') or {}
    last = stop.get('stop_frame_interference') or {}
    hits = [f for f in _rows(trajectory.get('frames')) if _clash(f)
            and type(f.get('frame')) is int and f['frame'] > 0]
    first = min(hits, key=lambda f:f['frame']) if hits else None
    if first or _clash(last):
        item = first or last
        frame = first['frame'] if first else stop.get('last_solved_frame')
        path = run.get('axial_travel_samples_mm') or []
        travel = path[frame] if first and isinstance(path,list) and frame < len(path) else None
        result['interference_status'] = 'increment_observed'
        result['interference'] = dict(_contacts(item,moving,ref,branch),
            observation='first_observed_sample' if first else 'stop_frame_only',
            frame=frame, travel_mm=travel, baseline_pairs=(trajectory if first else last).get('baseline_pair_count'))
        note('interference_increment', '在所列采样位置核对零件对、装配间隙与初态重叠，保留已知干涉。仅在恢复确认后另行预演缩程。')
    elif trajectory.get('clash_detected') is False and not failed and run.get('native_time_axis_verified') is True:
        checked = trajectory.get('checked_frame_indices')
        frames = _rows(trajectory.get('frames'))
        if (len(frames)>=2 and checked == [r.get('frame') for r in frames] and
                all(type(i) is int and i>=0 for i in checked) and checked[0]==0 and checked==sorted(set(checked)) and
                all(type(r.get(k)) is int and r[k]==0 for r in frames for k in ('new_count','increased_count'))):
            result['interference_status'] = 'no_increment_at_checked_samples'
    return result


def record_drift(diagnosis, details):
    """Use the existing protected-frame gate, never infer drift from magnitude alone."""
    if not isinstance(details, dict) or not details.get('instance') or type(details.get('frame')) is not int:
        return
    if not all(_number(details.get(k)) for k in ('translation_mm','rotation_deg')):
        return
    diagnosis['protected_drift'] = {k:details.get(k) for k in (
        'frame','instance','parent_occurrence','translation_mm','rotation_deg')}
    diagnosis['findings'].insert(0,'protected_frame_drift')
    diagnosis['repair_plan'].insert(0, dict(reason='protected_frame_drift',
        recommendation='核对首个越界实例与所属基准之间的定位配合，优先检查漏配合和错误的柔性设置，保持其他实例不动。'))


def summarize(trials):
    """Report recurring first-hit pairs with exact occurrence names per direction."""
    seen = {}
    findings = []
    for trial in trials:
        for code in (trial.get('diagnosis') or {}).get('findings', []):
            if code not in findings:
                findings.append(code)
        if trial.get('status') != 'clash':
            continue
        for item in _rows(trial.get('affected_pairs')):
            names = _parts(item)
            if names:
                key = (1 if trial['requested_mm']>0 else -1, names)
                seen.setdefault(key,set()).add(trial['run_id'])
    repeated = [dict(sign=sign,parts=list(pair),runs=len(runs)) for (sign,pair),runs in seen.items() if len(runs)>1]
    return dict(findings=findings, repeated_first_hit_pairs=repeated[:8], repeated_pair_count=len(repeated),
                root_cause_proven=False, automatic_write_allowed=False, automatic_retry=False,
                review='按方向复核重复出现的零件对。各次依据及修复建议见 verification.trials[].diagnosis。')
