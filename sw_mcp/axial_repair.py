"""Conditional, read-only axial retention plans for an observed joint chain."""
from collections import defaultdict
from math import isfinite

from . import assembly_connections as joints, constraint_graph


def _bearing_signature(link, mates):
    # Compare the two actual cylindrical references. Do not parse occurrence
    # suffixes or assume that parallel shafts are copies of the same joint.
    cylinders = [mates[f] for f in link['mate_ids'] if f in mates and mates[f]['type'] == 1]
    if len(cylinders) != 1:
        return None
    faces = [e.get('geometry') or {} for e in cylinders[0]['entities']]
    if len(faces) != 2 or any(f.get('kind') != 'cylindrical_axis' for f in faces):
        return None
    pairs = [(f.get('cylinder_radius_m'), f.get('area_m2')) for f in faces]
    if any(not v or not isfinite(v) or v <= 0 for pair in pairs for v in pair):
        return None
    return sorted((round(r, 9), round(area, 11)) for r, area in pairs)


def _peer(link, hinges, mates):
    signature = _bearing_signature(link, mates)
    if not signature:
        return None
    groups = {link['group_a'], link['group_b']}
    matches = [other for other in hinges if groups.isdisjoint((other['group_a'], other['group_b']))
               and _bearing_signature(other, mates) == signature
               and abs(joints.ac.dot(link['axis_global'], other['axis_global'])) >= 1 - 1e-8]
    if len(matches) == 1:
        return {k: matches[0][k] for k in ('instance_a', 'instance_b', 'mate_ids')}


def _support_slide(link, ids, fixed, rooted, rows):
    # A single face pair can look like a slide via the rest of the chain.
    # Never make this exception for a directly observed guide or a free body.
    if link['kind'] != 'prismatic' or link['direct_rank'] != 3:
        return False
    a, b = ids[link['instance_a']], ids[link['instance_b']]
    if not ((a in fixed and b in rooted) or (b in fixed and a in rooted)):
        return False
    return any(abs(joints.ac.dot(link['axis_global'], r['connection_intent']['axis_hint'])) >= 1 - 1e-8
               for r in rows)


def _project_slides(survey, slides, plan):
    if not slides:
        return []
    # A fresh basis: mutating the survey cache would contaminate later plans.
    graph = constraint_graph.Graph(survey)
    for goal in plan['goals']:
        rows = joints.target_rows(goal['kind'], goal['axis_global'], goal['reference_point_global_m'],
                                  graph.origin, graph.scale)
        for row in graph.lift(rows, goal['component_a'], goal['component_b']):
            graph.matrix.add(row)
    effects = []
    for link, a, b in slides:
        if graph.rank(a, b) == 6:
            effects.append(dict(instance_a=link['instance_a'], instance_b=link['instance_b'],
                                direct_rank=link['direct_rank'], before_rank=5, projected_rank=6,
                                axis_global=link['axis_global'], mate_ids=link['mate_ids'],
                                separate_action=False, requires_stationary_support_intent=True))
    return effects


def retained_joints(survey, links, ids, mates, rows):
    """Protect existing joint spaces and separately evaluate indirect support motion."""
    hinges, retained = [], []
    neighbors = defaultdict(set)
    fixed = {c['component_id'] for c in survey['components'] if c.get('fixed_component') is True}
    rooted = {g['component_id'] for g in constraint_graph.model(survey).ground_links
              if mates[g['native_feature_id']]['type'] == 0}
    slides = []
    for link in links:
        if link['kind'] not in ('revolute', 'prismatic', 'cylindrical'):
            continue
        x, y = link['group_a'], link['group_b']
        neighbors[x].add(y)
        neighbors[y].add(x)
        if link['kind'] == 'cylindrical' or link['effective_rank'] != 5:
            continue
        if link['kind'] == 'revolute' and link['direct_rank'] == 5:
            hinges.append(link)
        if _support_slide(link, ids, fixed, rooted, rows):
            slides.append((link, ids[link['instance_a']], ids[link['instance_b']]))
            continue
        retained.append(dict(component_a=ids[link['instance_a']], component_b=ids[link['instance_b']],
                             kind=link['kind'], axis_global=link['axis_global'],
                             reference_point_global_m=link['axis_point_global_m']))
    return hinges, neighbors, retained, slides


def recommend(survey, review, layout, assessment):
    """Preflight the complete set together. No subset is silently substituted."""
    rows = [r for r in assessment.get('axial_locations', []) if r['axial_stops_if_revolute'] == 1]
    if not rows or not layout:
        return None
    result = dict(scope='conditional_axial_stops_only', design_intent_proven=False,
                  native_verified=False, write_dispatched=False, candidate_count=len(rows))

    def blocked(reason):
        return dict(result, status='review_required', reason=reason)

    if (not assessment.get('candidate_search', {}).get('all_pair_ranges_read')
            or not assessment.get('accounting_complete') or not review.get('complete')
            or review.get('write_scope_allowed') is False or review.get('mate_health_issues')
            or review.get('suppressed_mates') or survey.get('nonlinear_constraints')
            or any(c.get('parent_component_id') for c in survey['components'])):
        return blocked('review_inventory_or_native_relations')
    if len(rows) > 8:
        return blocked('declared_goal_budget_exceeded')
    links = layout['links']
    ids = {c['instance']: c['component_id'] for c in survey['components']}
    if len({name.casefold() for name in ids}) != len(survey['components']):
        return blocked('ambiguous_instances')
    mates = {m['native_feature_id']: m for m in survey['mates']}
    targets, details = [], []
    hinges, neighbors, retained, slides = retained_joints(survey, links, ids, mates, rows)
    connected = {link['group_a'] for link in hinges}
    pending = list(connected)
    while pending:
        for group in neighbors[pending.pop()] - connected:
            connected.add(group)
            pending.append(group)
    for row in rows:
        pair = {row['instance_a'], row['instance_b']}
        matches = [link for link in links if link['kind'] == 'cylindrical'
                   and {link['instance_a'], link['instance_b']} == pair
                   and link['direct_rank'] == link['effective_rank'] == 4
                   and set(row['native_concentric_feature_ids']).intersection(link['mate_ids'])]
        if len(matches) != 1:
            return blocked('ambiguous_or_indirect_link')
        link = matches[0]
        if min(len(neighbors[link['group_a']]), len(neighbors[link['group_b']])) < 2:
            return blocked('end_joint_may_allow_sliding')
        if link['group_a'] not in connected:
            return blocked('no_existing_hinge_in_chain')
        intent = row['connection_intent']
        targets.append(dict(intent, component_a=ids[intent['component_a']], component_b=ids[intent['component_b']]))
        detail = dict(candidate_id=row['candidate_id'], concentric_ids=row['native_concentric_feature_ids'],
                      groups=[link['group_a'], link['group_b']])
        peer = _peer(link, hinges, mates)
        if peer:
            detail['similar_hinge_evidence_only'] = peer
        details.append(detail)
    # The same planner used by plan_mechanism_task must gain one independent
    # equation per pair and leave observed revolute/prismatic spaces intact.
    try:
        plan = joints.plan(survey, targets, preserved_goals=retained)
    except ValueError as error:
        return blocked(str(error))
    if plan['status'] != 'plan_ready':
        return blocked(plan['status'])
    if (len(plan['actions']) != len(rows) or len(plan['goals']) != len(rows)
            or plan['existing_mates_deleted'] or plan['existing_mates_suppressed'] or plan['fixed_state_changes']):
        return blocked('shared_or_unresolved_coordinates')
    for action, goal, detail in zip(plan['actions'], plan['goals'], details):
        if (goal['kind'] != 'revolute' or goal['missing_supported_constraints_before'] != 1
                or goal['remaining_supported_constraints'] or goal['added_action_count'] != 1
                or action['kind'] != 'distance' or not isfinite(action['value'])
                or any(action[key] != goal[key] for key in ('component_a', 'component_b'))):
            return blocked('non_axial_or_dependent_action')
        detail.update(kind='distance', reference_spacing_mm=round(1000 * action['value'], 9))
    effects = _project_slides(survey, slides, plan)
    caution = ''
    if effects:
        names = '、'.join(e['instance_a'] + ' / ' + e['instance_b'] for e in effects)
        caution = f'预计同时消除 {names} 的间接滑移。须确认这些支承应静止，若需滑动则不得采用整批方案。'
        result['indirect_support_effects'] = effects
    return dict(result, status='conditional_preview_available', expected_added_mates=len(details),
                retained_joint_spaces=len(retained) + len(slides) - len(effects), actions=details,
                omitted_feature_ids=plan['omitted_native_feature_ids'],
                plan_arguments=dict(completion_scope='declared',
                                    connection_intent=[r['connection_intent'] for r in rows]),
                instruction=caution + '仅当这些关节应转动且不应轴向滑移时，按给出的目标一起预演。若允许滑移，保留相应圆柱副。距离沿用当前参考间距，不移动初态。原生预演和授权后方可写入。')
