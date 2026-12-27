"""Generic basic joints in the existing conversation task lifecycle."""
import hashlib
import json
import math
import uuid
from . import core,source_integrity,task_execution
from .task_engine import matching_components,mechanical_choices,short_name
from ..bridge import CadError
from .. import assembly_connections as joints,connection_trials as trials,connection_recommendations as recommendations,connection_groups,assembly_overview,connection_batches,assembly_hierarchy,mirror_connections


def capture_trial_budget_failure(s, error, probe_id, trial, component_id, target_json):
    details=error.diagnostics.get('details') or {}
    budget=details.get('pose_budget') or {}
    if (error.code!='CONNECTION_CREATE_FAILED' or details.get('probe_id')!=probe_id
            or budget.get('reason')!='connection_trial_observed_pose_budget_failed'):
        return
    instances={row['component_id']:row['instance'] for row in s.result_inspection['components']}
    review={**budget,'probe_id':probe_id,'goal_index':details['goal_index'],'trial':trial['label'],
        'allowed_trial':trial['allowed'],'instance':instances.get(component_id),
        'native_trial_return':details.get('native_trial_return'),'native_move':details.get('native_move'),
        'trial_restoration_status':error.restoration_status,'retry_write_allowed':False,
        'exceeded_components':[{**row,'instance':instances.get(row['component_id'])}
            for row in budget['exceeded_components']]}
    error.diagnostics['connection_trial_pose_budget']=review
    try:
        path=core.no_links(s.runtime/'runs'/'connection-probes'/(probe_id+'.json'))
        evidence=core.read(path)
        if not isinstance(evidence,dict) or (evidence.get('model_id'),evidence.get('probe_id'),evidence.get('component_id'),evidence.get('request_target_sha256'))!=(
                s.model,probe_id,component_id,hashlib.sha256(target_json.encode('utf-8')).hexdigest()):
            review['artifact_status']='identity_mismatch'
            return
        destination=s.folder/('有界试验越界-'+probe_id+'.json')
        core.write(destination,{'trial':trial['label'],'instance_by_component_id':instances,'native_evidence':evidence})
        review['artifact_status']='captured'
        review['artifact_path']=str(destination)
    except (OSError,ValueError,core.StopBatch):
        review['artifact_status']='capture_unavailable'


def discover(s, continued_batch=None):
    s.state('reviewing_constraints','正在只读核对配合健康、固定状态及局部运动线索…')
    from . import constraint_inventory
    preflight=getattr(s,'import_preflight',None) or {}
    if constraint_inventory.blockers(preflight):
        if continued_batch is not None:raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','当前副本不能继续补齐。')
        return constraint_inventory.discover(s,preflight)
    try:
        survey=s.call('_survey_assembly_connections',model_id=s.model)
    except (core.StopBatch,CadError) as error:
        diagnostic=error.diagnostics if isinstance(error.diagnostics,dict) else {}
        details=diagnostic.get('details') or {}
        if (continued_batch is not None or error.code!='CONNECTION_REFERENCE_INVALID' or getattr(s,'unknown',True)
                or not isinstance(details,dict) or details.get('reason') not in ('native_mate_reference_identity_unavailable','native_in_place_mate_not_in_signature')
                or details.get('write_dispatched') is not False or details.get('signature_complete') is not False):
            raise
        # The native signature reader stopped before candidate traversal or writes.
        # Do not replace missing identity with a constant or certify it unchanged.
        core.write(s.folder/'现有配合参考身份未认证.json',details)
        s.state('reviewing_constraints','现有配合参考身份未认证，正在只读报告结构及原生健康；未跳过写入签名门禁。')
        return constraint_inventory.discover(s,preflight,reference_issue=details)
    if continued_batch is None:
        s.initial_inspection=survey if survey.get('inventory_complete') else s.call('inspect_model',model_id=s.model,detail_level='full')
    else:
        audit_continuation(s,survey,continued_batch)
    s.connection_survey=survey
    s.connection_survey_path=s.folder/('通用配合原生调查.json' if continued_batch is None else '通用配合原生调查-第'+str(continued_batch)+'批.json')
    core.write(s.connection_survey_path,survey)
    review=joints.review(survey);core.write(s.folder/'通用配合体检.json',review)
    core.write(s.folder/'整装配约束图.json',review.get('assembly_constraint_graph'))
    binding=str(s.folder.parent.absolute())
    context=recommendations.prepare_context(survey,review,binding) if review.get('complete') and not review.get('mate_health_issues') else None
    draft=recommendations.draft(survey,review,binding=binding,context=context);s.connection_draft=draft
    core.write(s.folder/'装配连接自动草案.json',draft)
    overview=assembly_overview.recommend(survey,review);core.write(s.folder/'整装配组件推荐与遗漏检查.json',overview)
    from .. import assembly_assessment
    assessment=assembly_assessment.build(survey,review,overview,draft,binding=binding,draft_context=context)
    s.connection_candidates=(context or {}).get('captured_candidates',draft.get('candidates',[]))
    s.assembly_assessment=assessment;core.write(s.folder/'首轮装配处理结论.json',assessment)
    from ..connection_layers import catalog
    layers=catalog(s.call('_survey_connection_layers',model_id=s.model))
    s.assembly_layers=layers;core.write(s.folder/'分层装配检查清单.json',layers)
    return {'connection_review':review,'connection_draft':draft,'assembly_overview':overview,'assembly_layers':layers,'assembly_assessment':assessment}


def publish_review(engine,t,value):
    s=engine.sessions[t['task_id']];source_integrity.bind(t,s)
    t['assembly_layers']=value.get('assembly_layers')
    assessment=value.get('assembly_assessment')
    if assessment is None:
        from .. import assembly_assessment
        assessment=assembly_assessment.readonly(getattr(s,'connection_survey',{}),value['connection_review'])
    t['assembly_assessment']=assessment
    t.update(model_id=s.model,phase='constraint_review_ready',connection_review=value['connection_review'],connection_draft=value['connection_draft'],assembly_overview=value.get('assembly_overview'),
        next_action={'tool':'plan_mechanism_task','arguments':{'task_id':t['task_id']},
            'instruction':'AI先解释原生配合故障、压缩项及局部连接线索。按用户已说明的机械目标，用connection_intent填写组件名称及rigid/revolute/prismatic；可自动采用唯一几何轴线，仅真实歧义才集中询问。不把局部秩当全机构自由度，不为消除浮动而锁死运动。若仅体检，可直接finish恢复收尾。'})
    if assessment.get('automatic_plan_available'):
        t['next_action'].update(arguments={'task_id':t['task_id'],'auto_plan':True},instruction='AI解释首轮完整分类，自动读取建议目标的原生预演。建议机械用途仍待具体方案确认，不直接execute。')
    elif assessment.get('group_seed_suggestions'):
        t['next_action']['instruction']+='组件较多时，AI先复用已明确用途和group_seed_suggestions，自选各运动组代表件调用group_seeds只读推荐附件；只集中澄清仍冲突的归属，不把选代表件或逐件填清单交给用户。'
    t['next_action']['instruction']+='阵列件优先按已观察的完整种子链组成同用途局部组，仅为种子补必要约束，保留派生关系并逐次验证全部组成员；不要求用户逐个指定派生件。'
    if any(c.get('subassembly_solving')==0 and c.get('parent_component_id') is None for c in (getattr(s,'connection_survey',None) or {}).get('components',[])):
        t['next_action']['instruction']+='若任务明确需要固定机体或让子装配内关节参与顶层求解，AI从组件体检选择顶层实例，单独填写component_setup预演。'

    if value.get('constraint_structure'):
        from .constraint_inventory import publish
        publish(engine,t,value)
    from . import assembly_snapshot
    assembly_snapshot.publish_prepare(t,s)
    from .constraint_inventory import limited_leaf
    leaf=limited_leaf(getattr(s,'assembly_layers',None) or {},t['connection_review'])
    if leaf:
        hint={'assembly_scope_hint':leaf['instance']}
        t['assembly_brief']['limited_leaf_review']={'arguments':hint,'write_authorized':False}
        t['next_action']={'tool':'plan_mechanism_task','arguments':dict(task_id=t['task_id'],**hint),
            'instruction':'发现一条非共享柔性限位支链。先读取该层几何和配合，只有唯一临界铰点缺项才允许预演。原总装不写入。'}
    inplace=t['connection_review'].get('in_place_review')
    if inplace:
        t['assembly_brief']['in_place_review']=inplace
        t['next_action']['instruction']+=' 就地配合不属于普通配合列表。按 in_place_review 分列普通配合和就地配合，禁止把未建模的就地连接当作缺失铰链。'
        return
    from . import opposed_jaws
    suggestion=opposed_jaws.offer(getattr(s,'connection_survey',None) or {})
    if suggestion:
        t['assembly_brief']['opposed_jaws']=suggestion
        t['next_action']['instruction']+=' 若目标是双爪开合，先读 assembly_brief.opposed_jaws，说明未认证参考，结束体检后以推荐组件另建直线 motion 任务，禁止据此改配合。'
    from . import four_finger_sample, hydraulic_hinge_sample
    survey=getattr(s,'connection_survey',None) or {}
    review=four_finger_sample.identification(survey)
    sample=four_finger_sample.reviewed_option(review)
    t.pop('verified_sample_option',None)
    t.pop('verified_sample_review',None)
    if sample:
        t['verified_sample_option']=sample
        t['next_action']={'tool':'plan_mechanism_task','arguments':{'task_id':t['task_id'],'candidate_id':sample['candidate_id']},
            'instruction':'如果用户要复验四指爪开合，先预演识别到的本机验收方案，再说明改动并取得执行确认。'}
    elif ((review['component_count'],review['mate_count'])==(49,101) or
          set(four_finger_sample.OUTPUTS).issubset({short_name(c['instance']) for c in survey.get('components') or []
                                                     if isinstance(c,dict) and isinstance(c.get('instance'),str)})):
        t['verified_sample_review']=review
    hydraulic=hydraulic_hinge_sample.option(survey)
    if hydraulic:
        t['verified_sample_option']=hydraulic
        t['next_action']={'tool':'plan_mechanism_task',
            'arguments':{'task_id':t['task_id'],'candidate_id':hydraulic['candidate_id']},
            'instruction':'如需修复该液压连杆样本，预演只移除明确的旧 Motion 曲线、补一项跨层铰链定位并复算原算例。解释具体改动后取得确认。'}


def resolve(s,intents,maximum=8):
    if not isinstance(intents,list) or not 1<=len(intents)<=maximum:
        raise core.StopBatch('CONNECTION_INTENT_INVALID','本次连接目标上限为'+str(maximum)+'项。'+
            ('需要覆盖整个装配时可明确选择whole_assembly（最多128项）；局部修复可拆成各自有机械意义的批次。' if maximum==8 else ''),
            {'maximum_goals':maximum,'write_dispatched':False})
    cs=s.connection_survey['components'];out=[]
    for raw in intents:
        if hasattr(raw,'model_dump'):raw=raw.model_dump()
        if not isinstance(raw,dict) or set(raw)-{'component_a','component_b','kind','axis_hint','candidate_id'}:
            raise core.StopBatch('CONNECTION_INTENT_INVALID','连接目标含未知字段。')
        row=dict(raw)
        for key in ('component_a','component_b'):
            text=row.get(key)
            if not isinstance(text,str) or not text.strip():raise core.StopBatch('CONNECTION_INTENT_INVALID','组件名称不能为空。')
            matches=matching_components(cs,text,None)
            if len(matches)!=1:
                return None,{'needs_mechanical_clarification':True,'field':key,'name_hint':text,
                    'choices':mechanical_choices(cs,text,None),'question':'请澄清组件名称或实例后缀；AI使用当前副本候选，不需要用户抄实体ID。','write_dispatched':False}
            row[key]=matches[0]['component_id']
        if row.get('kind') not in joints.KINDS:raise core.StopBatch('CONNECTION_INTENT_INVALID','仅支持rigid/revolute/prismatic/cylindrical（轴向移动和转动均保留）。')
        if row.get('axis_hint') is not None:
            try:joints.ac.unit(row['axis_hint'])
            except (ValueError,TypeError) as error:raise core.StopBatch('CONNECTION_INTENT_INVALID','方向须为三个有限数，且不能为零向量。') from error
        for key in ('candidate_id','axis_hint'):
            if not row.get(key):row.pop(key,None)
        out.append(row)
    return out,None


def resolve_coaxial_groups(s,groups):
    if type(groups) is not list or not 1<=len(groups)<=16:
        raise core.StopBatch('CONNECTION_INTENT_INVALID','coaxial_groups需要1至16个同轴组。')
    normalized=[]
    components=s.connection_survey['components']
    for group in groups:
        if (type(group) is not dict or set(group)-{'name','axis_component','members','axis_hint','axis_point_hint_m'}
                or type(group.get('name')) is not str or not group['name'].strip()
                or type(group.get('members')) is not list or not 2<=len(group['members'])<=16
                or any(type(m) is not dict or set(m)!={'component','axial'} or m['axial'] not in ('free','located') for m in group['members'])):
            raise core.StopBatch('CONNECTION_INTENT_INVALID','同轴组需要名称、轴线载体和至少两个各自声明轴向用途的成员。')
        members=[dict(m) for m in group['members']]
        resolved={**group,'members':members}
        for obj,key in [(resolved,'axis_component'),*((m,'component') for m in members)]:
            hint=obj.get(key)
            if type(hint) is not str or not hint.strip():raise core.StopBatch('CONNECTION_INTENT_INVALID','同轴组组件名称不能为空。')
            matches=matching_components(components,hint,None)
            if len(matches)!=1:
                return None,{'needs_mechanical_clarification':True,'group':group['name'],'field':key,'name_hint':hint,
                    'choices':mechanical_choices(components,hint,None),'write_dispatched':False,'confirmation_token_created':False}
            obj[key]=matches[0]['component_id']
        for key in ('axis_hint','axis_point_hint_m'):
            v=group.get(key)
            if v is not None and (type(v) is not list or len(v)!=3 or any(type(x) not in (float,int) or not math.isfinite(x) for x in v)
                    or (key=='axis_hint' and not any(v))):
                raise core.StopBatch('CONNECTION_INTENT_INVALID','同轴组轴线方向或材料点须为三个有限数，方向不能为零。')
        normalized.append(resolved)
    return normalized,None


def select_scope(engine,t,row):
    s=engine.sessions[t['task_id']]
    s.root_connection_survey=s.connection_survey
    if row.get('solving_mode')==1:
        if not getattr(s,'checkpoint',None):
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','未取得总装导入检查点，不切换柔性文档。')
        s.root_import_checkpoint=s.checkpoint
    core.write(s.folder/'根装配原始调查.json',s.connection_survey)
    selected=s.call('_select_connection_layer',model_id=s.model,instance=row['instance'])
    core.write(s.folder/'内部装配范围绑定.json',selected)
    checkpoint=s.call('create_model_checkpoint',model_id=s.model)
    # Commit checkpoint and comparison frame together, before geometry
    # discovery can fail. Root and inner snapshots are never mixed.
    selected_inspection=s.call('inspect_model',model_id=s.model,detail_level='full')
    s.checkpoint=checkpoint['checkpoint_id'];s.initial_inspection=selected_inspection;s.import_restored=False
    selected={**selected,'scope_import_checkpoint_id':s.checkpoint,'scope_checkpoint_includes_all_import_files':True}
    s.selected_assembly_layer=selected;core.write(s.folder/'内部装配范围绑定.json',selected)
    core.write(s.folder/'内部装配导入检查点.json',checkpoint)
    t['selected_assembly_layer']=selected;engine.save(t)
    if selected.get('limited_pivot_only'):
        s.import_preflight={}
        s.readonly_constraint_inventory=False
        t.pop('constraint_structure',None)
    publish_review(engine,t,discover(s))
    t['next_action']['instruction']='当前检查范围为'+selected['selected_instance']+'的内部文档；AI使用本轮内部组件名称规划，此文档以外的层尚未补齐认证。'+t['next_action']['instruction']
    engine.save(t)


def _mate_state(inspection):
    return {m['native_feature_id']:(m['type'],m['suppressed']) for m in inspection['mates']}


def audit_continuation(session,survey,number):
    from .motion_tasks import pose_snapshot,require_same_poses
    previous=session.result_inspection
    def fixed(view):
        return {c['component_id']:c['fixed_component'] for c in view['components']}
    if (survey.get('model_id')!=session.model or survey.get('inventory_complete') is not True
            or fixed(previous)!=fixed(survey) or _mate_state(previous)!=_mate_state(survey)):
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','续批前的模型身份、既有配合或固定状态与已验证成果不一致。')
    pose=require_same_poses(pose_snapshot(previous['components']),pose_snapshot(survey['components']),'same_copy_verified_batch')
    core.write(session.folder/('续批原生起点-第'+str(number)+'批.json'),{
        'model_id':session.model,'previous_checkpoint_id':session.result_checkpoint,'match_pose':pose,
        'existing_mate_count':len(survey['mates']),'native_mate_and_fixed_inventory_match':True})


def can_continue(task,session):
    proposal=task.get('proposal') or {}
    return (task.get('phase')=='verified' and not task.get('closed') and not task.get('error')
            and task.get('verification',{}).get('declared_scope_passed') is True
            and proposal.get('completion_scope')=='declared' and not proposal.get('fixed_state_changes')
            and not proposal.get('mate_changes') and not proposal.get('group_bindings')
            and not any(g.get('coupled_verification_only') for g in proposal.get('goals',[]))
            and not task.get('assembly_sequence_id') and not getattr(session,'selected_assembly_layer',None)
            and getattr(session,'result_checkpoint',None) and getattr(session,'result_inspection',None)
            and not getattr(session,'unknown',True)
            and not any(c.get('subassembly') or c.get('parent_component_id') for c in session.result_inspection['components'])
            and len(getattr(session,'preserved_connection_goals',[]))+len(proposal.get('goals',[]))<128)


def continue_batch(engine,task):
    task_id=task['task_id']
    engine._require_session(task_id)
    session=engine.sessions[task_id]
    if not can_continue(task,session):
        raise core.StopBatch('TASK_NOT_READY_FOR_PLAN','仅已通过局部验证并明确提示 continue_in_same_copy 的活副本可在同一任务续批。请查询当前任务的 next_action。')

    def operation():
        history=task.get('connection_batch_history',[])
        number=len(history)+1
        path=session.folder/('已验证局部批次-'+str(number)+'.json')
        core.write(path,{'model_id':session.model,'proposal':task['proposal'],'verification':task['verification'],
            'confirmation':task.get('confirmation'),'result_checkpoint_id':session.result_checkpoint,
            'result_inspection':session.result_inspection})
        history.append({'batch_number':number,'evidence_path':str(path),'evidence_sha256':core.digest(path),
            'goal_count':len(task['proposal']['goals']),'verification_passed':True,
            'snapshots':[task[k] for k in ('assembly_prepare_snapshot','assembly_plan_snapshot') if task.get(k)]})
        task['connection_batch_history']=history
        session.preserved_connection_goals=[*getattr(session,'preserved_connection_goals',[]),*task['proposal']['goals']]
        for key in ('proposal','verification','confirmation','plan_token','assembly_plan_snapshot','assembly_plan_review'):
            task.pop(key,None)
        task.update(execution_consumed=False,plan_token_revoked=True)
        if not source_integrity.review(task,session)['unchanged']:
            raise core.StopBatch('SOURCE_CHANGED','原文件已变化，未在现有副本开始下一批。')
        review=discover(session,number+1)
        if review['connection_review'].get('complete') is not True or review['connection_review'].get('mate_health_issues'):
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','续批体检未通过，保留已验证批次和默认恢复入口。')
        session.connection_batch_baseline=session.result_inspection
        publish_review(engine,task,review)
        task['assembly_brief']['automatic_plan_available']=False
        task['next_action']={'tool':'plan_mechanism_task','arguments':{'task_id':task_id},
            'instruction':'已核对上批成果并复用同一CAD副本。AI推荐本批明确连接目标，解释对旧批次的保护；当前批须用新令牌重新确认。'}

    return engine._submit(task,'reviewing_next_connection_batch',operation)


def propose(engine,t,intents,rigid_groups=None,release_fixed_components=None,completion_scope='declared',assembly_scope_hint='',auto_plan=False,group_seeds=None,
            verification_mode='independent_joint_trials',moving_hint='',reference_hint='',output_hints=None,alignment_mode='strict',initial_translation_limit_mm=.001,mate_changes=None,coaxial_groups=None):
    if type(auto_plan) is not bool:raise core.StopBatch('CONNECTION_INTENT_INVALID','auto_plan须为布尔值。')
    # A complete explicit whole-machine intent uses the ordinary full planner;
    # auto_plan is not a reason to reject it or force seven public tasks.
    if auto_plan and completion_scope=='whole_assembly' and intents is not None and coaxial_groups is None:
        auto_plan=False
    if coaxial_groups is not None and (auto_plan or group_seeds is not None or assembly_scope_hint):
        raise core.StopBatch('CONNECTION_INTENT_INVALID','同轴组随明确机械目标预演，不能与自动草案、层选择或分组推荐同传。')
    if mate_changes is not None and (auto_plan or group_seeds is not None or assembly_scope_hint or not intents or alignment_mode!='strict'
            or (completion_scope=='declared' and any(value is not None for value in (rigid_groups,release_fixed_components,coaxial_groups)))):
        raise core.StopBatch('CONNECTION_INTENT_INVALID','既有配合压缩修改须随显式目标预演。局部模式仅调整目标零件对，不混用自动草案、分组、层选择、解除固定或初态平移。')
    driven=verification_mode=='driven_loop' 
    if verification_mode not in {'independent_joint_trials','driven_loop'}:raise core.StopBatch('CONNECTION_INTENT_INVALID','未知验证方式。')
    if driven:
        if alignment_mode=='strict' and initial_translation_limit_mm!=.001:raise core.StopBatch('CONNECTION_INTENT_INVALID','strict不使用初态平移预算，未静默忽略。')
        if (completion_scope!='whole_assembly' or auto_plan or group_seeds is not None or assembly_scope_hint
                or not moving_hint or not reference_hint or not isinstance(output_hints,list) or not 1<=len(output_hints)<=16
                or alignment_mode not in {'strict','small_translation','small_planar'} or (alignment_mode=='small_planar' and coaxial_groups is not None)):
            raise core.StopBatch('CONNECTION_INTENT_INVALID','整机闭环须明确主直线输入、接地参考及输出，用完整目标规划；不混用层选择或自动草案，平面微调不混用共享轴组。')
    elif (moving_hint or reference_hint or output_hints is not None or
          not ((alignment_mode=='strict' and initial_translation_limit_mm==.001) or
               (alignment_mode=='small_translation' and completion_scope=='whole_assembly' and intents and not auto_plan
                and group_seeds is None and not assembly_scope_hint))):
        raise core.StopBatch('CONNECTION_INTENT_INVALID','主驱动、输出和平面微调仅用于显式driven_loop。微量平移需显式整机目标。')
    if type(auto_plan) is not bool:raise core.StopBatch('CONNECTION_INTENT_INVALID','auto_plan须为布尔值。')
    if completion_scope not in {'declared','whole_assembly'}:raise core.StopBatch('CONNECTION_INTENT_INVALID','completion_scope须为declared或whole_assembly。')
    whole=completion_scope=='whole_assembly'
    engine._require_session(t['task_id'])
    if t['phase'] not in {'constraint_review_ready','awaiting_confirmation'}:raise core.StopBatch('TASK_NOT_READY_FOR_PLAN')
    s=engine.sessions[t['task_id']]
    preserved=getattr(s,'preserved_connection_goals',[])
    scoped_pivot=bool((getattr(s,'selected_assembly_layer',None) or {}).get('limited_pivot_only'))
    if scoped_pivot:
        suggested=(((t.get('assembly_brief') or {}).get('concentric_repair') or {}).get('limit_pivot_review') or {}).get('connection_intent')
        # The MCP schema fills optional defaults when an unchanged recommendation is sent back.
        def normalized(rows):
            return [dict({'axis_hint':None,'candidate_id':''},**row) for row in rows or []]
        if (not suggested or normalized(intents)!=normalized(suggested) or whole or auto_plan or driven or assembly_scope_hint
                or any(v is not None for v in (rigid_groups,release_fixed_components,group_seeds,mate_changes,coaxial_groups))):
            raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','柔性内部只接受同一轮临界铰点建议的一项同心复核。')
    if assembly_scope_hint and (t.get('connection_review') or {}).get('write_scope_allowed') is False:
        from .constraint_inventory import limited_leaf
        leaf=limited_leaf(s.assembly_layers,t['connection_review'])
        if (leaf and assembly_scope_hint==leaf['instance'] and not whole and not auto_plan and not driven
                and t['phase']=='constraint_review_ready' and not getattr(s,'selected_assembly_layer',None)
                and all(v is None for v in (intents,rigid_groups,release_fixed_components,group_seeds,mate_changes,coaxial_groups))):
            return engine._submit(t,'selecting_assembly_layer',lambda:select_scope(engine,t,leaf))
        raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','当前无可独立复核的唯一柔性限位层。')
    if mate_changes is not None and getattr(s,'selected_assembly_layer',None):
        raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','既有配合压缩修改须在根装配范围预演。')
    if preserved and (whole or auto_plan or assembly_scope_hint or release_fixed_components is not None or rigid_groups is not None or mate_changes is not None):
        raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','同一副本后续批次仅接受明确的局部连接目标，保留原固定状态和已通过批次。')
    loop_profile=None
    if driven:
        selected=[]
        for label,hint in [('primary_input',moving_hint),('grounded_reference',reference_hint)]+[('output',h) for h in output_hints]:
            if not isinstance(hint,str) or not hint.strip():raise core.StopBatch('CONNECTION_INTENT_INVALID','主驱动和输出必须使用组件名称。')
            matches=matching_components(s.connection_survey['components'],hint,None)
            if len(matches)!=1:return {'task_id':t['task_id'],'needs_mechanical_clarification':True,'field':label,'name_hint':hint,
                'choices':mechanical_choices(s.connection_survey['components'],hint,None),'write_dispatched':False,'confirmation_token_created':False}
            selected.append(matches[0]['component_id'])
        loop_profile={'primary':{'component_a':selected[0],'component_b':selected[1],'kind':'prismatic'},'outputs':selected[2:]}
    if group_seeds is not None:
        if intents is not None or rigid_groups is not None or release_fixed_components is not None or completion_scope!='declared' or assembly_scope_hint or auto_plan:
            raise core.StopBatch('CONNECTION_INTENT_INVALID','group_seeds仅只读推荐归属，不混用写入目标、范围选择或自动预演。')
        from .constraint_inventory import require_write_scope
        require_write_scope(t)
        from .. import group_review
        if not isinstance(group_seeds,dict):raise core.StopBatch('CONNECTION_INTENT_INVALID','group_seeds须为命名运动组到代表件名称列表。')
        normalized={}
        for label,names in group_seeds.items():
            if not isinstance(names,list):raise core.StopBatch('CONNECTION_INTENT_INVALID','每组代表件须为名称列表。')
            normalized[label]=[]
            for name in names:
                if not isinstance(name,str) or not name.strip():raise core.StopBatch('CONNECTION_INTENT_INVALID','代表件名称不能为空。')
                found=matching_components(s.connection_survey['components'],name,None)
                if len(found)!=1:return {'task_id':t['task_id'],'needs_mechanical_clarification':True,'group':label,'name_hint':name,
                    'choices':mechanical_choices(s.connection_survey['components'],name,None),'write_dispatched':False,'confirmation_token_created':False,
                    'question':'请用用途或实例后缀澄清这个组的代表件；AI不要求实体ID。'}
                normalized[label].append(found[0]['instance'])
        try:result=group_review.recommend(s.connection_survey,normalized)
        except (ValueError,TypeError) as error:raise core.StopBatch('CONNECTION_INTENT_INVALID','运动组推荐输入或范围未通过核对。',{'reason':str(error),'cad_dispatched':False}) from error
        path=s.folder/('装配分组推荐-'+uuid.uuid4().hex+'.json');core.write(path,result)
        t['group_recommendation']={**result,'evidence_path':str(path),'observation_scope':'prepare_snapshot_not_current_native_preflight'};engine.save(t)
        return {'task_id':t['task_id'],'group_recommendation':t['group_recommendation'],'write_dispatched':False,'confirmation_token_created':False,
            'pending_plan_preserved':t['phase']=='awaiting_confirmation','instruction':result['instruction']}
    if auto_plan:
        if (t.get('connection_review') or {}).get('write_scope_allowed') is False:
            suggestion=(t.get('assembly_brief') or {}).get('opposed_jaws')
            if (suggestion and t['phase']=='constraint_review_ready' and intents is None and rigid_groups is None
                    and release_fixed_components is None and not assembly_scope_hint and completion_scope=='declared'
                    and coaxial_groups is None and mate_changes is None and output_hints is None and group_seeds is None
                    and initial_translation_limit_mm==.001 and verification_mode=='independent_joint_trials'):
                return {'task_id':t['task_id'],'readonly_structure':True,'write_dispatched':False,
                        'confirmation_token_created':False,'write_scope_allowed':False,'opposed_jaws':suggestion,
                        'instruction':'根参考未认证，保留原配合。仅当用户目标为双爪开合，结束当前任务后用建议的运动件和固定件另建线性运动任务。'}
            from .constraint_inventory import require_write_scope
            require_write_scope(t)
        if rigid_groups is not None or release_fixed_components is not None or assembly_scope_hint or t['phase']!='constraint_review_ready':
            raise core.StopBatch('CONNECTION_INTENT_INVALID','自动预演须从新体检开始；分组、解除固定或替换方案用普通整机规划。',
                {'write_dispatched':False,'supported_route':{'completion_scope':'whole_assembly','auto_plan':False}})
        assessment=t.get('assembly_assessment') or {}
        if intents is not None:
            from .. import assembly_assessment
            overrides,question=resolve(s,intents,assembly_assessment.MAX_AUTOMATIC_GOALS)
            if question:return {'task_id':t['task_id'],**question}
            try:assessment=assembly_assessment.clarify(s.connection_survey,assessment,overrides)
            except (ValueError,TypeError) as error:
                raise core.StopBatch('CONNECTION_INTENT_INVALID','局部用途与当前装配证据不兼容；未派发原生预演。',{'reason':str(error),'write_dispatched':False}) from error
            t['clarified_assembly_assessment']=assessment;engine.save(t)
            core.write(s.folder/'局部用途与整机目标合并.json',assessment)
        if not assessment.get('automatic_plan_available'):
            trial=(t.get('assembly_brief') or {}).get('preserve_motion_trial') if intents is None else None
            return {'task_id':t['task_id'],'needs_mechanical_clarification':bool(assessment.get('mechanical_question_groups')),
                    **({'preserve_motion_trial':trial} if trial else {}),
                    'needs_scope_review':bool(assessment.get('proposal_review_issues') or assessment.get('write_scope_blockers')),'assembly_assessment':assessment,
                    'write_dispatched':False,'confirmation_token_created':False,
                    'whole_assembly_route':(t.get('assembly_brief',{}).get('intent_guide') or {}).get('whole_assembly_route'),
                    'candidate_search':assessment.get('candidate_search'),
                    'next_action':t.get('next_action'),
                    'instruction':(trial['instruction'] if trial else '')+'AI先读几何组和用户既有目标。已知完整用途可直接提交whole_assembly普通目标，候选搜索不完整不等于显式目标不能规划；仍需几何信息时按remaining_cursor续查，不反复auto_plan或让用户逐件填表。'}
        selected=assessment['suggested_plan_arguments'];intents=selected['connection_intent'];completion_scope=selected['completion_scope'];whole=completion_scope=='whole_assembly'
        t['automatic_mechanical_goal_proposal']=True
    elif intents is not None or rigid_groups is not None or release_fixed_components is not None:
        t.pop('automatic_mechanical_goal_proposal',None)
    if (t.get('connection_review') or {}).get('write_scope_allowed') is False:
        if intents is None and rigid_groups is None and release_fixed_components is None and coaxial_groups is None and completion_scope=='declared' and not assembly_scope_hint:
            return {'task_id':t['task_id'],'readonly_structure':True,'constraint_structure':t['constraint_structure'],
                    'connection_review':t['connection_review'],'write_dispatched':False,'confirmation_token_created':False}
        from .constraint_inventory import require_write_scope
        require_write_scope(t)
    if assembly_scope_hint:
        from ..connection_layers import resolve as resolve_layer
        if getattr(s,'selected_assembly_layer',None):
            if assembly_scope_hint!=s.selected_assembly_layer['selected_instance']:
                raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','当前内部事务范围已绑定；结束本任务后再检查其他装配层。')
        else:
            if intents is not None or rigid_groups is not None or release_fixed_components is not None or completion_scope!='declared':
                raise core.StopBatch('CONNECTION_INTENT_INVALID','先只传assembly_scope_hint选择范围并读取内部草案，再用内部组件名称形成方案；未静默忽略连接输入。')
            try:row,question=resolve_layer(s.assembly_layers,assembly_scope_hint)
            except ValueError as error:raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','装配层范围未通过校验。',{'reason':str(error),'write_dispatched':False}) from error
            if question:return {'task_id':t['task_id'],**question}
            if t['phase']=='awaiting_confirmation':
                t.pop('plan_token',None);t.pop('proposal',None);t.update(phase='constraint_review_ready',plan_token_revoked=True);engine.save(t)
            return engine._submit(t,'selecting_assembly_layer',lambda:select_scope(engine,t,row))
    if intents is None and rigid_groups is None and release_fixed_components is None and coaxial_groups is None:return {'task_id':t['task_id'],'needs_connection_intent':True,
        'assembly_assessment':t.get('assembly_assessment'),
        'connection_draft':getattr(s,'connection_draft',None) or recommendations.draft(s.connection_survey),
        'connection_review':t['connection_review'],'assembly_overview':t.get('assembly_overview'),'assembly_layers':t.get('assembly_layers'),'selected_assembly_layer':t.get('selected_assembly_layer'),'write_dispatched':False,
        'instruction':'AI读取connection_draft，用候选connection_intent及推荐依据形成整组方案；已有机械目标可直接选择，真正歧义集中询问。草案不是原生预演或执行授权，实际plan仍须传具体connection_intent。现有方案不因只读草案查询自动撤销。'}
    if t['phase']=='awaiting_confirmation':
        t['previous_plan_id']=(t.get('proposal') or {}).get('plan_id')
        t.pop('plan_token',None);t.pop('proposal',None)
        t.update(phase='constraint_review_ready',plan_token_revoked=True);engine.save(t)
    goals,question=resolve(s,intents,128 if whole else 8) if intents is not None else ([],None)
    if question:return {'task_id':t['task_id'],**question}
    groups,question=resolve_coaxial_groups(s,coaxial_groups) if coaxial_groups is not None else ([],None)
    if question:return {'task_id':t['task_id'],**question}
    expansion=None
    try:
        planning_survey=s.connection_survey
        approved_mate_changes=[]
        if mate_changes is not None:
            from .. import connection_mate_changes
            planning_survey,approved_mate_changes=connection_mate_changes.prepare(planning_survey,mate_changes,local_goals=None if whole else goals)
        coaxial_bindings=[]
        if groups:
            from .. import coaxial_groups as shared_axes
            extra,coaxial_bindings,question=shared_axes.expand(planning_survey,groups,initial_translation_limit_mm if alignment_mode=='small_translation' else None)
            if question:return {'task_id':t['task_id'],**question}
            goals+=extra
        mirror_rows=mirror_connections.review(planning_survey)
        mirror_blockers=mirror_connections.blockers(planning_survey,goals,mirror_rows)
        mirror_query=next((q['arguments'] for q in (t.get('assembly_prepare_snapshot') or {}).get('queries',[])
                           if ':mirror_dependencies:' in q['arguments']['snapshot_cursor']),None)
        if mirror_blockers:
            raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','镜向派生目标已在原生预演前识别。AI结合源件链复核机械用途，同属刚性运动时用rigid_groups保留并验证派生件；其余目标可重新提交局部方案。',
                {'reason':'mirror_occurrence_requires_source_review','blocked_goals':mirror_blockers,
                 'remaining_goal_indices_not_verified':[i for i in range(len(goals)) if all(b['goal_index']!=i for b in mirror_blockers)],
                 'cad_dispatched':False,'write_dispatched':False,'confirmation_token_created':False,
                 'partial_submission':False,'automatic_goal_remap':False,'mirror_review_arguments':mirror_query})
        if len(goals)>(128 if whole else 8) or len(goals)+len(preserved)>128:
            raise ValueError('connection_goal_budget_exceeded_after_group_expansion')
        pairs=[frozenset((g['component_a'],g['component_b'])) for g in [*goals,*preserved]]
        if len(set(pairs))!=len(pairs):raise ValueError('duplicate_or_conflicting_connection_goals')
        attachments=[]
        if whole and loop_profile and alignment_mode=='small_planar':
            from . import jaw_mounts
            rigid_groups,attachments=jaw_mounts.review(planning_survey,rigid_groups,release_fixed_components,loop_profile['outputs'],goals)
            if any(row['status'] in ('conflict','ambiguous') for row in attachments):
                return dict(task_id=t['task_id'],status='attachment_review_required',needs_mechanical_clarification=True,
                            write_dispatched=False,confirmation_token_created=False,attachment_review=attachments,
                            instruction='安装孔列与分组冲突或候选不唯一。核对表中附件及所属输出组，澄清后重新规划。')
        if rigid_groups is not None or release_fixed_components is not None:
            expansion=connection_groups.expand(planning_survey,goals,rigid_groups,release_fixed_components,whole_assembly=whole)
            core.write(s.folder/'整组目标展开.json',{k:v for k,v in expansion.items() if k!='planning_survey'})
            if expansion['status']!='group_expanded':return {'task_id':t['task_id'],**{k:v for k,v in expansion.items() if k!='planning_survey'},'confirmation_token_created':False}
            for group in expansion['rigid_groups']:
                added=[row['attachment_id'] for row in attachments if row['status']=='proposed' and row['suggested_group']==group['name']]
                if added:
                    group.update(mechanical_membership_source='declared_group_with_proposed_attachment_members',
                                 proposed_attachment_ids=added)
            goals=expansion['goals'];planning_survey=expansion['planning_survey']
        if whole:
            goals.sort(key=lambda g:g['kind']!='rigid')
            coverage=assembly_overview.coverage(s.connection_survey,goals,(expansion or {}).get('group_bindings',[]))
            core.write(s.folder/'整装配目标覆盖.json',coverage)
            if not coverage['all_components_have_declared_targets']:
                return {'task_id':t['task_id'],'status':'assembly_goal_coverage_required','component_coverage':coverage,
                        'write_dispatched':False,'confirmation_token_created':False,'instruction':'整装配方案仍有未声明组件。AI结合用户目标归组或集中澄清，不把未分配件默认静止，也不部分提交。'}
        initialization=None
        if alignment_mode in ('small_translation','small_planar'):
            from .. import initial_translation,planar_alignment
            planner=planar_alignment if alignment_mode=='small_planar' else initial_translation
            planning_survey,initialization=planner.propose(planning_survey,goals,initial_translation_limit_mm)
            original={c['component_id']:c['fixed_component'] for c in s.connection_survey['components']}
            for row in initialization['entries']:row['initially_fixed']=original[row['component_id']]
            if alignment_mode=='small_planar':
                for goal in goals:goal.pop('candidate_id',None)
            core.write(s.folder/'微量初态平移预测.json',initialization)
        if groups:shared_axes.rebind(planning_survey,goals,coaxial_bindings,initialization)
        proposal=joints.plan(planning_survey,goals,whole_assembly=whole,driven_loop=loop_profile,preserved_goals=preserved,planar_locks=alignment_mode=='small_planar')
        if coaxial_bindings:proposal['coaxial_groups']=coaxial_bindings
        if approved_mate_changes:proposal['mate_changes']=approved_mate_changes
        if initialization is not None:proposal['initial_translation']=initialization
        if any(g.get('coupled_verification_only') for g in proposal.get('goals',[])) and (expansion is not None or whole):
            raise ValueError('coupled_verification_cannot_mix_supplements')
        if expansion:
            proposal.update(group_bindings=expansion['group_bindings'],rigid_groups=expansion['rigid_groups'],
                pattern_scope_reviews=expansion.get('pattern_scope_reviews',[]),
                fixed_state_changes=expansion['fixed_state_changes'],skipped_existing_pairs=expansion['skipped_existing_pairs'],
                unassigned_components=expansion['unassigned_components'],mechanical_ownership_of_unassigned_components_inferred=False)
    except (ValueError,TypeError) as error:
        reason=str(error)
        code='CONNECTION_GOAL_CONFLICT' if reason in {'existing_constraints_conflict_with_declared_motion','existing_indirect_constraints_conflict_with_declared_motion','proposed_group_constraints_conflict_with_declared_motion','mobile_joint_inside_declared_rigid_group','both_components_fixed_no_floating_target_for_native_trial','native_fully_constrained_mobile_goal_requires_review','native_full_constraint_conflicts_with_supported_missing_rank'} else 'CONNECTION_SCOPE_UNSUPPORTED' if reason in {'coupled_verification_cannot_mix_supplements','native_inventory_or_health_requires_review','pattern_group_requires_seed_scope_review','pattern_member_fixed_release_unsupported','fixed_release_requires_an_existing_fixed_reference_to_remain'} else 'CONNECTION_INTENT_INVALID'
        explanation={'local_mate_change_requires_matching_declared_pair':'已有配合不在任何已声明的局部目标零件对内。先复核受影响的机械关系，跨零件对的整机调整使用whole_assembly。',
            'native_fully_constrained_mobile_goal_requires_review':'局部运动线索与原生全约束观察冲突；先核对装配模型作用域及整条约束链，未解固定或补配合。',
            'native_full_constraint_conflicts_with_supported_missing_rank':'原生报告已全约束，但受支持局部模型仍有缺口；未知约束不能当作不存在，未继续补配合。',
            'existing_constraints_conflict_with_declared_motion':'原配合与目标运动冲突；未自动删除、压缩或解除固定。',
            'existing_indirect_constraints_conflict_with_declared_motion':'受支持的间接约束链与目标运动冲突；AI核对整装配约束图，不把直接配合较少当成缺项，不自动删除旧约束。',
            'proposed_group_constraints_conflict_with_declared_motion':'整组目标在闭环中约束了某个声明副的独立运动；AI读取具体冲突目标。若设计就是联动闭环，须明确主输入和输出后评估driven_loop；不把该见证自动解释为应删除的配合。',
            'driven_loop_primary_input_locked_or_incompatible':'完整目标使主输入锁死或与声明方向不兼容；AI读取秩变化和闭合目标见证，核对关节用途，不强行放行或自动删除约束。',
            'driven_loop_primary_goal_not_unique':'在完整目标中找不到唯一匹配的主滑动副。AI读取有名称和秩的候选，先推荐符合浮动输入和接地参考的组，再澄清剩余歧义。',
            'driven_loop_requires_floating_input_and_grounded_reference':'主输入需要浮动件和接地参考；AI读取满足条件的主滑动副候选，核对机构实际驱动。',
            'driven_loop_declared_targets_not_fulfilled':'拟建配合未实现完整目标。AI查看目标级零件对、秩及额外自由方向，重新核对材料参考。',
            'driven_loop_actions_exceed_declared_targets':'拟建配合增加了未声明的约束。AI查看目标级秩、受限方向和拟建关系，再重新预演。',
            'both_components_fixed_no_floating_target_for_native_trial':'目标两件均固定；先澄清机械目标，未自动解除固定。'}.get(reason,'连接目标或当前受支持范围未通过校验；AI核对诊断，不重试写入。')
        if reason=='pattern_group_requires_seed_scope_review':explanation='局部阵列的种子链、原生关系或同组范围未完整认证。AI先核对诊断中的种子归属并补全同用途组；不让用户逐个填写实体，不对派生件重试写入。'
        if reason in {'driven_loop_primary_input_locked_or_incompatible','driven_loop_declared_targets_not_fulfilled','driven_loop_actions_exceed_declared_targets','proposed_batch_conflicts_with_previously_verified_goal'}:
            code='CONNECTION_GOAL_CONFLICT'
        if reason=='active_axial_stroke_requires_preservation':
            code='CONNECTION_GOAL_CONFLICT'
            explanation='原生同心与轴向限距指向可变行程。保留滑动，勿补固定间距。若确需改造，先单独核对限距和运动目标。'
        if reason=='proposed_batch_conflicts_with_previously_verified_goal':
            explanation='下一批会改变已通过连接的受支持相对自由度。AI核对冲突零件对，当前批未进入原生预演。'
        raise core.StopBatch(code,explanation,{'reason':reason,'cad_dispatched':False,'write_dispatched':False,
            'native_state_review_path':str(s.folder/'通用配合体检.json'),
            'constraint_graph_path':str(s.folder/'整装配约束图.json'),
            'component_state_observations':[{'instance':c['instance'],'fixed_component':c.get('fixed_component'),'constraint_state':c.get('constraint_state')}
                for c in s.connection_survey['components'] if c['component_id'] in {getattr(error,'diagnostics',{}).get('component_a'),getattr(error,'diagnostics',{}).get('component_b')}],
            'nonlinear_constraints_observed':s.connection_survey.get('nonlinear_constraints',[]),
            'group_intent_diagnostics':getattr(error,'diagnostics',None),
            'observation_scope':'whole_inventory_non_equality_constraints_are_not_proven_root_causes',
            'original_mates_or_fixed_flags_automatically_changed':False}) from error
    if whole and proposal['status']=='plan_ready':
        proposal['component_coverage']=coverage
        try:transaction=connection_batches.prepare(proposal)
        except ValueError as error:raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','整装配事务预算或完整性未通过，未部分提交。',{'reason':str(error),'write_dispatched':False}) from error
        core.write(s.folder/'整装配冻结批次.json',transaction)
    if attachments:proposal['attachment_review']=attachments
    proposal['selected_assembly_layer']=getattr(s,'selected_assembly_layer',None)
    core.write(s.folder/'通用连接补齐规划.json',proposal)
    if proposal['status']!='plan_ready':return {'task_id':t['task_id'],**proposal,
        'instruction':'仅当前已支持几何范围；AI解释缺失参考或轴线歧义，未部分提交配合。'}
    def operation():
        from . import coupled_motion,mate_motion
        from .. import angle_limits
        loop=proposal.get('driven_loop_review')
        toggle=None
        if not (whole or loop or (proposal['selected_assembly_layer'] and not scoped_pivot) or t.get('connection_batch_history')):
            toggle=angle_limits.supplemental_trial(s.connection_survey,proposal)
        if scoped_pivot and not toggle:
            raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','柔性层未取得单一限位铰点双向验证证据。')
        if toggle:
            pin=toggle['pivots'][0]
            faces=mate_motion.component_geometry(s,pin['component_a'])
            matches=[v for v in faces if v.get('component_id')==pin['component_a'] and v.get('kind')=='cylindrical_axis'
                     and joints._line_matches(v,pin)]
            if not matches:
                raise core.StopBatch('MOTION_POSE_EVIDENCE_UNAVAILABLE','限位铰链缺少同轴驱动面，未创建临时角度约束。')
            face=min(matches,key=lambda v:(-v.get('area_m2',0),v['entity_id']))
            pin['axis_global']=face['axis_global']
            toggle['driver']=dict(drive=face,positive_trial_reverse=False)
            proposal['goals'][0]['rotary_trial_driver']=None
            proposal['limit_pivot_trial']=toggle
        if loop:
            primary=proposal['goals'][loop['primary_goal_index']]
            primary['driven_loop_driver']=coupled_motion.choose(primary,mate_motion.component_geometry(s,primary['component_a'],'planar_normal'))
            if alignment_mode=='small_planar':primary['driven_loop_driver'].update(speed_mm_s=.05,translation_step_m=.00005)
        for goal in proposal['goals']:
            if goal.get('coupled_verification_only'):
                goal['coupled_motion_driver']=coupled_motion.choose(goal,mate_motion.component_geometry(s,goal['component_a'],'planar_normal'))
        core.write(s.folder/'通用连接补齐规划.json',proposal)
        payload=connection_batches.request(transaction,0,s.connection_survey['reference_state_signature']) if whole else {**proposal,'reference_state_signature':s.connection_survey['reference_state_signature']}
        native=s.call('_preview_assembly_connections',model_id=s.model,proposal_json=json.dumps(payload,ensure_ascii=False))
        from .. import assembly_assessment
        assessment=assembly_assessment.for_plan(s.connection_survey,proposal);assessment['native_preview_completed']=True
        t['assembly_assessment']=assessment;core.write(s.folder/'具体目标逐组件结论.json',assessment)
        if whole:t['connection_transaction']=transaction
        else:t.pop('connection_transaction',None)
        t.update(phase='awaiting_confirmation',plan_token=uuid.uuid4().hex,plan_token_revoked=False,proposal={**native,
            'actions':proposal['actions'],'goals':proposal['goals'],'expected_added_mates':len(proposal['actions']),
            'fixed_state_changes':proposal.get('fixed_state_changes',[]),'mate_changes':proposal.get('mate_changes',[]),'completion_scope':completion_scope,
            'verification_mode':verification_mode,'driven_loop_review':proposal.get('driven_loop_review'),'initial_translation':proposal.get('initial_translation'),
            'attachment_review':attachments,
            'construction_review':proposal.get('construction_review'),
            'linear_allowed_trial_strategy':'temporary_native_motion_study_0_1mm_per_s_1s_30fps_then_verified_checkpoint_restore' if any(g.get('coupled_verification_only') for g in proposal['goals']) else native.get('linear_allowed_trial_strategy'),
            'batches':transaction['batches'] if whole else None,'component_coverage':proposal.get('component_coverage'),
            'all_or_restore_import_checkpoint':whole,'omitted_native_feature_ids':proposal['omitted_native_feature_ids'],
            'group_bindings':proposal.get('group_bindings',[]),'rigid_groups':proposal.get('rigid_groups',[]),'coaxial_groups':proposal.get('coaxial_groups',[]),
            'pattern_scope_reviews':proposal.get('pattern_scope_reviews',[]),
            'skipped_existing_pairs':proposal.get('skipped_existing_pairs',[]),'unassigned_components':proposal.get('unassigned_components',[]),
            'scope':'declared_basic_joints_small_trials_only_not_global_DOF_or_full_travel',
            'finish_policy':'restore_import_checkpoint_by_default'},
            next_action={'tool':'execute_mechanism_task','arguments':{'task_id':t['task_id']},
                'instruction':('本方案仅验证已有丝杆联动：新增0项，不解除固定；保留全约束原生观测。正反向各创建临时线性马达，0.1mm/s、1秒、30fps，逐帧核对丝杆关系、限位和接地参考并恢复移除；不添加临时距离配合。' if any(g.get('coupled_verification_only') for g in proposal['goals']) else '允许方向可使用临时距离或角度约束驱动，逐次恢复成果检查点移除。')+'解释连接目标、自动采用轴线、逐项新增配合、保留的旧约束及未知项、仅副本初态准备和有界试验范围。禁止方向用装配移动求解。取得当前具体方案授权后一次执行。未证明全行程、受力或接触；默认恢复原导入状态。'})
        if toggle:
            t['proposal'].update(verification_mode='limit_pivot_motion',limit_pivot_trial=toggle,
                rotary_allowed_trial_strategy='temporary_relative_rotary_motion_two_directions_restored')
            t['next_action']['instruction']='说明临界姿态、保留原限位及新增同心。经确认后以 '+toggle['moving_component_hint']+' 相对 '+toggle['reference_component_hint']+' 正反各 0.6° 试算，每次 1 秒 30 fps，核对四铰点、输出和恢复。不声明独立自由度或全行程。'
        if native.get('configuration_scope'):
            t['next_action']['instruction']='说明新增配合只在当前配置生效，并报告受保护的其他配置。'+t['next_action']['instruction']
        if t.get('automatic_mechanical_goal_proposal'):t['next_action']['instruction']='这些连接用途由AI提出，尚未证明设计意图。先向用户集中确认各运动组应保留的运动及具体改动，再执行。'+t['next_action']['instruction']
        if driven:
            t['proposal']['verification']={'method':'native_primary_driven_motion_both_signs_all_components_all_declared_joints_and_outputs',
                'duration_s_per_direction':1,'output_fps':30,'input_translation_m_per_direction':primary['driven_loop_driver']['translation_step_m'],
                'independent_joint_actuation_certified':False,'whole_travel_certified':False}
            t['next_action']['instruction']='解释完整连接及主直线驱动、全部输出；闭环局部铰接不承诺能独立转动。执行后须正反各'+str(primary['driven_loop_driver']['speed_mm_s'])+'毫米临时Motion，逐帧核对全部组件、全部关节、接地件静止和各输出确实运动，逐次恢复。未证明全行程或接触受力。'
        if attachments:
            t['next_action']['instruction']+='解释attachment_review中按孔列和厚度推测的附件归属，随方案确认，几何匹配不能证明设计意图。'
        if (proposal.get('initial_translation') or {}).get('requires_alignment_confirmation'):
            scope='微量平移和转动，说明最大转角、包围盒角点位移及预算。' if alignment_mode=='small_planar' else '微量平移，无旋转。'
            if proposal['initial_translation'].get('preserved_sleeve_orientations'):
                scope+='确认清单内无定向特征的圆套保持原始周向姿态，平移就位后才锁定。'
            t['next_action']['instruction']+='零配合初态'+scope+'说明解除固定清单、最大预测平移及预算，另行取得alignment_confirmed授权。默认恢复原导入状态。'
        from . import assembly_snapshot
        assembly_snapshot.publish_plan(t,s)
    return engine._submit(t,'planning',operation)


def execute(engine,t,token,confirmed,scope_confirmed,alignment_confirmed):
    from .constraint_inventory import require_write_scope
    require_write_scope(t)
    engine._require_session(t['task_id'])
    if confirmed is not True or scope_confirmed is not True:raise core.StopBatch('CONFIRMATION_REQUIRED','须确认补齐和有限位移验证的具体范围。')
    task_execution.require_plan_token(t,token)
    init=t['proposal'].get('initial_translation') or {};needs_alignment=init.get('requires_alignment_confirmation') is True
    if needs_alignment and alignment_confirmed is not True:raise core.StopBatch('CONFIRMATION_REQUIRED','须另行确认冻结方案中的平移、转角和零件边界位移预算。',{'separate_alignment_confirmation_required':True,'constraint_write_dispatched':False})
    if not needs_alignment and alignment_confirmed is not False:raise core.StopBatch('CONNECTION_INTENT_INVALID','当前方案未包含待确认的初态调整。')
    t['execution_consumed']=True;t['confirmation']={'confirmed':True,'scope_confirmed':True,'alignment_confirmed':alignment_confirmed};engine.save(t)
    def perform():
        s=engine.sessions[t['task_id']];s.import_restored=False
        if t.get('connection_transaction'):
            from .connection_batch_task import apply
            applied=apply(engine,t,s)
        else:applied=s.call('_apply_assembly_connections',plan_id=t['proposal']['plan_id'],confirmed=True)
        core.write(s.folder/'通用连接补齐成果.json',applied)
        configuration_scope=t['proposal'].get('configuration_scope')
        if configuration_scope and (applied.get('other_configurations_verified') is not True or
                any(applied.get(key)!=value for key,value in configuration_scope.items())):
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','补齐配合缺少已确认的其他配置核验。')
        s.committed=True
        captured=s.capture_applied_result()
        from .assembly_snapshot import record_native_inventory
        record_native_inventory(t,s,captured)
        expected_fixed={c['component_id']:c['fixed_component'] for c in s.connection_survey['components']}
        for change in t['proposal'].get('fixed_state_changes',[]):
            if expected_fixed.get(change['component_id']) is not True or change['before'] is not True or change['after'] is not False:
                raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','固定状态变更与明确方案不符。')
            expected_fixed[change['component_id']]=False
        actual_fixed={c['component_id']:c['fixed_component'] for c in s.result_inspection['components']}
        fixed_audit={'passed':actual_fixed==expected_fixed,'expected':expected_fixed,'actual':actual_fixed,'changes':t['proposal'].get('fixed_state_changes',[])}
        core.write(s.folder/'固定状态变更核对.json',fixed_audit)
        if not fixed_audit['passed']:raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','实际固定标志超出确认的解除固定名单。',fixed_audit)
        expected_mates=_mate_state(getattr(s,'connection_batch_baseline',s.initial_inspection))
        for change in t['proposal'].get('mate_changes',[]):expected_mates[change['native_feature_id']]=(change['type'],change['after'])
        actual_mates=_mate_state(s.result_inspection)
        mate_audit={'passed':all(actual_mates.get(k)==v for k,v in expected_mates.items()),
                    'changes':t['proposal'].get('mate_changes',[]),'scope':'all_existing_mate_ids_types_and_expected_suppression_from_actual_result_readback'}
        core.write(s.folder/'既有配合压缩修改核对.json',mate_audit)
        if not mate_audit['passed']:raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','成果读回的原配合状态超出确认的压缩修改。',mate_audit)
        from . import four_finger_sample
        if t['proposal'].get('sample_id')==four_finger_sample.ID:
            four_finger_sample.verify(t,s,applied)
            return
        if t['proposal'].get('hydraulic_hinge'):
            from . import hydraulic_hinge_sample
            hydraulic_hinge_sample.verify(t,s,applied)
            return
        poses={c['component_id']:c['transform'] for c in s.result_inspection['components']}
        from .. import coupled_connections
        coupled_bounds={i:coupled_connections.bind(goal['coupling_evidence'],poses) for i,goal in enumerate(t['proposal']['goals']) if goal.get('coupled_verification_only')}
        if coupled_bounds and (t['proposal'].get('actions') or t['proposal'].get('fixed_state_changes') or t['proposal'].get('mate_changes')):raise core.StopBatch('CONNECTION_SCOPE_UNSUPPORTED','既有联动受限验证不允许持久配合或固定状态写入。')
        coupled_signs={}
        if coupled_bounds:core.write(s.folder/'联动有界审计绑定.json',coupled_bounds)
        try:bounds=[trials.bind(goal,poses) for goal in t['proposal']['goals']]
        except (ValueError,KeyError,TypeError) as error:raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','初态材料参考绑定未通过。',{'reason':str(error)}) from error
        hierarchy=assembly_hierarchy.analyze(s.result_inspection['components']);expected_parents=hierarchy['parents'] if hierarchy['native_observed'] else None
        declared_count=len(bounds);declared_pairs={frozenset((g['component_a'],g['component_b'])) for g in t['proposal']['goals']}
        preserved=getattr(s,'preserved_connection_goals',[])
        for goal in preserved:
            bounds.append(trials.bind(goal,poses))
            declared_pairs.add(frozenset((goal['component_a'],goal['component_b'])))
        preserved_count=len(bounds)-declared_count
        for binding in t['proposal'].get('group_bindings',[]):
            pair=frozenset((binding['component_a'],binding['component_b']))
            if pair not in declared_pairs:bounds.append(trials.bind(binding,poses));declared_pairs.add(pair)
        group_extra_count=len(bounds)-declared_count-preserved_count
        for binding in hierarchy['rigid_child_pairs']:
            pair=frozenset((binding['component_a'],binding['component_b']))
            if pair not in declared_pairs:bounds.append(trials.bind(binding,poses));declared_pairs.add(pair)
        hierarchy_extra_count=len(bounds)-declared_count-group_extra_count-preserved_count
        observed=joints.review({'components':s.result_inspection['components'],'mates':s.result_inspection['mates'],'inventory_complete':True})
        for row in observed['connections']:
            if row['recommended_joint_type'] not in joints.KINDS or frozenset((row['component_a'],row['component_b'])) in declared_pairs:continue
            old_goal={**row,'kind':row['recommended_joint_type'],'reference_point_global_m':row.get('axis_point_global_m')}
            bounds.append(trials.bind(old_goal,poses))
        core.write(s.folder/'已有连接运动保留绑定.json',bounds[declared_count:])
        audits=[];passed=True;toggle=t['proposal'].get('limit_pivot_trial')
        driven_review=toggle or t['proposal'].get('driven_loop_review')
        if driven_review:
            from . import driven_loop_motion
            audits=driven_loop_motion.run(s,t['proposal']['goals'],poses,bounds,driven_review)
            passed=len(audits)==2 and all(a['passed'] for a in audits)
        active_limits=trials.boundary_limits(s.connection_survey) if not driven_review else []
        passed_allowed={};pending_blocked={}
        def read_blocked_probe(probe_id,component_id,trial,target_json):
            path=core.no_links(s.runtime/'runs/connection-probes'/(probe_id+'.json'))
            path.relative_to(s.runtime.resolve())
            if not path.is_file():return None,None,None
            evidence=core.read(path)
            if (evidence.get('model_id')!=s.model or evidence.get('probe_id')!=probe_id
                    or evidence.get('component_id')!=component_id):return None,None,None
            try:binding=trials.require_target_binding(evidence,trial['target'],target_json)
            except (ValueError,KeyError,TypeError):return None,None,None
            receipt={'probe_id':probe_id,'artifact_path':str(path),'sha256':core.digest(path),
                     'restoration_status':evidence.get('restoration_status'),'native_motion_study_solved':False}
            return evidence,binding,receipt
        def record_audit(goal_idx,goal_obj,audit_row,binding,receipt):
            audits.append({**audit_row,'joint':{'goal_index':goal_idx,'kind':goal_obj['kind'],
                'component_a':goal_obj['component_a'],'component_b':goal_obj['component_b']},
                'request_target_binding':binding,'artifact':receipt})
            if getattr(s,'selected_assembly_layer',None):
                layer_audit=s.call('_verify_connection_layer',model_id=s.model)
                core.write(s.folder/('内部试验总装守卫-'+str(len(audits))+'.json'),layer_audit)
            core.write(s.folder/'基础运动副有界验证.json',audits)
        for i,goal in enumerate(t['proposal']['goals'] if not driven_review else []):
            for trial in trials.trials(goal,poses):
                if not passed:break
                if i in coupled_bounds and trial['allowed']:
                    from . import coupled_motion
                    audit=coupled_motion.run(s,goal,trial,poses,bounds,i,coupled_bounds[i])
                    sign=audit['observed_signed_relation'];previous=coupled_signs.setdefault(i,sign)
                    audit['signed_relation_consistent']=previous==sign;audit['passed']=audit['passed'] and previous==sign
                    audits.append(audit);core.write(s.folder/'基础运动副有界验证.json',audits);passed=audit['passed']
                    continue
                pair_key=(i,trial['angular'])
                probe_id=uuid.uuid4().hex;s.state('bounded_joint_trial','正在验证允许运动与禁止方向，并逐次核对全部组件恢复…',goal_index=i,trial=trial['label'])
                target_json=json.dumps(trial['target'])
                try:
                    receipt=s.call('_probe_assembly_connection_pose',model_id=s.model,component_id=goal['component_a'],
                        target_json=target_json,checkpoint_id=s.result_checkpoint,probe_id=probe_id,
                        goal_index=i,allowed_trial=trial['allowed'])
                except CadError as error:
                    if (trial['allowed'] and active_limits and i not in coupled_bounds
                            and pair_key not in pending_blocked and trials.is_restored_overdefined_error(error)):
                        blocked_evidence,blocked_binding,blocked_receipt=read_blocked_probe(probe_id,goal['component_a'],trial,target_json)
                        if blocked_evidence is not None:
                            if pair_key in passed_allowed:
                                pass_ev,pass_audit=passed_allowed[pair_key]
                                stop_audit=trials.audit_boundary_limit_stop(trial,blocked_evidence,pass_ev,pass_audit,active_limits,poses)
                                if stop_audit is not None:
                                    record_audit(i,goal,stop_audit,blocked_binding,blocked_receipt)
                                    continue
                            else:
                                pending_blocked[pair_key]=(trial,error,blocked_evidence,blocked_binding,blocked_receipt)
                                continue
                    capture_trial_budget_failure(s,error,probe_id,trial,goal['component_a'],target_json)
                    raise
                path=core.no_links(core.Path(receipt['artifact_path']));path.relative_to(s.runtime.resolve())
                if path.name!=probe_id+'.json' or receipt.get('sha256')!=core.digest(path):raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','试验工件身份或哈希不符。')
                evidence=core.read(path)
                if evidence.get('model_id')!=s.model or evidence.get('probe_id')!=probe_id or evidence.get('component_id')!=goal['component_a']:
                    raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','试验证据与当前请求不符。')
                try:
                    binding=trials.require_target_binding(evidence,trial['target'],target_json)
                    audit=trials.audit(evidence,bounds,i,trial,poses,expected_parents)
                    if i in coupled_bounds:
                        coupled=coupled_connections.audit(coupled_bounds[i],evidence['after']);sign=coupled['observed_signed_relation']
                        if sign is not None:
                            previous=coupled_signs.setdefault(i,sign);coupled['signed_relation_consistent']=previous==sign;coupled['passed']=coupled['passed'] and previous==sign
                        audit['coupled_motion_checks']=coupled;audit['passed']=audit['passed'] and coupled['passed']
                except (ValueError,KeyError,TypeError) as error:raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','试验变换或证据范围无效。',{'reason':str(error),'artifact':receipt}) from error
                record_audit(i,goal,audit,binding,receipt);passed=audit['passed']
                if passed and trial['allowed'] and i not in coupled_bounds:
                    passed_allowed[pair_key]=(evidence,audit)
                    if pair_key in pending_blocked:
                        b_trial,b_error,b_ev,b_bind,b_rec=pending_blocked.pop(pair_key)
                        stop_audit=trials.audit_boundary_limit_stop(b_trial,b_ev,evidence,audit,active_limits,poses)
                        if stop_audit is None:raise b_error
                        record_audit(i,goal,stop_audit,b_bind,b_rec)
            for key in [k for k in pending_blocked if k[0]==i]:
                _,b_error,_,_,_=pending_blocked.pop(key)
                if passed:raise b_error
        boundary_stop=any(a.get('boundary_limit_stop_observed') for a in audits)
        proof={'declared_scope_passed':passed,'method':'native_primary_driven_closed_loop_small_motion' if driven_review else 'native_motion_and_assembly_solver_small_trials' if coupled_bounds else 'native_assembly_solver_small_pose_trials',
            'driven_loop_review':None if toggle else driven_review,'limit_pivot_trial':toggle,'initial_translation':t['proposal'].get('initial_translation'),
            'independent_joint_actuation_certified':False,
            'boundary_limit_stop_observed':boundary_stop,
            'bidirectional_allowed_travel_verified':passed and not boundary_stop,
            'whole_assembly_declared_targets_passed':passed and t['proposal'].get('completion_scope')=='whole_assembly',
            'component_coverage':t['proposal'].get('component_coverage'),'batch_count':(t.get('connection_transaction') or {}).get('batch_count',1),
            'fixed_state_changes_verified':True,'fixed_state_changes':t['proposal'].get('fixed_state_changes',[]),
            'existing_mate_changes_verified':mate_audit['passed'],'existing_mate_changes':mate_audit['changes'],
            'connection_count':declared_count,'existing_supported_connection_checks':len(bounds)-declared_count-group_extra_count-hierarchy_extra_count,
            'previous_batch_joint_checks_per_trial':preserved_count,
            'native_rigid_subassembly_binding_checks':hierarchy_extra_count,
            'additional_group_binding_checks':group_extra_count,'declared_group_bindings_checked_per_trial':len(t['proposal'].get('group_bindings',[])),
            'declared_pattern_bindings_checked_per_trial':len(t['proposal'].get('pattern_scope_reviews',[])),
            'existing_connection_scope':'supported_native_pair_relations_only_not_unknown_constraints_or_global_DOF',
            'omitted_native_feature_ids':observed['omitted_native_feature_ids'],
            'coupled_verification_only':bool(coupled_bounds),'persistent_mates_added_for_coupled_review':0 if coupled_bounds else None,
            'completed_trials':len(audits),'trials':audits,'native_motion_study_solved':bool(coupled_bounds or driven_review),
            'global_DOF_certified':False,'whole_travel_certified':False,'contact_or_force_validated':False,
            'position_tolerance_m':trials.POSITION_TOLERANCE_M,'angle_tolerance_rad':trials.ANGLE_TOLERANCE_RAD}
        if configuration_scope:
            proof['configuration_scope']={**configuration_scope,'other_configurations_verified':True}
        if passed and getattr(s,'selected_assembly_layer',None):
            guard=s.call('_verify_connection_layer',model_id=s.model,rebuild_root=True)
            proof['assembly_layer_guard']=guard;proof['selected_assembly_layer']=s.selected_assembly_layer
            s.capture_applied_result()
            core.write(s.folder/'内部补齐总装守卫.json',guard)
        t['verification']=proof;core.write(s.folder/'通用配合验证结论.json',proof)
        if not passed:raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','补齐或有界运动验证未通过，停止后续试验；默认收尾恢复导入检查点。',proof)
        boundary_note=' 部分关节因初态顶在原生限位端点，已核实离开端点单向可动、反方向被原生限位拦截且全部禁止方向通过，不声称双向或全行程通过。' if boundary_stop else ''
        t.update(phase='verified',next_action={'tool':'finish_mechanism_task','arguments':{'task_id':t['task_id']},
            'instruction':'报告本次声明连接的小位移验证、旧约束和固定状态保持及每次恢复；不声称全机构自由度或全行程通过。'+boundary_note+'默认恢复导入检查点并正常退出；只有用户明确要求才保留已验证成果副本。'})
        if (getattr(s,'selected_assembly_layer',None) or {}).get('limited_pivot_only'):
            t['next_action']['instruction']+=' 已通过内部双向试算和回装核对。可在本任务单独传 reassembled_motion 指定相对转角、总装输出基准点、方向、位移和静止件，再次确认运动方案。'
        if can_continue(t,s):
            t['next_action']['continue_in_same_copy']={'tool':'plan_mechanism_task',
                'arguments':{'task_id':t['task_id'],'continue_verified_batch':True},
                'instruction':'只有还有补齐任务才复用当前副本，先复核上批成果，每批独立确认。'}
    def operation():
        try:return perform()
        except Exception as error:
            if isinstance(error,CadError) and error.code=='CONNECTION_APPLY_ROLLED_BACK' and isinstance(error.diagnostics,dict):
                details=error.diagnostics.get('details') or {}
                failed=details.get('failed_action') or {}
                original=(details.get('original_failure') or {}).get('details') or {}
                if original.get('native_error_name')=='swAddMateError_OverDefinedAssembly':
                    from ..mate_redundancy import review as redundancy_review
                    candidates=redundancy_review(engine.sessions[t['task_id']].connection_survey)
                    endpoints={failed.get('component_a'),failed.get('component_b')}
                    related=[c for c in candidates if endpoints.intersection(c['component_ids'])]
                    details['same_endpoint_redundancy_candidates']=related[:8]
                    details['snapshot_redundancy_candidate_count']=len(candidates)
                    details['conflicting_existing_mates_status']='not_proven_by_local_rank'
            if t.get('connection_transaction'):
                from .connection_batch_task import restore_failed_transaction
                restore_failed_transaction(engine.sessions[t['task_id']],t,error)
            raise
    return engine._submit(t,'executing',operation)
