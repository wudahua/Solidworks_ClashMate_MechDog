"""Task-bound compact observations and plan review. No Bridge or CAD calls."""
import copy,hashlib,json,re,threading
from collections import OrderedDict
from pathlib import Path
from . import core

PAGE_BYTES=8000
PAGE_ROWS=16
EXPANDED_PAGE_BYTES=14000
RECOMMENDED_PAGE_ROWS=50
KINDS=('components','candidates','goals','questions','geometry','actions','groups','fixed_changes','mechanical_groups','mate_changes','mates','mirror_dependencies','redundancy_candidates','connection_variations','axial_locations','cross_layer_hinges','loop_hinges','motion_members','motion_links','motion_branches','mounting_hosts')
_READ_CACHE=OrderedDict()
_READ_LOCK=threading.RLock()


def encoded(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')
def digest(value):return hashlib.sha256(encoded(value)).hexdigest()
def page_bytes(value):return len(json.dumps(value,ensure_ascii=False,allow_nan=False).encode('utf-8'))


def record_native_inventory(task,session,captured):
    """Keep actual result rows distinct from old prepare and expected additions."""
    inspection=getattr(session,'result_inspection',None) or (captured or {}).get('inspection') or {}
    if 'mates' not in inspection:return
    import time
    task['current_assembly_observation']={'mate_count':len(inspection['mates']),
        'component_count':len(inspection.get('components',[])),'observed_at':time.time(),
        'observation_stage':'after_apply_before_motion_trials','source':'native_result_checkpoint_inspection',
        'mate_count_scope':'returned_native_full_inspection_rows','model_id':session.model,
        'checkpoint_id':(captured or {}).get('checkpoint_id'),
        'historical_after_finish':False,'live_query_performed_by_get':False}


def _page_offsets(sizes,row_limit,byte_limit):
    offsets=[0]
    used=2
    for index,size in enumerate(sizes):
        if size+2>byte_limit:raise ValueError('snapshot_row_exceeds_page_budget')
        if index>offsets[-1] and (index-offsets[-1]>=row_limit or used+size+2>byte_limit):
            offsets.append(index)
            used=2
        used+=size+(2 if index>offsets[-1] else 0)
    if sizes:offsets.append(len(sizes))
    return offsets


def _read_snapshot(path,entry,task,folder):
    # Verify file bytes on *every* read. Only JSON parsing, canonical binding
    # validation and byte-budget boundaries are cached, never a live CAD state.
    data=path.read_bytes()
    if hashlib.sha256(data).hexdigest()!=entry['file_sha256']:raise ValueError('snapshot_bytes_changed')
    key=(str(path),entry['file_sha256'],task['task_id'],str(folder))
    with _READ_LOCK:
        cached=_READ_CACHE.get(key)
        if cached is not None:_READ_CACHE.move_to_end(key)
    if cached is None:
        snap=json.loads(data.decode('utf-8-sig'))
        if snap['task_id']!=task['task_id'] or digest({'binding':str(folder),'snapshot':snap})!=entry['snapshot_id']:
            raise ValueError('snapshot_binding_changed')
        sizes={kind:[page_bytes(row) for row in rows] for kind,rows in snap['collections'].items()}
        legacy_limit=PAGE_BYTES-2000
        cached=(snap,sizes,{kind:_page_offsets(values,PAGE_ROWS,legacy_limit)
                            for kind,values in sizes.items() if max(values,default=0)+2<=legacy_limit})
        with _READ_LOCK:
            _READ_CACHE[key]=cached
            while len(_READ_CACHE)>2:_READ_CACHE.popitem(last=False)
    snap,sizes,default_boundaries=cached
    for bound in [{'path':snap['source_file'],'sha256':snap['source_sha256']},*snap.get('additional_sources',[])]:
        p=core.no_links(folder/bound['path']);p.relative_to(folder)
        if core.digest(p)!=bound['sha256']:raise ValueError('snapshot_source_changed')
    return snap,sizes,default_boundaries


def reference(row):
    out={k:row[k] for k in ('entity_id','reference_kind','kind','axis_global','reference_point_global_m',
         'cylinder_radius_m','area_m2','reference_owner_instance') if k in row}
    if row.get('native_reference'):out['native_reference_sha256']=digest(row['native_reference'])
    return out


def _persist(task,session,stage,collections,source,additional_sources=None):
    folder=core.no_links(Path(task['directory']))
    source=core.no_links(source);source.relative_to(folder)
    snapshot={'schema_version':1,'task_id':task['task_id'],'model_id':session.model,'stage':stage,
              'source_file':str(source.relative_to(folder)),'source_sha256':core.digest(source),
              'additional_sources':[{'path':str(p.relative_to(folder)),'sha256':core.digest(p)} for p in (additional_sources or [])],
              'collections':collections,'scope':'frozen_observation_not_current_CAD_or_execution_authority'}
    sid=digest({'binding':str(folder),'snapshot':snapshot})
    path=folder/'session'/('装配'+('调查' if stage=='prepare' else '方案复核')+'快照-'+sid[:16]+'.json')
    core.write(path,snapshot)
    entry={'snapshot_id':sid,'path':str(path.relative_to(folder)),'file_sha256':core.digest(path),
           'counts':{k:len(v) for k,v in collections.items()},'stage':stage,
           'queries':[{'tool':'get_mechanism_task','arguments':{'task_id':task['task_id'],'snapshot_cursor':sid+':'+k+':0',
                       **({'snapshot_page_size':RECOMMENDED_PAGE_ROWS} if len(v)>PAGE_ROWS or page_bytes(v)>PAGE_BYTES-2000 else {})}}
                      for k,v in collections.items() if v],
           'plan_token':task.get('plan_token') if stage=='plan' else None}
    task['assembly_'+stage+'_snapshot']=entry
    return entry


def publish_prepare(task,session):
    survey=session.connection_survey;review=task.get('connection_review') or {};assessment=task.get('assembly_assessment') or {}
    readonly=review.get('write_scope_allowed') is False
    source=session.folder/'只读结构完整原生检查.json' if readonly else getattr(session,'connection_survey_path',session.folder/'通用配合原生调查.json')
    statuses={c['component_id']:c for c in assessment.get('components',[])}
    components=[];geometry=[]
    for c in survey.get('components',[]):
        components.append({**{k:c.get(k) for k in ('component_id','instance','fixed_component','parent_component_id','constraint_state','geometry_complete',
             'parent_document_fixed_component','fixed_flag_observation_scope','parent_active_configuration','parent_referenced_configuration','parent_fixed_source','document_type','subassembly','subassembly_solving','configuration')},
             'classification':statuses.get(c['component_id'],{}).get('status'),
             'origin_world_m':c.get('transform',[])[9:12],
             'captured_cylinders':len(c.get('cylinders',[])),'captured_planes':len(c.get('planes',[]))})
        for kind in ('cylinders','planes','completion_planes'):
            for i,row in enumerate(c.get(kind,[])):
                geometry.append({'instance':c['instance'],'component_id':c['component_id'],'collection':kind,
                                 'reference_index':i,**reference(row)})
    analytic=None;additional=[]
    metadata=survey.get('geometry_snapshot')
    if metadata is not None and not readonly:
        try:
            artifact=core.no_links(metadata['path']);artifact.relative_to(core.no_links(session.runtime))
            if core.digest(artifact)!=metadata['sha256']:raise ValueError('native_geometry_artifact_hash_changed')
            analytic=core.read(artifact)
            if (analytic.get('model_id')!=session.model or analytic.get('reference_state_signature')!=survey.get('reference_state_signature')
                    or len(analytic.get('rows',[]))!=metadata.get('row_count')
                    or len(analytic['rows'])>20000):raise ValueError('native_geometry_binding_changed')
            number=len(task.get('connection_batch_history',[]))+1
            saved=session.folder/('原生批量几何观察.json' if number==1 else '原生批量几何观察-第'+str(number)+'批.json')
            core.write(saved,analytic);additional.append(saved)
            # Raw persistent references remain only in the original native survey.
            geometry=[{**r,'collection':'analytic_faces'} for r in analytic['rows']]
            geometry += [{'instance':c['instance'],'component_id':c['component_id'],'collection':'completion_planes',
                          'reference_index':i,**reference(row)} for c in survey['components'] for i,row in enumerate(c.get('completion_planes',[]))]
        except (OSError,ValueError,KeyError,TypeError) as error:
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','原生批量几何工件不属于本任务或哈希/签名不一致，未访问CAD或重建。',{'reason':str(error)}) from error
    candidates=[]
    for row in getattr(session,'connection_candidates',task.get('connection_draft',{}).get('candidates',[])):
        candidates.append({**{k:row.get(k) for k in ('candidate_id','instance_a','instance_b','status','blocker','preferred_option_index','options_complete')},
            'options':[{**{k:o.get(k) for k in ('kind','axis_global','axis_point_global_m','source','supported_whole_inventory_missing_coordinates_if_goal_chosen')},
                        'axis_candidate_id':o.get('connection_intent',{}).get('candidate_id')} for o in row.get('options',[])]})
    questions=[]
    for q in assessment.get('mechanical_question_groups',[]):
        for name in q.get('instances',[]):questions.append({'reason':q['reason'],'instance':name,'design_intent_proven':False})
        for pair in q.get('pairs',[]):questions.append({'reason':q['reason'],'pair':pair,'design_intent_proven':False})
    for row in assessment.get('proposal_review_issues',[]):questions.append({'technical_blocker':row})
    goals=assessment.get('proposed_connection_intent',[])
    from ..assembly_intent_guide import build as intent_guide
    guide=intent_guide(survey,analytic) if not readonly else None
    names={c['component_id']:c['instance'] for c in survey['components']}
    from .. import width_support
    support = assessment.get('axial_support') or width_support.review(survey)
    support_by_id = {row['native_feature_id']:row for row in (support or {}).get('rows',[])}
    mates=[]
    for m in survey.get('mates',[]):
        bindings=[e.get('component_id') for e in m.get('entities',[])]
        lock=m.get('rotation_lock_observation')
        width=m.get('width_observation')
        observation=support_by_id.get(m.get('native_feature_id'))
        mates.append({**{k:m.get(k) for k in ('native_feature_id','name','type','suppressed','error','warning')},
            **({'rotation_lock_observation':{'status':lock.get('status'),'locked':lock.get('locked')}} if isinstance(lock,dict) else {}),
            **({'axial_support_observation':observation} if observation else {}),
            **({'width_observation':width} if isinstance(width,dict) else {}),
            'component_instances':[names.get(cid) for cid in bindings[:8]],
            'entity_count':len(bindings),'component_bindings_complete':len(bindings)<=8 and all(cid in names for cid in bindings),
            'state_scope':'prepared_snapshot_revalidated_by_native_plan_not_live_observation',
            'automatic_suppression_recommended':False})
    collections={'components':components,'candidates':candidates,'goals':goals,'questions':questions,'geometry':geometry,'mates':mates}
    overview=task.get('assembly_overview') or {}
    layout=overview.get('motion_layout') if not readonly else None
    if layout:
        collections.update(motion_members=layout['members'],motion_links=layout['links'])
        if layout.get('branches'):
            collections['motion_branches']=layout['branches']
    from . import mounting_hosts
    mounts=mounting_hosts.observe(survey,analytic) if not readonly and not task.get('selected_assembly_layer') else None
    if mounts and mounts['rows']:
        collections['mounting_hosts']=mounts['rows']
    axial=assessment.get('axial_locations') or []
    if axial:collections['axial_locations']=axial
    cross_layer=assessment.get('cross_layer_hinges') or []
    if cross_layer:collections['cross_layer_hinges']=cross_layer
    if guide:collections['mechanical_groups']=guide['groups']
    from .. import mirror_connections
    mirrors=mirror_connections.review(survey)
    if mirrors:collections['mirror_dependencies']=mirrors
    loop_review=None
    if not readonly:
        from . import loop_hinges
        loop_review,loop_rows=loop_hinges.review(survey)
        if loop_rows:collections['loop_hinges']=loop_rows
        from ..mate_redundancy import connection_variations,review as redundancy_review
        redundant=redundancy_review(survey)
        if redundant:collections['redundancy_candidates']=redundant
        differences=list(connection_variations(survey,mirrors))
        if differences:collections['connection_variations']=differences
    entry=_persist(task,session,'prepare',collections,source,additional)
    search=assessment.get('candidate_search') or {}
    task['assembly_brief']={'schema_version':1,'observation_stage':'prepare_snapshot_before_native_preview',
        'component_count':len(components),'mate_count':len(survey.get('mates',[])),
        'observed_fixed_flag_count':sum(c.get('fixed_component') is True for c in components),
        'fixed_flag_scope':'current_assembly_context_not_inferred_ground_for_descendants',
        'selected_scope':{'instance':(task.get('selected_assembly_layer') or {}).get('selected_instance'),
                          'coordinate_frame':'selected_assembly_document' if task.get('selected_assembly_layer') else 'root_assembly_document'},
        'accounting_complete':assessment.get('accounting_complete') is True,
        'geometry_captured':not readonly,'geometry_complete_for_captured_scope':analytic.get('analytic_geometry_complete') is True if analytic is not None else not readonly and bool(components) and all(c.get('geometry_complete') is True for c in components),
        'geometry_observation_scope':analytic.get('scope') if analytic else 'bounded_native_planner_reference_subset_not_all_faces',
        'planner_reference_geometry_complete':not readonly and bool(components) and all(c.get('geometry_complete') is True for c in components),
        'analytic_geometry_row_count':len(analytic['rows']) if analytic else None,
        'analytic_geometry_omitted_faces':analytic.get('omitted_faces') if analytic else None,
        'analytic_geometry_invalid_faces':analytic.get('invalid_faces') if analytic else None,
        'analytic_geometry_maximum_rows':analytic.get('maximum_rows') if analytic else None,
        'native_write_references_expanded':False,
        'candidate_pair_search_complete':search.get('all_pair_ranges_read') is True,
        'remaining_draft_cursor':search.get('remaining_cursor'),'candidate_search':search,
        'proposed_goal_count':len(goals),'question_row_count':len(questions),
        'category_counts':assessment.get('category_counts',{}),'write_scope_allowed':not readonly,
        'write_scope_blockers':review.get('write_scope_blockers',[]),'native_mate_health_issue_count':len(review.get('mate_health_issues',[])),
        'automatic_plan_available':assessment.get('automatic_plan_available') is True,
        'snapshot':entry,'mechanical_intent_proven':False,'motion_verified':False,
        'instruction':'AI先读取goals与questions，复用已明确用途集中澄清；需要时读取候选/组件/几何快照，不逐面访问CAD。快照不证明设计意图、缺项或当前状态。所有未知项及搜索截断仍保留阻断。实际plan须当前原生预演，具体方案确认后一次执行全部内部批次。'}
    if layout:
        from .. import motion_layout
        brief=task['assembly_brief']
        brief['motion_layout']={k:v for k,v in layout['summary'].items() if k!='preferred_input'}
        if layout.get('branches'):
            brief['motion_layout']['instruction']='读取 motion_branches 与 motion_members，按运动组编号核对相同关节序列的支链。拓扑相似不能证明镜像、同步或设计输出。'
        if layout['summary'].get('fixed_only_member_count'):
            brief['motion_layout']['instruction']='仅有固定标记的独立件仍需确认用途，不能全部当作机架。按 motion_members 核对。'
        if layout['summary']['review_reasons']==['choose_input_group']:
            brief['motion_layout']['instruction']='读 motion_members 和 motion_links，复用用户已给出的输入用途。若多个支承关节仍无法区分，只集中澄清由哪组驱动，不按名称或位置猜测。'
        trial=motion_layout.route(overview,assessment,review)
        if trial and not mirrors and not task.get('assembly_sequence_id') and not task.get('selected_assembly_layer') and not task.get('connection_batch_history'):
            brief['preserve_motion_trial']=trial
            task['next_action']['instruction']='若仅需运动且与原连接相符，优先读取 preserve_motion_trial。若需修改配合，'+task['next_action'].get('instruction','先核对机械用途。')
    if loop_review:
        task['assembly_brief']['loop_hinge_review']=loop_review
        if loop_review['candidate_count']:
            loop_review['query']=next(q for q in entry['queries'] if ':loop_hinges:' in q['arguments']['snapshot_cursor'])
            if 1<=loop_review.get('first_group_count',0)<=4 and not task.get('assembly_sequence_id') and not getattr(session,'selected_assembly_layer',None):
                loop_review['preview']={'tool':'plan_mechanism_task','arguments':{'task_id':task['task_id'],'candidate_id':'loop-hinge-probe'}}
            task['next_action']={**loop_review['query'],'instruction':loop_review['instruction']}
    from .. import axial_repair
    protected=axial_repair.protected_slides(survey)
    if axial:
        examples=[]
        for count in (1,0):
            first=next((r for r in axial if r['axial_stops_if_revolute']==count),None)
            if first:examples.append({k:first[k] for k in ('instance_a','instance_b','axial_stops_if_revolute','geometry_complete_for_pair')})
        task['assembly_brief']['axial_location_review']={'pair_count':len(axial),'examples':examples,
            'query':next(q for q in entry['queries'] if ':axial_locations:' in q['arguments']['snapshot_cursor']),
            'instruction':'按已解析的约束，若该关节仅应转动，1 表示建议预演一项轴向定位，0 表示其他支链已限位。若设计允许轴向滑动，请保留圆柱副。候选可能共用自由度，先预演一处，补齐后重新检查其余项。'}
        info=task['assembly_brief']['axial_location_review']
        info['indirectly_located_count']=sum(r['axial_stops_if_revolute']==0 for r in axial)
        if info['indirectly_located_count']==len(axial):
            info.update(decision='already_located_by_constraints',estimated_added_mates=0,
                        instruction='计入其他支链后，这些同心连接已有轴向定位，建议新增 0 项。实际运动仍需试算。')
        if layout and not mirrors and not task.get('assembly_sequence_id') and not getattr(session, 'selected_assembly_layer', None):
            repair = axial_repair.recommend(survey, review, layout, assessment)
            if repair:
                info = task['assembly_brief']['axial_location_review']
                info['minimal_repair'] = repair
                if repair['status'] == 'conditional_preview_available':
                    info['instruction'] = repair['instruction']
                    if not (loop_review or {}).get('candidate_count'):
                        task['next_action'] = {'tool': 'plan_mechanism_task',
                            'arguments': {'task_id': task['task_id'], **repair['plan_arguments']},
                            'instruction': repair['instruction']}
    if protected:
        info=task['assembly_brief'].setdefault('axial_location_review',{'pair_count':0,'examples':[]})
        info.update(protected_slide_count=len(protected),protected_slide_examples=protected[:3])
        info['instruction']='同心配合与轴向限距共同指向可变行程，保留这些组件间的滑动。限距数值不代表已验证行程。'+info.get('instruction','')
    config_review=(task.get('constraint_structure') or {}).get('configuration_inventory')
    if readonly and config_review:
        task['assembly_brief']['configuration_inventory']=config_review
    from .constraint_inventory import flexible_review
    flexible = flexible_review(getattr(session,'assembly_layers',None) or {},survey.get('components',[]))
    if flexible:
        task['assembly_brief']['flexible_review'] = flexible
    from . import roller_guide
    roller = roller_guide.review(survey)
    if roller:
        task['assembly_brief']['roller_guide_review'] = roller
    from .. import angle_limits
    angle_review = angle_limits.review(survey)
    if angle_review:
        task['assembly_brief']['angle_limit_review'] = angle_review
    if support:
        task['assembly_brief']['axial_support_review'] = {
            **{k:v for k,v in support.items() if k!='rows'},
            'examples':support['rows'][:4], 'detail_collection':'mates'}
    pivot = assessment.get('concentric_repair')
    if (pivot and pivot.get('limit_pivot_review') and not readonly
            and (task.get('selected_assembly_layer') or {}).get('limited_pivot_only')):
        task['assembly_brief']['concentric_repair']=pivot
        task['next_action']={'tool':'plan_mechanism_task','instruction':pivot['instruction'],
            'arguments':dict(task_id=task['task_id'],connection_intent=pivot['limit_pivot_review']['connection_intent'])}
    if (pivot and layout and not readonly and not mirrors and not task.get('assembly_sequence_id')
            and not task.get('selected_assembly_layer') and not getattr(session, 'selected_assembly_layer', None)
            and not task.get('connection_batch_history')):
        task['assembly_brief']['concentric_repair'] = pivot
        if pivot.get('instruction') and pivot.get('status') == 'review_required':
            task['next_action']['instruction'] = pivot['instruction'] + task['next_action'].get('instruction','')
        if pivot.get('plan_arguments') and not axial and not (loop_review or {}).get('candidate_count'):
            task['next_action'] = {'tool': 'plan_mechanism_task',
                'arguments': {'task_id': task['task_id'], **pivot['plan_arguments']},
                'instruction': pivot['instruction']}
    if cross_layer:
        task['assembly_brief']['cross_layer_hinge_review']={'pair_count':len(cross_layer),
            'query':next(q for q in entry['queries'] if ':cross_layer_hinges:' in q['arguments']['snapshot_cursor']),
            'instruction':'分别核对材料参考归属与顶层运动体。若原生仍报完全约束，先复核限位和既有驱动实际行程，再判断是否应补轴向定位。'}
    if mirrors:
        task['assembly_brief']['mirror_dependency_count']=len(mirrors)
        task['assembly_brief']['mirror_sources_requiring_review']=sum(m['source_binding_status']=='mirror_source_review_required' for m in mirrors)
        query=next(q for q in entry['queries'] if ':mirror_dependencies:' in q['arguments']['snapshot_cursor'])
        task['next_action']={**query,'instruction':'AI先读镜向源件及派生实例。根据机械用途评估源件目标，避免给派生件直接加配合或将镜向等同于刚性。'}
    if mounts:
        task['assembly_brief']['mounting_review']=mounts['summary']
    if guide:
        task['assembly_brief']['intent_guide']={k:v for k,v in guide.items() if k!='groups'}
        if guide['zero_mate_assembly'] and not mirrors:
            group_query=next((q for q in entry['queries'] if ':mechanical_groups:' in q['arguments']['snapshot_cursor']),None)
            mount_query=next((q for q in entry['queries'] if ':mounting_hosts:' in q['arguments']['snapshot_cursor']),None)
            if mount_query:
                task['next_action']={**mount_query,'instruction':'先读附件承载件建议和疑点，再由快照读取 mechanical_groups（如有）。结合任务集中核对运动组、机架及应保留的运动，预演和授权前不可写入。'}
            elif group_query:
                task['next_action']={'tool':group_query['tool'],'arguments':group_query['arguments'],
                    'instruction':'零配合没有既有约束路径；AI先读取几何同轴组，复用用户已说明的运动目标，按组集中澄清，再用whole_assembly一次预演、一次确认、内部自动分批。不让用户逐件填实体，不把同轴误当刚性。'}
    if not (readonly or mirrors or getattr(session,'selected_assembly_layer',None)):
        _offer_centered_pivots(task,survey,analytic)
    task['assembly_brief']['planning_guidance']=build_planning_guidance(task['assembly_brief'],questions)


def _offer_centered_pivots(task,survey,analytic):
    from .. import width_support
    brief=task['assembly_brief']
    loop=(brief.get('axial_support_review') or {}).get('loop_review') or {}
    review=task.get('connection_review') or {}
    current=task.get('next_action') or {}
    if (not loop.get('suspected_gaps') or not brief.get('write_scope_allowed')
            or not brief.get('candidate_pair_search_complete') or brief.get('write_scope_blockers')
            or review.get('complete') is not True or review.get('in_place_review')
            or review.get('mate_health_issues') or brief.get('preserve_motion_trial')
            or task.get('assembly_sequence_id') or task.get('selected_assembly_layer')
            or task.get('connection_batch_history') or current.get('tool')!='plan_mechanism_task'
            or current.get('arguments')!={'task_id':task['task_id']}):
        return
    try:
        args=width_support.minimal_pivot_preview(survey,analytic,loop)
    except (KeyError,ValueError,TypeError,IndexError,ArithmeticError):
        args=None
    if not args:
        return
    count=len(args['connection_intent'])
    brief['axial_support_review']['loop_review']={**loop,'conditional_preview_available':True,
        'estimated_added_mates':count,'mechanical_intent_proven':False,'write_authorized':False}
    task['next_action']={'tool':'plan_mechanism_task','arguments':dict(task_id=task['task_id'],**args),
        'instruction':f'若目标是恢复四杆铰接，可直接预演补 {count} 项同心，保留绕轴转动、居中宽度和既有限位。'
                      '用途不明时只需集中确认所列零件对是否应铰接。仅限局部候选，预演后仍须确认具体方案才能执行。'}


def build_planning_guidance(brief,questions):
    """Rank applicable routes by minimal change and consolidate open questions for one-shot clarification."""
    routes=[]
    if brief.get('preserve_motion_trial'):
        routes.append({'route':'preserve_motion_trial','change_tier':0,'write_required':False,'estimated_added_mates':0})
    flex_candidates=[b['instance'] for b in (brief.get('flexible_review') or {}).get('branches',[])
                     if b.get('trial_drive_scope')=='scoped_flexible_rotary_trial_candidate']
    if flex_candidates:
        routes.append({'route':'scoped_flexible_rotary_trial','change_tier':0,'write_required':False,
                       'estimated_added_mates':0,'candidate_instances':flex_candidates})
    flex_linear=[b['instance'] for b in (brief.get('flexible_review') or {}).get('branches',[])
                 if b.get('trial_drive_scope')=='scoped_flexible_linear_trial_candidate']
    if flex_linear:
        routes.append({'route':'scoped_flexible_linear_trial','change_tier':0,'write_required':False,
                       'estimated_added_mates':0,'candidate_instances':flex_linear})
    axial_repair=(brief.get('axial_location_review') or {}).get('minimal_repair') or {}
    if axial_repair.get('status')=='conditional_preview_available':
        count=axial_repair.get('expected_added_mates',1)
        routes.append({'route':'axial_minimal_repair','change_tier':1 if count==1 else 2,'write_required':True,'estimated_added_mates':count})
    centered=(brief.get('axial_support_review') or {}).get('loop_review') or {}
    if centered.get('conditional_preview_available'):
        count=centered['estimated_added_mates']
        routes.append({'route':'centered_pivot_repair','change_tier':count,'write_required':True,
                       'estimated_added_mates':count})
    pivot=brief.get('concentric_repair') or {}
    if pivot.get('plan_arguments') or pivot.get('limit_pivot_review'):
        ci=((pivot.get('plan_arguments') or {}).get('connection_intent')
            or (pivot.get('limit_pivot_review') or {}).get('connection_intent') or [])
        routes.append({'route':'concentric_pivot_repair','change_tier':1 if len(ci)<=1 else 2,
                       'write_required':True,'estimated_added_mates':len(ci) or 1})
    if (brief.get('loop_hinge_review') or {}).get('candidate_count',0)>0:
        routes.append({'route':'loop_hinge_probe','change_tier':1,'write_required':False,'temporary_probe':True})
    if brief.get('write_scope_allowed') and (brief.get('proposed_goal_count',0)>0 or (brief.get('intent_guide') or {}).get('zero_mate_assembly')):
        routes.append({'route':'whole_assembly_completion','change_tier':3,'write_required':True,
                       'proposed_goal_count':brief.get('proposed_goal_count',0)})
    if not brief.get('write_scope_allowed') and not flex_candidates and not flex_linear:
        routes.append({'route':'read_only_review_required','change_tier':9,'write_required':False,
                       'blockers':list(brief.get('write_scope_blockers') or [])})
    routes.sort(key=lambda r:(r['change_tier'],r['write_required'],r.get('estimated_added_mates') if r.get('estimated_added_mates') is not None else 999,r['route']))
    grouped={}
    for q in questions or []:
        if 'technical_blocker' in q:
            topic='technical_blocker'
            item=json.dumps(q['technical_blocker'],ensure_ascii=False,sort_keys=True)
        else:
            topic=str(q.get('reason') or 'mechanical_intent')
            item=q.get('instance') or tuple(q.get('pair') or ())
        bucket=grouped.setdefault(topic,[])
        if item not in bucket:
            bucket.append(item)
    topics=[{'topic':k,'count':len(v),'items':[list(x) if isinstance(x,tuple) else x for x in v[:8]],'truncated':len(v)>8}
            for k,v in sorted(grouped.items(),key=lambda kv:(0 if kv[0]=='technical_blocker' else 1,kv[0]))]
    total_open=sum(t['count'] for t in topics)
    return {
        'ordering_policy':'minimal_change_first_read_only_before_write',
        'minimal_change_order':routes,
        'clarifications':{
            'open_question_count':total_open,
            'topic_count':len(topics),
            'topics':topics,
            'single_turn_clarification_recommended':total_open>0,
        },
        'write_authorized':False,
    }


def publish_plan(task,session):
    p=task['proposal'];names={c['component_id']:c['instance'] for c in session.connection_survey['components']}
    def name(v):return names.get(v,v)
    goals=[]
    for i,g in enumerate(p.get('goals',[])):
        goals.append({'goal_index':i,**{k:g[k] for k in ('kind','axis_global','axis_point_global_m','reference_point_global_m','source','added_action_count','coupled_verification_only','declared_closed_loop_coupled','independent_actuation_required') if k in g},
                      'component_a':name(g['component_a']),'component_b':name(g['component_b'])})
    actions=[]
    for i,a in enumerate(p.get('actions',[])):
        actions.append({'action_index':i,'exact_action_sha256':digest(a),
            **{k:a[k] for k in ('kind','value','lock_rotation','alignment','flip','flip_dimension','reference_kind_a','reference_kind_b','reason','goal_index') if k in a},
            **{k:name(a[k]) for k in ('component_a','component_b') if k in a},
            **{k:reference(a[k]) for k in ('reference_a','reference_b') if isinstance(a.get(k),dict)},
            **{k+'_sha256':digest(a[k]) for k in ('reference_a','reference_b') if isinstance(a.get(k),str)},
            'value_unit':'m' if a.get('kind')=='distance' else 'native_parameter'})
    groups=[{'name':g.get('name'),'anchor':name(g.get('anchor')),'member':name(member)}
            for g in p.get('rigid_groups',[]) for member in g.get('members',[])]
    groups.extend({'name':g['name'],'kind':'shared_material_axis','axis_component':name(g['axis_component']),
                   'member':name(m['component']),'axial':m['axial'],'rotation':m['rotation'],
                   'axis_global':g['axis_global'],'reference_point_global_m':g['reference_point_global_m']}
                  for g in p.get('coaxial_groups',[]) for m in g['members'])
    # The full native plan remains in the task record and is hashed by this source.
    path=session.folder/('方案复核原文-'+task['plan_token']+'.json');core.write(path,p)
    entry=_persist(task,session,'plan',{'goals':goals,'actions':actions,'groups':groups,
                 'fixed_changes':p.get('fixed_state_changes',[]),'mate_changes':p.get('mate_changes',[])},path)
    task['assembly_plan_review']={'snapshot':entry,'attachment_review':[{k:r.get(k) for k in ('attachment','host','suggested_group','status')} for r in p.get('attachment_review',[])],'completion_scope':p.get('completion_scope'),
        'verification_mode':p.get('verification_mode','independent_joint_trials'),
        'construction_review':({k:p['construction_review'][k] for k in ('new_actions_before','new_actions_after','removed_new_action_indices','native_existing_mates_deleted','selection_basis','native_compatibility_verified')} if p.get('construction_review') else None),
        'initial_translation':{k:p['initial_translation'][k] for k in ('mode','maximum_translation_m','translation_budget_m','maximum_rotation_rad','rotation_budget_rad','preserved_sleeve_orientations','maximum_material_bound_m','material_budget_m','moved_components','requires_alignment_confirmation','native_pose_verified') if k in p['initial_translation']} if p.get('initial_translation') else None,
        'limit_pivot_trial':({k:p['limit_pivot_trial'][k] for k in ('moving_component_hint','reference_component_hint','angle_step_deg','limit','support','link')} if p.get('limit_pivot_trial') else None),
        'primary_driven_loop':({'input':name(p['driven_loop_review']['primary']['component_a']),
            'reference':name(p['driven_loop_review']['primary']['component_b']),
            'outputs':[name(cid) for cid in p['driven_loop_review']['output_components']],
            'coupled_goal_indices':p['driven_loop_review']['coupled_goal_indices'],
            'native_motion_and_all_joint_output_checks_required':True,'independent_actuation_certified':False} if p.get('driven_loop_review') else None),
        'selected_scope':task.get('assembly_brief',{}).get('selected_scope'),
        'expected_added_mates':p.get('expected_added_mates'),'mate_change_count':len(p.get('mate_changes',[])),'native_batch_count':len(p.get('batches') or [None]),
        'all_or_restore_import_checkpoint':p.get('all_or_restore_import_checkpoint'),
        'omitted_native_feature_ids':p.get('omitted_native_feature_ids'),
        'scope':p.get('scope'),'finish_policy':p.get('finish_policy'),
        'group_binding_count':len(p.get('group_bindings',[])),'coaxial_group_count':len(p.get('coaxial_groups',[])),
        'pattern_scope_review_count':len(p.get('pattern_scope_reviews',[])),
        'mechanical_intent_proven':False,'execution_authorized':False,
        'instruction':'按全部非空方案复核集合解释目标、每项新增与固定变化、完整组成员及试验范围，集中取得具体确认；一次令牌只用于这一方案。页尾只代表当前集合，不代替其他集合。'}


def page(task,cursor,owner_available=False,page_size=None):
    match=re.fullmatch(r'([a-f0-9]{64}):('+('|'.join(KINDS))+r'):([0-9]{1,5})(?::([1-9][0-9]{0,2}))?',cursor or '')
    if not match:raise core.StopBatch('CONNECTION_INTENT_INVALID','装配快照游标格式错误；未查询CAD。')
    sid,kind,offset=match[1],match[2],int(match[3]);folder=core.no_links(Path(task['directory']))
    cursor_size=int(match[4]) if match[4] else None
    if ((page_size is not None and (type(page_size) is not int or not 1<=page_size<=100))
            or (cursor_size is not None and (cursor_size>100 or page_size not in (None,cursor_size)))
            or (cursor_size is None and offset and page_size is not None)):
        raise core.StopBatch('CONNECTION_INTENT_INVALID','页大小在集合首页选择（1至100），后续使用原样返回的游标。')
    page_size=cursor_size if cursor_size is not None else page_size
    byte_limit=EXPANDED_PAGE_BYTES if page_size is not None else PAGE_BYTES
    entries=[task.get('assembly_'+stage+'_snapshot') or {} for stage in ('prepare','plan')]
    for batch in task.get('connection_batch_history',[]):entries.extend(batch['snapshots'])
    entry=next((e for e in entries if e.get('snapshot_id')==sid),None)
    if not entry:raise core.StopBatch('CONNECTION_INTENT_INVALID','游标不属于本任务当前登记的装配快照。')
    try:
        path=core.no_links(folder/entry['path']);path.relative_to(folder)
        snap,sizes,default_boundaries=_read_snapshot(path,entry,task,folder)
        rows=snap['collections'][kind]
        if offset<0 or offset>=len(rows):raise ValueError('snapshot_offset_out_of_range')
        # Reproduce variable byte-budget page boundaries, rejecting offsets that
        # could skip rows or turn a shortened page into a self-referencing cursor.
        boundaries=default_boundaries.get(kind) if page_size is None else _page_offsets(sizes[kind],page_size,byte_limit-700)
        if boundaries is None:
            raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','该集合有单行超出旧分页预算，用较大页重新从集合首行读取。',
                {'snapshot_cursor':sid+':'+kind+':0','snapshot_page_size':RECOMMENDED_PAGE_ROWS,'native_calls':False})
        if offset not in boundaries[:-1]:raise ValueError('snapshot_offset_not_page_boundary')
        end=boundaries[boundaries.index(offset)+1]
        next_cursor=sid+':'+kind+':'+str(end) if end<len(rows) else None
        current=owner_available and snap['stage']=='plan' and task.get('phase')=='awaiting_confirmation' and task.get('plan_token')==entry.get('plan_token') and not task.get('execution_consumed') and not task.get('plan_token_revoked')
        if page_size is not None:
            result={'task_id':task['task_id'],'snapshot_page':{'snapshot_id':sid,'stage':snap['stage'],'collection':kind,
                'rows':copy.deepcopy(rows[offset:end]),'range_start':offset,'range_end_exclusive':end,'total_count':len(rows),
                'next_cursor':next_cursor+':'+str(page_size) if next_cursor else None,'requested_page_size':page_size,
                'collection_suffix_complete':end==len(rows),'all_collections_read':False,'native_calls':False,'write_dispatched':False,'plan_current':current,
                'observation_scope':snap['scope']}}
            if page_bytes(result)>byte_limit:raise ValueError('snapshot_page_envelope_over_budget')
            return result
        result={'task_id':task['task_id'],'snapshot_page':{'snapshot_id':sid,'model_id':snap['model_id'],'stage':snap['stage'],'collection':kind,
            'rows':rows[offset:end],'range_start':offset,'range_end_exclusive':end,'total_count':len(rows),
            'next_cursor':next_cursor,
            'collection_suffix_complete':end==len(rows),'all_collections_read':False,
            'read_tracking':'not_tracked_stateless_page','all_collections_read_is_completion_claim':False,
            'other_collection_counts':entry['counts'],'native_calls':False,'write_dispatched':False,
            'observation_scope':snap['scope'],'plan_current':current},
            'instruction':'只读已保存快照；累计前页并保留其他集合待办。末页不表示所有集合读完、原生状态当前有效或已获得执行授权。'}
        if page_bytes(result)>PAGE_BYTES:raise ValueError('snapshot_page_envelope_over_budget')
        return copy.deepcopy(result)
    except (OSError,ValueError,KeyError,TypeError) as error:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','装配快照、源证据或分页边界未通过核对；未访问CAD或重新生成。',{'reason':str(error)}) from error


def summary(task):
    from .task_views import conclusions
    keys=('task_id','phase','busy','closed','task_kind','server_instance_id','model_id','error','previous_failure',
          'next_action','progress','native_stage','plan_token','plan_token_revoked','assembly_brief','assembly_plan_review',
          'connection_status','task_owner_available','native_close_pending','current_assembly_observation','validation_conclusions',
          'orphan_review','verified_sample_option','verified_sample_review','cad_startup')
    result={k:task[k] for k in keys if k in task}
    inplace=(task.get('assembly_brief') or {}).get('in_place_review')
    if inplace:
        slim={**inplace,'features':[{k:row.get(k) for k in ('native_feature_id','name','suppressed','error','warning','parent_components','member_instances')}
                                    for row in inplace['features'][:4]],'truncated':inplace['in_place_count']>4}
        result['assembly_brief']={**result['assembly_brief'],'in_place_review':slim}
    result['validation_conclusions']=conclusions(task)
    proposal=task.get('proposal') or {}
    if proposal.get('task_operation') in ('loop-hinge-probe','loop-hinge-replace'):
        result['loop_plan']={key:proposal[key] for key in ('task_operation','joints','temporary_only')}
    if task.get('loop_trials'):result['loop_trials']=task['loop_trials']
    if proposal.get('sample_id'):
        result['verified_sample_plan']={k:proposal[k] for k in ('sample_id','action_review','mate_changes','target_openings_mm','probe_strokes_mm')}
    if proposal.get('hydraulic_hinge'):
        result['hydraulic_hinge_review']=proposal['review']
    if proposal.get('task_operation') in {'change_existing_mates','independentize_mirrors'}:
        result['assembly_repair_plan']={k:proposal[k] for k in ('task_operation','affected_component_pairs','mirror_features',
            'independent_occurrences','expected_added_mates','motion_verified')}
    if proposal.get('task_operation')=='component_setup':
        result['component_setup_plan']={k:proposal[k] for k in ('component_changes','expected_added_mates','motion_verified',
            'configuration','protected_configurations') if k in proposal}
    if proposal.get('configuration_scope'):
        result['configuration_scope']=proposal['configuration_scope']
    if proposal.get('task_operation')=='paired_rotary_cycle':
        result['paired_rotary_plan']={k:proposal[k] for k in ('request','axes','duration_s','output_fps')}
        verification=task.get('verification') or {}
        if verification.get('scope') in ('paired_rotary_sampled_cycle','paired_rotary_kinematics_only'):
            result['paired_rotary_result']={k:verification.get(k) for k in ('declared_scope_passed','study','frames',
                'scope','interference_warning','measured_increased_peaks_mm3',
                'paired_output_review','max_angle_error_deg','max_pose_error_mm','max_rotation_error_deg','base_mm',
                'base_deg','sampled_interference_passed','increase_count','continuous_clearance_verified','curve_path')}
            result['paired_rotary_result']['first_increases']=verification['first_increases'][:2]
    if proposal.get('task_operation')=='multi_drive_replay':
        result['multi_drive_replay_plan']={k:proposal[k] for k in ('drive_count','outputs','duration_s','output_fps')}
        verification=task.get('verification') or {}
        if verification.get('scope')=='recreated_multi_drive_native_sampled_motion':
            result['multi_drive_replay_result']={k:verification[k] for k in ('declared_scope_passed','frames','max_joint_error_deg',
                'max_output_error_mm','curve_path','saved_native_study_recalculation_verified')}
    if task.get('assembly_repair_review'):
        result['assembly_repair_review']=task['assembly_repair_review']
    if task.get('connection_batch_history'):
        result['previously_verified_batch_count']=len(task['connection_batch_history'])
    if (task.get('proposal') or {}).get('task_operation')=='assign_part_materials':
        result['material_assignment_review']={'count':len(task['proposal']['assignments']),
            'requires_explicit_confirmation':True,
            'query':{'tool':'get_mechanism_task','arguments':{'task_id':task['task_id'],'full_record':True}}}
    if task.get('material_input_review'):
        material_review=task['material_input_review']
        details=(material_review.get('diagnostics') or {}).get('details') or {}
        result['material_input_review']={k:material_review[k] for k in ('code','message')}
        for key in ('database_status','material_status','requested_database','requested_material','candidate_materials'):
            if key in details:
                result['material_input_review'][key]=details[key]
    for key in ('error','previous_failure'):
        if isinstance(result.get(key),dict):
            failure=result[key]
            result[key]={k:failure[k] for k in ('code','message','assertion','restoration_status','native_unknown','retry_write_allowed') if k in failure}
            diagnostics=failure.get('diagnostics') or {}
            for field in ('solver_context','incomplete_travel','aperture_endpoint'):
                if diagnostics.get(field):
                    result[key][field]=diagnostics[field]
            details=diagnostics.get('details') or {}
            if isinstance(details,dict):
                if failure.get('code')=='SOURCE_REFERENCE_MISSING' and details.get('missing_references'):
                    result[key]['missing_reference_count']=details.get('missing_reference_count')
                    result[key]['missing_references']=[{'name':r.get('name'),'referencing_documents':r.get('referencing_documents',[])[:3]}
                                                       for r in details['missing_references'][:4]]
                    result[key]['missing_details_in_full_task']=True
                original=details.get('original_failure')
                native=(original.get('details') or details) if isinstance(original,dict) else details
                if isinstance(native,dict) and native.get('native_rebuild_return') is False:
                    health=native.get('mate_health') or {}
                    fields=('name','native_feature_id','native_feature_type','native_error','native_error_name')
                    result[key]['connection_rebuild']={'stage':native.get('stage'),
                        'mate_issue_count':health.get('affected_feature_count'),
                        'root_feature_issue_count':native.get('root_feature_issue_count'),
                        'root_features':[{k:r.get(k) for k in fields}
                                         for r in native.get('root_feature_issues',[])[:3]]}
            result[key]['details_in_full_task']=True
    if isinstance(task.get('verification'),dict):
        result['verification']={k:v for k,v in task['verification'].items() if v is None or type(v) in (str,int,float,bool)}
        for key in ('initial_openings_mm','achieved_openings_mm','final_openings_mm','return_openings_mm','target_openings_mm','measurement_table'):
            if key in task['verification']:result['verification'][key]=task['verification'][key]
        if task['verification'].get('scope')=='sampled_opposed_material_crests':
            result['verification']['trial_limits']=[{k:r.get(k) for k in ('stroke_mm','frames','passed')} for r in task['verification']['trials']]
            hit=next((r['first'] for r in reversed(task['verification']['trials']) if r['first']),None)
            if hit:
                result['verification']['last_rejection']={**hit,'hits':dict(list(hit['hits'].items())[:3]),'hit_count':len(hit['hits'])}
        hinge=task['verification'].get('hinge_observation')
        if hinge:
            rows=hinge.get('observations',[])
            ordered=sorted(rows,key=lambda row:row['status']!='drift')
            result['verification']['hinge_observation']={**hinge,'observation_count':len(rows),
                'observations':ordered[:2],'more_in_full_task':len(rows)>2}
        failed_trials=[row for row in task['verification'].get('trials',[]) if row.get('passed') is False and row.get('joint')]
        if failed_trials:
            fields=('joint','trial','actual_travel','requested_travel','requested_travel_unit','travel_requirement_applicable','allowed_travel_verified')
            result['verification']['failed_joint_trials']=[{k:row.get(k) for k in fields} for row in failed_trials[:8]]
        result['verification']['full_task_retains_detailed_evidence']=True
    if task.get('finish'):
        f=task['finish'];result['finish']={k:f.get(k) for k in ('cleanup_status','next_round_allowed','source_files_unchanged','result_assembly_path','result_assembly_sha256','native_exit','executor_exit')}
        restored=f.get('restoration') or {}
        result['finish']['restoration']={k:restored.get(k) for k in ('restoration_status','source_files_unchanged','maximum_transform_delta')}
    result.update(summary_only=True,native_calls=False,
        observation_scope='saved_task_state_and_frozen_evidence_not_live_native_admission',
        full_record_query={'tool':'get_mechanism_task','arguments':{'task_id':task['task_id'],'full_record':True}})
    if task.get('assembly_brief'):
        result['assembly_brief_context']='historical_prepare_observation_not_current_mate_count'
    if task.get('closed') and result.get('current_assembly_observation'):
        result['current_assembly_observation']={**result['current_assembly_observation'],'historical_after_finish':True}
    if task.get('assembly_plan_review') and task.get('phase')=='awaiting_confirmation':
        result['assembly_brief_context']='historical_prepare_observation; current_concrete_goals_are_in_assembly_plan_review'
        result['next_action']={'tool':'get_mechanism_task','arguments':task['assembly_plan_review']['snapshot']['queries'][0]['arguments'],
              'instruction':'先累计方案复核的所有非空集合、解释完整改动并取得具体授权，再使用本任务令牌执行；摘要不代替方案复核或确认。'}
    if (task.get('error') or task.get('busy')) and task.get('connection_status')!='owner_lost_read_only':
        result['next_action']={'tool':'get_mechanism_task','arguments':{'task_id':task['task_id'],'full_record':True},
            'instruction':'运行或失败摘要仅来自保存记录；读取完整任务核对原请求、进度和恢复结论，不据摘要重复执行或关闭。'}
        if (result.get('error') or {}).get('missing_references'):
            result['next_action']['instruction']+=' 缺件路径请看 error.missing_references。核对原任务已停止并安全收尾，补齐源文件后再建任务，不按近似名称替换。'
    return result
