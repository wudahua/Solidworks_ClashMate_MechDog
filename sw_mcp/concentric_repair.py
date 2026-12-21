"""Conditional repair of one missing pivot axis in a supported linkage."""
from math import isfinite

from . import assembly_connections as joints, axial_repair


def _similar_pivot(hinges, mates, groups, axis, faces):
    # Only compare the selected two material faces; no model names or feature order.
    pairs = [(f.get('cylinder_radius_m'), f.get('area_m2')) for f in faces]
    if any(not v or not isfinite(v) or v <= 0 for p in pairs for v in p):
        return None
    signature = sorted((round(r, 9), round(area, 11)) for r, area in pairs)
    matches = [e for e in hinges if groups.isdisjoint((e['group_a'], e['group_b']))
               and abs(joints.ac.dot(e['axis_global'], axis)) >= 1-1e-8
               and axial_repair._bearing_signature(e, mates) == signature]
    if len(matches) == 1:
        return {k: matches[0][k] for k in ('instance_a', 'instance_b', 'mate_ids')}


def _guided(neighbors, axis):
    if sorted(e['kind'] for e in neighbors) != ['prismatic', 'revolute']:
        return False
    return all((abs(joints.ac.dot(e['axis_global'], axis)) >= 1-1e-8 if e['kind']=='revolute'
                else abs(joints.ac.dot(e['axis_global'], axis)) < 1e-7) for e in neighbors)


def _projected_alignment(axis, ends):
    # Distance of the proposed pivot from the line joining its two neighboring
    # pivots in the plane normal to their axes. This is not a travel limit.
    ac = joints.ac
    z = ac.unit(axis['axis_global'])
    if any(e['kind'] != 'revolute' or abs(ac.dot(z, ac.unit(e['axis_global']))) < 1-1e-8 for e in ends):
        return None
    def project(e):
        delta = [x-y for x,y in zip(e['axis_point_global_m'], axis['reference_point_global_m'])]
        return ac.cross(z, delta)
    u, v = map(project, ends)
    d = [x-y for x,y in zip(u,v)]
    if min(ac.dot(w,w) for w in (u,v,d)) <= (5e-8)**2:
        return None
    height = abs(ac.dot(z, ac.cross(u,v))) / ac.dot(d,d)**.5
    return dict(offset_mm=height*1000, within_line_tolerance=height<=5e-8,
                current_pose_only=True, dead_center_proven=False)


def _end_links(links, pair, mates, *, indirect=False):
    # The same rigid body may also have coaxial screws. Require the actual
    # material owners to participate in the surrounding kinematic chain.
    ends = []
    for name in pair:
        adjacent = [e for e in links if name in (e['instance_a'], e['instance_b'])
                    and e['kind'] in ('prismatic','revolute')
                    and e['effective_rank'] == 5
                    and (e['direct_rank'] == 5 or
                         (indirect and e['kind']=='revolute' and e['direct_rank']==4
                          and any(mates.get(mid, {}).get('type')==1 and
                                  (mates[mid].get('rotation_lock_observation') or {}).get('locked') is False
                                  for mid in e['mate_ids'])))]
        if len(adjacent) != 1:
            return None
        ends.extend(adjacent)
    return ends


def _candidate(row, components, groups, links, mates):
    if row.get('blocker') or not row.get('options_complete') or row['supported_direct_rank'] not in (0, 3):
        return None
    if row['supported_whole_inventory_effective_rank'] >= 5:
        return None
    axis = row['evidence'].get('single_material_axis')
    options = [o for o in row['options'] if o['kind']=='revolute']
    if not axis or len(options)!=1:
        return None
    option, = options
    if not joints._line_matches(axis, dict(axis_global=option['axis_global'],
                                         reference_point_global_m=option['axis_point_global_m'])):
        return None
    pair = (row['instance_a'], row['instance_b'])
    ends = _end_links(links, pair, mates)
    if not ends and row['supported_direct_rank']==3:
        # An indirectly located end may only supply a diagnostic, never a plan.
        ends = _end_links(links, pair, mates, indirect=True)
        if ends:
            if not _projected_alignment(axis, ends):
                return None
            fits = []
            for name in pair:
                radii = {r for face in components[name].get('cylinders', [])
                         if (r := face.get('cylinder_radius_m')) and isfinite(r) and r>0
                         and joints._line_matches(face, axis)}
                fits.append(radii)
            if not any(abs(r-s)<=5e-8 for r in fits[0] for s in fits[1]):
                return None
    if not ends or groups[pair[0]] == groups[pair[1]]:
        return None
    owners = [components[n] for n in pair]
    if any(c.get('fixed_component') or (c.get('constraint_state') or {}).get('fully_constrained') for c in owners):
        return None
    features = row['native_feature_ids']
    if row['supported_direct_rank'] == 3:
        if len(features)!=1 or mates[features[0]]['type'] not in (0,5):
            return None
    elif features:
        return None
    # A native relation outside the linear analysis must never be replaced.
    if any({e.get('component_id') for e in m.get('entities', [])} >= {c['component_id'] for c in owners}
           and mid not in features for mid,m in mates.items()):
        return None
    return (pair, ends, option['connection_intent'], row)


def recommend(survey, review, layout, assessment, candidates):
    if (not layout or not assessment['candidate_search']['all_pair_ranges_read']
            or not assessment['accounting_complete'] or not review.get('complete')
            or review.get('write_scope_allowed') is False or review.get('mate_health_issues')
            or review.get('suppressed_mates') or any(
                n.get('kind')!='limit_angle' or n.get('status')!='observed'
                or n.get('parameters_in_input_signature') is not True for n in survey.get('nonlinear_constraints', []))
            or any(c.get('parent_component_id') for c in survey['components'])):
        return None
    by = {c['instance']:c for c in survey['components']}
    if len({n.casefold() for n in by}) != len(survey['components']):
        return None
    groups = {m['instance']:m['group_id'] for m in layout['members']}
    ids = {n:c['component_id'] for n,c in by.items()}
    links = layout['links']
    mates = {m['native_feature_id']:m for m in survey['mates']}
    found = [c for row in candidates if (c := _candidate(row, by, groups, links, mates))]
    from . import paired_pivots
    paired = paired_pivots.recommend(survey, candidates, by, groups, links, mates, found)
    if paired:
        return paired
    if not found:
        return None
    base = dict(scope='conditional_linkage_pivot', design_intent_proven=False, native_verified=False,
                write_dispatched=False, candidate_count=len(found))

    def blocked(reason):
        return dict(base, status='review_required', reason=reason)

    if len(found)!=1:
        return blocked('multiple_material_pivots_require_review')
    pair, ends, intent, row = found[0]
    first, second = pair
    hinges, graph, retained, slides = axial_repair.retained_joints(
        survey, links, ids, mates, [dict(connection_intent=intent)])
    # Require a second route through observed joints back to the opposite end.
    for link in links:
        if link['kind'] == 'rigid' and link['effective_rank'] == 6:
            x, y = link['group_a'], link['group_b']
            if {x, y} != {groups[first], groups[second]}:
                graph[x].add(y)
                graph[y].add(x)
    connected = {groups[first]}
    pending = list(connected)
    while pending:
        for g in graph[pending.pop()] - connected:
            connected.add(g)
            pending.append(g)
    if groups[second] not in connected:
        return blocked('unconfirmed_chain_closure')
    indirect = [e for e in ends if e['direct_rank'] == 4]
    if indirect:
        base.update(instance_a=first, instance_b=second, existing_feature_ids=row['native_feature_ids'],
                    suspected_missing_kind='concentric', missing_connection_proven=False,
                    geometry_complete_for_pair=row['evidence']['geometry_complete_for_pair'],
                    indirect_neighbor_mate_ids=[e['mate_ids'] for e in indirect],
                    projected_alignment=_projected_alignment(row['evidence']['single_material_axis'], ends),
                    instruction=f'{first} 与 {second} 有同轴材料面，相邻铰链依赖间接定位。先核对原生限位及非共线姿态，不自动补配合。')
    try:
        plan = joints.plan(survey, [dict(intent, component_a=ids[first], component_b=ids[second])],
                           preserved_goals=retained)
    except ValueError as error:
        diag = getattr(error, 'diagnostics', {})
        if (str(error)=='proposed_batch_conflicts_with_previously_verified_goal'
                and diag.get('before_rank')==5 and diag.get('after_rank')==6):
            names = {v:k for k,v in ids.items()}
            x,y = names[diag['component_a']], names[diag['component_b']]
            base.update(instance_a=first, instance_b=second, suspected_missing_kind='concentric',
                        missing_connection_proven=False,
                        affected_joint=dict(instance_a=x, instance_b=y, kind=diag['declared_kind'],
                                            before_rank=5, projected_rank=6, native_motion_verified=False))
            note = '相邻三轴投影在当前姿态近共线。' if (base.get('projected_alignment') or {}).get('within_line_tolerance') else ''
            base['instruction'] = (f'{first} 与 {second} 疑缺同心。{note}若按转动副闭合，当前线性分析预测 '
                                   f'{x} 与 {y} 的相对运动受限（秩 5→6）。核对限位及其他姿态，不能据此认定永久锁死或直接写入。')
            if indirect and (base.get('projected_alignment') or {}).get('within_line_tolerance'):
                # The rank conflict remains visible. Offer a declared local test,
                # never a relaxation of a previously verified batch.
                from .angle_limits import supplemental_trial
                try:
                    local = joints.plan(survey, [dict(intent, component_a=ids[first], component_b=ids[second])])
                    trial = supplemental_trial(survey, local) if local.get('status')=='plan_ready' else None
                except ValueError:
                    trial = None
                if trial:
                    base['limit_pivot_review'] = dict(connection_intent=[intent],
                        moving=trial['moving_component_hint'], reference=trial['reference_component_hint'],
                        requires_goal_confirmation=True, angle_step_deg=trial['angle_step_deg'],
                        independent_joint_actuation_certified=False)
                    base['instruction'] += ('若此处用途已确认为转动铰链，可用 limit_pivot_review.connection_intent '
                        '单独预演，核对一项同心、保留限位和双向相对马达方案。确认前不执行。')
        return blocked(str(error))
    if indirect:
        return blocked('indirect_pivot_requires_native_review')
    if survey.get('nonlinear_constraints'):
        return blocked('angle_limit_requires_native_review')
    if plan['status'] != 'plan_ready':
        return blocked(plan['status'])
    actions = plan['actions']
    kinds = [a['kind'] for a in actions]
    if (kinds not in (['concentric'], ['concentric','distance'])
            or (row['native_feature_ids'] and len(actions)!=1)
            or plan['existing_mates_deleted'] or plan['existing_mates_suppressed'] or plan['fixed_state_changes']
            or any((a['component_a'], a['component_b']) != (ids[first],ids[second]) for a in actions)):
        return blocked('not_a_minimal_pivot_supplement')
    axis = row['evidence']['single_material_axis']
    faces = []
    for name,key in zip(pair, ('reference_a','reference_b')):
        refs = [f for f in by[name].get('cylinders',[]) if f.get('native_reference')==actions[0][key]]
        if len(refs)!=1 or not joints._line_matches(refs[0], axis):
            return blocked('pivot_face_binding_requires_review')
        faces.extend(refs)
    radii = [f.get('cylinder_radius_m') for f in faces]
    if any(not r or not isfinite(r) or r <= 0 for r in radii) or abs(radii[0]-radii[1])>5e-8:
        return blocked('pivot_fit_requires_review')
    peer = _similar_pivot(hinges, mates, {groups[n] for n in pair}, axis['axis_global'], faces)
    if peer:
        base['similar_hinge_evidence_only'] = peer
    guided = _guided(ends, axis['axis_global'])
    if not peer and not guided and not row['native_feature_ids']:
        return blocked('pivot_use_requires_clarification')
    effects = axial_repair._project_slides(survey, slides, plan)
    notice = ''
    if not row['evidence']['geometry_complete_for_pair'] or plan['omitted_native_feature_ids']:
        notice = '几何或约束分析覆盖有限，须核对原生预演和整机运动。'
    if effects:
        base['indirect_support_effects'] = effects
        names = '、'.join(v['instance_a']+' / '+v['instance_b'] for v in effects)
        notice += f'预计同时消除 {names} 的间接滑移，须确认支承应静止。'
    return dict(base, status='conditional_preview_available', expected_added_mates=len(actions),
                instance_a=first, instance_b=second, existing_feature_ids=row['native_feature_ids'],
                guided_link=guided, radius_mm=round(radii[0]*1000,9),
                geometry_complete_for_pair=row['evidence']['geometry_complete_for_pair'],
                omitted_feature_ids=plan['omitted_native_feature_ids'],
                actions=[dict(kind=a['kind'], **({'reference_spacing_mm':round(a['value']*1000,9)}
                                                 if a['kind']=='distance' else {})) for a in actions],
                plan_arguments=dict(completion_scope='declared', connection_intent=[intent]),
                instruction=f'{first} 与 {second} 存在同轴圆柱面。仅在两者应形成只转动的铰链时预演。'
                            + notice + '保留旋转和现有配合，若允许滑移或另有连接用途则暂停。预演后仍需确认。')
