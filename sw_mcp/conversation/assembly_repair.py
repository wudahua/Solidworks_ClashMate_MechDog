"""Explicit standalone changes to an owned assembly and its saved checkpoint."""
import json
import uuid

from . import core, task_execution
from .. import connection_mate_changes
from ..bridge import CadError


def propose(engine, task, requests, independentize_mirrors):
    task_id = task['task_id']
    engine._require_session(task_id)
    if task['phase'] not in {'constraint_review_ready', 'awaiting_confirmation'} or task.get('connection_batch_history'):
        raise core.StopBatch('TASK_NOT_READY_FOR_PLAN', '请在装配体检副本中单独规划装配改造。')
    session = engine.sessions[task_id]
    survey = getattr(session, 'connection_survey', None)
    if (getattr(session, 'selected_assembly_layer', None) or task.get('assembly_sequence_id')
            or not isinstance(survey, dict) or survey.get('inventory_complete') is not True):
        raise core.StopBatch('PARAMETER_NOT_APPLICABLE', '装配改造须在装配根范围使用完整配合清单。')

    changes = []
    affected_pairs = []
    if requests is not None:
        try:
            _, changes = connection_mate_changes.prepare(survey, requests, allow_lock_rotation=True)
            names = {c['component_id']: c['instance'] for c in survey['components']}
            mates = {m['native_feature_id']: m for m in survey['mates']}
            for change in changes:
                refs = mates[change['native_feature_id']].get('entities') or []
                components = [names.get(ref.get('component_id')) for ref in refs]
                if len(components) != 2 or any(not name for name in components) or components[0] == components[1]:
                    raise ValueError('mate_change_requires_observed_component_pair')
                field = 'lock_rotation' if change['action'] == 'set_lock_rotation' else 'suppressed'
                affected_pairs.append({'name': change['name'], 'components': components, 'action': change['action'],
                                       f'before_{field}': change['before'], f'after_{field}': change['after']})
        except (ValueError, TypeError, KeyError) as error:
            raise core.StopBatch('MATE_CHANGE_REVIEW_REQUIRED', '请从本次体检中选择身份明确的基础配合，复核受影响的零件对。',
                                 {'reason': str(error), 'write_dispatched': False}) from error

    operation_kind = 'independentize_mirrors' if independentize_mirrors else 'change_existing_mates'
    previous = {k: task.get(k) for k in ('phase', 'proposal', 'plan_token', 'plan_token_revoked', 'next_action')}

    def operation():
        try:
            plan = session.call('_preview_assembly_repair', model_id=session.model,
                                proposal_json=json.dumps({'mate_changes': changes}, ensure_ascii=False),
                                independentize_mirrors=independentize_mirrors)
        except CadError as error:
            if error.code != 'ASSEMBLY_REPAIR_SCOPE_UNVERIFIED' or session.unknown:
                raise
            task.update(previous)
            task['assembly_repair_review'] = {'code': error.code, 'message': str(error),
                                              'diagnostics': error.diagnostics, 'write_dispatched': False}
            return
        task.pop('assembly_repair_review', None)
        task.pop('assembly_plan_review', None)
        task.pop('assembly_plan_snapshot', None)
        proposal = {**plan, 'task_operation': operation_kind, 'affected_component_pairs': affected_pairs}
        task.update(phase='awaiting_confirmation', plan_token=uuid.uuid4().hex, plan_token_revoked=False,
                    proposal=proposal, next_action={'tool': 'execute_mechanism_task', 'arguments': {'task_id': task_id},
                        'instruction': '说明受影响的零件对或镜向特征及实例，取得明确同意后执行。核验范围是装配状态，运动需另行验证。'})
        core.write(session.folder/'装配改造方案.json', proposal)

    return engine._submit(task, 'planning_assembly_repair', operation)


def propose_component_setup(engine, task, request):
    task_id = task['task_id']
    engine._require_session(task_id)
    session = engine.sessions[task_id]
    if (task['phase'] not in {'constraint_review_ready', 'awaiting_confirmation'} or task.get('connection_batch_history')
            or task.get('assembly_sequence_id') or getattr(session, 'selected_assembly_layer', None)):
        raise core.StopBatch('TASK_NOT_READY_FOR_PLAN', '请在根装配体检中单独规划接地和柔性化。')
    previous = {k: task.get(k) for k in ('phase', 'proposal', 'plan_token', 'plan_token_revoked', 'next_action')}

    def operation():
        try:
            plan = session.call('_preview_component_setup', model_id=session.model, **request)
        except CadError as error:
            if error.code != 'COMPONENT_SETUP_UNVERIFIED' or session.unknown:
                raise
            task.update(previous)
            task['assembly_repair_review'] = {'code': error.code, 'message': str(error),
                                              'diagnostics': error.diagnostics, 'write_dispatched': False}
            return
        expected = [(request['ground_component_id'], 'ground')] if request['ground_component_id'] else []
        expected += [(cid, 'make_flexible') for cid in request['flexible_subassembly_ids']]
        if ([(c['component_id'], c['action']) for c in plan['component_changes']] != expected
                or plan.get('write_dispatched') is not False or plan.get('motion_verified') is not False):
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED', '组件设置预演回执与申请范围不符。')
        for key in ('assembly_repair_review','assembly_plan_review','assembly_plan_snapshot'):
            task.pop(key, None)
        proposal = {**plan, 'task_operation': 'component_setup'}
        protected = plan.get('protected_configurations') or []
        instruction = '用实例名称说明哪个零件接地、哪些子装配将柔性求解，并取得明确确认。通过后核对副本重开，运动另行验证。'
        if protected:
            instruction += '说明只修改当前配置及要保护的其他配置。'
        task.update(phase='awaiting_confirmation', plan_token=uuid.uuid4().hex, plan_token_revoked=False,
                    proposal=proposal, next_action={'tool': 'execute_mechanism_task', 'arguments': {'task_id': task_id},
                        'instruction': instruction})
        core.write(session.folder/'组件设置方案.json', proposal)

    return engine._submit(task, 'planning_assembly_repair', operation)


def require_component_setup_readback(changes, components):
    observed = {c['component_id']: c for c in components}
    for change in changes:
        component = observed.get(change['component_id'], {})
        verified = (component.get('fixed_component') is True if change['action']=='ground'
                    else type(component.get('subassembly_solving')) is int and component['subassembly_solving']==1)
        if component.get('instance') != change['instance'] or not verified:
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED', '成果检查点的组件设置没有通过独立读回。')


def execute(engine, task, token, confirmed, scope_confirmed, alignment_confirmed):
    task_id = task['task_id']
    engine._require_session(task_id)
    if confirmed is not True or scope_confirmed is not True:
        raise core.StopBatch('CONFIRMATION_REQUIRED', '须明确确认装配改造方案及涉及的实例范围。')
    if alignment_confirmed is not False:
        raise core.StopBatch('PARAMETER_NOT_APPLICABLE', '装配改造方案没有初态对齐选项。')
    task_execution.require_plan_token(task, token)
    task.update(execution_consumed=True, confirmation={'confirmed': True, 'scope_confirmed': True})
    engine.save(task)

    def operation():
        session = engine.sessions[task_id]
        proposal = task['proposal']
        if proposal['task_operation'] == 'component_setup':
            note = session.call('_apply_component_setup', plan_id=proposal['plan_id'], confirmed=True)
            core.write(session.folder/'组件设置原生核对.json', note)
            protected = proposal.get('protected_configurations') or []
            if protected and (note.get('other_configurations_verified') is not True
                              or note.get('configuration') != proposal['configuration']
                              or note.get('protected_configurations') != protected):
                raise core.StopBatch('CONNECTION_EVIDENCE_FAILED', '组件设置缺少已确认的其他配置核验。')
            if (not all(note.get(k) is True for k in ('component_setup_verified','mate_inventory_verified',
                    'reopened_verified','source_files_unchanged','dependent_files_unchanged'))
                    or note.get('added_mates') != 0 or note.get('motion_verified') is not False
                    or note.get('component_changes') != proposal['component_changes']):
                raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','组件设置回执与已确认的改动不一致。')
            session.capture_applied_result()
            require_component_setup_readback(note['component_changes'],session.result_inspection['components'])
            session.committed=True
            session.import_restored=False
            task.update(phase='verified', verification={'declared_scope_passed':True,'scope':'component_setup',**note},
                        next_action={'tool':'finish_mechanism_task','arguments':{'task_id':task_id},
                            'instruction':'核对接地和柔性状态，并按用户意图保留已重开的装配成果。此回执只认证组件设置。'})
            return
        note = session.call('_apply_assembly_repair', plan_id=proposal['plan_id'], confirmed=True)
        core.write(session.folder/'装配改造原生核对.json', note)
        if (not all(note.get(k) is True for k in ('mate_inventory_verified', 'poses_references_fixed_flags_verified',
                                               'reopened_verified', 'source_files_unchanged'))
                or note.get('added_mates') != 0 or note.get('motion_verified') is not False
                or note.get('mate_changes') != proposal['mate_changes']
                or note.get('mirror_feature_ids') != [m['native_feature_id'] for m in proposal['mirror_features']]
                or note.get('independent_occurrences') != proposal['independent_occurrences']):
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED', '改造回执与已确认的装配变更不一致。')
        session.capture_applied_result()
        lock_edits = [change for change in proposal['mate_changes'] if change['action'] == 'set_lock_rotation']
        if lock_edits:
            replacements = note.get('replaced_native_feature_ids', [])
            require_lock_readback(lock_edits, replacements, session.result_inspection['mates'])
        session.committed = True
        session.import_restored = False
        task.update(phase='verified', verification={'declared_scope_passed': True,
                    'scope': proposal['task_operation'], **note},
                    next_action={'tool': 'finish_mechanism_task', 'arguments': {'task_id': task_id},
                        'instruction': '核对改造范围和重开回执。经确认保留成果后，用成果副本继续体检、补配合或运动验证。'})

    return engine._submit(task, 'applying_assembly_repair', operation)


def require_lock_readback(edits, replacements, mates):
    expected = {change['native_feature_id']: change for change in edits}
    mapped = {}
    targets = set()
    current = {mate['native_feature_id']: mate for mate in mates}
    for row in replacements:
        old, new = row.get('requested'), row.get('replacement')
        if (old not in expected or old in mapped or type(new) is not int or new <= 0
                or new in expected or new in targets or old in current):
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED', '同心锁旋转的原生特征替换映射与确认方案不符。')
        mapped[old] = new
        targets.add(new)
    for old, change in expected.items():
        native = current.get(mapped.get(old, old)) or {}
        lock = native.get('rotation_lock_observation') or {}
        if (native.get('name') != change['name'] or native.get('type') != 1 or native.get('suppressed') is not False
                or lock.get('status') != 'observed' or lock.get('locked') is not change['after']):
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED', '保存重开后的同心锁态未通过独立读回。')
