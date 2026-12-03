"""Bounded repair and native aperture verification for the recorded 49/101 sample."""
import hashlib
import json
import math
import uuid

from .. import assembly_connections as joints, connection_mate_changes
from . import aperture, core, mate_motion
from .task_engine import short_name


ID = 'four-finger-101'
SIGNATURE = 'ecdd4ea40f1df39f05c33c5c0f8e4bec65b958a35f1eae57780a8e2c126b7bc4'
TARGETS = (485., 494.)
STROKES = (5., 7.5)
SUPPORTS = ('零件6-3', '零件16-1', '零件3-4')
OUTPUTS = tuple(f'零件9-{index}' for index in range(1, 5))


def identification(survey):
    components, mates = survey.get('components', []), survey.get('mates', [])
    report = {'candidate_id': ID, 'component_count': len(components) if isinstance(components,list) else None,
              'mate_count': len(mates) if isinstance(mates,list) else None,
              'expected_signature': SIGNATURE, 'matched': False}
    if survey.get('inventory_complete') is not True:
        return {**report, 'reason': 'inventory_incomplete'}
    if report['component_count'] != 49 or report['mate_count'] != 101:
        return {**report, 'reason': 'inventory_counts_differ'}
    try:
        names = {row['component_id']: short_name(row['instance']) for row in components}
        if len(names) != 49 or len(set(names.values())) != 49:
            return {**report, 'reason': 'component_identity_not_unique'}

        def normal(values):
            return [round(v * 10_000_000) for v in values]

        component_rows = sorted((names[row['component_id']], row['fixed_component'], normal(row['transform'][:12]))
                                for row in components)
        mate_rows = []
        for mate in mates:
            if mate['error'] or mate['warning'] or type(mate['suppressed']) is not bool:
                return {**report, 'reason': 'mate_state_unverified', 'mate_name':mate['name'],
                        'error':mate['error'], 'warning':mate['warning'], 'suppressed':mate['suppressed']}
            entities = []
            for entity in mate['entities']:
                geometry = entity.get('geometry') or entity.get('constraint_geometry')
                if not geometry:
                    return {**report, 'reason':'mate_geometry_unavailable','mate_name':mate['name'],
                            'component_id':entity.get('component_id'),'geometry_status':entity.get('geometry_status')}
                entities.append((names[entity['component_id']], entity['reference_kind'], geometry['kind'],
                                 normal(geometry['axis_global']), normal(geometry['reference_point_global_m']),
                                 normal([geometry.get('cylinder_radius_m') or 0, geometry.get('circle_radius_m') or 0])))
            lock = (mate.get('rotation_lock_observation') or {}).get('locked')
            mate_rows.append((mate['name'], mate['type'], mate['alignment'], mate['suppressed'], lock, sorted(entities)))
        if len({m[0] for m in mate_rows}) != 101:
            return {**report, 'reason':'mate_name_not_unique'}
        payload = json.dumps((component_rows, sorted(mate_rows)), ensure_ascii=False, separators=(',', ':'))
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError) as error:
        return {**report,'reason':'survey_field_unreadable','error_type':type(error).__name__,'message':str(error)[:256]}
    observed=hashlib.sha256(payload.encode('utf-8')).hexdigest()
    return {**report,'observed_signature':observed,'matched':observed==SIGNATURE,
            'reason':'exact_match' if observed==SIGNATURE else 'signature_differs'}


def signature(survey):
    return identification(survey).get('observed_signature')


def option(survey):
    return reviewed_option(identification(survey))


def reviewed_option(review):
    if review['matched']:
        return {'candidate_id': ID, 'source_component_count': 49, 'source_mate_count': 101,
                'expected_added_mates': 8, 'suppressed_mates': ['重合57'], 'target_openings_mm': list(TARGETS),
                'stroke_limits_mm': list(STROKES), 'four_jaw_sample_only': True}
    return None


def require(condition, reason):
    if not condition:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED', '四指爪验收证据未通过。', {'reason': reason})


def preview_payload(survey):
    review=identification(survey)
    if not review['matched']:
        raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED', '当前原生装配调查与已验四指爪样本不匹配。',
                             {'required_candidate': ID, 'write_dispatched': False, **review})
    selected = {short_name(c['instance']): c for c in survey['components']}
    body, shaft, disk = (selected[name]['component_id'] for name in ('零件1-1', '零件15-1', '零件10-2'))
    mate, = [row for row in survey['mates'] if row['name'] == '重合57']
    virtual, changes = connection_mate_changes.prepare(survey, [{'native_feature_id': mate['native_feature_id'], 'suppressed': True}])
    intents = [{'component_a': shaft, 'component_b': body, 'kind': 'cylindrical', 'axis_hint': [0, 0, -1]}]
    intents.extend({'component_a': selected[name]['component_id'], 'component_b': body, 'kind': 'rigid'} for name in SUPPORTS)
    plan = joints.plan(virtual, intents)
    expected = ['concentric', 'distance', 'distance', 'distance', 'parallel', 'distance', 'distance']
    require(plan.get('status') == 'plan_ready' and [a['kind'] for a in plan['actions']] == expected,
            'verified_sample_positioning_plan_changed')
    guide, *positioning = plan['actions']
    for side, name, radius in (('a', '零件15-1', .012), ('b', '零件1-1', .015)):
        surfaces = selected[name]['cylinders']
        require(any(g['native_reference'] == guide['reference_' + side] and abs(g['cylinder_radius_m'] - radius) <= 1e-8
                    for g in surfaces), 'verified_sample_guide_face_changed')

    def angle(a, plane_a, b, plane_b, expected_degrees):
        parts = [selected[a], selected[b]]
        refs = []
        for part, name in zip(parts, (plane_a, plane_b)):
            choices=[f for f in part['completion_planes'] if f['feature']==name]
            require(len(choices)==1, 'verified_sample_angle_plane_missing_or_ambiguous')
            refs.append(choices[0])
        value = math.acos(max(-1, min(1, joints.ac.dot(*(r['axis_global'] for r in refs)))))
        require(abs(math.degrees(value) - expected_degrees) <= .00001, 'verified_sample_angle_changed')
        return {'kind': 'angle', 'component_a': parts[0]['component_id'], 'component_b': parts[1]['component_id'],
                'reference_a': refs[0]['native_reference'], 'reference_b': refs[1]['native_reference'],
                'reference_kind_a': 'datum_plane', 'reference_kind_b': 'datum_plane', 'value': value}

    distances = [a['value'] for a in positioning if a['kind'] == 'distance']
    require(all(abs(a-b) <= 1e-8 for a,b in zip(distances, (.0635, .34, .0375, .0375, .0275))),
            'verified_sample_distances_changed')
    stop = angle('零件10-2', '右视基准面', '零件1-1', '上视基准面', 7.662255660766051)
    jaw = angle('零件14-2', '上视基准面', '零件9-4', '上视基准面', 47.56349683017924)
    plan['actions'] = [guide, stop, *positioning[:-1], jaw]
    plan['goals'][-1]['added_action_count'] = 1
    plan['mate_changes'] = changes
    plan['reference_state_signature'] = survey['reference_state_signature']
    return plan


def propose(engine, task):
    from .constraint_inventory import require_write_scope
    require_write_scope(task)
    tid = task['task_id']
    engine._require_session(tid)
    session = engine.sessions[tid]
    if task['phase'] not in {'constraint_review_ready', 'awaiting_confirmation'} or task.get('assembly_sequence_id') or task.get('connection_batch_history'):
        raise core.StopBatch('TASK_NOT_READY_FOR_PLAN')
    if getattr(session, 'selected_assembly_layer', None):
        raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED')
    payload = preview_payload(session.connection_survey)

    def operation():
        native = session.call('_preview_assembly_connections', model_id=session.model, proposal_json=json.dumps(payload, ensure_ascii=False))
        require(native.get('expected_added_mates') == 8 and native.get('write_dispatched') is False, 'verified_sample_preview_mismatch')
        names = {c['component_id']: short_name(c['instance']) for c in session.connection_survey['components']}
        review = []
        for action in payload['actions']:
            row = {'kind': action['kind'], 'parts': [names[action['component_a']], names[action['component_b']]]}
            if action['kind'] == 'angle':
                row['angle_deg'] = math.degrees(action['value'])
            if action['kind'] == 'distance':
                row['distance_mm'] = 1000 * action['value']
            review.append(row)
        task.pop('assembly_plan_review', None)
        task.pop('connection_transaction', None)
        task.update(phase='awaiting_confirmation', plan_token=uuid.uuid4().hex, plan_token_revoked=False,
                    proposal={**native, 'sample_id': ID, 'actions': payload['actions'],
                              'action_review': review, 'target_openings_mm': list(TARGETS), 'probe_strokes_mm': list(STROKES)},
                    next_action={'tool': 'execute_mechanism_task', 'arguments': {'task_id': tid},
                                 'instruction': '说明这8项补配合、只压缩重合57、5和7.5毫米开合与回位标准。用户确认后用当前令牌执行。'})
        core.write(session.folder / '四指样本原生预演.json', task['proposal'])
    return engine._submit(task, 'planning', operation)


def verify(task, session, applied):
    from .motion_tasks import group_directions, motion_direction_binding, require_same_poses, pose_snapshot

    require(applied.get('added_mates') == 8 and len(session.result_inspection['mates']) == 109,
            'verified_sample_applied_mate_count')
    require_same_poses(pose_snapshot(session.connection_survey['components']), pose_snapshot(session.result_inspection['components']),
                       'four_finger_sample_applied_start')
    parts = {short_name(c['instance']): c for c in session.result_inspection['components']}
    drive_id = parts['零件10-2']['component_id']
    require(session.call('_prepare_owned_snapshot_restore', model_id=session.model)['model_context_verified'],
            'verified_sample_model_context')
    faces = group_directions(mate_motion.component_geometry(session, drive_id, 'planar_normal'), 'linear')
    drives = [row for row in faces if row['axis_global'][2] > .999999]
    require(len(drives)==1,'verified_sample_drive_face_missing_or_ambiguous')
    drive=drives[0]
    reference = parts['零件1-1']
    binding = motion_direction_binding(drive, {'motion': 'linear', 'reverse_direction': True})
    require(binding['expected_sign_about_selected_native_axis'] == -1, 'verified_sample_closing_direction')
    import_inspection = session.initial_inspection
    session.initial_inspection = session.result_inspection
    try:
        card = aperture.bind(session, {'drive': drive, 'reference': reference, 'axis_global': drive['axis_global']},
                             list(TARGETS), list(OUTPUTS), 'axis_min')
        card.update(probe_strokes_mm=list(STROKES),
                    stationary_instance_names=[parts[name]['instance'] for name in SUPPORTS],
                    linked_drive_instance=parts['零件15-1']['instance'])
        task['proposal']['aperture_validation'] = card
        session.temporary_motion_created = True
        result = aperture.run(session, {'aperture_validation': card, 'direction_binding': binding}, drive, reference,
                              strokes=STROKES, require_clear_probe_cycle=True)
    finally:
        session.initial_inspection = import_inspection
    passed = result['declared_scope_passed']
    task.update(phase='verified' if passed else 'verification_failed', verification={**result, 'sample_id': ID},
                next_action={'tool': 'finish_mechanism_task', 'arguments': {'task_id': task['task_id']},
                             'instruction': '报告原生开合和回位结果。仅用户明确要求保留且验证通过时传 keep_result=true。'})
