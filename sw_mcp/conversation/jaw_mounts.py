"""Observed, repeated mounting rows on a pair of declared planar output groups."""
from copy import deepcopy
import math
from . import geometry_audit as g

MATCH_M = 1e-5
SAME_LINE_M = 1e-7


def center(component):
    box = component.get('box') or []
    if len(box) != 6 or not all(type(x) in (int,float) and math.isfinite(x) for x in box) or any(x >= y for x,y in zip(box,box[3:])):
        return None
    return [(x+y)*.5 for x,y in zip(box,box[3:])]


def cylinders(component):
    seen=set()
    for row in component.get('cylinders', []):
        if row.get('component_id') != component['component_id']:
            continue
        entity=row.get('entity_id')
        if not entity or entity in seen:
            continue
        seen.add(entity)
        point, radius = row.get('reference_point_global_m') or [], row.get('cylinder_radius_m')
        axis = row.get('axis_global') or []
        if (len(point)==len(axis)==3 and all(type(x) in (int,float) and math.isfinite(x) for x in [*point,*axis,radius])
            and radius>0 and g.norm(axis)>1.e-8):
            yield point, g.unit(axis), radius


def mounting_row(component):
    # Require two distinct coaxial face references per station, e.g. the two sides of a slotted plate.
    rows = list(cylinders(component))
    if not 6 <= len(rows) <= 128 or center(component) is None:
        return None
    _, axis, radius = rows[0]
    stations = []
    for point, direction, r in rows:
        if abs(g.dot(direction,axis)) < 1-1e-8 or abs(r-radius) > SAME_LINE_M:
            return None
        for p, heights in stations:
            if g.norm(g.cross(g.sub(p,point),axis)) <= SAME_LINE_M:
                heights.append(g.dot(point,axis))
                break
        else:
            stations.append((point,[g.dot(point,axis)]))
    if len(stations)<3 or any(len(h)!=2 for _,h in stations):
        return None
    points = [g.sub(p,[x*g.dot(p,axis) for x in axis]) for p,_ in stations]
    along = g.unit(g.sub(points[1],points[0]))
    if any(g.norm(g.cross(g.sub(p,points[0]),along)) > SAME_LINE_M for p in points):
        return None
    distances=sorted(g.dot(p,along) for p in points)
    if min(b-a for a,b in zip(distances,distances[1:])) <= 2*radius:
        return None
    return axis, radius, points


def match(row, plate, host):
    axis, radius, points = row
    if center(host) is None or abs(g.dot(axis,g.sub(center(plate),center(host)))) > MATCH_M:
        return None
    holes = [p for p,n,r in cylinders(host) if abs(g.dot(axis,n))>=1-1e-8 and abs(radius-r)<=SAME_LINE_M]
    if len(holes)<len(points):
        return None
    used=set()
    errors=[]
    for p in points:
        hits=[(i,g.norm(g.cross(g.sub(p,h),axis))) for i,h in enumerate(holes)]
        close=[(i,d) for i,d in hits if d<=MATCH_M]
        if len(close)!=1 or close[0][0] in used:
            return None
        used.add(close[0][0])
        errors.append(close[0][1])
    return max(errors)


def review(survey, groups, releases, outputs, goals):
    """Propose only unique assignments inside the existing release scope. Never silently move a member."""
    if not groups or len(outputs)!=2 or len(set(outputs))!=2 or survey.get('mates'):
        return groups, []
    by={c['component_id']:c for c in survey['components']}
    names={c['instance'].casefold():k for k,c in by.items()}
    if len(names)!=len(by) or not set(outputs)<=by.keys():
        return groups,[]
    groups=deepcopy(groups)
    member={}
    for i,item in enumerate(groups):
        if type(item)!=dict or type(item.get('name'))!=str or type(item.get('members'))!=list:
            return groups,[]
        for name in item['members']:
            cid=names.get(str(name).casefold())
            if not cid or cid in member:
                return groups,[]
            member[cid]=i
    if any(k not in member for k in outputs) or member[outputs[0]]==member[outputs[1]]:
        return groups,[]
    owners={member[o]:o for o in outputs}
    protected=set(outputs)|{goal[k] for goal in goals for k in ('component_a','component_b')}
    released={names.get(str(name).casefold()) for name in releases or []}
    reports=[]
    for cid,part in by.items():
        if cid in protected or cid not in released:
            continue
        row=mounting_row(part)
        if not row:
            continue
        candidates=[]
        for hid,host in by.items():
            if hid==cid:
                continue
            error=match(row,part,host)
            if error is not None:
                candidates.append((hid,error))
        if not any(member.get(h) in owners for h,_ in candidates):
            continue
        record=dict(attachment_id=cid,attachment=part['instance'],stations=len(row[2]),axis=row[0],
                    candidates=[by[h]['instance'] for h,_ in candidates],status='ambiguous',
                    observed_geometry_only=True,mechanical_intent_proven=False)
        reports.append(record)
        if len(candidates)!=1:
            continue
        hid,error=candidates[0]
        idx=member[hid]
        record.update(host_id=hid,host=by[hid]['instance'],output_id=owners[idx],suggested_group=groups[idx]['name'],
                      maximum_offset_mm=error*1000)
        if cid in member:
            record.update(status='confirmed_geometry' if member[cid]==idx else 'conflict',declared_group=groups[member[cid]]['name'])
        else:
            groups[idx]['members'].append(part['instance'])
            groups[idx]['members'].sort()
            record.update(status='proposed')
    return groups,reports
