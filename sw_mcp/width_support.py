"""Read-only support evidence. Never substitute a width mate with face coincidence."""
from collections import defaultdict
from itertools import combinations
import math

from . import assembly_constraints as ac
from . import assembly_connections as joints


def _parallel(a, b):
    return math.hypot(*ac.cross(a,b)) <= 5e-7


def _healthy(m):
    return (m.get('suppressed') is False and type(m.get('error')) is int
            and m['error'] == 0 and m.get('warning') is False)


def _width(m):
    mode = m.get('width_observation') or {}
    if (mode.get('status') != 'observed' or type(mode.get('constraint_type')) is not int
            or mode.get('centered') is not (mode['constraint_type'] == 0)):
        raise ValueError('width_mode_unverified')
    if not mode['centered']:
        raise ValueError('width_not_centered')
    groups = defaultdict(list)
    for e in m['entities']:
        groups[e['component_id']].append(ac._shape(e))
    if len(groups) != 2 or sorted(map(len,groups.values())) not in ([1,2],[2,2]):
        raise ValueError('width_reference_grouping')
    planes, other = sorted(groups.values(),key=len,reverse=True)
    normal = planes[0][1]
    if not math.hypot(*normal) > .99:
        raise ValueError('width_normal_invalid')
    def midpoint(pair):
        if not all(k == 'planar_normal' and _parallel(normal,n) for k,n,_ in pair):
            raise ValueError('width_planes_not_parallel')
        a,b = [ac.dot(normal,p) for _,_,p in pair]
        if abs(a-b) <= 1e-7:
            raise ValueError('width_degenerate_planes')
        return (a+b)/2
    center = midpoint(planes)
    if len(other) == 2:
        target = midpoint(other)
        kind = 'plane_pair'
    else:
        kind, direction, point = other[0]
        if kind != 'cylindrical_axis' or abs(ac.dot(normal,direction)) > 5e-7:
            raise ValueError('width_tab_axis_unverified')
        target = ac.dot(normal,point)
    gap = abs(center-target)
    if not gap <= 5e-8:
        raise ValueError('width_midplane_gap')
    return dict(direction=normal,tab=kind,midplane_gap_m=gap)


def _axis(m):
    es = m['entities']
    if len(es) != 2:
        raise ValueError('axis_reference_count')
    ac._rows(m,es,[0.,0.,0.],1.)
    a,b = [e.get('geometry') or e.get('constraint_geometry') for e in es]
    if not joints._line_matches(a,b):
        raise ValueError('axis_mismatch')
    if m['type'] == 1:
        lock = m.get('rotation_lock_observation') or {}
        if lock.get('status') != 'observed' or lock.get('locked') is not False:
            raise ValueError('pivot_rotation_not_confirmed_free')
    return dict(axis_global=ac.unit(a['axis_global']),reference_point_global_m=a['reference_point_global_m'])


def _loop(widths, axes, mates, candidates, components):
    # A single four-link hypothesis only. Width is a position observation,
    # never an equality row used to approve a write or to infer global DOF.
    ids = set().union(*widths)
    if (len(ids) != 4 or len(widths) < 2 or
            sum(components[i].get('fixed_component') is True for i in ids) != 1):
        return None
    n = next(iter(widths.values()))['direction']
    if not all(_parallel(n,w['direction']) for w in widths.values()):
        return None
    edges, missing = {}, []
    transverse = []
    for pair in combinations(sorted(ids),2):
        key = frozenset(pair)
        existing = axes.get(key,[])
        originals = [m for m in mates[key] if m.get('type')==1 or
                     ac.datum_coincidence(m,m.get('entities') or [])]
        if len(originals) != len(existing) or len(existing) > 1:
            return None
        if existing:
            row = existing[0]
            if not _parallel(n,row['axis_global']):
                if row['kind'] != 'datum_axis' or abs(ac.dot(n,row['axis_global'])) > 5e-7:
                    return None
                transverse.append(key)
            edges[key] = row
            continue
        options = [c for c in candidates if {c['component_a'],c['component_b']} == key]
        if not options:
            continue
        if len(options) != 1:
            return None
        c = options[0]
        evidence = c['evidence'].get('single_material_axis')
        if not evidence or not _parallel(n,ac.unit(evidence['axis_global'])):
            continue
        allowed = all(_healthy(m) and ((m['type']==11 and key in widths) or
                      (m['type']==6 and 'limit' in m.get('native_feature_type','').lower()))
                      for m in mates[key])
        pivots = [o for o in c['options'] if o['kind']=='revolute']
        if (not allowed or c['options_complete'] is not True or len(pivots)!=1 or
                not joints._line_matches(evidence,dict(axis_global=pivots[0]['axis_global'],
                    reference_point_global_m=pivots[0]['axis_point_global_m']))):
            return None
        edge = dict(instances=[components[i]['instance'] for i in pair],
                    axis_global=evidence['axis_global'],reference_point_global_m=evidence['reference_point_global_m'],
                    candidate_id=c['candidate_id'],blocker=c.get('blocker'),kind='axis_alignment_to_review')
        edges[key] = edge
        missing.append(edge)
    if (len(edges)!=4 or len(missing)>2 or len(transverse)>1 or
            any(sum(i in pair for pair in edges)!=2 for i in ids)):
        return None
    if transverse and (len(widths)!=2 or len(missing)>1 or
                       not all(len(k & transverse[0])==1 for k in widths)):
        return None
    if not transverse and (len(widths)<3 or any(w['tab']!='plane_pair' for w in widths.values())):
        return None
    if any(joints._line_matches(a,b) for a,b in combinations(edges.values(),2)):
        return None
    return dict(topology='three_parallel_one_transverse' if transverse else 'four_parallel',
                retained_axis_ids=sorted(e['native_feature_id'] for e in edges.values() if 'native_feature_id' in e),
                width_ids=sorted(w['native_feature_id'] for w in widths.values()),suspected_gaps=missing,
                status='confirm_axis_purpose' if missing else 'axes_observed',
                instruction=('请确认候选两件是否应在所示轴线上铰接。先核对基准轴或实体同心的原设计用途，保留宽度和限位。'
                             if missing else '四处轴线关系均已观察到，无需按此环重复添加同心。'))


def review(survey, candidates=(), *, search_complete=False):
    components = {c['component_id']:c for c in survey.get('components',[])}
    rows, widths, axes, mates = [], {}, defaultdict(list), defaultdict(list)
    blocked = False
    for m in survey.get('mates',[]):
        es = m.get('entities') or []
        key = frozenset(e.get('component_id') for e in es)
        mates[key].append(m)
        datum = ac.datum_coincidence(m,es)
        width = m.get('type') == 11
        if not (width or datum or m.get('type')==1):
            continue
        kind = 'width' if width else 'datum_axis' if datum else 'concentric'
        row = dict(kind=kind,native_feature_id=m.get('native_feature_id'),
                   instances=sorted(components[i]['instance'] for i in key if i in components))
        if width or datum:
            rows.append(row)
        try:
            if (not _healthy(m) or len(key)!=2 or not key <= components.keys()
                    or type(row['native_feature_id']) is not int):
                raise ValueError('activity_health_or_owner_unverified')
            if width:
                row.update(_width(m),status='centered_location')
                if key in widths:
                    blocked = True
                widths[key] = row
            else:
                row.update(_axis(m),status='axis_observed')
                axes[key].append(row)
        except (ValueError,KeyError,IndexError,TypeError,ArithmeticError) as exc:
            row.update(status='unverified',reason=str(exc))
            if width or datum:
                blocked = True
    if not rows:
        return None
    result = dict(width_count=sum(r['status']=='centered_location' for r in rows),datum_axis_count=sum(r['kind']=='datum_axis' and
                  r['status']=='axis_observed' for r in rows),unverified_count=sum(r['status']=='unverified' for r in rows),
                  geometry_truncated=any(c.get('geometry_complete') is not True for c in components.values()),
                  scope='observed_references_only',missing_connection_proven=False,write_dispatched=False,
                  motion_verified=False,rows=rows)
    if (not blocked and search_complete and survey.get('inventory_complete') is True and widths
            and len(components) == len(survey['components'])
            and all(c.get('parent_component_id') is None and type(c.get('fixed_component')) is bool
                    for c in components.values())):
        try:
            loop = _loop(widths,axes,mates,candidates,components)
        except (KeyError,TypeError,ValueError,IndexError,ArithmeticError):
            result['loop_blocker'] = 'invalid_candidate_evidence'
            return result
        if loop:
            result['loop_review'] = loop
    return result


def _unique_common_line(left, right, expected):
    # The planner captures at most a subset of writable faces. Recheck the
    # whole analytic inventory without promoting observation rows to references.
    if not left or not right or len(left)*len(right)>16384:
        return False
    matched=False
    for a in left:
        for b in right:
            if joints._line_matches(a,b):
                if not (joints._line_matches(a,expected) and joints._line_matches(b,expected)):
                    return False
                matched=True
    return matched


def minimal_pivot_preview(survey, analytic, loop):
    """Conditional local plan for a centered four-link loop, never a write."""
    gaps=loop.get('suspected_gaps') or []
    if (loop.get('status')!='confirm_axis_purpose' or not 1<=len(gaps)<=2
            or not analytic or analytic.get('analytic_geometry_complete') is not True
            or analytic.get('omitted_faces')!=0 or analytic.get('invalid_faces')!=0
            or not survey.get('reference_state_signature') or not survey.get('model_id')
            or any(analytic.get(k)!=survey[k] for k in ('model_id','reference_state_signature'))
            or survey.get('inventory_complete') is not True or not all(_healthy(m) for m in survey['mates'])):
        return None
    by_name={c['instance']:c['component_id'] for c in survey['components']}
    if len(by_name)!=len(survey['components']) or len({n.casefold() for n in by_name})!=len(by_name):
        return None
    lines=defaultdict(list)
    for row in analytic['rows']:
        if row['kind']=='cylindrical_axis':
            if by_name.get(row['instance'])!=row['component_id']:
                return None
            lines[row['component_id']].append(row)
    goals=[]
    for gap in gaps:
        if gap.get('blocker'):
            return None
        a,b=(by_name[n] for n in gap['instances'])
        if not _unique_common_line(lines[a],lines[b],gap):
            return None
        goals.append(dict(component_a=a,component_b=b,kind='revolute',axis_hint=gap['axis_global']))
    plan=joints.plan(survey,goals)
    if (plan.get('status')!='plan_ready' or plan.get('write_dispatched') is not False
            or len(plan['actions'])!=len(goals) or len(plan['goals'])!=len(goals)
            or any(plan.get(k) for k in ('existing_mates_deleted','existing_mates_suppressed',
                                        'fixed_state_changes','initial_translation','mate_changes'))):
        return None
    intent=[]
    for gap,goal,action in zip(gaps,plan['goals'],plan['actions']):
        pair=[by_name[n] for n in gap['instances']]
        if (any([r['component_a'],r['component_b']]!=pair for r in (goal,action))
                or goal['kind']!='revolute' or goal['added_action_count']!=1
                or goal['remaining_supported_constraints']!=0 or not joints._line_matches(goal,gap)
                or not goal.get('centered_width_feature_ids')
                or not set(goal['centered_width_feature_ids'])<=set(loop['width_ids'])
                or action['kind']!='concentric' or action.get('lock_rotation')
                or any(action['reference_kind_'+k]!='cylindrical_face' or not action['reference_'+k] for k in 'ab')):
            return None
        intent.append(dict(component_a=goal['instance_a'],component_b=goal['instance_b'],
                           kind='revolute',axis_hint=goal['axis_global']))
    return dict(connection_intent=intent,completion_scope='declared')


def axial_stop(survey, a, b, axis):
    """For an explicitly declared revolute axis only.

    After radial alignment a revolute goal has one more scalar constraint
    than a cylindrical goal. Two centered plane pairs can supply that stop
    directly or via their common fixed carrier. No synthetic face is added.
    """
    links = defaultdict(list)
    n = ac.unit(axis)
    for m in survey['mates']:
        if m.get('type') != 11:
            continue
        ids = frozenset(e.get('component_id') for e in m.get('entities',[]))
        if len(ids) != 2 or not ids.intersection((a,b)):
            continue
        try:
            w = _width(m)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            continue
        if (_healthy(m) and w['tab']=='plane_pair' and _parallel(n,w['direction'])
                and type(m.get('native_feature_id')) is int):
            links[ids].append(m['native_feature_id'])
    paths = [links[frozenset((a,b))]] if len(links[frozenset((a,b))])==1 else []
    for carrier in survey['components']:
        k = carrier['component_id']
        if (k in (a,b) or carrier.get('parent_component_id') is not None
                or carrier.get('fixed_component') is not True):
            continue
        left,right = (links[frozenset((v,k))] for v in (a,b))
        if len(left)==len(right)==1:
            paths.append(left+right)
    if len(paths)>1 or any(len(v)>1 for v in links.values()):
        raise ValueError('ambiguous_centered_width_stop')
    return paths[0] if paths else []
