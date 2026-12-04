"""Repair and re-solve the recorded 12-component SOLIDWORKS hydraulic tutorial."""
import hashlib
import json
import math
import uuid

from .. import assembly_constraints as ac, connection_trials as trials
from . import core, coupled_motion


ID = 'hydraulic-cross-layer-hinge'
SIGNATURE = '2ad6abf422bf63cd02e1668ade35e45cb13de8dccebd0ced080a6da7030a7e53'
STUDY = 'Motion Study 1'
PLOT = {'study': STUDY, 'plot_id': 69, 'plot_name': 'Plot1'}
ROD = 'piston male-1'
TUBE = 'piston female-1'
LINKAGE = 'top linkage-1'
PIN = LINKAGE + '/connector-3'


def signature(survey):
    components, mates = survey.get('components', []), survey.get('mates', [])
    if (survey.get('inventory_complete') is not True or len(components) != 12 or len(mates) != 18
            or any(m.get('suppressed') is not False or m.get('error') != 0 or m.get('warning') for m in mates)):
        return None
    names = {c['component_id']: c['instance'] for c in components}
    if len(names) != len(set(names.values())) or not {ROD, TUBE, LINKAGE, PIN} <= set(names.values()):
        return None

    def vector(values):
        return tuple(round(x * 1e8) for x in values)

    def entity(e):
        g = e.get('geometry') or e.get('constraint_geometry') or {}
        return (names.get(e.get('component_id'), 'assembly-root'), e.get('reference_type_name'),
                g.get('kind'), vector(g.get('axis_global', [])), vector(g.get('reference_point_global_m', [])))

    rows = {
        'components': sorted((c['instance'], c.get('document_type'), names.get(c.get('parent_component_id')),
                              c.get('subassembly_solving'), c.get('fixed_component'), vector(c['transform'][:12]))
                             for c in components),
        'mates': sorted((m['native_feature_id'], m['name'], m['type'], m.get('alignment'),
                         [entity(e) for e in m['entities']]) for m in mates),
        'nonlinear': sorted((n['native_feature_id'], n['kind'], n['minimum_distance_m'], n['maximum_distance_m'])
                            for n in survey.get('nonlinear_constraints', [])),
        'studies': [(s['name'], s['type'], s['duration_s'], s['fps'], s['time_s']) for s in survey.get('studies', [])],
    }
    return hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def option(survey):
    try:
        observed = signature(survey)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if observed == SIGNATURE:
        return {'candidate_id': ID, 'scope': 'verified_hydraulic_tutorial_signature',
                'plot_to_remove': PLOT, 'motion_study': STUDY, 'expected_added_mates': 1}
    return None


def require(condition, reason):
    if not condition:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED', '液压跨层铰链验收证据未通过。', {'reason': reason})


def binding(survey, parts, first, second, kind):
    a, b = parts[first], parts[second]
    matches = [m for m in survey['mates'] if m['type'] == 1 and
               {e['component_id'] for e in m['entities']} == {a, b}]
    require(len(matches) == 1, 'native_material_axis_not_unique')
    axis = matches[0]['entities'][0]['geometry']
    return {'component_a': a, 'component_b': b, 'kind': kind, 'axis_global': axis['axis_global'],
            'reference_point_global_m': axis['reference_point_global_m']}


def preview_payload(survey):
    require(option(survey) is not None, 'observed_tutorial_assembly_signature_differs')
    components = {c['instance']: c for c in survey['components']}
    parts = {n: c['component_id'] for n, c in components.items()}
    hinge = binding(survey, parts, ROD, PIN, 'revolute')
    axis = hinge['axis_global']
    choices = [(a, b) for a in components[ROD]['planes'] for b in components[LINKAGE]['planes']
               if b.get('reference_owner_component_id') == parts[PIN]
               and abs(ac.dot(a['axis_global'], axis)) > 1 - 1e-8
               and ac.dot(a['axis_global'], b['axis_global']) < -1 + 1e-8
               and abs(ac.dot(axis, [x - y for x, y in zip(a['reference_point_global_m'],
                                                          b['reference_point_global_m'])])) < 1e-8]
    require(len(choices) == 1, 'opposed_coplanar_bearing_faces_not_unique')
    a, b = choices[0]
    goal = {**hinge, 'component_b': parts[LINKAGE], 'instance_a': ROD, 'instance_b': LINKAGE}
    action = {'kind': 'coincident', 'component_a': parts[ROD], 'component_b': parts[LINKAGE],
              'reference_a': a['native_reference'], 'reference_b': b['native_reference'],
              'reference_kind_a': 'planar_face', 'reference_kind_b': 'planar_face'}
    return {'goals': [goal], 'actions': [action], 'motion_plot_removal': PLOT,
            'reference_state_signature': survey['reference_state_signature']}


def propose(engine, task):
    tid = task['task_id']
    engine._require_session(tid)
    if task['phase'] != 'constraint_review_ready' or task.get('connection_batch_history'):
        raise core.StopBatch('TASK_NOT_READY_FOR_PLAN')
    session = engine.sessions[tid]
    payload = preview_payload(session.connection_survey)

    def operation():
        native = session.call('_preview_assembly_connections', model_id=session.model,
                              proposal_json=json.dumps(payload, ensure_ascii=False))
        require(native['expected_added_mates'] == 1 and native['motion_plot_removal'] == PLOT
                and native['write_dispatched'] is False, 'native_plot_or_axial_mate_preview_changed')
        review = {'motion_plot_removal': PLOT, 'axial_mate': {'kind': 'coincident',
                  'material_instances': [ROD, PIN], 'root_instances': [ROD, LINKAGE]},
                  'verification': {'study': STUDY, 'duration_s': 5, 'fps': 25, 'frames': 126}}
        task.update(phase='awaiting_confirmation', plan_token=uuid.uuid4().hex, plan_token_revoked=False,
                    proposal={**native, 'hydraulic_hinge': True, 'actions': payload['actions'], 'review': review},
                    next_action={'tool': 'execute_mechanism_task', 'arguments': {'task_id': tid},
                                 'instruction': '说明将从副本移除历史曲线 Plot1、保留原 Motion 算例、补一项铰链轴向定位。请取得具体执行确认。'})
        core.write(session.folder / '液压铰链原生预演.json', task['proposal'])
    return engine._submit(task, 'planning', operation)


def measure(frames, poses, hinge, slide):
    revolute = trials.bind(hinge, poses)
    actuator = trials.bind(slide, poses)
    hinge_rows = [trials.measure(revolute, frame) for frame in frames]
    slide_rows = [trials.measure(actuator, frame) for frame in frames]
    offsets = [row['axial_displacement_m'] for row in slide_rows]
    return {
        'hinge_valid_at_all_frames': all(row['passed'] for row in hinge_rows),
        'actuator_valid_at_all_frames': all(row['passed'] for row in slide_rows),
        'hinge_maximum_axial_mm': 1000 * max(abs(row['axial_displacement_m']) for row in hinge_rows),
        'hinge_maximum_twist_deg': math.degrees(max(abs(row['signed_twist_rad']) for row in hinge_rows)),
        'actuator_range_mm': 1000 * (max(offsets) - min(offsets)),
        'actuator_signed_final_mm': 1000 * (offsets[-1] - offsets[0]),
    }


def verify(task, session, applied):
    from .motion_tasks import pose_snapshot, require_same_poses
    removal = applied.get('motion_plot_removal') or {}
    require(applied['added_mates'] == 1 and len(session.result_inspection['mates']) == 19
            and removal.get('removed_plot_id') == PLOT['plot_id']
            and removal.get('study_states_preserved') is True and removal.get('mate_parameters_preserved') is True,
            'applied_axial_mate_or_plot_mismatch')
    survey = session.connection_survey
    components = session.result_inspection['components']
    require_same_poses(pose_snapshot(survey['components']), pose_snapshot(components), 'hydraulic_repair_initial_pose')
    poses = {c['component_id']: c['transform'] for c in components}
    names = {c['instance']: c['component_id'] for c in components}
    hinge = binding(survey, names, ROD, PIN, 'revolute')
    slide = binding(survey, names, ROD, TUBE, 'cylindrical')
    run_id = uuid.uuid4().hex
    run = session.call('run_user_study', model_id=session.model, study=STUDY, run_id=run_id, duration_s=5, output_fps=25)
    core.write(session.folder / '液压铰链Motion回执.json', run)
    require(run.get('run_id') == run_id and run.get('solver_status') == run.get('sampling_status') == 'completed'
            and run.get('restoration_status') == 'restored' and run.get('frames') == 126,
            'native_hydraulic_motion_not_completed')
    folder = core.no_links(session.runtime / 'runs' / run_id)
    folder.relative_to(core.no_links(session.runtime))
    csv = core.no_links(folder / 'component-poses.csv')
    frame_manifest = core.read(folder / 'solve.json')
    require(frame_manifest.get('poses_sha256', '').replace('-', '').lower() == core.digest(csv),
            'native_pose_artifact_digest_mismatch')
    frames = coupled_motion.samples(csv, poses, 126, 25)
    require_same_poses({k: v[:12] for k, v in poses.items()}, {k: v[:12] for k, v in frames[0].items()}, 'hydraulic_frame_zero')
    evidence = measure(frames, poses, hinge, slide)
    passed = (evidence['hinge_valid_at_all_frames'] and evidence['actuator_valid_at_all_frames']
              and evidence['hinge_maximum_axial_mm'] <= .001 and 2.7 <= evidence['hinge_maximum_twist_deg'] <= 2.75
              and 201.0 <= evidence['actuator_range_mm'] <= 201.2 and evidence['actuator_signed_final_mm'] < -201.0)
    proof = {**evidence, 'declared_scope_passed': passed, 'motion_verified': passed, 'frames': 126,
             'scope': 'hydraulic_sample_joint_motion', 'run_id': run_id, 'pose_artifact': str(csv),
             'clock_and_pose_restoration': run['restoration_status'], 'mated_parts': [ROD, PIN],
             'reference_actuator': TUBE, 'motion_plot_removal': removal}
    task['verification'] = proof
    core.write(session.folder / '液压铰链运动验收.json', proof)
    require(passed, 'hydraulic_sample_joint_motion_failed')
    task.update(phase='verified', next_action={'tool': 'finish_mechanism_task', 'arguments': {'task_id': task['task_id']},
                'instruction': '报告铰链转角、轴向窜动和液压缸行程。经用户确认可保留已核验的成果副本。'})
