"""Remove repeated diagnostic inventories from presentation, never from admission."""
from . import core


def kept_result_scope(task):
    proposal=task.get('proposal') or {}
    verification=task.get('verification') or {}
    if proposal.get('hydraulic_hinge') or proposal.get('task_operation') in {
            'assign_part_materials','change_existing_mates','independentize_mirrors','component_setup','paired_rotary_cycle',
            'loop-hinge-replace'}:
        return verification.get('scope')
    if proposal.get('aperture_validation'):
        return proposal['aperture_validation']['scope']
    if task.get('task_kind')=='assembly_constraints':
        return 'verified_declared_basic_joint_small_trials_not_global_DOF_or_full_travel'
    return 'verified_declared_motion_or_concentric_scope_not_whole_mechanism_or_DOF'


def conclusions(value):
    """Present independent conclusions without upgrading narrow validation."""
    v=value.get('verification') or {};f=value.get('finish') or {}
    mechanism=v.get('working_stroke') or v.get('driven_loop_review') or v.get('paired_output_review') or v.get('opposed_output_review')
    oc=v.get('output_certification')
    ti=v.get('trajectory_interference')
    declared=v.get('declared_scope_passed')
    whole=v.get('whole_assembly_declared_targets_passed')
    if value.get('task_kind')=='assembly_constraints' and (value.get('proposal') or {}).get('completion_scope')=='declared':
        whole=None
    status=lambda passed:'pass' if passed is True else 'fail' if passed is False else 'not_verified'
    if v.get('opposed_output_review'):
        output_val=status(v['opposed_output_review'].get('kinematics_passed'))
        output_basis='declared_primary_input_and_outputs'
    elif isinstance(oc,dict):
        output_val=status(oc.get('output_certified'))
        output_basis='declared_outputs_sampled_trial'
    elif mechanism:
        output_val=status(declared)
        output_basis='declared_primary_input_and_outputs'
    else:
        output_val='not_verified'
        output_basis='no_complete_output_contract_verified'
    ti_status='not_checked'
    fc=None
    if isinstance(ti,dict):
        ti_status='clash_detected' if ti.get('clash_detected') else 'pass' if ti.get('status') in {'clean','pass_no_new_or_increased_clash'} else str(ti.get('status') or 'unknown')
        fc=ti.get('first_clash') if isinstance(ti.get('first_clash'),dict) else None
    shots=v.get('keyframe_screenshots') if isinstance(v.get('keyframe_screenshots'),dict) else None
    result={'declared_scope_validation':status(declared),
            'driver_direction_validation':status(v.get('direction_verified_about_selected_native_axis')),
            'whole_assembly_declared_joints':status(whole),
            'mechanism_output_validation':output_val,
            'mechanism_output_basis':output_basis,
            'trajectory_interference_validation':ti_status,
            'restoration_status':f.get('restoration_status') or (f.get('restoration') or {}).get('restoration_status') or 'not_verified',
            'cleanup_status':f.get('cleanup_status','not_finished'),
            'whole_travel_certified':False,'global_DOF_certified':False,'contact_or_force_validated':False,
            'instruction':'驱动移动或轨迹有效不能代替声明输出联动；仅按本次范围和证据报告结论。'}
    if fc is not None:
        result.update(first_clash_frame=fc.get('first_clash_frame'),
                      safe_travel_before_first_clash=fc.get('safe_travel_before_first_clash'),
                      safe_travel_unit=fc.get('travel_unit'))
    if shots is not None:
        result['keyframe_screenshot_count']=shots.get('captured_count',0)
    return result


def present(value):
    value['validation_conclusions']=conclusions(value)
    from .managed_wait import MAX_CALL_WAIT_S
    value['native_wait_policy']={'managed_call_maximum_wait_s':MAX_CALL_WAIT_S,'native_operation_cancelled_on_expiry':False,
        'repeated_dispatch_allowed':False,'heartbeat_is_native_progress_proof':False,'duration_is_estimate':False}
    record=core.Path(value['directory'])/'任务状态.json'
    def pointer(path):return {'full_record_path':str(record),'json_pointer':path,'scope':'presentation_only_full_evidence_retained'}
    transaction=value.get('connection_transaction')
    if isinstance(transaction,dict) and 'payloads' in transaction:
        transaction.pop('payloads')
        transaction['frozen_payloads']=pointer('/connection_transaction/payloads')
    scope=value.get('scope_review')
    if isinstance(scope,dict):
        resolved=value.get('requires_stationary_scope_review') is False
        if resolved:
            value['scope_review']={'status':'historical_scope_review_resolved_by_current_plan',
                                   'active_blocker':False,**pointer('/scope_review')}
        else:
            compact={k:v for k,v in scope.items() if k not in {'pair_issues','constraint_inventory','stationary_preparation','assembly_constraint_review'}}
            compact['pair_issues']=[{**{k:r.get(k) for k in ('input','output','code','message')},
                                      'diagnostic_details':pointer('/scope_review/pair_issues/'+str(i)+'/diagnostics')}
                                     for i,r in enumerate(scope.get('pair_issues',[]))]
            inventory=scope.get('constraint_inventory') or {}
            compact['constraint_inventory']={k:v for k,v in inventory.items() if k!='components'}
            compact['constraint_inventory']['components']=[{**{k:c.get(k) for k in ('component_id','instance','fixed_component','category','remaining_DOF','stationary_during_motion_verified')},
                'native_constraint_state':(c.get('constraint_state') or {}).get('native_name')} for c in inventory.get('components',[])]
            compact['constraint_inventory']['full_details']=pointer('/scope_review/constraint_inventory')
            preparation=scope.get('stationary_preparation') or {}
            compact['stationary_preparation']={k:v for k,v in preparation.items() if k!='candidates'}
            compact['stationary_preparation']['candidate_instances']=[c['instance'] for c in preparation.get('candidates',[])]
            compact['full_details']=pointer('/scope_review')
            value['scope_review']=compact
    proposal=value.get('proposal') or {}
    recommendation=proposal.get('recommendation') or {}
    completion=recommendation.get('constraint_completion')
    if isinstance(completion,dict):
        recommendation['constraint_completion']={k:v for k,v in completion.items() if k in {'scope','status','uncompleted_components','write_dispatched','fixed_states_preserved'}}
        recommendation['constraint_completion'].update(action_count=len(completion.get('actions',[])),
            duplicate_detailed_actions_inlined=False,execution_actions_json_pointer='/proposal/actions',
            **pointer('/proposal/recommendation/constraint_completion'))
    if value.get('phase')=='planning' and value.get('blocking_code'):
        value['prior_scope_blocking_code']=value.pop('blocking_code')
        value['scope_review_status']='planning_current_intent_not_a_new_scope_rejection'
    return value
