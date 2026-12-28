"""Bounded rotary/linear dialogue workflow; geometry recommendations do not infer intent."""
import hashlib,json,math,time,uuid,re
from pathlib import Path
from .task_engine import TaskEngine,ConversationSession,core,matching_components,mechanical_choices
from . import mate_motion,startup_gate,source_integrity,task_execution,task_progress
from sw_mcp.native_grid import require_grid,MINIMUM_INTERVALS
from . import motion_diagnosis


def incomplete_travel_review(run, parameters, proposal, session_layers=None):
    """Summarize native coverage without inferring a physical stop position."""
    fd=run.get('failure_diagnostics') or {}
    axis=fd.get('time_axis') or {}
    first,last=axis.get('first_time_s'),axis.get('last_time_s')
    duration=parameters['duration_s']
    expected,observed=axis.get('expected_count'),axis.get('actual_count')
    rate=parameters['speed']*(6 if parameters['motion']=='rotary' else 1)
    requested_travel=rate*duration
    unit='deg' if parameters['motion']=='rotary' else 'mm'
    matched_prefix=(axis.get('finite') is True and axis.get('strictly_increasing') is True
                    and axis.get('configuration_changed_during_native_solve') is False
                    and expected==round(duration*parameters['output_fps'])+1
                    and type(observed) is int and 1<observed<expected
                    and all(type(v) in (int,float) and math.isfinite(v) for v in (first,last))
                    and abs(first)<=1e-7 and 0<last<duration
                    and type(axis.get('maximum_grid_error_s')) in (int,float)
                    and 0<=axis['maximum_grid_error_s']<=1e-7)
    comparison_available=(matched_prefix and run.get('restoration_status')=='restored'
          and run.get('source_files_unchanged') is True and type(parameters.get('reverse_direction')) is bool
          and proposal.get('initial_state')=='saved' and not proposal.get('working_stroke_validation'))
    stop_obs=run.get('stop_frame_observation') or fd.get('stop_frame_observation')
    measured_travel=None
    measured_status='not_sampled_on_incomplete_grid'
    if isinstance(stop_obs,dict):
        dc=stop_obs.get('driven_component') if isinstance(stop_obs.get('driven_component'),dict) else {}
        if type(dc.get('signed_travel')) in (int,float) and math.isfinite(dc['signed_travel']):
            measured_travel=dc['signed_travel']
            measured_status='sampled_at_last_native_frame'
        elif parameters['motion']=='linear' and type(dc.get('translation_mm')) in (int,float) and math.isfinite(dc['translation_mm']):
            measured_travel=dc['translation_mm']
            measured_status='sampled_magnitude_at_last_native_frame'
        elif parameters['motion']=='rotary' and type(dc.get('rotation_deg')) in (int,float) and math.isfinite(dc['rotation_deg']):
            measured_travel=dc['rotation_deg']
            measured_status='sampled_magnitude_at_last_native_frame'
    review={'requested_duration_s':duration,'last_native_time_s':last,
            'requested_frames':expected,'observed_frames':observed,
            'travel_unit':unit,
            'requested_commanded_travel':requested_travel,
            'nominal_commanded_travel_at_last_frame':round(rate*last,9) if matched_prefix else None,
            'measured_travel':measured_travel,'measured_travel_status':measured_status,
            'cause_status':'not_proven','direction_comparison':{
                'status':'separate_task_option' if comparison_available else 'not_suggested_for_this_evidence',
                'original_task_retried':False,'reverse_result_can_satisfy_original_task':False,
                **({'requested_reverse_direction':not parameters['reverse_direction'],
                    'requires_finished_restored_original_task':True,'requires_matching_assembly_and_initial_pose':True,
                    'requires_new_confirmation':True,
                    'instruction':'恢复并正常收尾后，可另行确认同装配初态、轴线、参考和预算的反向对照。比较原生帧与测得姿态；相同停时不能定位死点或证明配合锁死。'}
                  if comparison_available else {})}}
    if isinstance(stop_obs,dict):
        review['stop_frame_observation']=stop_obs
        review['solver_termination_diagnostics']={
            'native_solver_stop_reason_api_available':False,
            'cross_run_stop_point_variance_possible':True,
            'variance_note':'SOLIDWORKS Motion 数值求解器在逼近限位/几何边界时的截断帧可能跨会话波动；单一停止时刻不构成确定性阻挡点证明，请结合停帧实测位移、停帧干涉增量、停帧配合健康与停帧截图综合判断。',
        }
    snap=fd.get('native_motor_snapshot') or fd.get('registered_native_motor_before_calculate') or {}
    if (isinstance(snap,dict)
            and snap.get('status')=='native_feature_identity_and_parameters_observed'
            and snap.get('identity_fallback_used') is True):
        review['motor_identity_assessment']={
            'status':'resolved_via_exact_name_id_fallback',
            'persistent_reference_invalid_is_expected_for_motion_motors':True,
            'motor_parameters_observed':True,
            'likely_cause_of_truncation':False,
            'note':'SOLIDWORKS Motion 马达特征不支持持久引用读回属于已知原生行为，已通过精确名称+原生特征ID核实马达参数，不是求解截断的直接原因。',
        }
    if isinstance(session_layers,dict):
        drive_name=((proposal.get('drive') or {}).get('component_name')
                    or (proposal.get('selected_drive') or {}).get('component_name')
                    or proposal.get('component_name') or '')
        ref_name=((proposal.get('reference') or {}).get('component_name')
                  or (proposal.get('selected_drive') or {}).get('reference_name')
                  or proposal.get('reference_name') or '')
        if isinstance(drive_name,str) and isinstance(ref_name,str) and drive_name and ref_name:
            for layer in session_layers.get('layers') or []:
                if layer.get('solving_mode')!=1 or not layer.get('instance'):
                    continue
                prefix=layer['instance']+'/'
                if not (drive_name.startswith(prefix) and ref_name.startswith(prefix)):
                    continue
                pair_set={drive_name[len(prefix):],ref_name[len(prefix):]}
                fdef=layer.get('flexible_definition') or {}
                if parameters['motion']=='linear':
                    lims=fdef.get('distance_limits') or []
                    keys=('minimum_distance_m','distance_m','maximum_distance_m',1000.0,'limit_distance')
                else:
                    lims=fdef.get('angle_limits') or []
                    keys=('minimum_angle_rad','current_angle_rad','maximum_angle_rad',180.0/math.pi,'limit_angle')
                lo_k,cur_k,hi_k,scale,kind=keys
                for lim in lims:
                    comps=lim.get('components') or []
                    if (len(comps)!=2 or set(comps)!=pair_set or lim.get('assembly_root_indices')
                            or lim.get('suppressed') is not False or lim.get('error',0)!=0 or lim.get('warning')):
                        continue
                    lo,cur,hi=lim.get(lo_k),lim.get(cur_k),lim.get(hi_k)
                    if not all(type(v) in (int,float) and math.isfinite(v) for v in (lo,cur,hi)) or not lo<=cur<=hi:
                        continue
                    low_m=round((cur-lo)*scale,6)
                    high_m=round((hi-cur)*scale,6)
                    smaller=min(low_m,high_m)
                    if smaller<requested_travel:
                        nominal_stop=review.get('nominal_commanded_travel_at_last_frame')
                        actual_stop=abs(measured_travel) if type(measured_travel) in (int,float) and math.isfinite(measured_travel) else None
                        exceeds_margin=bool((nominal_stop is not None and nominal_stop>smaller) or (actual_stop is not None and actual_stop>smaller))
                        clue_note=f'文档中该限位副一侧余量仅约 {smaller} {unit}，小于请求行程 {requested_travel} {unit}；建议优先在余量内缩小行程复测，或核对另一方向行程余量（不直接证明求解停止根因）。'
                        if exceeds_margin:
                            clue_note+=' 注意：本次观测到的停时/实测位移已超过该文档余量，说明仅凭子装配文档余量不能解释实际停止点。'
                        review['observed_limit_margin_clue']={
                            'kind':kind,
                            'native_feature_id':lim.get('native_feature_id'),
                            'document_lower_margin':low_m,
                            'document_upper_margin':high_m,
                            'smaller_margin':smaller,
                            'requested_travel':requested_travel,
                            'unit':unit,
                            'exceeds_smaller_document_margin':True,
                            'stop_exceeds_document_margin':exceeds_margin,
                            'scope':'advisory_document_observation_not_proven_solver_stop_cause',
                            'instruction':clue_note,
                        }
                        break
                if 'observed_limit_margin_clue' in review:
                    break
    return review


def prepare_limits():
    """Public card limits, also consumed by gear admission. No CAD inspection."""
    grid={'minimum_intervals':MINIMUM_INTERVALS,'duration_times_fps_must_be_integer':True}
    return {
        'assembly_constraints':{'maximum_top_level_components':128,'maximum_connection_goals':8,'maximum_added_mates':64,
            'maximum_total_component_nodes':128,'subassembly_scope':'resolved_external_native_rigid_only',
            'nested_component_edits_allowed':True,'internal_edit_scope':'one_unique_external_rigid_document_per_transaction',
            'readonly_structure_maximum_components':500,'readonly_structure_page_size':16,'readonly_structure_does_not_authorize_writes':True,
            'internal_scope_parameter':'plan.assembly_scope_hint','automatic_recursive_completion':False,'internal_fixed_flags_use_parent_frame':True,
            'internal_fixed_flag_source':'owning_assembly_document_not_root_context_IsFixed',
            'whole_assembly_mode':{'maximum_expanded_goals':128,'maximum_total_added_mates':512,'maximum_goals_per_native_batch':8,'maximum_added_mates_per_native_batch':64,'complete_declared_component_coverage_required':True,'failure_restore_import_checkpoint':True},
            'native_motion_study_solved':False,'saved_pose_model_context_only':True,
            'translation_trial_m':.0001,'rotation_trial_deg':.05,'global_DOF_certified':False},
        'motion':{'maximum_duration_s':5,'minimum_output_fps':5,'maximum_output_fps':120,'maximum_frames':601,
            'bounded_flexible_trial_maximum_components':256,
            'aperture_cycle':{'target_parameter':'plan.target_openings_mm','outputs':4,'maximum_input_travel_mm':20,
                'duration_s':4,'output_fps':10,'target_semantics':'two_maximum_opposed_gaps_in_initial_gap_order'},
            'working_stroke_validation':{'parameter':'plan.validated_assembly_task_id','requires_exact_kept_verified_flat_mechanism':True,
                'motion':'linear','maximum_input_travel_mm':20,'maximum_component_translation_mm':50,'maximum_component_rotation_deg':15,
                'jaw_cycle':{'option':'plan.verify_jaw_cycle','duration_s':4,'output_fps':10,'maximum_one_way_mm':10,
                             'requires_opposed_toothed_plates':True,'speed_is_round_trip_mean_mm_s':True},
                'design_full_travel_certified':False,'contact_force_certified':False},**grid},
        'concentric':{'motion':'rotary','speed_rpm':12,'duration_s':1,'allowed_output_fps':[30],'maximum_frames':31},
        'gear_transmission':{'motion':'rotary','maximum_speed_rpm':60,'maximum_duration_s':2,
            'allowed_output_fps':[30,60],'maximum_frames':121,'minimum_travel_must_be_zero':True,**grid},
        'external_gear_pair':{'motion':'rotary','maximum_speed_rpm':60,'maximum_duration_s':2,
            'minimum_output_fps':5,'maximum_output_fps':120,'maximum_frames':241,'minimum_travel_must_be_zero':True,
            'plan_native_grid_confirmation_required':True,'future_native_grid_guaranteed':False,**grid}}


def environment_prepare_limits(environment):
    """Explain the distinction between low-level ceilings and dialogue cards."""
    return {**environment,'budget_matrix':{**environment.get('budget_matrix',{}),'managed_tasks':prepare_limits()},
            'budget_matrix_scope':'new_solve_is_low_level_ceiling_managed_tasks_have_separate_card_limits',
            'sampling_fps_confirmation':'prepare_validates_request_plan_confirms_exact_native_grid_no_interpolation'}


def parameters(motion,speed,duration,fps,reverse,minimum):
    if motion not in {'rotary','linear'}:raise core.StopBatch('INVALID_MOTION_TYPE')
    for n in (speed,duration,minimum):
        if type(n) not in (int,float) or not math.isfinite(n):raise core.StopBatch('INVALID_MOTION_PARAMETERS')
    if not 0<speed<=(6000 if motion=='rotary' else 500) or not 0<duration<=5 or type(fps) is not int or not 5<=fps<=120 or duration*fps>600 or type(reverse) is not bool:
        raise core.StopBatch('INVALID_MOTION_PARAMETERS','对话验证限5秒、601帧；速度单位为rpm或mm/s。')
    require_grid(duration,fps)
    expected=speed*duration*(6 if motion=='rotary' else 1)
    if not 0<=minimum<=expected:raise core.StopBatch('INVALID_MINIMUM_TRAVEL')
    return dict(motion=motion,speed=speed,duration_s=duration,output_fps=fps,reverse_direction=reverse,
                minimum_travel=minimum or expected*.95,expected_travel=expected,
                speed_unit='rpm' if motion=='rotary' else 'mm/s',travel_unit='deg' if motion=='rotary' else 'mm')


def prepare_inputs(path,task_kind='motion',motion='rotary',speed=12,duration_s=1,
                   output_fps=30,reverse_direction=False,minimum_travel=0):
    """Read-only admission shared by owner dispatch and direct task preparation.

    Validate parameters before the path, as in the original task handler. No
    lease, task record, executor, COM call or startup-gate mutation belongs here.
    The task handler repeats this check so direct calls cannot bypass admission.
    """
    if task_kind not in {'motion','concentric','gear_transmission','external_gear_pair','assembly_constraints'}:raise core.StopBatch('INVALID_TASK_KIND')
    if task_kind=='assembly_constraints' and (motion!='rotary' or speed!=12 or duration_s!=1 or output_fps!=30 or reverse_direction is not False or minimum_travel!=0):
        raise core.StopBatch('CONNECTION_INTENT_INVALID','配合体检不使用马达参数，须保留默认值；具体连接目标在plan填写。')
    if task_kind=='concentric' and (motion!='rotary' or speed!=12 or duration_s!=1 or output_fps!=30 or reverse_direction is not False or minimum_travel!=0):
        raise core.StopBatch('CONCENTRIC_FIXED_CARD_PARAMETERS','圆边首版固定12rpm、1秒30fps；不静默忽略其他运动参数。')
    settings=parameters(motion,speed,duration_s,output_fps,reverse_direction,minimum_travel) if task_kind in {'motion','gear_transmission','external_gear_pair'} else None
    if task_kind in {'gear_transmission','external_gear_pair'}:
        limits=prepare_limits()[task_kind]
        fps_allowed=output_fps in limits['allowed_output_fps'] if 'allowed_output_fps' in limits else limits['minimum_output_fps']<=output_fps<=limits['maximum_output_fps']
        if motion!='rotary' or speed>limits['maximum_speed_rpm'] or duration_s>limits['maximum_duration_s'] or not fps_allowed or minimum_travel!=0:
            detail=('泵模板gear_transmission限旋转、60rpm、2秒、30/60fps。' if task_kind=='gear_transmission' else
                    '普通外齿轮external_gear_pair限旋转、60rpm、2秒、整数5–120fps；时长与输出帧须对齐，plan仍须核验并确认原生精确网格。')
            raise core.StopBatch('GEAR_PARAMETERS_INVALID',detail+'minimum_travel保留默认0，验证完整目标角度。',
                {'task_kind':task_kind,'limits':limits,'requested':{'motion':motion,'speed':speed,'duration_s':duration_s,'output_fps':output_fps,'minimum_travel':minimum_travel},'cad_dispatched':False,'job_created':False})
    if task_kind in {'gear_transmission','external_gear_pair'}:
        settings.pop('minimum_travel')
        settings.update(requested_minimum_travel=minimum_travel,
                        verification_criterion='full_signed_input_waveform_and_external_ratio_not_minimum_travel',
                        signed_target_travel_deg=settings['expected_travel']*(-1 if reverse_direction else 1),
                        input_waveform_tolerance_deg=.1,external_ratio_tolerance_deg=1e-4)
    if not Path(path).is_absolute():raise core.StopBatch('INVALID_ASSEMBLY_PATH','需要装配体绝对路径，由AI定位。')
    assembly=core.no_links(Path(path))
    if not assembly.is_file() or assembly.suffix.lower()!='.sldasm':raise core.StopBatch('INVALID_ASSEMBLY_PATH')
    return assembly,settings


def validate_prepare_arguments(arguments):
    """Map schema-checked public names to the shared admission defaults."""
    fields=('task_kind','motion','speed','duration_s','output_fps','reverse_direction','minimum_travel')
    validate_gear_hints(arguments.get('task_kind','motion'),arguments.get('moving_component_hint',''),arguments.get('reference_component_hint',''))
    return prepare_inputs(arguments.get('assembly_path',''),**{k:arguments[k] for k in fields if k in arguments})

def validate_gear_hints(kind,moving,reference):
    if kind=='gear_transmission' and (moving not in {'','长轴'} or reference not in {'','泵体'}):
        raise core.StopBatch('GEAR_ROLE_SELECTION_REQUIRED','首版泵模板自动推荐长轴输入及泵体参考；其他名称不被静默忽略。')


def direction_key(row,motion):
    axis=mate_motion.unit(row['axis_global'])
    # Parallel plane normals are equivalent motor directions. Cylinder axes must also share a line.
    sign=next((1 if x>0 else -1 for x in axis if abs(x)>1e-8),1)
    canonical=[x*sign for x in axis]
    point=row['reference_point_global_m'];along=sum(x*y for x,y in zip(point,canonical))
    line=[x-along*y for x,y in zip(point,canonical)] if motion=='rotary' else []
    return tuple(round(x,7) for x in canonical+line)


def group_directions(rows,motion):
    grouped={}
    for row in rows:grouped.setdefault(direction_key(row,motion),[]).append(row)
    out=[]
    for key,items in sorted(grouped.items()):
        # Entity IDs may change between copies. For linear directions prefer
        # an actually available native face with the canonical axis sign;
        # never synthesize/flip an entity normal or silently change the axis.
        def order(row):
            a=mate_motion.unit(row['axis_global'])
            positive=next((x>0 for x in a if abs(x)>1e-8),True)
            return ((0 if positive else 1) if motion=='linear' else 0,-row.get('area_m2',0),row['entity_id'])
        items.sort(key=order)
        out.append({**items[0],'equivalent_direction_face_count':len(items),
            'grouping_scope':'same_axis_line' if motion=='rotary' else 'parallel_plane_normal_only'})
    return out


def pose_snapshot(components):
    return {c['component_id']:c['transform'][:12] for c in components}


def motion_direction_binding(drive,settings):
    reverse=settings['reverse_direction'];sign=-1 if reverse else 1
    result={'requested_reverse_direction':reverse,'native_reverse_direction':reverse,
        'expected_sign_about_selected_native_axis':sign,'measurement_axis_global':drive.get('axis_global'),
        'conversion':'unchanged_rotary_axis'}
    if settings['motion']!='linear':return result
    # verify_motion_preservation reports signed travel about the analytic
    # surface axis. The motor follows the topological face normal instead.
    from .coupled_motion import choose
    binding=choose({'component_a':drive['component_id'],'component_b':'direction-only',
                    'axis_global':drive['axis_global']},[drive])
    result.update(native_reverse_direction=reverse != binding['positive_trial_reverse'],
        native_face_normal_global=binding['native_face_normal_global'],
        conversion='selected_analytic_axis_to_oriented_native_face_before_solve')
    return result


def expected_direction_sign(drive,settings):
    return motion_direction_binding(drive,settings)['expected_sign_about_selected_native_axis']


def require_same_poses(expected,actual,stage):
    if expected.keys()!=actual.keys():raise core.StopBatch('INITIAL_POSE_COMPONENT_SCOPE_CHANGED',stage)
    translation=rotation=0
    for key,a in expected.items():
        b=actual[key]
        if len(a)!=12 or len(b)!=12 or any(not math.isfinite(x) for x in a+b):raise core.StopBatch('INVALID_INITIAL_POSE')
        translation=max(translation,math.sqrt(sum((a[i]-b[i])**2 for i in range(9,12))))
        rotation=max(rotation,math.acos(max(-1,min(1,(sum(a[i]*b[i] for i in range(9))-1)/2))))
    proof={'stage':stage,'components':len(expected),'maximum_translation_m':translation,'maximum_rotation_rad':rotation,
        'translation_tolerance_m':1e-7,'rotation_tolerance_rad':1e-6,'passed':translation<=1e-7 and rotation<=1e-6}
    if not proof['passed']:raise core.StopBatch('INITIAL_POSE_MISMATCH','机械起点发生变化；已保留诊断，不从漂移初态继续。',proof)
    return proof


def paired_branch_snapshot(row,components):
    evidence=row.get('axis_evidence') or {}
    if evidence.get('shared_document_instances')!=2:
        return None
    root=evidence['occurrence'].split('/')[0]
    held={c['component_id']:c['instance'] for c in components
          if not c['instance'].startswith(root+'/') or c.get('subassembly_solving')==1
          or c.get('parent_document_fixed_component') is True and c['instance'].startswith(evidence['occurrence']+'/')}
    paths={c['path'] for c in components}
    return dict(branch=root,protected=held,files={p:core.digest(core.no_links(Path(p))) for p in paths})


def paired_branch_check(state,grid):
    if not state['protected'] or not state['files'] or len(grid)<2:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','缺少未驱动侧、文档或运动帧。')
    worst_mm=worst_deg=0.
    for i,frame in enumerate(grid):
        for key,name in state['protected'].items():
            a,b=grid[0][key],frame[key]
            mm=1000*math.dist(a[9:12],b[9:12])
            deg=math.degrees(math.acos(max(-1,min(1,(sum(x*y for x,y in zip(a[:9],b[:9]))-1)/2))))
            if not (mm<=.01 and deg<=.01):
                raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','机架或非驱动支链发生运动。',
                    dict(frame=i,instance=name,translation_mm=mm,rotation_deg=deg))
            worst_mm=max(mm,worst_mm)
            worst_deg=max(deg,worst_deg)
    changed=[Path(p).name for p,h in state['files'].items() if core.digest(core.no_links(Path(p)))!=h]
    if changed:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','子装配或零件文件发生变化。',dict(files=changed))
    return dict(branch=state['branch'],protected_count=len(state['protected']),frames=len(grid),
                maximum_translation_mm=worst_mm,maximum_rotation_deg=worst_deg,
                child_files_unchanged=True,output_certified=False)


def _pose_delta(a,b):
    return (1000*math.dist(a[9:12],b[9:12]),
            math.degrees(math.acos(max(-1,min(1,(sum(x*y for x,y in zip(a[:9],b[:9]))-1)/2)))))


def _relative_pose(parent,child):
    # SolidWorks MathTransform row-vector convention:
    # R_world = R_local * R_parent => R_local = R_world * R_parent^T
    # t_world = t_local * R_parent + t_parent => t_local = (t_world - t_parent) * R_parent^T
    dx,dy,dz=child[9]-parent[9],child[10]-parent[10],child[11]-parent[11]
    r=[child[i*3]*parent[j*3]+child[i*3+1]*parent[j*3+1]+child[i*3+2]*parent[j*3+2] for i in range(3) for j in range(3)]
    t=[dx*parent[j*3]+dy*parent[j*3+1]+dz*parent[j*3+2] for j in range(3)]
    return r+t


def flexible_branch_snapshot(row,components,root_path=None):
    """Capture grounded frame, local base, same-document peers, and all child file hashes."""
    evidence=row.get('axis_evidence') or {}
    occurrence=evidence.get('occurrence')
    if not occurrence:
        return None
    by_id={c['component_id']:c for c in components}
    target_row=next((c for c in components if c.get('instance')==occurrence),None)
    target_doc=(target_row or {}).get('path')
    root_fixed={c['component_id'] for c in components if not c.get('parent_component_id') and c.get('fixed_component') is True}
    def under_grounded_frame(c):
        cur=c
        while cur:
            pid=cur.get('parent_component_id')
            if not pid:return cur['component_id'] in root_fixed
            parent=by_id.get(pid)
            if not parent:return False
            if parent.get('subassembly_solving')==0:
                cur=parent;continue
            if parent.get('subassembly_solving')==1 and cur.get('parent_document_fixed_component') is True:
                cur=parent;continue
            return False
        return False
    parent_id=(target_row or {}).get('parent_component_id')
    parent_row=by_id.get(parent_id) if parent_id else None
    same_flex_parent=bool(parent_row and parent_row.get('subassembly_solving')==1)
    same_doc_peers=[c for c in components
                    if target_doc and c.get('instance')!=occurrence and c.get('subassembly_solving')==1
                    and str(c.get('path','')).lower()==str(target_doc).lower()]
    coupled_peer_prefixes=[c['instance']+'/' for c in same_doc_peers
                           if same_flex_parent and c.get('parent_component_id')==parent_id]
    peer_prefixes=[c['instance']+'/' for c in same_doc_peers
                   if not (same_flex_parent and c.get('parent_component_id')==parent_id)]
    occ_id=(target_row or {}).get('component_id')
    held={};local_bases={}
    for c in components:
        inst=c['instance']
        if under_grounded_frame(c) or any(inst==p[:-1] or inst.startswith(p) for p in peer_prefixes):
            held[c['component_id']]=inst
        elif occ_id and c.get('parent_component_id')==occ_id and c.get('parent_document_fixed_component') is True:
            local_bases[c['component_id']]=inst
    ancestor_flex=[c['instance'] for c in components
                   if c.get('subassembly_solving')==1 and occurrence.startswith(c['instance']+'/')]
    excluded_peers={p[:-1] for p in peer_prefixes}|{p[:-1] for p in coupled_peer_prefixes}
    other_flex=[c['instance'] for c in components
                if c.get('subassembly_solving')==1 and c['instance']!=occurrence
                and not occurrence.startswith(c['instance']+'/')
                and c['instance'] not in excluded_peers]
    root_norm=str(Path(root_path).resolve()).lower() if root_path else None
    paths={c['path'] for c in components if c.get('path') and (not root_norm or str(Path(c['path']).resolve()).lower()!=root_norm)}
    return dict(occurrence=occurrence,occurrence_id=(target_row or {}).get('component_id'),
                protected=held,local_bases=local_bases,
                peer_shared_occurrences=[p[:-1] for p in peer_prefixes],
                coupled_shared_peers=[p[:-1] for p in coupled_peer_prefixes],
                ancestor_flexible_branches=ancestor_flex,
                other_flexible_branches=other_flex,
                files={p:core.digest(core.no_links(Path(p))) for p in sorted(paths)})


def flexible_branch_check(state,grid,components=None):
    if not state or not state['protected'] or not state['files'] or len(grid)<2:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','缺少柔性支链静止参考、子文件哈希或运动帧。')
    worst_mm=worst_deg=0.
    for i,frame in enumerate(grid):
        for key,name in state['protected'].items():
            if key not in frame or key not in grid[0]:
                raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','静止参考件不在运动采样帧中。',dict(instance=name))
            mm,deg=_pose_delta(grid[0][key],frame[key])
            if not (mm<=.01 and deg<=.01):
                raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','机架或同文档未驱动支链发生漂移。',
                    dict(frame=i,instance=name,translation_mm=mm,rotation_deg=deg))
            worst_mm=max(mm,worst_mm)
            worst_deg=max(deg,worst_deg)
    local_rel_mm=local_rel_deg=0.
    local_bases=state.get('local_bases') or {}
    occ_id=state.get('occurrence_id')
    if local_bases:
        if not occ_id or occ_id not in grid[0]:
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','柔性支链载体不在运动采样帧中。',dict(occurrence=state.get('occurrence')))
        rel0={}
        for key,name in local_bases.items():
            if key not in grid[0]:
                raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','局部基准件不在运动采样帧中。',dict(instance=name))
            rel0[key]=_relative_pose(grid[0][occ_id],grid[0][key])
        for i,frame in enumerate(grid):
            if occ_id not in frame:
                raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','柔性支链载体不在运动采样帧中。',dict(frame=i,occurrence=state.get('occurrence')))
            for key,name in local_bases.items():
                if key not in frame:
                    raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','局部基准件不在运动采样帧中。',dict(frame=i,instance=name))
                mm,deg=_pose_delta(rel0[key],_relative_pose(frame[occ_id],frame[key]))
                if not (mm<=.01 and deg<=.01):
                    raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','局部基准相对所属柔性子装配发生漂移。',
                        dict(frame=i,instance=name,parent_occurrence=state.get('occurrence'),translation_mm=mm,rotation_deg=deg))
                local_rel_mm=max(mm,local_rel_mm)
                local_rel_deg=max(deg,local_rel_deg)
    changed=[Path(p).name for p,h in state['files'].items() if core.digest(core.no_links(Path(p)))!=h]
    if changed:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','子装配或共享零件文件字节发生变化。',dict(files=changed))
    def branch_motion(names):
        rows=[]
        if not components or not names:return rows
        for branch in names:
            b_ids=[c['component_id'] for c in components if (c['instance']==branch or c['instance'].startswith(branch+'/')) and c['component_id'] in grid[0]]
            b_mm=b_deg=0.
            for frame in grid:
                for cid in b_ids:
                    mm,deg=_pose_delta(grid[0][cid],frame[cid])
                    b_mm=max(b_mm,mm);b_deg=max(b_deg,deg)
            rows.append(dict(instance=branch,max_translation_mm=round(b_mm,6),max_rotation_deg=round(b_deg,6),moved=b_mm>.01 or b_deg>.01))
        return rows
    return dict(occurrence=state['occurrence'],protected_count=len(state['protected']),
                local_base_count=len(local_bases),
                local_base_relative_max_translation_mm=round(local_rel_mm,6),
                local_base_relative_max_rotation_deg=round(local_rel_deg,6),
                peer_shared_occurrences=state['peer_shared_occurrences'],
                coupled_shared_peer_branches=branch_motion(state.get('coupled_shared_peers')),
                checked_child_file_count=len(state['files']),frames=len(grid),
                maximum_translation_mm=worst_mm,maximum_rotation_deg=worst_deg,
                child_files_unchanged=True,
                ancestor_flexible_branches=branch_motion(state.get('ancestor_flexible_branches')),
                other_flexible_branches=branch_motion(state.get('other_flexible_branches')),
                output_certified=False,whole_travel_certified=False,global_DOF_certified=False)


def resolve_declared_outputs(components,hints,drive_id):
    if type(hints) is not list or not hints or len(hints)>16 or any(type(h) is not str or not h.strip() for h in hints):
        raise core.StopBatch('CONNECTION_INTENT_INVALID','output_component_hints须为1至16个非空组件名称或实例路径。')
    resolved=[];seen=set()
    for raw in hints:
        hint=raw.strip()
        matches=matching_components(components,hint,None)
        if len(matches)!=1:
            raise core.StopBatch('COMPONENT_NAME_AMBIGUOUS','输出件提示未唯一匹配组件，请使用更具体的名称或实例路径。',
                {'hint':hint,'field':'output_component_hints','choices':mechanical_choices(components,hint,None)[:12]})
        comp=matches[0]
        if comp['component_id']==drive_id:
            raise core.StopBatch('CONNECTION_INTENT_INVALID','输出件不能与当前驱动件相同。',{'hint':hint,'instance':comp['instance']})
        if comp['component_id'] in seen:continue
        seen.add(comp['component_id'])
        resolved.append({'hint':hint,'component_id':comp['component_id'],'instance':comp['instance']})
    return resolved


def verify_declared_outputs(declared_outputs,grid,threshold_mm=.05,threshold_deg=.05):
    if not declared_outputs or len(grid)<2:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','缺少声明输出件或有效运动采样帧。')
    rows=[]
    for item in declared_outputs:
        cid=item['component_id']
        if cid not in grid[0]:
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','声明输出件不在运动采样帧中。',{'component_id':cid,'instance':item['instance']})
        max_mm=max_deg=0.;peak_frame=0
        for i,frame in enumerate(grid):
            if cid not in frame:
                raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','声明输出件在中间帧缺失。',{'frame':i,'component_id':cid,'instance':item['instance']})
            mm,deg=_pose_delta(grid[0][cid],frame[cid])
            if mm>max_mm or (mm==max_mm and deg>max_deg):peak_frame=i
            max_mm=max(max_mm,mm);max_deg=max(max_deg,deg)
        net_mm,net_deg=_pose_delta(grid[0][cid],grid[-1][cid])
        moved=max_mm>=threshold_mm or max_deg>=threshold_deg
        rows.append(dict(hint=item['hint'],component_id=cid,instance=item['instance'],
            max_translation_mm=round(max_mm,6),net_translation_mm=round(net_mm,6),
            max_rotation_deg=round(max_deg,6),net_rotation_deg=round(net_deg,6),
            peak_frame=peak_frame,moved=moved))
    all_moved=all(r['moved'] for r in rows)
    return dict(declared_output_count=len(rows),frames=len(grid),
                translation_threshold_mm=threshold_mm,rotation_threshold_deg=threshold_deg,
                outputs=rows,all_declared_outputs_moved=all_moved,output_certified=all_moved,
                certification_scope='declared_outputs_sampled_trial_only',
                whole_travel_certified=False,global_DOF_certified=False,contact_or_force_validated=False)


def bmp_to_png(bmp_path,png_path):
    """Convert uncompressed 24/32-bit Windows BMP to PNG using only Python stdlib."""
    import struct,zlib
    data=Path(bmp_path).read_bytes()
    if len(data)<54 or data[:2]!=b'BM':return False
    offset=struct.unpack_from('<I',data,10)[0]
    width,height=struct.unpack_from('<ii',data,18)
    bpp,comp=struct.unpack_from('<HI',data,28)
    if comp!=0 or bpp not in (24,32) or width<=0 or height==0:return False
    top_down=height<0;h=abs(height);step=bpp//8
    stride=((width*step+3)//4)*4
    if offset+stride*h>len(data):return False
    rows=[]
    for y in range(h):
        src_y=y if top_down else (h-1-y)
        start=offset+src_y*stride
        raw=data[start:start+width*step]
        rgb=bytearray(width*3)
        if step==3:
            rgb[0::3]=raw[2::3];rgb[1::3]=raw[1::3];rgb[2::3]=raw[0::3]
        else:
            rgb[0::3]=raw[2::4];rgb[1::3]=raw[1::4];rgb[2::3]=raw[0::4]
        rows.append(b'\x00'+bytes(rgb))
    def chunk(tag,payload):
        return struct.pack('>I',len(payload))+tag+payload+struct.pack('>I',zlib.crc32(tag+payload)&0xffffffff)
    ihdr=struct.pack('>IIBBBBB',width,h,8,2,0,0,0)
    png=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',ihdr)+chunk(b'IDAT',zlib.compress(b''.join(rows),6))+chunk(b'IEND',b'')
    Path(png_path).parent.mkdir(parents=True,exist_ok=True)
    Path(png_path).write_bytes(png)
    return True


def package_keyframe_screenshots(raw_shots,out_dir):
    if not isinstance(raw_shots,dict) or not raw_shots.get('images'):return None
    out_dir=Path(out_dir);out_dir.mkdir(parents=True,exist_ok=True)
    images=[]
    for item in raw_shots.get('images',[]):
        entry=dict(item)
        bmp=item.get('bmp_path')
        if item.get('status')=='captured' and bmp and Path(bmp).is_file():
            png=out_dir/(Path(bmp).stem+'.png')
            try:
                if bmp_to_png(bmp,png):
                    entry.update(png_path=str(png),png_sha256=core.digest(png),png_bytes=png.stat().st_size)
            except Exception as exc:
                entry['png_conversion_error']=type(exc).__name__
        images.append(entry)
    captured=sum(1 for x in images if x.get('status')=='captured')
    return {**raw_shots,'images':images,'captured_count':captured,
            'png_count':sum(1 for x in images if x.get('png_path')),
            'session_screenshot_dir':str(out_dir)}


def frame_zero(path):
    import csv
    result={}
    with Path(path).open(encoding='utf-8-sig',newline='') as f:
        for row in csv.DictReader(f):
            if int(row['frame'])!=0:continue
            if abs(float(row['time_s']))>1e-7 or row['component_id'] in result:raise core.StopBatch('INITIAL_FRAME_INVALID')
            result[row['component_id']]=[float(row['r'+str(i)+str(j)]) for i in range(3) for j in range(3)]+[float(row[k]) for k in ('x_m','y_m','z_m')]
    return result


class MotionSession(ConversationSession):
    task_kind='concentric'
    def restore(self):
        if getattr(self,'temporary_motion_created',False):
            if self.unknown:raise core.StopBatch('NATIVE_STATE_UNKNOWN')
            prepared=self.call('_prepare_owned_snapshot_restore',model_id=self.model)
            core.write(self.folder/'运动恢复准备.json',prepared)
            if prepared.get('model_context_verified') is not True or prepared.get('source_files_unchanged') is not True:
                self.unknown=True;raise core.StopBatch('RESTORE_NOT_VERIFIED')
        return super().restore()
    def rescan(self,hint=''):
        if self.task_kind=='assembly_constraints':
            from .connection_task import discover
            return discover(self)
        if self.task_kind=='external_gear_pair':
            from .external_gear_task import discover
            return discover(self)
        if self.task_kind=='gear_transmission':
            from .gear_transmission import discover
            return discover(self)
        if self.task_kind!='motion':return super().rescan(hint)
        inspection=self.call('inspect_model',model_id=self.model,detail_level='full')
        if self.initial_inspection is None:self.initial_inspection=inspection
        self.motion_inspection=inspection
        components=inspection['components']
        from . import roller_guide
        guide=roller_guide.review(inspection) if self.motion_parameters['motion']=='linear' else None
        auto_pair=guide if guide and not self.moving_hint and not self.reference_hint else {}
        moving=matching_components(components,self.moving_hint or auto_pair.get('moving_component_hint',''),False)
        reference_filter=None if self.reference_hint or auto_pair else True
        references=matching_components(components,self.reference_hint or auto_pair.get('reference_component_hint',''),reference_filter)
        if auto_pair and (len(moving)!=1 or len(references)!=1):raise core.StopBatch('COMPONENT_NAME_AMBIGUOUS')
        for values,text,fixed in [(moving,self.moving_hint,False),(references,self.reference_hint,reference_filter)]:
            if text and len(values)!=1:
                raise core.StopBatch('COMPONENT_NAME_AMBIGUOUS','请用名称、用途或实例后缀澄清。',
                    {'choices':mechanical_choices(components,text,fixed) or mechanical_choices(components,'',fixed),
                     'field':'reference_component_hint' if fixed else 'moving_component_hint'})
        if not references:raise core.StopBatch('REFERENCE_COMPONENT_SELECTION_REQUIRED','未找到唯一参考件，请按机械用途说明；不自动固定零件。',
            {'choices':mechanical_choices(components,'',None)})
        if len(moving)>20:raise core.StopBatch('MOVING_SCOPE_TOO_BROAD','浮动件超过20个，请以名称或用途缩小目标。')
        if len(references)>1:
            raise core.StopBatch('COMPONENT_NAME_AMBIGUOUS','存在多个固定参考件，请按机械用途说明参考件。',
                {'choices':mechanical_choices(components,'',True),'field':'reference_component_hint'})
        rows=[];kind='cylindrical_axis' if self.motion_parameters['motion']=='rotary' else 'planar_normal'
        for component in moving:
            if component['component_id']==references[0]['component_id']:continue
            if component.get('parent_component_id') and kind=='planar_normal':
                faces=mate_motion.component_geometry(self,component['component_id'],kind,linear_drive=True)
            elif component.get('parent_component_id') and kind=='cylindrical_axis':
                faces=mate_motion.component_geometry(self,component['component_id'],kind,rotary_drive=True)
            else:
                faces=mate_motion.component_geometry(self,component['component_id'],kind)
            for face in group_directions(faces,self.motion_parameters['motion']):
                rows.append({'drive':face,'reference':references[0],
                    'component_name':component['instance'],'reference_name':references[0]['instance'],
                    'axis_global':face['axis_global'],'axis_point_global_m':face['reference_point_global_m'],
                    'reason':'已核对浮动目标、参考件及原生几何；参考件未固定不代表不能相对测量，方向分组不证明机构运动相容。'})
                if self.motion_parameters['motion']=='linear' and 'face_normal_global' in face:
                    rows[-1].update(motor_direction_axis_global=face['axis_global'],native_face_normal_global=face['face_normal_global'],
                        motor_direction_axis_source='managed_selected_axis_converted_to_native_face_sense_before_solve')
        if not rows:raise core.StopBatch('NO_MOTION_DRIVE_CANDIDATE','未找到受支持的原生驱动面；不自动解除固定或补配合。')
        if self.motion_parameters['motion']=='linear':
            from .axis_guidance import annotate_linear_axes
            annotate_linear_axes(rows,inspection.get('mates',[]))
            if guide:roller_guide.annotate(rows,inspection)
            from . import opposed_jaws
            self.jaw_hint=opposed_jaws.recommend(inspection)
        if (kind in {'cylindrical_axis','planar_normal'} and len(moving)==1 and moving[0].get('parent_component_id')
                and moving[0]['parent_component_id']==references[0].get('parent_component_id')
                and any(c['component_id']==moving[0]['parent_component_id'] and c.get('subassembly_solving')==1
                        for c in components)):
            from .axis_guidance import annotate_flexible_axes
            self.assembly_layers=self.call('_survey_connection_layers',model_id=self.model)
            annotate_flexible_axes(rows,self.assembly_layers,motion=self.motion_parameters['motion'])
        self.motion_candidates=rows
        self.motion_signature=self.call('_circular_reference_state',model_id=self.model)['signature']
        return {'motion_candidates':rows,'geometry_complete':True,
            'scope':'floating_targets_with_explicit_reference_or_unique_fixed_reference',
            'studies':self.call('list_motion_studies',model_id=self.model)}


class MotionTaskEngine(TaskEngine):
    def __init__(self,project,work,runtime_base,session_factory=MotionSession):
        super().__init__(project,work,runtime_base,session_factory)

    def prepare(self,path,moving='',reference='',task_kind='motion',motion='rotary',speed=12,
                duration_s=1,output_fps=30,reverse_direction=False,minimum_travel=0,_sequence_binding=None):
        assembly,settings=prepare_inputs(path,task_kind,motion,speed,duration_s,output_fps,reverse_direction,minimum_travel)
        validate_gear_hints(task_kind,moving,reference)
        with self.lock:
            if self.prior_unfinished:raise core.StopBatch('PRIOR_TASK_UNCONFIRMED',diagnostics=self.prior_task_diagnostics())
            if self.active:raise core.StopBatch('TASK_SESSION_ACTIVE',diagnostics={'task_id':self.active})
            # Refuse contention before creating an active task that cannot own a CAD session.
            startup_gate.require_idle(self.work/'startup-check')
            tid=uuid.uuid4().hex;folder=self.work/('task-'+tid);folder.mkdir()
            t=dict(task_id=tid,directory=str(folder),source=str(assembly),**source_integrity.snapshot_record(assembly),
                task_kind=task_kind,motion_parameters=settings,moving_component_hint=moving,reference_component_hint=reference,
                phase='created',busy=False,closed=False,confirmation_required=True,automatic_write_retry=False,
                server_pid=__import__('os').getpid(),server_instance_id=self.server_instance_id)
            if _sequence_binding is not None:
                from .assembly_sequence import bind_new
                bind_new(self,t,_sequence_binding)
            self.tasks[tid]=t;self.active=tid
        def operation():
            def stage(status,message):
                task_progress.observe_stage(self,t,status,message)
            s=self.session_factory(self.project,folder/'session',self.runtime_base,moving=moving,reference=reference,on_stage=stage,
                on_progress=lambda value:task_progress.observe_call(self,t,value))
            s.task_kind=task_kind;s.motion_parameters=settings;self.sessions[tid]=s
            self._proposals(t,s.discover(assembly))
        return self._submit(t,'preparing',operation)

    def _proposals(self,t,value):
        if t.get('task_kind')=='assembly_constraints':
            from .connection_task import publish_review
            publish_review(self,t,value)
            from .assembly_sequence import after_prepare
            return after_prepare(self,t,self.sessions[t['task_id']])
        if t.get('task_kind')=='external_gear_pair':
            from .external_gears import public_card
            source_integrity.bind(t,self.sessions[t['task_id']]);suggestion=value['external_gear_pair']
            t.update(model_id=self.sessions[t['task_id']].model,phase='scope_review_required' if suggestion.get('requires_stationary_scope_review') else 'proposal_ready',**{**suggestion,'proposals':[public_card(p) for p in suggestion['proposals']]},
                next_action={'tool':'plan_mechanism_task','arguments':{'task_id':t['task_id']},
                    'instruction':'AI解释两轴、齿轮、键和固定支承推荐及比例依据；唯一方案自动采用推荐。只在角色或比例无法确定时用自然语言澄清，不让用户填写实体ID。'})
            if suggestion.get('requires_stationary_scope_review'):
                t['next_action']['instruction']='优先复用assembly_group_recommendation.assembly_intent_draft，向用户集中解释并澄清mechanical_questions；不要让用户逐个填组件名称或ID。草稿和局部约束路径不是机械意图或刚性证明，只有当前对话已明确的目标可直接用于填清单；未知归属须澄清，不能把剩余件全归静止。AI依据完整stationary/input/output三组互斥清单填写plan_mechanism_task的assembly_intent，只读生成最小补配合方案，取得当前具体方案确认后执行。initial_state=saved在确认后仅在副本移除非零历史算例并采用保存姿态建立新运动，不调用公共checkpoint/reset，也不证明历史零时刻。stationary_component_hints仅用于明确授权的固定简化，不等同于补配合。'
            if len(suggestion['proposals'])==1:t['next_action']['arguments']['candidate_id']=suggestion['proposals'][0]['candidate_id']
            return
        if t.get('task_kind')=='gear_transmission':
            source_integrity.bind(t,self.sessions[t['task_id']]);proposal=value['gear_transmission']
            t.update(model_id=self.sessions[t['task_id']].model,phase='proposal_ready',proposals=[{'candidate_id':'candidate-1',**proposal}],
                requires_selection=False,next_action={'tool':'plan_mechanism_task','arguments':{'task_id':t['task_id'],'candidate_id':'candidate-1'},
                    'instruction':'解释完整泵两侧推荐角色和反向1∶1比例；准备明确的解除固定、刚性连接、轴定位及齿轮方案，用户确认前不改写。'})
            return
        if t.get('task_kind')!='motion':return super()._proposals(t,value)
        source_integrity.bind(t,self.sessions[t['task_id']])
        rows=value['motion_candidates'];s=self.sessions[t['task_id']]
        t.update(model_id=s.model,phase='proposal_ready',proposals=[{'candidate_id':'candidate-'+str(i+1),
            **{k:r[k] for k in ['component_name','reference_name','axis_global','axis_point_global_m','reason']},
            **{k:r[k] for k in ('axis_evidence','recommended_from_native_mate_axis','motor_direction_axis_global','motor_direction_axis_source','native_face_normal_global') if k in r}}
            for i,r in enumerate(rows)],requires_selection=len(rows)!=1,scope_geometry_complete=True,
            geometry_scope=value['scope'],studies=value['studies'],
            next_action={'tool':'plan_mechanism_task','arguments':{'task_id':t['task_id']},
                'instruction':'解释推荐的组件、参考及方向；存在不同轴线时按机械用途澄清。'})
        preferred=[p for p in t['proposals'] if p.get('recommended_from_native_mate_axis')]
        t['suggested_candidate_id']=preferred[0]['candidate_id'] if len(preferred)==1 else None
        t['recommendation_scope']='native_joint_axis_hint_not_proven_allowed_motion_or_design_intent'
        if t['suggested_candidate_id']:
            t['next_action']['arguments']['candidate_id']=t['suggested_candidate_id']
            t['next_action']['instruction']='AI优先解释与原生同轴配合轴线一致的候选及其证据；该线索不等于自由度证明，不覆盖用户明确指定方向。确认具体试算方案后才execute。'
            if (preferred[0].get('axis_evidence') or {}).get('scope')=='roller_guide_trial_only':
                t['recommendation_scope']='roller_guide_trial_only'
                t['next_action']['instruction']='说明滚轮相切证据、限位与滑座参考。方向符号、允许行程和运动相容性未验证，确认目标及试算方案后才执行。'
        t.pop('component_selection',None)

    def plan(self,task_id,candidate_id='',moving_component_hint='',reference_component_hint='',initial_state='saved',alignment_mode='strict',
             gear_ratio_numerator=0,gear_ratio_denominator=0,input_shaft_hint='',output_shaft_hint='',input_gear_hint='',output_gear_hint='',stationary_component_hints=None,assembly_intent=None,connection_intent=None,rigid_groups=None,release_fixed_components=None,completion_scope='declared',assembly_scope_hint='',assembly_sequence='',auto_plan=False,group_seeds=None,
             verification_mode='independent_joint_trials',output_component_hints=None,initial_translation_limit_mm=.001,validated_assembly_task_id='',mate_changes=None,
             target_openings_mm=None,aperture_output_hints=None,aperture_tip_end='axis_min',coaxial_groups=None,continue_verified_batch=False,
             material_assignments=None,independentize_mirrors=False,component_setup=None,drive_recipe_path=None,verify_jaw_cycle=False,reassembled_motion=None):
        t=self.tasks[task_id]
        explore_linear_stroke=verification_mode=='linear_bidirectional'
        if explore_linear_stroke:
            from . import linear_exploration
            if (t.get('task_kind')!='motion' or initial_state!='saved'
                    or any(x is not None for x in (reassembled_motion,drive_recipe_path,target_openings_mm,aperture_output_hints))
                    or validated_assembly_task_id or candidate_id=='opposed-jaws' or verify_jaw_cycle or t.get('reassembled_motion')):
                raise core.StopBatch('CONNECTION_INTENT_INVALID','双向试算须单独用于已保存初态的直线驱动。')
            exploration=linear_exploration.settings(t['motion_parameters'])
            verification_mode='independent_joint_trials'  # mode consumed, never forwarded to a joint planner
        if reassembled_motion is not None:
            import inspect
            from . import reassembled
            values=locals()
            if any(values[k]!=param.default for k,param in inspect.signature(MotionTaskEngine.plan).parameters.items()
                   if k not in ('self','task_id','reassembled_motion')):
                raise core.StopBatch('PARAMETER_NOT_APPLICABLE','回装复验单独规划，不混用配合或其他运动选项。')
            return reassembled.resume(self,t,reassembled_motion)
        if t.get('reassembled_motion') and (not candidate_id or candidate_id!=t.get('suggested_candidate_id')
                                            or initial_state!='saved' or t.get('phase')!='proposal_ready'):
            raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','回装复验仅允许已绑定的唯一铰轴和保存初态。')
        if (t.get('selected_assembly_layer') or {}).get('limited_pivot_only') and (
                not connection_intent or candidate_id or assembly_sequence or continue_verified_batch or mate_changes
                or component_setup or independentize_mirrors or drive_recipe_path or material_assignments):
            raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','该层仅允许当前唯一同心补齐方案或已验证后的回装。')
        if type(verify_jaw_cycle) is not bool:
            raise core.StopBatch('PARAMETER_NOT_APPLICABLE','verify_jaw_cycle 须为布尔值。')
        if verify_jaw_cycle:
            params=t.get('motion_parameters') or {}
            if (not validated_assembly_task_id or t.get('task_kind')!='motion' or params.get('motion')!='linear'
                or params.get('duration_s')!=4 or params.get('output_fps')!=10 or initial_state!='saved'
                or target_openings_mm is not None or aperture_output_hints is not None or aperture_tip_end!='axis_min'
                or abs(params['minimum_travel']-.95*params['expected_travel'])>1e-8):
                raise core.StopBatch('CONNECTION_INTENT_INVALID','齿板往返需指定已验证整机、保存初态、直线4秒10fps，使用默认最低行程，不能混用开口参数。')
        if type(independentize_mirrors) is not bool:
            raise core.StopBatch('PARAMETER_NOT_APPLICABLE','independentize_mirrors 须为布尔值。')
        standalone_mates=mate_changes is not None and connection_intent is None
        if material_assignments is not None or standalone_mates or independentize_mirrors or component_setup is not None or drive_recipe_path is not None:
            if (t.get('task_kind')!='assembly_constraints' or initial_state!='saved' or alignment_mode!='strict'
                or completion_scope!='declared' or verification_mode!='independent_joint_trials' or initial_translation_limit_mm!=.001
                or (material_assignments is not None and (mate_changes is not None or independentize_mirrors))
                or (independentize_mirrors and mate_changes is not None)
                or (component_setup is not None and (material_assignments is not None or mate_changes is not None or independentize_mirrors))
                or (drive_recipe_path is not None and (material_assignments is not None or mate_changes is not None or independentize_mirrors or component_setup is not None))
                or any((candidate_id,moving_component_hint,reference_component_hint,gear_ratio_numerator,gear_ratio_denominator,
                        input_shaft_hint,output_shaft_hint,input_gear_hint,output_gear_hint,assembly_scope_hint,assembly_sequence,
                        auto_plan,validated_assembly_task_id,aperture_tip_end!='axis_min',continue_verified_batch))
                or any(v is not None for v in (stationary_component_hints,assembly_intent,connection_intent,rigid_groups,
                                              release_fixed_components,group_seeds,output_component_hints,
                                              target_openings_mm,aperture_output_hints,coaxial_groups))):
                raise core.StopBatch('PARAMETER_NOT_APPLICABLE','多马达复算、组件设置、材质、单独配合状态调整和镜向独立化须在装配体检任务中分别规划，不能与连接目标或求解参数同传。')
            if drive_recipe_path is not None:
                from . import drive_replay
                return drive_replay.propose(self,t,drive_recipe_path)
            if component_setup is not None:
                from . import assembly_repair
                return assembly_repair.propose_component_setup(self,t,component_setup)
            if material_assignments is not None:
                from . import material_task
                return material_task.propose(self,t,material_assignments)
            from . import assembly_repair
            return assembly_repair.propose(self,t,mate_changes,independentize_mirrors)
        if target_openings_mm is not None:
            if (t.get('task_kind')!='motion' or t.get('motion_parameters',{}).get('motion')!='linear' or initial_state!='saved' or
                validated_assembly_task_id or type(target_openings_mm) is not list or len(target_openings_mm)!=2 or
                any(type(v) not in (int,float) or not math.isfinite(v) or v<=0 for v in target_openings_mm) or
                (aperture_output_hints is not None and (type(aperture_output_hints) is not list or len(aperture_output_hints)!=4 or
                 any(type(h) is not str or not h.strip() for h in aperture_output_hints))) or aperture_tip_end not in {'axis_min','axis_max'}):
                raise core.StopBatch('CONNECTION_INTENT_INVALID','目标开口需要保存初态的直线运动、两个正的开口上限，以及可选的四个爪部件名称。')
        elif aperture_output_hints is not None or aperture_tip_end!='axis_min':
            raise core.StopBatch('CONNECTION_INTENT_INVALID','开口测点参数需要同时给出两个目标开口。')
        if validated_assembly_task_id and (t.get('task_kind')!='motion' or initial_state!='saved'):
            raise core.StopBatch('CONNECTION_INTENT_INVALID','工作行程只能复用已保留整机成果的普通直线motion任务及保存初态，不混用配合写入、齿轮或归零初态。')
        if type(auto_plan) is not bool:raise core.StopBatch('CONNECTION_INTENT_INVALID','auto_plan须为布尔值。')
        if type(continue_verified_batch) is not bool or (t.get('task_kind')!='assembly_constraints' and (coaxial_groups is not None or continue_verified_batch)):
            raise core.StopBatch('CONNECTION_INTENT_INVALID','coaxial_groups和continue_verified_batch仅用于assembly_constraints。')
        if t.get('task_kind')=='assembly_constraints':
            from . import four_finger_sample, hydraulic_hinge_sample, loop_probe
            samples={four_finger_sample.ID:four_finger_sample,hydraulic_hinge_sample.ID:hydraulic_hinge_sample,loop_probe.ID:loop_probe}
            if candidate_id in samples:
                if (initial_state!='saved' or alignment_mode!='strict' or completion_scope!='declared'
                        or verification_mode!='independent_joint_trials' or initial_translation_limit_mm!=.001
                        or any((moving_component_hint,reference_component_hint,gear_ratio_numerator,gear_ratio_denominator,
                                input_shaft_hint,output_shaft_hint,input_gear_hint,output_gear_hint,assembly_scope_hint,
                                assembly_sequence,auto_plan,validated_assembly_task_id,continue_verified_batch))
                        or any(value is not None for value in (stationary_component_hints,assembly_intent,connection_intent,
                                rigid_groups,release_fixed_components,group_seeds,output_component_hints,mate_changes,coaxial_groups))):
                    raise core.StopBatch('CONNECTION_INTENT_INVALID','验收样本须单独预演，不能混用其他配合或运动参数。')
                return samples[candidate_id].propose(self,t)
            if candidate_id or (verification_mode!='driven_loop' and (moving_component_hint or reference_component_hint)) or initial_state!='saved' or assembly_intent is not None or stationary_component_hints is not None or gear_ratio_numerator or gear_ratio_denominator or input_shaft_hint or output_shaft_hint or input_gear_hint or output_gear_hint:
                raise core.StopBatch('CONNECTION_INTENT_INVALID','通用连接目标使用connection_intent，不混用齿轮分组、运动初态或圆边对齐参数。')
            if assembly_sequence or continue_verified_batch:
                conflicts=[name for name,present in (
                    ('mate_changes',mate_changes is not None),('connection_intent',connection_intent is not None),
                    ('rigid_groups',rigid_groups is not None),('release_fixed_components',release_fixed_components is not None),
                    ('coaxial_groups',coaxial_groups is not None),('completion_scope',completion_scope!='declared'),
                    ('assembly_scope_hint',assembly_scope_hint),('auto_plan',auto_plan),('group_seeds',group_seeds is not None),
                    ('verification_mode',verification_mode!='independent_joint_trials'),('output_component_hints',output_component_hints is not None),
                    ('initial_translation_limit_mm',initial_translation_limit_mm!=.001),('moving_component_hint',moving_component_hint),
                    ('reference_component_hint',reference_component_hint),('alignment_mode',alignment_mode!='strict')) if present]
                if assembly_sequence and continue_verified_batch:
                    conflicts.extend(('assembly_sequence','continue_verified_batch'))
                if conflicts:
                    steps=[]
                    if continue_verified_batch:
                        steps.append({'arguments':{'task_id':task_id,'continue_verified_batch':True},
                            'prerequisite':'verified_declared_batch_with_continue_in_same_copy',
                            'instruction':'单独调用后查询同一任务，等到 constraint_review_ready 再提交本批 connection_intent。'})
                    if assembly_sequence in {'start','continue','stop'}:
                        instruction={
                            'start':'对新总装体检单独启动序列，查询返回的任务并按当前层提示规划。',
                            'continue':'完成当前层验证、保存和关闭后单独调用，查询返回的新 task_id，再按该层提示规划。',
                            'stop':'当前层空闲时单独停止后续层；仍需按任务指引完成当前副本的收尾。'}
                        steps.append({'arguments':{'task_id':task_id,'assembly_sequence':assembly_sequence},
                            'instruction':instruction[assembly_sequence]})
                    raise core.StopBatch('CONNECTION_INTENT_INVALID','批次控制须单独调用。按当前任务的续批入口处理冲突字段。',
                        {'conflicting_fields':conflicts,'control_call_options':steps})
                if continue_verified_batch:
                    from .connection_task import continue_batch
                    return continue_batch(self,t)
                from .assembly_sequence import dispatch
                return dispatch(self,t,assembly_sequence)
            from .connection_task import propose
            return propose(self,t,connection_intent,rigid_groups,release_fixed_components,completion_scope,assembly_scope_hint,auto_plan,group_seeds=group_seeds,
                verification_mode=verification_mode,moving_hint=moving_component_hint,reference_hint=reference_component_hint,output_hints=output_component_hints,alignment_mode=alignment_mode,initial_translation_limit_mm=initial_translation_limit_mm,mate_changes=mate_changes,coaxial_groups=coaxial_groups)
        if mate_changes is not None or connection_intent is not None or rigid_groups is not None or release_fixed_components is not None or completion_scope!='declared' or assembly_scope_hint or assembly_sequence or auto_plan or group_seeds is not None or verification_mode!='independent_joint_trials' or (output_component_hints is not None and t.get('task_kind')!='motion') or initial_translation_limit_mm!=.001:raise core.StopBatch('CONNECTION_INTENT_INVALID','通用连接及completion_scope参数仅用于assembly_constraints，不静默忽略。')
        if t.get('task_kind')=='external_gear_pair':
            from .external_gear_task import propose
            return propose(self,t,candidate_id,initial_state,alignment_mode,moving_component_hint,reference_component_hint,
                           gear_ratio_numerator,gear_ratio_denominator,{'input_shaft':input_shaft_hint,'output_shaft':output_shaft_hint,'input_gear':input_gear_hint,'output_gear':output_gear_hint},stationary_component_hints,assembly_intent)
        if assembly_intent is not None or stationary_component_hints or gear_ratio_numerator or gear_ratio_denominator or input_shaft_hint or output_shaft_hint or input_gear_hint or output_gear_hint:
            raise core.StopBatch('EXTERNAL_GEAR_OPTIONS_NOT_APPLICABLE','两轴比例或角色补充参数只用于external_gear_pair，不静默忽略。')
        if t.get('task_kind')=='gear_transmission':
            from .gear_transmission import propose
            return propose(self,t,candidate_id,initial_state,alignment_mode,moving_component_hint,reference_component_hint)
        if t.get('task_kind')!='motion' or t['phase']=='awaiting_component_selection':
            if initial_state!='saved':raise core.StopBatch('INITIAL_STATE_SELECTION_NOT_READY')
            return super().plan(task_id,candidate_id,moving_component_hint,reference_component_hint,alignment_mode)
        if alignment_mode!='strict':raise core.StopBatch('INVALID_ALIGNMENT_MODE')
        self._require_session(task_id)
        if t['phase']!='proposal_ready':raise core.StopBatch('TASK_NOT_READY_FOR_PLAN')
        if moving_component_hint or reference_component_hint:
            s=self.sessions[task_id]
            sel=[r for r in (t.get('proposals') or []) if candidate_id and r.get('candidate_id')==candidate_id]
            chosen=sel[0] if len(sel)==1 else None
            def _hint_matches(val, bound, prop_name):
                v=(val or '').strip()
                if not v:return True
                b=(bound or '').strip()
                return (b and v==b) or (chosen is not None and v==(chosen.get(prop_name) or '').strip())
            if not (_hint_matches(moving_component_hint,getattr(s,'moving_hint',''),'component_name')
                    and _hint_matches(reference_component_hint,getattr(s,'reference_hint',''),'reference_name')):
                raise core.StopBatch('COMPONENT_SELECTION_NOT_REQUESTED',
                    '当前任务在 prepare 阶段已绑定驱动与参考组件并进入 proposal_ready；plan 阶段只需传 candidate_id，不允许在此处更改组件（此为入参校验拦截，非 CAD 原生状态异常；如需更换零件请先收尾或新建任务）。',
                    {'phase':t['phase'],'cad_dispatched':False,'retry_write_allowed':False})
        opposed=candidate_id=='opposed-jaws'
        if output_component_hints is not None and (opposed or target_openings_mm is not None or validated_assembly_task_id):
            raise core.StopBatch('CONNECTION_INTENT_INVALID','output_component_hints不能与双爪、目标开口或工作行程模式混用。')
        if opposed:
            from . import opposed_jaws
            s=self.sessions[task_id]
            spec=getattr(s,'jaw_hint',None)
            params=t['motion_parameters']
            if (not spec or params['motion']!='linear' or initial_state!='saved' or target_openings_mm is not None
                    or validated_assembly_task_id or params['duration_s']!=4 or params['output_fps']!=10
                    or params['speed']!=.25 or abs(params['minimum_travel']-.95)>1e-8):
                raise core.StopBatch('CONNECTION_INTENT_INVALID','双爪专用往复要求已识别支链、保存初态、直线平均速度 0.25 mm/s、4 秒、10 fps 和默认运动阈值。')
            sign=-1 if params['reverse_direction'] else 1
            candidates=[i for i,r in enumerate(s.motion_candidates) if r['drive']['component_id']==spec['driver']
                        and r['reference']['component_id']==spec['ground']
                        and sign*sum(a*b for a,b in zip(r['axis_global'],spec['closing_direction']))>1-1e-7]
            if len(candidates)!=1:
                raise core.StopBatch('INVALID_TASK_CANDIDATE','双爪闭合轴线与请求方向未唯一匹配，不自动反转。')
            candidate_id=t['proposals'][candidates[0]]['candidate_id']
        if not candidate_id:
            if len(t['proposals'])!=1:return {'task_id':task_id,'needs_selection':True,'proposals':t['proposals'],
                'question':'希望沿哪条轴线运动？AI可按轴线方向和零件用途解释候选。'}
            candidate_id=t['proposals'][0]['candidate_id']
        found=[i for i,r in enumerate(t['proposals']) if r['candidate_id']==candidate_id]
        if len(found)!=1:raise core.StopBatch('INVALID_TASK_CANDIDATE')
        if initial_state not in {'saved','study_zero'}:raise core.StopBatch('INVALID_INITIAL_STATE')
        studies=t['studies']
        if isinstance(studies,dict):studies=studies.get('studies',[])
        nonzero=[r for r in studies if abs(r.get('time_s',r.get('current_time_s',0)))>1e-8 and (initial_state=='study_zero' or r.get('active') is True)]
        if nonzero and initial_state=='saved':
            if explore_linear_stroke:
                raise core.StopBatch('CONNECTION_INTENT_INVALID','双向试算需要已保存的零时刻初态。')
            if opposed:
                raise core.StopBatch('CONNECTION_INTENT_INVALID','双爪试算只支持已保存的零时刻初态，不能切换为普通单向驱动。')
            return {'task_id':task_id,'needs_initial_state_selection':True,'nonzero_studies':nonzero,
                'question':'保存的算例停在非零时间。是否允许仅在副本重算并回到算例零时刻，再从该机械初态试算？结束仍恢复导入时状态。',
                'next_action':{'tool':'plan_mechanism_task','arguments':{'task_id':task_id,'candidate_id':candidate_id,'initial_state':'study_zero'}}}
        def operation():
            s=self.sessions[task_id]
            if s.call('_circular_reference_state',model_id=s.model)['signature']!=s.motion_signature:
                raise core.StopBatch('MOTION_PROPOSAL_STALE')
            mechanism=None
            aperture_card=None
            if opposed:
                aperture_card=opposed_jaws.bind(s,s.motion_candidates[found[0]],spec)
            if target_openings_mm is not None:
                from . import aperture
                aperture_card=aperture.bind(s,s.motion_candidates[found[0]],target_openings_mm,aperture_output_hints,aperture_tip_end)
            if validated_assembly_task_id:
                from . import working_stroke
                mechanism=working_stroke.bind(self,t,s,validated_assembly_task_id,s.motion_candidates[found[0]])
                if verify_jaw_cycle:
                    from . import jaw_cycle
                    aperture_card=jaw_cycle.bind(s,mechanism,self.tasks[validated_assembly_task_id])
            declared_outputs=None
            if output_component_hints is not None:
                declared_outputs=resolve_declared_outputs(s.initial_inspection['components'],output_component_hints,s.motion_candidates[found[0]]['drive']['component_id'])
            t.update(phase='awaiting_confirmation',selected_index=found[0],plan_token=uuid.uuid4().hex,
                proposal={**t['proposals'][found[0]],**t['motion_parameters'],
                    'direction_binding':motion_direction_binding(s.motion_candidates[found[0]]['drive'],t['motion_parameters']),
                    'initial_state':initial_state,'reset_studies_before_drive':[r['name'] for r in nonzero] if initial_state=='study_zero' else [],
                    'scope':'selected_motion_only_not_all_DOF','finish_policy':'restore_import_checkpoint_then_close_owned_CAD',
                    'original_files_modified':False},
                next_action={'tool':'execute_mechanism_task','arguments':{'task_id':task_id},
                    'instruction':'解释组件、参考、带符号轴线、反向开关、速度和行程；用户授权后只执行一次。'})
            if explore_linear_stroke:
                t['proposal']['linear_exploration']=exploration
                t['next_action']['instruction']+=' 说明正反两方向、每方向最多一次缩程复查、仅作离散采样、恢复后不保留马达。两件式单一未锁同心导向允许绕轴自转，仍检查倾斜和轴心偏移。确认后执行。'
            if declared_outputs:
                t['proposal'].update(declared_outputs=declared_outputs,scope='declared_input_and_outputs_with_keyframe_interference')
                t['next_action']['instruction']+=' 本次同时核验声明输出件联动位移及关键帧原生干涉增量（仅限抽样关键帧，不代表连续扫掠碰撞、全行程或接触力认证）。'
            if t.get('reassembled_motion'):
                t['proposal']['reassembled_motion']=t['reassembled_motion']
                t['next_action']['instruction']+=' 本次核对修复后的总装相对驱动、输出件有符号位移和逐帧静止基准。'
            if mechanism:
                t['proposal'].update(working_stroke_validation=mechanism,scope='sampled_declared_mechanism_working_stroke')
                t['next_action']['instruction']='说明复用的整机成果、全部目标、主输入方向与行程及硬位姿预算；这不是设计全行程或抓取力认证。明确确认后执行，失败不扩大范围或重算。'
            if aperture_card:
                for field in ('speed','speed_unit','duration_s','output_fps','minimum_travel','expected_travel'):
                    t['proposal'].pop(field,None)
                t['proposal'].update(aperture_validation=aperture_card,scope=aperture_card['scope'],drive_profile='linear_displacement_open_close_open')
                t['next_action']['instruction']='解释两组测点、开口上限、主输入闭合方向和最多20毫米试算范围。取得确认后分段试算并扫描干涉，通过才保存41帧开合算例和测量表。'
                if verify_jaw_cycle:
                    t['proposal']['drive_profile']='open_and_return'
                    t['next_action']['instruction']='解释每排齿板、初始开口、滑座方向与单程上限。最多5次稀疏往返和一次41帧复核，按干涉增量及姿态限制缩小行程，仅保留通过复核的算例。明确确认缩程策略后执行，报告上限是否达到和既有干涉。'
                if opposed:
                    t['next_action']['instruction']='说明两侧实体测点及未认证的根参考。只在副本闭合 0.5 mm 再回位，4 秒共 41 帧，检查两个输出、铰点与干涉增量，投影开口须缩小至少 0.1 mm。不改配合，确认后执行。'
            native_inspection=getattr(s,'motion_inspection',{})
            if native_inspection.get('mates') is not None:
                from ..mate_redundancy import drive_review
                selected=s.motion_candidates[found[0]]
                review=drive_review(native_inspection,selected['drive'],selected['reference'],t['motion_parameters']['motion'])
                t['proposal']['pre_solve_constraint_review']=review
                core.write(s.folder/'求解前约束复核.json',review)
                if review['status']=='supported_direction_blocked_at_start' or review.get('reference_link_observed') is False:
                    t['next_action']['instruction']+=' 求解前先复核可能受限的方向、驱动与参考的显式配合路径及另行报告的镜向依赖。'
        return self._submit(t,'planning',operation)

    def execute(self,task_id,plan_token,confirmed=False,scope_confirmed=False,alignment_confirmed=False):
        t=self.tasks[task_id]
        from . import loop_probe
        if (t.get('proposal') or {}).get('task_operation') in (loop_probe.ID,loop_probe.REPLACE):
            return loop_probe.execute(self,t,plan_token,confirmed,scope_confirmed,alignment_confirmed)
        if (t.get('proposal') or {}).get('task_operation')=='paired_rotary_cycle':
            from . import paired_rotary
            return paired_rotary.execute(self,t,plan_token,confirmed,scope_confirmed,alignment_confirmed)
        if (t.get('proposal') or {}).get('task_operation')=='multi_drive_replay':
            from . import drive_replay
            return drive_replay.execute(self,t,plan_token,confirmed,scope_confirmed,alignment_confirmed)
        if (t.get('proposal') or {}).get('task_operation') in {'change_existing_mates','independentize_mirrors','component_setup'}:
            from . import assembly_repair
            return assembly_repair.execute(self,t,plan_token,confirmed,scope_confirmed,alignment_confirmed)
        if (t.get('proposal') or {}).get('task_operation')=='assign_part_materials':
            from . import material_task
            return material_task.execute(self,t,plan_token,confirmed,scope_confirmed,alignment_confirmed)
        if t.get('task_kind')=='assembly_constraints':
            from .connection_task import execute
            return execute(self,t,plan_token,confirmed,scope_confirmed,alignment_confirmed)
        if t.get('task_kind')=='external_gear_pair':
            from .external_gear_task import execute
            return execute(self,t,plan_token,confirmed,scope_confirmed,alignment_confirmed)
        if t.get('task_kind')=='gear_transmission':
            from .gear_transmission import execute
            return execute(self,t,plan_token,confirmed,scope_confirmed,alignment_confirmed)
        if t.get('task_kind')!='motion':return super().execute(task_id,plan_token,confirmed,scope_confirmed,alignment_confirmed)
        if alignment_confirmed is not False:raise core.StopBatch('INVALID_ALIGNMENT_MODE')
        self._require_session(task_id)
        if confirmed is not True or scope_confirmed is not True:raise core.StopBatch('CONFIRMATION_REQUIRED')
        task_execution.require_plan_token(t,plan_token)
        t['execution_consumed']=True;t['confirmation']={'confirmed':True,'scope_confirmed':True,'at':time.time()};self.save(t)
        def operation():
            s=self.sessions[task_id];p=t['motion_parameters'];r=s.motion_candidates[t['selected_index']]
            mechanism=t['proposal'].get('working_stroke_validation')
            if mechanism:
                from . import working_stroke
                working_stroke.load(s,mechanism)
            if s.call('_circular_reference_state',model_id=s.model)['signature']!=s.motion_signature:
                raise core.StopBatch('MOTION_PROPOSAL_STALE')
            if t['proposal'].get('linear_exploration'):
                from . import linear_exploration
                try:
                    result=linear_exploration.run(s,t['proposal'],r)
                except core.StopBatch as error:
                    if isinstance(error.diagnostics,dict) and error.diagnostics.get('diagnosis'):
                        t['motion_diagnosis']=error.diagnostics['diagnosis']
                    raise
                t['motion_diagnosis']=motion_diagnosis.summarize(result['trials'])
                t.update(phase='verified' if result['declared_scope_passed'] else 'verification_failed',
                         verification=result,next_action={'tool':'finish_mechanism_task','arguments':{'task_id':task_id},
                         'instruction':'分别说明每方向的实测区间、干涉与求解完成情况。缩短试算不能替代原目标。按默认恢复收尾。'})
                return
            if t['proposal'].get('aperture_validation'):
                from . import aperture,opposed_jaws
                s.import_restored=False
                runner=opposed_jaws if t['proposal']['aperture_validation'].get('opposed') else aperture
                if t['proposal']['aperture_validation'].get('jaw_cycle'):
                    from . import jaw_cycle
                    runner=jaw_cycle
                result=runner.run(s,t['proposal'],r['drive'],r['reference'])
                passed=result['declared_scope_passed']
                s.temporary_motion_created=passed
                t.update(phase='verified' if passed else 'verification_failed',verification=result,
                    next_action={'tool':'finish_mechanism_task','arguments':{'task_id':task_id},
                        'instruction':'说明开口、干涉及测量表，用户明确要保留时使用keep_result。' if passed else
                        '请报告对应零件对、行程及最后通过采样点，再按默认恢复收尾。'})
                return
            study='Dialogue_'+uuid.uuid4().hex[:10];drive=r['drive'];ref=r['reference']
            paired=paired_branch_snapshot(r,s.initial_inspection['components']) if r.get('axis_evidence') else None
            root_asm=(core.read(s.folder/'导入.json').get('path') if (s.folder/'导入.json').is_file() else None)
            flex_snap=flexible_branch_snapshot(r,s.initial_inspection['components'],root_asm) if r.get('axis_evidence') else None
            for name in t['proposal']['reset_studies_before_drive']:
                reset=s.call('reset_study_time',model_id=s.model,study=name,allow_recalculate=True)
                core.write(s.folder/('归零-'+hashlib.sha256(name.encode()).hexdigest()[:10]+'.json'),reset)
            if t['proposal']['reset_studies_before_drive']:
                nested=any(c.get('parent_component_id') and c['component_id']==drive['component_id']
                           for c in s.initial_inspection['components'])
                if nested and drive['kind']=='planar_normal':
                    refreshed=mate_motion.component_geometry(s,drive['component_id'],drive['kind'],linear_drive=True)
                elif nested and drive['kind']=='cylindrical_axis':
                    refreshed=mate_motion.component_geometry(s,drive['component_id'],drive['kind'],rotary_drive=True)
                else:
                    refreshed=mate_motion.component_geometry(s,drive['component_id'],drive['kind'])
                matches=[f for f in refreshed if f['entity_id']==drive['entity_id']]
                if len(matches)!=1 or direction_key(matches[0],p['motion'])!=direction_key(drive,p['motion']):
                    raise core.StopBatch('MOTION_AXIS_CHANGED_AFTER_RESET','归零后原轴线改变，未创建驱动；先恢复并按正确初态重新规划。')
                drive=matches[0]
            initial=pose_snapshot(s.call('inspect_model',model_id=s.model,detail_level='components')['components'])
            binding=motion_direction_binding(drive,p);expected_sign=binding['expected_sign_about_selected_native_axis']
            if binding['native_reverse_direction']!=t['proposal']['direction_binding']['native_reverse_direction']:
                raise core.StopBatch('MOTION_AXIS_CHANGED_AFTER_RESET','原生面朝向与已确认方向绑定不符，未创建马达。')
            core.write(s.folder/'运动方向绑定.json',binding)
            gates=[]
            if t['proposal']['initial_state']=='saved':
                gates.append(require_same_poses(pose_snapshot(s.initial_inspection['components']),initial,'before_create_saved_import_pose'))
            core.write(s.folder/'机械起点门禁.json',gates)
            s.state('creating_drive','正在副本创建已确认的驱动，并核对创建前后机械起点…')
            created=s.call('create_motion_study',model_id=s.model,study=study,component_id=drive['component_id'],
                entity_id=drive['entity_id'],motor_type=p['motion'],speed=p['speed'],reverse_direction=binding['native_reverse_direction'],
                reference_component_id=ref['component_id'],duration_s=p['duration_s'],output_fps=p['output_fps'])
            core.write(s.folder/'驱动创建.json',created)
            s.temporary_motion_created=True
            flex_mode=(created.get('flexible_trial') or {}).get('mode')
            is_pair=flex_mode=='paired_flexible_opposite_link_trial'
            is_scoped_flex=flex_mode in {'scoped_flexible_branch_rotary_trial','scoped_flexible_branch_linear_trial'}
            if is_pair and not paired:
                raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','共享柔性轴缺少唯一的实例绑定。')
            if is_scoped_flex and not flex_snap:
                raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','多支链柔性旋转试算缺少唯一的实例路径绑定。')
            gates.append(require_same_poses(initial,pose_snapshot(s.call('inspect_model',model_id=s.model,detail_level='components')['components']),'after_create'))
            core.write(s.folder/'机械起点门禁.json',gates)
            s.state('solving','正在求解并核对实际时间轴、运动方向和全组件首帧…')
            declared_outputs=t['proposal'].get('declared_outputs')
            verify_kwargs=dict(model_id=s.model,study=study,component_id=drive['component_id'],
                entity_id=drive['entity_id'],expected_motion=p['motion'],minimum_travel=p['minimum_travel'],
                duration_s=p['duration_s'],output_fps=p['output_fps'],reference_component_id=ref['component_id'],run_id=uuid.uuid4().hex,plan_id='')
            if is_scoped_flex or declared_outputs:
                verify_kwargs['check_interference']=True
                verify_kwargs['capture_keyframes']=True
            run=s.call('verify_motion_preservation',**verify_kwargs)
            core.write(s.folder/'运动验证.json',run)
            if p['motion']=='linear':
                t['motion_diagnosis']=motion_diagnosis.diagnose(run,created,r.get('component_name'),r.get('reference_name'))
            native_ok=run.get('assertion')=='pass' and run.get('restoration_status')=='restored' and run.get('source_files_unchanged') is True and not run.get('error_code')
            t['verification']={'declared_scope_passed':False,'run_id':run.get('run_id'),'native_assertion':run.get('assertion'),
                'native_error_code':run.get('error_code'),'native_restoration_status':run.get('restoration_status'),
                'report_path':run.get('report_path'),'scope':'selected_motion_only_not_all_DOF',
                'curve_status':'not_exported_native_verification_not_passed','whole_mechanism_or_DOF_certified':False}
            if p['motion']=='linear':
                from .linear_exploration import measurements
                t['verification']['linear_measurement']=measurements(run)
            if not native_ok:
                if run.get('error_code'):
                    fd=run.get('failure_diagnostics') or {}
                    stop_obs=run.get('stop_frame_observation') or fd.get('stop_frame_observation')
                    raw_kf=run.get('keyframe_screenshots') or fd.get('keyframe_screenshots')
                    kf_shots=package_keyframe_screenshots(raw_kf,s.folder/'关键帧截图') if isinstance(raw_kf,dict) else None
                    if isinstance(kf_shots,dict):
                        core.write(s.folder/'关键帧截图清单.json',kf_shots)
                        t['verification']['keyframe_screenshots']=kf_shots
                        t['verification']['screenshot_status']='captured_incomplete_stop_without_extra_solve' if kf_shots.get('captured_count',0)>0 else 'capture_failed_no_extra_solve'
                    if isinstance(stop_obs,dict):
                        core.write(s.folder/'停帧观测.json',stop_obs)
                        t['verification']['stop_frame_observation']=stop_obs
                    review=t['proposal'].get('pre_solve_constraint_review')
                    diagnostics={'run_id':run.get('run_id'),'report_path':run.get('report_path'),
                         'native_verification':run,'task_verification_path':str(s.folder/'运动验证.json'),
                         'pre_solve_constraint_review':review,
                         'constraint_review_instruction':'安全收尾后可在新装配体检复核驱动与参考的配合路径、镜向依赖及候选冗余。先核对关节用途，再对已明确影响范围的单项调整进行预演并确认。'}
                    if isinstance(kf_shots,dict):diagnostics['keyframe_screenshots']=kf_shots
                    if isinstance(stop_obs,dict):diagnostics['stop_frame_observation']=stop_obs
                    if run['error_code'] in {'RESULTS_STALE','MOTION_RESULTS_INCOMPLETE'}:
                        from ..mate_redundancy import stale_motion_context
                        diagnostics['solver_context']=stale_motion_context(review)
                    if run['error_code']=='MOTION_RESULTS_INCOMPLETE':
                        diagnostics['incomplete_travel']=incomplete_travel_review(run,p,t['proposal'],session_layers=getattr(s,'assembly_layers',None))
                    raise core.StopBatch(run['error_code'],run.get('failure') or '原生运动验证未完成；读取已保存诊断并恢复收尾，不重复求解。',diagnostics)
                t.update(phase='verification_failed',next_action={'tool':'finish_mechanism_task','arguments':{'task_id':task_id},
                    'instruction':'原生判据、恢复或源文件核对未全部通过；读取运动验证记录后安全收尾，不导出为成功曲线，不自动重算。'})
                return
            poses=s.runtime/'runs'/run['run_id']/'component-poses.csv'
            if not poses.is_file():
                raise core.StopBatch('MOTION_POSE_EVIDENCE_UNAVAILABLE','原生返回成功，但没有可核对的姿态文件；未导出曲线或宣告运动通过。',
                    {'run_id':run['run_id'],'pose_path':str(poses),'report_path':run.get('report_path')})
            gates.append(require_same_poses(initial,frame_zero(poses),'actual_solved_frame_zero'))
            paired_proof=None
            flex_proof=None
            root_proof=None
            output_cert=None
            traj_interf=run.get('trajectory_interference')
            if isinstance(traj_interf,dict):
                core.write(s.folder/'轨迹干涉核验.json',traj_interf)
            kf_shots=package_keyframe_screenshots(run.get('keyframe_screenshots'),s.folder/'关键帧截图')
            if isinstance(kf_shots,dict):
                core.write(s.folder/'关键帧截图清单.json',kf_shots)
            if t.get('reassembled_motion'):
                from . import reassembled
                from .coupled_motion import samples
                root_proof=reassembled.audit(t['reassembled_motion'],samples(poses,initial))
                core.write(s.folder/'回装输出核验.json',root_proof)
            pose_grid=None
            if is_pair or is_scoped_flex or declared_outputs:
                from .coupled_motion import samples
                fps=p['output_fps']
                pose_grid=samples(poses,initial,round(p['duration_s']*fps)+1,fps)
            if is_pair:
                paired_proof=paired_branch_check(paired,pose_grid)
                core.write(s.folder/'共享支链静止核验.json',paired_proof)
            elif is_scoped_flex:
                try:
                    flex_proof=flexible_branch_check(flex_snap,pose_grid,s.initial_inspection['components'])
                except core.StopBatch as error:
                    if t.get('motion_diagnosis'):
                        motion_diagnosis.record_drift(t['motion_diagnosis'],error.diagnostics)
                    raise
                core.write(s.folder/'柔性支链静止与文件核验.json',flex_proof)
            if declared_outputs:
                output_cert=verify_declared_outputs(declared_outputs,pose_grid)
                core.write(s.folder/'输出联动核验.json',output_cert)
                if flex_proof:
                    flex_proof['output_certified']=output_cert['output_certified']
                    core.write(s.folder/'柔性支链静止与文件核验.json',flex_proof)
            core.write(s.folder/'机械起点门禁.json',gates)
            working_proof=None
            if mechanism:
                try:
                    working_proof=working_stroke.verify(s,mechanism,poses)
                except core.StopBatch:
                    t['verification'].update(scope='sampled_declared_mechanism_working_stroke',
                        curve_status='not_exported_working_stroke_verification_failed')
                    raise
            from sw_mcp.artifacts import Artifacts
            artifacts=Artifacts(s.runtime)
            quantity='angular_velocity' if p['motion']=='rotary' else 'displacement'
            curve=artifacts.export_history_curve(run['run_id'],drive['component_id'],quantity,'magnitude',True)
            core.write(s.folder/'运动曲线.json',curve)
            signed=run.get('signed_net_travel')
            direction_pass=type(signed) in (int,float) and math.isfinite(signed) and signed*expected_sign>0
            output_ok=(output_cert is None or output_cert['all_declared_outputs_moved'] is True)
            passed=run.get('assertion')=='pass' and run.get('restoration_status')=='restored' and run.get('source_files_unchanged') is True and direction_pass and output_ok
            t.update(phase='verified' if passed else 'verification_failed',verification={'declared_scope_passed':passed,
                'run_id':run['run_id'],'native_assertion':run.get('assertion'),'scope':'selected_motion_only_not_all_DOF',
                'signed_net_travel':signed,'direction_verified_about_selected_native_axis':direction_pass,
                'expected_sign_about_selected_native_axis':expected_sign,
                'direction_scope':'native_axis_and_reverse_switch_not_unstated_designer_intent',
                'curve':curve,'curve_scope':'global_component_origin_magnitude_not_signed_relative_travel',
                'curve_status':'exported_validated_native_run',
                'screenshot_status':'not_requested_no_extra_solve','whole_mechanism_or_DOF_certified':False},
                next_action={'tool':'finish_mechanism_task','arguments':{'task_id':task_id},
                    'instruction':'报告原生验证与曲线；恢复初始检查点并核对退出后再开始下一轮。'})
            from . import loop_hinges
            hinge=loop_hinges.motion_observation(getattr(s,'motion_inspection',None),poses,run['run_id'],p['output_fps'],p['duration_s'])
            if paired_proof:
                t['verification']['paired_branch']=paired_proof
            if flex_proof:
                t['verification']['flexible_branch']=flex_proof
            if output_cert:
                t['verification']['output_certification']=output_cert
                t['verification']['scope']='declared_input_and_outputs_with_keyframe_interference' if isinstance(traj_interf,dict) else 'declared_input_and_outputs_sampled_trial'
                if not output_cert['all_declared_outputs_moved']:
                    t['next_action']['instruction']+=' 声明输出件未达到联动位移阈值，本次输出联动认证未通过。'
            if isinstance(traj_interf,dict):
                t['verification']['trajectory_interference']=traj_interf
                t['verification']['interference_clean']=not bool(traj_interf.get('clash_detected'))
                if traj_interf.get('clash_detected'):
                    fc=traj_interf.get('first_clash') or {}
                    if fc.get('first_clash_frame') is not None:
                        unit=fc.get('travel_unit') or ''
                        t['next_action']['instruction']+=f" 警告：首个观测到新增或增大干涉的采样点为第 {fc['first_clash_frame']} 帧（行程 {fc.get('first_clash_travel')} {unit}），此前最后一个未见干涉增量的采样行程为 {fc.get('safe_travel_before_first_clash')} {unit}（第 {fc.get('last_clean_frame')} 帧），不能据此保证连续无碰撞。"
                    else:
                        t['next_action']['instruction']+=' 警告：抽样关键帧检测到新增或增大的实体干涉，请核对轨迹干涉核验记录。'
            if p['motion']=='linear':
                t['verification']['linear_measurement']=measurements(run)
                if t['motion_diagnosis']['findings']:
                    t['next_action']['instruction']+=' 请同时报告 motion_diagnosis 的异常和复核方案。运动通过不能代替无干涉验收。'
            if isinstance(kf_shots,dict):
                t['verification']['keyframe_screenshots']=kf_shots
                t['verification']['screenshot_status']='captured_without_extra_solve' if kf_shots.get('captured_count',0)>0 else 'capture_failed_no_extra_solve'
            if root_proof:
                t['verification'].update(reassembled_motion=root_proof,prior_repair=t['prior_repair'],
                                         scope='repaired_pivot_and_selected_root_motion')
            if hinge:
                t['verification']['hinge_observation']=hinge
                core.write(s.folder/'同圆边运动复核.json',hinge)
                t['next_action']['instruction']+=' 单列同圆边铰接复核。驱动通过不能认证原铰接保留；有滑移、未见相对转动或证据不足时不得宣称改造通过。'
            if working_proof:
                t['verification'].update(scope='sampled_declared_mechanism_working_stroke',working_stroke=working_proof,
                    whole_assembly_declared_targets_passed=passed,whole_travel_certified=False,contact_or_force_validated=False)
        return self._submit(t,'running',operation)

    def get(self,task_id='',draft_cursor='',structure_cursor='',snapshot_cursor='',summary_only=False,compact=False,progress_only=False,snapshot_page_size=None):
        if snapshot_page_size is not None and not snapshot_cursor:
            raise core.StopBatch('CONNECTION_INTENT_INVALID','snapshot_page_size须与快照游标一起使用。')
        if progress_only:
            if any((draft_cursor,structure_cursor,snapshot_cursor,summary_only,compact)) or not re.fullmatch('[a-f0-9]{32}',task_id):
                raise core.StopBatch('CONNECTION_INTENT_INVALID','进度查询需要有效task_id及单一视图。')
            with self.lock:
                if task_id not in self.tasks:raise core.StopBatch('TASK_NOT_IN_CURRENT_SERVER')
                return task_progress.compact_status(self.tasks[task_id],self.sessions.get(task_id),self.server_instance_id)
        if snapshot_cursor or summary_only:
            if draft_cursor or structure_cursor or (snapshot_cursor and summary_only) or not re.fullmatch('[a-f0-9]{32}',task_id):
                raise core.StopBatch('CONNECTION_INTENT_INVALID','装配摘要/快照需要task_id，且不混用其他分页或摘要参数。')
            with self.lock:
                if task_id not in self.tasks:raise core.StopBatch('TASK_NOT_IN_CURRENT_SERVER')
                t=self.tasks[task_id]
                if snapshot_cursor and t.get('task_kind')!='assembly_constraints':
                    raise core.StopBatch('PARAMETER_NOT_APPLICABLE','snapshot_cursor仅用于装配快照，当前任务可用summary_only或progress_only。',
                        {'parameter':'snapshot_cursor','task_kind':t.get('task_kind'),'cad_dispatched':False})
                from . import assembly_snapshot
                if snapshot_cursor:return assembly_snapshot.page(t,snapshot_cursor,task_id in self.sessions and t.get('server_instance_id')==self.server_instance_id,snapshot_page_size)
                result=assembly_snapshot.summary(t)
                if task_id in self.sessions:
                    result=task_progress.current_view(self.sessions[task_id],result)
                if task_id not in self.sessions and not t.get('closed'):
                    result['task_owner_available']=False
                    result['next_action']={'tool':'get_mechanism_task','arguments':{'task_id':task_id},'instruction':'缺少原活会话，读取完整任务核对归属和恢复；不按保存摘要执行。'}
                return __import__('copy').deepcopy(result)
        if structure_cursor:
            if draft_cursor or not re.fullmatch('[a-f0-9]{32}',task_id):raise core.StopBatch('CONNECTION_INTENT_INVALID','结构分页需要有效task_id，且不混用草案游标。')
            if task_id not in self.tasks:raise core.StopBatch('TASK_NOT_IN_CURRENT_SERVER')
            from .constraint_inventory import page
            return page(self.tasks[task_id],structure_cursor)
        value=super().get(task_id,draft_cursor)
        if draft_cursor:return value
        from . import assembly_sequence
        if task_id and self.tasks[task_id].get('assembly_sequence_id'):
            value['assembly_sequence']=assembly_sequence.view(self,self.tasks[task_id])
        elif not task_id:
            # One canonical record per sequence; no CAD access or dispatch.
            seen=set();values=[]
            for t in self.tasks.values():
                sid=t.get('assembly_sequence_id')
                if sid and sid not in seen:
                    seen.add(sid);values.append(assembly_sequence.view(self,t))
            value['assembly_sequences']=values
        if compact and task_id and not draft_cursor and self.tasks[task_id].get('task_kind')=='assembly_constraints':
            from . import assembly_snapshot
            # Run the normal get above first: late original replies and close
            # receipts must settle before projecting a compact observation.
            result=assembly_snapshot.summary(value)
            result.update(summary_only=False,original_request_coordination_performed=True)
            if value.get('busy'):
                result['next_action']={'tool':'get_mechanism_task','arguments':{'task_id':task_id},
                    'automatic_retry':False,'instruction':'继续观察同一原请求；默认查询会协调迟到响应并返回紧凑状态，不重复执行。'}
            return result
        return value

    def _settle_closed(self,t,finish,integrity):
        super()._settle_closed(t,finish,integrity)
        from .assembly_sequence import closed
        closed(self,t)

    def finish(self,task_id,close_unrestored=False,keep_result=False):
        if keep_result and close_unrestored:raise core.StopBatch('INCOMPATIBLE_FINISH_CHOICES')
        if not keep_result:return super().finish(task_id,close_unrestored)
        t=self.tasks[task_id]
        if (t.get('proposal') or {}).get('linear_exploration'):
            raise core.StopBatch('PARAMETER_NOT_APPLICABLE','双向试算已恢复初态，仅保留测量记录。')
        if (t.get('proposal') or {}).get('task_operation')=='multi_drive_replay':
            raise core.StopBatch('PARAMETER_NOT_APPLICABLE','多马达复算保留轨迹工件。请按默认方式恢复并结束本次临时算例。')
        if getattr(self.sessions.get(task_id),'pending_owned_close',None) and not t.get('busy'):self.get(task_id)
        if t.get('closed'):return {'task_id':task_id,'closed':True,'result':t['finish'],'replayed':False}
        self._require_session(task_id)
        if t['phase']!='verified' or t.get('verification',{}).get('declared_scope_passed') is not True:
            raise core.StopBatch('KEEP_REQUIRES_VERIFIED_RESULT','只允许明确保留本次已验证成果；失败或未知状态不能保留为成功。')
        def operation():
            s=self.sessions[task_id]
            restored_result=None
            aperture_result=t.get('proposal',{}).get('aperture_validation')
            saved_cycle=bool(aperture_result) or t.get('proposal',{}).get('task_operation')=='paired_rotary_cycle'
            if not saved_cycle and t.get('task_kind') in {'concentric','gear_transmission','external_gear_pair','assembly_constraints'}:
                if not getattr(s,'result_checkpoint',None):raise core.StopBatch('RESULT_CHECKPOINT_UNAVAILABLE')
                restored_result=s.call('restore_model_checkpoint',model_id=s.model,checkpoint_id=s.result_checkpoint)
                if not core.restored_ok(restored_result):s.unknown=True;raise core.StopBatch('RESULT_RESTORE_NOT_VERIFIED')
                current=s.call('inspect_model',model_id=s.model,detail_level='full')
                proof=require_same_poses(pose_snapshot(s.result_inspection['components']),pose_snapshot(current['components']),'kept_applied_result')
                if len(current.get('mates',[]))!=len(s.result_inspection.get('mates',[])):
                    raise core.StopBatch('KEPT_MATE_STATE_MISMATCH')
                if t.get('proposal',{}).get('task_operation')=='component_setup':
                    from .assembly_repair import require_component_setup_readback
                    require_component_setup_readback(t['verification']['component_changes'],current['components'])
                core.write(s.folder/'保留成果核对.json',proof)
            imported=core.read(s.folder/'导入.json')
            result_path=core.no_links(Path(imported['path']))
            result_path.relative_to(s.runtime.resolve())
            if saved_cycle and source_integrity.normalized_hash(t['verification']['saved_assembly_sha256'])!=core.digest(result_path):
                raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','已验证开合算例的保存文件发生变化，未作为本次成果交付。')
            if getattr(s,'selected_assembly_layer',None):
                guard=s.call('_verify_connection_layer',model_id=s.model,rebuild_root=True)
                core.write(s.folder/'保留内部成果总装守卫.json',guard)
            if t.get('task_kind')=='motion' and not saved_cycle:
                from .late_close import motion_binding
                s.motion_close_binding=motion_binding(t,s,result_path)
            s.committed=True;s.import_restored=False
            t['finish']={'restoration':None,'restoration_status':'not_requested_result_preserved',
                'result_checkpoint_restore':restored_result,'cleanup_status':'pending','next_round_allowed':False};self.save(t)
            receipt=s.close()
            t['finish']['session']=receipt;self.save(t)
            native=core.read(s.folder/'exit.json');executor=core.read(s.folder/'执行器收尾.json')
            t['finish'].update(native_exit=native,executor_exit=executor);self.save(t)
            if executor.get('confirmed') is not True or not native.get('native_process_exited'):raise core.StopBatch('TASK_FINISH_UNCONFIRMED')
            integrity=self._source_review(t,s)
            from .task_views import kept_result_scope
            self._settle_closed(t,{'restoration':None,'restoration_status':'not_requested_result_preserved',
                'result_checkpoint_restore':restored_result,'session':receipt,'native_exit':native,'executor_exit':executor,
                'cleanup_status':'pass' if native.get('normal_zero_exit') is True else 'warning_nonzero_native_exit',
                'result_assembly_path':str(result_path),
                'result_assembly_sha256':core.digest(result_path),'includes_test_motion_study':saved_cycle or t.get('task_kind')!='assembly_constraints',
                'result_scope':kept_result_scope(t)},integrity)
        return self._submit(t,'keeping_result',operation)
