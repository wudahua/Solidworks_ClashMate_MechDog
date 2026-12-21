"""Two missing hinge axes with separate retained axial stops. Advice only."""

from collections import Counter, defaultdict
from math import isfinite

from . import assembly_connections as joints, axial_repair


def _joint(row, by, mates):
    first, second = row['instance_a'], row['instance_b']
    ids = {by[n]['component_id'] for n in (first, second)}
    if (len(ids) != 2 or row.get('blocker') or not row.get('options_complete')
            or len(row['native_feature_ids']) != 1 or any(
                by[n].get('fixed_component') is not False or
                (by[n].get('constraint_state') or {}).get('fully_constrained')
                for n in (first, second))):
        return None
    mid, = row['native_feature_ids']
    stop = mates.get(mid, {})
    axis = row['evidence'].get('single_material_axis')
    options = [o for o in row['options'] if o['kind'] == 'revolute']
    if not axis or len(options) != 1 or stop.get('type') not in (0, 5):
        return None
    option, = options
    if not joints._line_matches(axis, dict(axis_global=option['axis_global'],
                                         reference_point_global_m=option['axis_point_global_m'])):
        return None
    entities = stop.get('entities', [])
    if (len(entities) != 2 or {e.get('component_id') for e in entities} != ids or
            stop.get('error') != 0 or stop.get('warning') or stop.get('suppressed')):
        return None
    for e in entities:
        face = e.get('geometry') or {}
        if (face.get('kind') != 'planar_normal' or not face.get('axis_global') or
                abs(joints.ac.dot(axis['axis_global'], face['axis_global'])) < 1-1e-8):
            return None
    if any(k != mid and ids.issubset(e.get('component_id') for e in m.get('entities', []))
           for k, m in mates.items()):
        return None
    return option


def _closed_pairs(pairs, links, groups):
    # A stem common to two missing hinges may have no intact hinge of its own.
    # Test each proposed edge against the rest of the projected chain.
    degree = Counter(n for pair in pairs for n in pair)
    edges = [(groups[a], groups[b]) for a, b in pairs]
    if any(x == y for x, y in edges) or len(set().union(*edges)) != len(degree):
        return False
    for link in links:
        if link['kind'] == 'rigid' and link['effective_rank'] == 6:
            edges.append((link['group_a'], link['group_b']))
        elif (link['kind'] in ('revolute', 'prismatic') and
              link['direct_rank'] == link['effective_rank'] == 5):
            edges.append((link['group_a'], link['group_b']))
            degree.update((link['instance_a'], link['instance_b']))
    if any(degree[name] != 2 for pair in pairs for name in pair):
        return False
    for i, (start, end) in enumerate(edges[:2]):
        graph = defaultdict(set)
        for j, (x, y) in enumerate(edges):
            if i != j:
                graph[x].add(y)
                graph[y].add(x)
        seen = {start}
        queue = [start]
        while queue:
            for n in graph[queue.pop()] - seen:
                seen.add(n)
                queue.append(n)
        if end not in seen:
            return False
    return True


def _fit(action, pair, by, axis):
    radii = []
    for name, key in zip(pair, ('reference_a', 'reference_b')):
        refs = [f for f in by[name].get('cylinders', []) if f.get('native_reference')
                and f['native_reference'] == action[key] and joints._line_matches(f, axis)]
        if len(refs) != 1:
            return None
        r = refs[0].get('cylinder_radius_m')
        if not r or not isfinite(r) or r <= 0:
            return None
        radii.append(r)
    if abs(radii[0]-radii[1]) <= 5e-8:
        return round(radii[0]*1000, 9)


def recommend(survey, candidates, by, groups, links, mates, singles):
    if survey.get('nonlinear_constraints') or len(mates) != len(survey['mates']):
        return None
    rows = [r for r in candidates if r['supported_direct_rank'] == 3 and
            r['supported_whole_inventory_effective_rank'] < 5 and
            any(o['kind'] == 'revolute' for o in r['options'])]
    if len(rows) != 2 or any(c[-1] not in rows for c in singles):
        return None
    options = [_joint(row, by, mates) for row in rows]
    if not all(options):
        return None
    axes = [r['evidence']['single_material_axis'] for r in rows]
    pairs = [(r['instance_a'], r['instance_b']) for r in rows]
    if (abs(joints.ac.dot(axes[0]['axis_global'], axes[1]['axis_global'])) < 1-1e-8 or
            joints._line_matches(*axes) or not _closed_pairs(pairs, links, groups)):
        return None
    ids = {n:c['component_id'] for n,c in by.items()}
    intents = [o['connection_intent'] for o in options]
    if any((it['component_a'], it['component_b']) != pair for it, pair in zip(intents, pairs)):
        return None
    goals = [dict(it, component_a=ids[a], component_b=ids[b]) for it,(a,b) in zip(intents,pairs)]
    _, _, retained, slides = axial_repair.retained_joints(survey, links, ids, mates, options)
    base = dict(scope='two_distinct_linkage_pivots', candidate_count=2, native_verified=False,
                design_intent_proven=False, missing_connection_proven=False, write_dispatched=False,
                status='review_required')
    try:
        plan = joints.plan(survey, goals, preserved_goals=retained)
    except ValueError as error:
        return dict(base, reason=str(error))
    if (plan['status'] != 'plan_ready' or plan['existing_mates_deleted'] or plan['existing_mates_suppressed']
            or plan['fixed_state_changes'] or len(plan['actions']) != 2 or
            axial_repair._project_slides(survey, slides, plan)):
        return dict(base, reason='two_pivot_preservation_requires_review')
    detail = []
    for row, pair, axis in zip(rows, pairs, axes):
        a, b = pair
        actions = [v for v in plan['actions'] if v['kind'] == 'concentric' and
                   (v['component_a'], v['component_b']) == (ids[a], ids[b])]
        radius = _fit(actions[0], pair, by, axis) if len(actions) == 1 else None
        if not radius:
            return dict(base, reason='two_pivot_fit_requires_review')
        detail.append(dict(instance_a=a, instance_b=b, radius_mm=radius, kind='concentric',
                           existing_feature_ids=row['native_feature_ids'],
                           geometry_complete_for_pair=row['evidence']['geometry_complete_for_pair']))
    names = '、'.join('/'.join(pair) for pair in pairs)
    base.update(status='conditional_preview_available', expected_added_mates=2, actions=detail,
                omitted_feature_ids=plan['omitted_native_feature_ids'],
                plan_arguments=dict(completion_scope='declared', connection_intent=intents),
                instruction=f'{names} 各保留一项轴向定位。确认两处均应为转动铰链后才联合预演。'
                            '几何或约束覆盖可能不完整。核对未计入的约束和两项同心，保留旋转。'
                            '预演后仍需确认，局部验证通过后另验整机输出。')
    return base
