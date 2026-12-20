"""Read-only guide evidence for rigid roller carriages. Never a DOF or clearance proof."""
import math
from .axis_guidance import parallel, unit


def _dot(a,b):
    return sum(x*y for x,y in zip(a,b))


def _point(v):
    return isinstance(v,(list,tuple)) and len(v)==3 and all(type(x) in (float,int) and math.isfinite(x) for x in v)


def _root(component,by_id):
    seen=set()
    while component:
        key=component['component_id']
        if key in seen or component.get('suppressed') or component.get('loaded') is False:return None
        seen.add(key)
        if component.get('document_type')==2 and component.get('subassembly_solving')!=0:return None
        parent=component.get('parent_component_id')
        if not parent:return key
        component=by_id.get(parent)
    return None


def _bound_contact(mate):
    faces=[e.get('geometry') or {} for e in mate.get('entities',[])]
    if len(faces)!=2 or [g.get('kind') for g in faces].count('planar_normal')!=1:return None
    i=next(i for i,g in enumerate(faces) if g.get('kind')=='planar_normal')
    plane,roller=faces[i],faces[1-i]
    if roller.get('kind')!='cylindrical_axis':return None
    n=unit(plane.get('axis_global'))
    a=unit(roller.get('axis_global'))
    p=plane.get('reference_point_global_m')
    q=roller.get('reference_point_global_m')
    r=roller.get('cylinder_radius_m')
    if (not n or not a or abs(_dot(n,a))>1e-6 or not _point(p) or not _point(q)
            or type(r) not in (int,float) or not math.isfinite(r) or r<=0
            or abs(abs(_dot(n,[x-y for x,y in zip(p,q)]))-r)>1e-7):return None
    return i,n,a,q


def review(survey):
    """Two distinct guide normals and independent roller stations on each side."""
    components=survey.get('components') or []
    if not components or survey.get('inventory_complete') is False or any(
            not c.get('component_id') or not c.get('instance') or not c.get('native_hierarchy_observed')
            or c.get('document_type') not in (1,2) or c.get('speedpak') for c in components):return None
    by_id={c['component_id']:c for c in components}
    if len(by_id)!=len(components) or survey.get('source_files_unchanged') is not True:return None
    roots={k:_root(c,by_id) for k,c in by_id.items()}
    if None in roots.values():return None
    mates=[m for m in survey.get('mates',[]) if not m.get('suppressed')]
    if any(m.get('error')!=0 or m.get('warning') is not False for m in mates):return None
    if any(m.get('suppressed') is not False or type(m.get('native_feature_id')) is not int for m in mates):return None
    if len({m['native_feature_id'] for m in mates})!=len(mates):return None
    contacts=[];pairs=set()
    for m in mates:
        if m.get('type_name')!='swMateTANGENT':continue
        bound=_bound_contact(m)
        if not bound:return None
        i,n,a,q=bound
        ids=[e.get('component_id') for e in m['entities']]
        if any(k not in roots for k in ids):return None
        base,moving=roots[ids[i]],roots[ids[1-i]]
        if by_id[base].get('fixed_component') is not True or by_id[moving].get('fixed_component') is not False:return None
        pairs.add((base,moving))
        contacts.append((n,a,q,ids[1-i],m['native_feature_id']))
    if len(pairs)!=1 or len(contacts)<4 or len({c[3] for c in contacts})!=len(contacts):return None
    base,moving=next(iter(pairs))
    if base==moving:return None
    n=contacts[0][0]
    other=next((x for x,*_ in contacts if abs(_dot(n,x))<1e-6),None)
    if not other:return None
    axis=unit([n[1]*other[2]-n[2]*other[1],n[2]*other[0]-n[0]*other[2],n[0]*other[1]-n[1]*other[0]])
    if any(not (parallel(x,n) or parallel(x,other)) or abs(_dot(a,axis))>1e-6 for x,a,*_ in contacts):return None
    for normal in (n,other):
        stations=[_dot(axis,q) for x,_,q,*_ in contacts if parallel(x,normal)]
        if len(stations)<2 or max(stations)-min(stations)<1e-6:return None
    limits=[]
    for m in mates:
        entities=m.get('entities',[])
        owners={roots.get(e.get('component_id')) for e in entities}
        if moving not in owners or m.get('type_name')=='swMateTANGENT':continue
        if (owners!={moving,base} or m.get('native_feature_type')!='MateLimitDistanceDim' or len(entities)!=2
                or not any((e.get('geometry') or {}).get('kind')=='planar_normal' and
                           parallel(axis,unit(e['geometry'].get('axis_global'))) for e in entities)):return None
        limits.append(m['native_feature_id'])
    if len(limits)!=1:return None
    def anchor(parent):
        parts=[v for v in components if v.get('parent_component_id')==parent and
               v.get('document_type')==1 and v.get('parent_document_fixed_component') is True]
        return parts[0] if len(parts)==1 else None
    target,reference=anchor(moving),anchor(base)
    if not target or not reference or target.get('fixed_component') is not False:return None
    result=dict(kind='roller_guide',moving_root=by_id[moving]['instance'],support_root=by_id[base]['instance'],
                moving_component_hint=target['instance'],reference_component_hint=reference['instance'],
                tangent_feature_ids=sorted(c[-1] for c in contacts),limit_feature_id=limits[0],
                unsigned_axis_global=axis,allowed_direction_verified=False,motion_verified=False,write_authorized=False,
                instruction='两组相切滚轮与限位支持此直线试算方向。核对行程余量，保留滚动与原限位。方向符号、自由度和接触均须单独验证。')
    for item in survey.get('nonlinear_constraints') or []:
        if item.get('native_feature_id')!=limits[0] or item.get('kind')!='limit_distance' or item.get('status')!='observed':continue
        bounds=[item.get(k) for k in ('minimum_distance_m','distance_m','maximum_distance_m')]
        if _point(bounds) and bounds[0]<=bounds[1]<=bounds[2]:
            result['limit_mm']=dict(zip(('minimum','current','maximum'),[x*1000 for x in bounds]))
    return result


def annotate(rows,inspection):
    if not rows or any(r.get('axis_evidence',{}).get('native_mate_axes') for r in rows):return
    hint=review(inspection)
    if not hint:return
    matched=[r for r in rows if r.get('component_name')==hint['moving_component_hint']
             and r.get('reference_name')==hint['reference_component_hint']
             and parallel(unit(r.get('axis_global')),hint['unsigned_axis_global'])]
    if len(matched)!=1:return
    row=matched[0]
    row.update(recommended_from_native_mate_axis=True,axis_evidence=dict(hint,scope='roller_guide_trial_only',
               solve_required=True,degrees_of_freedom_status='unknown'))
    row['reason']+=' 两组滚轮的相切方向与唯一距离限位相符。只推荐试算，不推断实际行程。'
