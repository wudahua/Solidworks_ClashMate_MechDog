"""Read-only angle stops and projected toggle geometry. No DOF or direction inference."""
from math import degrees, isfinite
from . import assembly_constraints as ac

def _pins(survey):
    edges = {}
    for m in survey.get('mates', []):
        if (m.get('type') != 1 or m.get('error') != 0 or m.get('warning') or m.get('suppressed') is not False
                or (m.get('rotation_lock_observation') or {}).get('locked') is not False):
            continue
        gs = [e.get('geometry') or {} for e in m.get('entities', [])]
        names = frozenset(g.get('instance') for g in gs)
        if len(gs) != 2 or len(names) != 2 or None in names or any(g.get('kind')!='cylindrical_axis' for g in gs):
            continue
        if any(not all(isinstance(g.get(key), (list,tuple)) and len(g[key])==3
                       and all(type(x) in (float,int) and isfinite(x) for x in g[key])
                       for key in ('axis_global','reference_point_global_m'))
               or ac.dot(g['axis_global'],g['axis_global'])<1e-12 for g in gs):
            continue
        edges.setdefault(names, []).append(gs[0])
    return {k:v[0] for k,v in edges.items() if len(v)==1}

def _linkage(survey, pair, addition=None):
    pins = _pins(survey)
    if addition:
        edge=frozenset((addition['instance_a'],addition['instance_b']))
        if edge in pins or edge==pair:
            return None
        pins[edge]=addition
    if len(pair)!=2 or pair not in pins or any(c.get('parent_component_id') for c in survey['components']):
        return None
    fixed = {c['instance'] for c in survey['components'] if c.get('fixed_component') is True}
    if len(fixed)!=1 or fixed & pair:
        return None
    base, = fixed
    # Identify the grounded rocker, coupler and the second rocker without part labels.
    paths=[]
    for output in pair:
        moving, = pair-{output}
        if frozenset((base,output)) not in pins or frozenset((base,moving)) in pins:
            continue
        for edge in pins:
            if moving not in edge or edge==pair:
                continue
            link, = edge-{moving}
            support = frozenset((link,base))
            if support in pins:
                paths.append((moving,output,link,pins[edge],pins[support]))
    if len(paths)!=1:
        return None
    moving,output,link,middle,outer = paths[0]
    center = pins[pair]
    z=ac.unit(center['axis_global'])
    if any(abs(ac.dot(z,ac.unit(g['axis_global'])))<1-1e-8 for g in
           [middle,outer,pins[frozenset((base,output))]]):
        return None
    def projection(g):
        return ac.cross(z,[x-y for x,y in zip(g['reference_point_global_m'],middle['reference_point_global_m'])])
    u,v=projection(outer),projection(center)
    d=[x-y for x,y in zip(u,v)]
    if min(ac.dot(w,w) for w in (u,v,d)) <= (5e-8)**2:
        return None
    height=abs(ac.dot(z,ac.cross(u,v)))/ac.dot(d,d)**.5
    if addition and middle is not addition:
        return None
    return dict(support=base,link=link,moving_component_hint=moving,reference_component_hint=output,
        axis_global=z,axis_point_global_m=center['reference_point_global_m'],offset_mm=height*1000,
        near_collinear=height<=5e-8,instantaneous_rank_is_travel_proof=False,
        suggested_relative_probe_deg=.6,mechanical_role_confirmed=False)


def supplemental_trial(survey, proposal):
    """Single restored pivot on a planar toggle. Trial axis is the existing limited pin."""
    if (len(proposal.get('goals',[]))!=1 or len(proposal.get('actions',[]))!=1
            or proposal['actions'][0]['kind']!='concentric'
            or any(proposal.get(k) for k in ('mate_changes','fixed_state_changes','initial_translation','group_bindings'))
            or len(survey.get('nonlinear_constraints',[]))!=1):
        return None
    goal=proposal['goals'][0]
    if goal['kind']!='revolute' or goal.get('remaining_supported_constraints')!=0:
        return None
    info=review(survey)
    if not info or info['limits'][0].get('position') not in ('upper','lower','interior'):
        return None
    limit=info['limits'][0]
    if limit['maximum_deg']-limit['minimum_deg']<1.2:
        return None
    pair=frozenset(limit['components'])
    link=_linkage(survey,pair,goal)
    if not link or not link['near_collinear']:
        return None
    ids={c['instance']:c['component_id'] for c in survey['components']}
    a,b=link['moving_component_hint'],link['reference_component_hint']
    base,arm=link['support'],link['link']
    pins=_pins(survey)
    pivots=[]
    for x,y in ((a,b),(b,base),(arm,base)):
        g=pins[frozenset((x,y))]
        pivots.append(dict(component_a=ids[x],component_b=ids[y],kind='revolute',
            axis_global=g['axis_global'],reference_point_global_m=g['reference_point_global_m']))
    return dict(**link,pivots=pivots,grounded_components=[ids[base]],output_components=[ids[arm],ids[b]],
        limit=limit,angle_step_deg=.6,independent_joint_actuation_certified=False)

def review(survey):
    rows=[]
    for entry in survey.get('nonlinear_constraints',[]):
        if entry.get('kind')!='limit_angle' or entry.get('suppressed') is True:
            continue
        item=dict(native_feature_id=entry['native_feature_id'],components=entry.get('components',[]),
                  status='requires_review')
        rows.append(item)
        values=[entry.get(k) for k in ('minimum_angle_rad','current_angle_rad','maximum_angle_rad')]
        if (entry.get('status')!='observed' or entry.get('parameters_in_input_signature') is not True
                or not all(type(n) in (int,float) and isfinite(n) for n in values)):
            continue
        low,current,high=map(degrees,values)
        if low>high or not low-1e-6<=current<=high+1e-6:
            continue
        state='fixed_range' if high-low<=1e-6 else 'upper' if high-current<=1e-6 else 'lower' if current-low<=1e-6 else 'interior'
        item.update(status='observed',minimum_deg=low,current_deg=current,maximum_deg=high,position=state)
        if state!='fixed_range' and len(item['components'])==2 and all(isinstance(n,str) and n for n in item['components']):
            link=_linkage(survey,frozenset(item['components']))
            if link:item['relative_pivot']=link
    if rows:
        return dict(count=len(rows),limits=rows[:8],truncated=len(rows)>8,write_dispatched=False,
            motion_verified=False,instruction='限位角是当前读数，不能直接推定马达转向。对近共线连杆先核对相对驱动与输出，用隔离副本做经确认的小角度试算，保留限位。')
