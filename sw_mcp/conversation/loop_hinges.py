"""Read-only planar loop hypotheses and independent motion evidence.

Only two full circular edges with native identity qualify. An alternative
axial path is a reason to test, never a proof of redundancy or a write plan.
"""
from collections import Counter, defaultdict, deque
import csv
import math
from . import core, geometry_audit as g

MAX_MATES = 512
MAX_LINKS = 12
MAX_WITNESSES = 16
CENTER_M = 1e-6
AXIS_RAD = 1e-5
DRIFT_MM = .01
TILT_DEG = .01


def _vec(v):
    return (isinstance(v, list) and len(v) == 3 and
            all(type(x) in (int, float) and math.isfinite(x) for x in v))


def _axis_error(a, b):
    return math.atan2(g.norm(g.cross(a, b)), abs(g.dot(a, b)))


def _circle_pair(mate, owners):
    ends = mate.get('entities') or []
    if not isinstance(ends, list) or len(ends) != 2:
        return
    refs = []
    for e in ends:
        if not isinstance(e, dict):
            return
        geo = e.get('geometry') or {}
        if not isinstance(geo, dict):
            return
        cid = e.get('component_id')
        axis, center = geo.get('axis_global'), geo.get('reference_point_global_m')
        rad = geo.get('circle_radius_m')
        if (not isinstance(cid, str) or cid not in owners or e.get('instance') != owners[cid]['instance'] or
                geo.get('component_id') != cid or geo.get('instance') != e['instance'] or
                e.get('geometry_status') != 'resolved_circular_edge' or
                geo.get('kind') != 'circular_edge' or geo.get('full_circle') is not True or
                geo.get('native_reference_roundtrip_verified') is not True or
                not isinstance(geo.get('entity_id'), str) or not geo['entity_id'] or
                type(rad) not in (float, int) or not math.isfinite(rad) or rad <= 0 or
                not _vec(axis) or abs(g.norm(axis)-1) > 1e-6 or not _vec(center)):
            return
        refs.append((cid, geo['entity_id'], center, axis, rad))
    a, b = sorted(refs)
    if (a[0] == b[0] or a[1] == b[1] or abs(a[4]-b[4]) > CENTER_M or
            math.dist(a[2], b[2]) > CENTER_M or _axis_error(a[3], b[3]) > AXIS_RAD):
        return
    return a, b


def _alternative(graph, fid, a, b):
    # No shaft-only joints on the witness path. At each vertex there
    # must be a different pivot, not just a duplicated coaxial feature.
    queue = deque([(a[0], a[2], (), {a[0]})])
    visited = set()
    while queue:
        current, last, path, nodes = queue.popleft()
        if len(path) >= MAX_LINKS:
            continue
        for link, other, center, axis in graph[current]:
            if link == fid or other in nodes or (current, link) in visited:
                continue
            if (_axis_error(a[3], axis) > AXIS_RAD or
                    g.norm(g.cross(g.sub(center, last), a[3])) <= CENTER_M):
                continue
            visited.add((current, link))
            if other == b[0]:
                if len(path) >= 2 and g.norm(g.cross(g.sub(center, b[2]), a[3])) > CENTER_M:
                    return path + (link,)
                continue
            queue.append((other, center, path+(link,), nodes | {other}))


def _inventory(survey):
    components = survey.get('components') or []
    owners = {c.get('component_id'): c for c in components}
    mates = survey.get('mates') or []
    ids = [m.get('native_feature_id') for m in mates]
    if (not owners or len(owners) != len(components) or
            not all(isinstance(k,str) and k and isinstance(c.get('instance'),str) and c['instance']
                    for k,c in owners.items()) or
            len({c.get('instance') for c in components}) != len(components) or
            survey.get('observed_mate_feature_count',len(mates)) != len(mates) or
            len(mates) > MAX_MATES or len(set(ids)) != len(mates) or
            not all(type(i) is int and i > 0 for i in ids) or survey.get('in_place_mates') or
            survey.get('source_files_unchanged') is not True):
        return None
    return owners


def review(survey):
    mates = survey.get('mates') or []
    suspects = [m for m in mates if m.get('suppressed') is False and
                (m.get('warning') or m.get('error'))]
    if not suspects:
        return None, []
    result = dict(status='insufficient_evidence', affected_mates=len(suspects), candidate_count=0,
                  scope='planar_circle_pairs_only', cause_proven=False, write_authorized=False,
                  native_trials_run=False, automatic_suppression_recommended=False)
    owners = _inventory(survey)
    tree = survey.get('structural_relations') or {}
    members = tree.get('components') or []
    if (not owners or survey.get('inventory_complete') is not True or survey.get('skipped') or
            not survey.get('reference_state_signature') or tree.get('issues') or tree.get('mirrors') or
            tree.get('feature_inventory_truncated') is not False or len(members) != len(owners) or
            {v.get('component_id') for v in members} != set(owners)):
        return result, []
    seeds = {cid for pattern in tree.get('patterns') or [] for cid in pattern.get('seed_component_ids') or []}
    usable = {v['component_id']: owners[v['component_id']] for v in members
              if v.get('is_pattern_instance') is False and
              v['component_id'] not in seeds and
              v.get('instance') == owners[v['component_id']].get('instance') and
              v.get('native_feature_type') == 'Reference' and isinstance(v.get('instance'), str)
              and 0 < len(v['instance']) <= 240 and '/' not in v['instance'] and
              not owners[v['component_id']].get('subassembly')}
    graph = defaultdict(list)
    links = {}
    counts = Counter()
    pivot_degree = Counter()
    for m in mates:
        if m.get('suppressed') is not False:
            continue
        entities = m.get('entities') or []
        if any(not isinstance(e, dict) for e in entities):
            return result, []
        ids = [e.get('component_id') for e in entities]
        if len(ids) == 2:
            counts[frozenset(ids)] += 1
        if m.get('type_name') == 'swMateCONCENTRIC':
            pivot_degree.update(ids)
        if m.get('type_name') != 'swMateCOINCIDENT' or m.get('type') != 0:
            continue
        pair = _circle_pair(m, usable)
        if not pair:
            continue
        if m.get('error') and m.get('warning') is not True:
            continue
        fid = m['native_feature_id']
        links[fid] = pair
        pivot_degree.update(ids)
        for a, b in (pair, pair[::-1]):
            graph[a[0]].append((fid, b[0], a[2], a[3]))
    rows = []
    for m in suspects:
        fid = m['native_feature_id']
        if fid not in links or m.get('warning') is not True or not isinstance(m.get('name'), str):
            continue
        pair = links[fid]
        ids = [r[0] for r in pair]
        if counts[frozenset(ids)] != 1 or any(owners[i].get('fixed_component') is not False for i in ids):
            continue
        path = _alternative(graph, fid, *pair)
        if not path:
            continue
        states = [owners[i].get('constraint_state') or {} for i in ids]
        invalid = sum(s.get('status') == 'observed' and s.get('native_name') == 'swInvalidSolution'
                      for s in states)
        degree = max(pivot_degree[i] for i in ids)
        rows.append(dict(native_feature_id=fid, name=m['name'][:240],
                         instances=[owners[i]['instance'] for i in ids],
                         parallel_axis_alternate_path_ids=list(path),
                         invalid_solution_endpoints=invalid, maximum_pivot_degree=degree,
                         proposal='test_unlocked_concentric_on_same_two_edges_in_copy',
                         required_checks=['restore_original_after_each_probe','no_open_chain',
                                          'same_edges_and_other_mates','reopen_and_rebuild',
                                          'relative_rotation','axial_radial_tilt','declared_outputs'],
                         write_authorized=False, equivalence_proven=False))
    # Prefer the less coupled joints, report ties rather than name a culprit.
    rank = lambda r: (not r['invalid_solution_endpoints'], r['maximum_pivot_degree'])
    rows.sort(key=lambda r: (rank(r), r['native_feature_id']))
    if rows:
        for row in rows:
            row['first_probe_group'] = rank(row) == rank(rows[0])
        result.update(status='alternative_axial_path_observed', candidate_count=len(rows),
                      first_group_count=sum(r['first_probe_group'] for r in rows),
                      first_group_examples=[r['name'][:80] for r in rows[:3] if r['first_probe_group']],
                      instruction='先逐项对照并还原。不得只压缩断链。轴向定位路径仅是线索，原圆边改同心需另行确认和验证。')
    else:
        result.update(status='no_supported_alternative_found')
    return result, rows


def _witnesses(inspection, owners):
    inactive = defaultdict(list)
    active = defaultdict(list)
    for m in inspection['mates']:
        if m.get('error') != 0 or m.get('warning') is not False:
            continue
        old = m.get('type') == 0 and m.get('type_name') == 'swMateCOINCIDENT' and m.get('suppressed') is True
        new = m.get('type') == 1 and m.get('type_name') == 'swMateCONCENTRIC' and m.get('suppressed') is False
        if not (old or new):
            continue
        pair = _circle_pair(m, owners)
        if not pair:
            continue
        key = tuple(e[:2] for e in pair)
        (inactive if old else active)[key].append((m, pair))
    for key in inactive.keys() & active.keys():
        if len(inactive[key]) != 1 or len(active[key]) != 1:
            continue
        old, original = inactive[key][0]
        new, current = active[key][0]
        lock = new.get('rotation_lock_observation') or {}
        if lock.get('status') != 'observed' or lock.get('locked') is not False:
            continue
        if all(math.dist(a[2], b[2]) < CENTER_M and _axis_error(a[3], b[3]) < AXIS_RAD
               and abs(a[4]-b[4]) <= CENTER_M for a, b in zip(original, current)):
            yield old['native_feature_id'], new['native_feature_id'], current


def _samples(path, inspection, run_id, fps, duration):
    solve = core.read(path.parent/'solve.json')
    n = round(fps*duration)+1
    if (not run_id or solve.get('run_id') != run_id or not inspection.get('model_id') or
            not inspection.get('configuration') or
            solve.get('model_id') != inspection['model_id'] or solve.get('frames') != n or
            solve.get('configuration') != inspection.get('configuration') or
            solve.get('output_fps') != fps or solve.get('duration_s') != duration or
            solve.get('result_validity') != 'verified' or solve.get('restoration_status') != 'restored' or
            solve.get('native_time_axis_verified') is not True or solve.get('interpolation_used') is not False or
            not 2 <= n <= 1801 or fps <= 0 or abs((n-1)/fps-duration) > 1e-7):
        raise ValueError('unverified_run_or_grid')
    sha = solve['poses_sha256'].replace('-', '').lower()
    if core.digest(path) != sha:
        raise ValueError('pose_digest_mismatch')
    data = g.load(path)
    if core.digest(path) != sha or len(data) != n*len(inspection['components']):
        raise ValueError('pose_sample_count_or_digest')
    for c in inspection['components']:
        cid = c['component_id']
        pose = c['transform']
        for i in range(n):
            row = data[i, cid]
            if row['instance'] != c['instance'] or abs(float(row['time_s'])-i/fps) > 1e-7:
                raise ValueError('component_or_frame_mismatch')
        actual = data[0, cid]
        if (len(pose) < 12 or not all(math.isfinite(v) for v in pose[:12]) or
                math.dist(pose[9:12], g.origin(actual)) > 1e-7 or
                math.dist(pose[:9], sum(g.rotation(actual), [])) > 2e-6):
            raise ValueError('inspection_pose_changed')
    return data, n, sha


def _measure(pair, data, count):
    # Bind the world-space center, axis and a common radial direction to
    # each material frame. Global motion must cancel in all four metrics.
    axis = pair[0][3]
    ref = g.unit(g.cross(axis, [1,0,0] if abs(axis[0]) < .8 else [0,1,0]))
    local = []
    for cid, _, center, direction, _ in pair:
        base = data[0, cid]
        mat = g.rotation(base)
        local.append((cid, g.mv(mat, g.sub(center, g.origin(base))), g.mv(mat, direction), g.mv(mat, ref)))
    peaks = [0., 0., 0., 0.]
    first = None
    for i in range(count):
        world = []
        for cid, point, normal, radial in local:
            row = data[i, cid]
            mat = g.transpose(g.rotation(row))
            world.append((g.point_world(row, point), g.unit(g.mv(mat, normal)), g.mv(mat, radial)))
        (a, u, ra), (b, v, rb) = world
        delta = g.sub(b, a)
        tilt = math.degrees(_axis_error(u, v))
        twist = math.degrees(abs(math.atan2(g.dot(u, g.cross(ra, rb)), g.dot(ra, rb))))
        values = (abs(g.dot(delta, u))*1000, g.norm(g.cross(delta, u))*1000, tilt, twist)
        peaks = [max(x,y) for x,y in zip(peaks,values)]
        if first is None and (max(values[:2]) > DRIFT_MM or tilt > TILT_DEG):
            first = i
    return dict(max_axial_gap_mm=peaks[0], max_radial_offset_mm=peaks[1],
                max_axis_tilt_deg=peaks[2], peak_relative_twist_deg=peaks[3],
                first_out_of_tolerance_frame=first,
                status='drift' if first is not None else 'within_tolerance' if peaks[3] >= .01 else 'rotation_not_observed')


def motion_observation(inspection, path, run_id, fps, duration):
    """Report a hypothetical revolute requirement separately from driver success."""
    if not isinstance(inspection, dict) or not any(isinstance(m,dict) and m.get('type') == 0 and
            m.get('suppressed') is True for m in (inspection.get('mates') or [])):
        return None
    result = dict(scope='same_edges_suppressed_coincident_active_concentric',
                  design_intent_proven=False, global_DOF_certified=False,
                  axial_radial_tolerance_mm=DRIFT_MM, tilt_tolerance_deg=TILT_DEG,
                  minimum_observed_twist_deg=.01)
    try:
        owners = _inventory(inspection)
        if not owners:
            return None
        witnesses = sorted(_witnesses(inspection, owners))
        if not witnesses:
            return None
        if len(witnesses) > MAX_WITNESSES:
            raise ValueError('hinge_observation_budget')
        data, count, sha = _samples(path, inspection, run_id, fps, duration)
        rows = [dict(inactive_id=old, active_id=new, instances=[owners[e[0]]['instance'] for e in pair],
                     **_measure(pair, data, count)) for old, new, pair in witnesses]
        states = {r['status'] for r in rows}
        return dict(result, observations=rows, frames=count, run_id=run_id, poses_sha256=sha,
                    status='drift' if 'drift' in states else
                    'rotation_not_observed' if 'rotation_not_observed' in states else 'within_tolerance')
    except (ValueError, TypeError, KeyError, IndexError, ArithmeticError, AttributeError, OSError, csv.Error) as exc:
        return dict(result, status='inconclusive', reason=str(exc)[:140])

