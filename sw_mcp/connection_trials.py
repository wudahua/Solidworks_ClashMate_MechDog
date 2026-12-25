"""Material-bound, small-displacement checks; no contact or full travel claim."""
import math
import hashlib
import json
from . import assembly_constraints as a
from .conversation import geometry_audit as g

TRANSLATION_STEP_M=.0001
ROTATION_STEP_RAD=math.pi/3600
POSITION_TOLERANCE_M=1e-7
ANGLE_TOLERANCE_RAD=1e-6

# Only the JSON double round trip. These are not mechanical pose/travel tolerances.
TARGET_SERIALIZATION_ULPS=4
TARGET_SERIALIZATION_POSITION_CAP_M=1e-12
TARGET_SERIALIZATION_COEFFICIENT_CAP=1e-14


def require_target_binding(evidence,expected,request_json):
    """Exact wire hash plus a few binary64 ULPs; no legacy/missing-hash fallback."""
    validate(expected)
    if not isinstance(request_json,str):raise ValueError('invalid_target_request_json')
    try:requested=json.loads(request_json)
    except (TypeError,ValueError) as error:raise ValueError('invalid_target_request_json') from error
    validate(requested)
    if requested!=expected:raise ValueError('expected_target_does_not_match_request_json')
    digest=hashlib.sha256(request_json.encode('utf8')).hexdigest()
    if evidence.get('request_target_sha256')!=digest:raise ValueError('target_request_fingerprint_missing_or_mismatched')
    actual=evidence.get('target');validate(actual);differences=[]
    for i,(x,y) in enumerate(zip(expected,actual)):
        delta=abs(x-y)
        cap=TARGET_SERIALIZATION_POSITION_CAP_M if 9<=i<12 else TARGET_SERIALIZATION_COEFFICIENT_CAP
        limit=min(TARGET_SERIALIZATION_ULPS*max(math.ulp(x),math.ulp(y)),cap)
        if delta>limit:raise ValueError(f'native_target_coefficient_mismatch:index={i},delta={delta!r},maximum={limit!r}')
        if delta:differences.append({'coefficient':i,'difference':delta,'maximum':limit})
    return {'request_sha256_verified':True,'serialization_ULPs':TARGET_SERIALIZATION_ULPS,
        'nonidentical_coefficients':differences,'mechanical_tolerances_changed':False}


def rotation(p):return [p[i:i+3] for i in (0,3,6)]


def validate(p):
    if not isinstance(p,list) or len(p)!=16 or any(type(x) not in (int,float) or not math.isfinite(x) for x in p):
        raise ValueError('invalid_rigid_transform')
    r=rotation(p);o=g.mm(r,g.transpose(r))
    if max(abs(o[i][j]-(i==j)) for i in range(3) for j in range(3))>1e-7 or abs(a.dot(r[0],a.cross(r[1],r[2]))-1)>1e-7 or abs(p[12]-1)>1e-9 or any(abs(x)>1e-9 for x in p[13:]):
        raise ValueError('invalid_rigid_transform')


def point(p,local):return [x+y for x,y in zip(g.mv(g.transpose(rotation(p)),local),p[9:12])]


def target(p,axis,amount,angular=False,pivot=None):
    validate(p);axis=a.unit(axis);out=list(p)
    if not angular:
        out[9:12]=[p[9+i]+amount*axis[i] for i in range(3)];return out
    c,s=math.cos(amount),math.sin(amount);x,y,z=axis
    skew=[[0,-z,y],[z,0,-x],[-y,x,0]]
    q=[[c*(i==j)+(1-c)*axis[i]*axis[j]+s*skew[i][j] for j in range(3)] for i in range(3)]
    out[:9]=sum(g.mm(rotation(p),g.transpose(q)),[])
    pivot=p[9:12] if pivot is None else pivot
    out[9:12]=[pivot[i]+v for i,v in enumerate(g.mv(q,g.sub(p[9:12],pivot)))];validate(out);return out


def bind(goal,poses):
    pa,pb=(poses[goal[k]] for k in ('component_a','component_b'))
    validate(pa);validate(pb)
    p=goal['reference_point_global_m'] if goal['kind']!='rigid' else pa[9:12]
    axis=a.unit(goal['axis_global']) if goal['kind']!='rigid' else [0,0,1]
    return {**goal,'anchor_a_local_m':g.mv(rotation(pa),g.sub(p,pa[9:12])),
        'anchor_b_local_m':g.mv(rotation(pb),g.sub(p,pb[9:12])),
        'axis_a_local':g.mv(rotation(pa),axis),'axis_b_local':g.mv(rotation(pb),axis),
        'relative_rotation_initial':g.mm(rotation(pa),g.transpose(rotation(pb)))}


def measure(bound,poses):
    pa,pb=(poses[bound[k]] for k in ('component_a','component_b'));validate(pa);validate(pb)
    rb=rotation(pb);axis=a.unit(bound['axis_b_local'])
    d=g.mv(rb,g.sub(point(pa,bound['anchor_a_local_m']),point(pb,bound['anchor_b_local_m'])))
    axial=a.dot(d,axis);radial=g.norm(g.sub(d,[axial*x for x in axis]))
    actual=a.unit(g.mv(rb,g.mv(g.transpose(rotation(pa)),bound['axis_a_local'])))
    tilt=math.atan2(g.norm(a.cross(actual,axis)),a.dot(actual,axis))
    relative=g.mm(rotation(pa),g.transpose(rb))
    q=g.quat(g.mm(g.transpose(relative),bound['relative_rotation_initial']))
    angle=2*math.atan2(g.norm(q[1:]),abs(q[0]))
    twist=2*math.atan2(a.dot(q[1:],axis),q[0]);twist=(twist+math.pi)%(2*math.pi)-math.pi
    kind=bound['kind']
    passed=(g.norm(d)<=POSITION_TOLERANCE_M and angle<=ANGLE_TOLERANCE_RAD if kind=='rigid' else
            g.norm(d)<=POSITION_TOLERANCE_M and tilt<=ANGLE_TOLERANCE_RAD if kind=='revolute' else
            radial<=POSITION_TOLERANCE_M and tilt<=ANGLE_TOLERANCE_RAD if kind=='cylindrical' else
            radial<=POSITION_TOLERANCE_M and angle<=ANGLE_TOLERANCE_RAD)
    return dict(passed=passed,anchor_gap_m=g.norm(d),axial_displacement_m=axial,radial_offset_m=radial,
        relative_rotation_rad=angle,axis_tilt_rad=tilt,signed_twist_rad=twist)


def trials(goal,poses):
    p=poses[goal['component_a']];kind=goal['kind'];axis=goal.get('axis_global') or [0,0,1]
    perpendicular=a.perpendiculars(axis);out=[]
    def add(label,axis,angular,allowed=False,sign=1):
        amount=sign*(ROTATION_STEP_RAD if angular else TRANSLATION_STEP_M)
        out.append(dict(label=label,allowed=allowed,angular=angular,requested=amount,
            target=target(p,axis,amount,angular,goal.get('reference_point_global_m'))))
    if kind=='revolute':
        for sign in (1,-1):add('allowed_rotation_'+str(sign),axis,True,True,sign)
        for i,v in enumerate(([1,0,0],[0,1,0],[0,0,1])):add('forbidden_translation_'+str(i),v,False)
        for i,v in enumerate(perpendicular):add('forbidden_tilt_'+str(i),v,True)
    elif kind=='prismatic':
        for sign in (1,-1):add('allowed_translation_'+str(sign),axis,False,True,sign)
        for i,v in enumerate(perpendicular):add('forbidden_transverse_'+str(i),v,False)
        for i,v in enumerate(([1,0,0],[0,1,0],[0,0,1])):add('forbidden_rotation_'+str(i),v,True)
    elif kind=='cylindrical':
        for sign in (1,-1):
            add('allowed_translation_'+str(sign),axis,False,True,sign)
            add('allowed_rotation_'+str(sign),axis,True,True,sign)
        for i,v in enumerate(perpendicular):
            add('forbidden_transverse_'+str(i),v,False)
            add('forbidden_tilt_'+str(i),v,True)
    else:
        for angular in (False,True):
            for i,v in enumerate(([1,0,0],[0,1,0],[0,0,1])):add('forbidden_'+('rotation_' if angular else 'translation_')+str(i),v,angular)
    return out


def fixed_pose_checks(before,after,fixed_states,expected_parents,observed_parents):
    if expected_parents is None:
        if observed_parents is not None and (set(observed_parents)!=set(before) or any(v is not None for v in observed_parents.values())):
            raise ValueError('verified_expected_parent_scope_required')
        parents={cid:None for cid in before}
    else:
        if set(expected_parents)!=set(before) or observed_parents!=expected_parents:raise ValueError('trial_parent_scope_changed_or_missing')
        parents=expected_parents
    from .assembly_hierarchy import ancestors
    if any(parent is not None and parent not in parents for parent in parents.values()):
        raise ValueError('trial_parent_outside_inventory')
    for cid in parents:
        seen=set()
        for parent in ancestors(cid,parents):
            if parent in seen:raise ValueError('trial_parent_cycle')
            seen.add(parent)
    checks=[]
    for cid,fixed in fixed_states.items():
        if not fixed:continue
        parent=parents[cid]
        if parent is None:
            q=g.quat(g.mm(g.transpose(rotation(before[cid])),rotation(after[cid])))
            passed=math.dist(before[cid][9:12],after[cid][9:12])<=POSITION_TOLERANCE_M and 2*math.atan2(g.norm(q[1:]),abs(q[0]))<=ANGLE_TOLERANCE_RAD
        else:passed=measure(bind({'component_a':cid,'component_b':parent,'kind':'rigid'},before),after)['passed']
        checks.append({'component_id':cid,'reference_parent_id':parent,'passed':passed})
    return {'passed':all(c['passed'] for c in checks),'checks':checks,'expected_parent_scope_verified':expected_parents is not None}


def audit(evidence,bounds,selected,trial,expected_poses=None,expected_parents=None):
    before,after,restored=(evidence[k] for k in ('before','after','restored'))
    if set(before)!=set(after) or set(before)!=set(restored):raise ValueError('trial_component_scope_changed')
    if set(evidence['fixed_states'])!=set(before) or any(type(v) is not bool for v in evidence['fixed_states'].values()):raise ValueError('trial_fixed_state_scope_invalid')
    for poses in (before,after,restored):
        for p in poses.values():validate(p)
    def same(x,y):
        q=g.quat(g.mm(g.transpose(rotation(x)),rotation(y)))
        return math.dist(x[9:12],y[9:12])<=POSITION_TOLERANCE_M and 2*math.atan2(g.norm(q[1:]),abs(q[0]))<=ANGLE_TOLERANCE_RAD
    fixed_audit=fixed_pose_checks(before,after,evidence['fixed_states'],expected_parents,evidence.get('fixed_reference_parents'))
    fixed=fixed_audit['passed']
    restore=all(same(before[k],restored[k]) for k in before)
    initial=expected_poses is None or set(expected_poses)==set(before) and all(same(expected_poses[k],before[k]) for k in before)
    checks=[measure(b,after) for b in bounds];current=checks[selected]
    travel=current['signed_twist_rad' if trial['angular'] else 'axial_displacement_m']
    native_return=evidence.get('native_trial_return',evidence.get('native_set_transform_return'))
    allowed=(not trial['allowed'] or native_return is True and abs(travel-trial['requested'])<=max(abs(trial['requested'])*.05,ANGLE_TOLERANCE_RAD if trial['angular'] else POSITION_TOLERANCE_M))
    passed=initial and fixed and restore and allowed and all(c['passed'] for c in checks) and evidence.get('original_mates_parameters_unchanged') is True and evidence.get('restoration_status')=='restored'
    return dict(passed=passed,trial=trial['label'],allowed_travel_verified=allowed,
        travel_requirement_applicable=trial['allowed'],
        fixed_poses_unchanged=fixed,fixed_pose_audit=fixed_audit,all_poses_restored=restore,initial_pose_scope_matches=initial,connection_checks=checks,
        actual_travel=travel,requested_travel=trial['requested'],requested_travel_unit='rad' if trial['angular'] else 'm',native_return_is_not_verification=True,
        global_DOF_certified=False,whole_travel_certified=False,native_motion_study_solved=False)


def boundary_limits(survey):
    """Return active, healthy, observed native limit mates sitting at their min/max stop."""
    if not isinstance(survey,dict):return []
    counts={}
    by_instance={}
    for c in survey.get('components',[]):
        inst,cid=c.get('instance'),c.get('component_id')
        if isinstance(inst,str) and isinstance(cid,str):
            counts[inst]=counts.get(inst,0)+1;by_instance[inst]=cid
    by_instance={k:v for k,v in by_instance.items() if counts[k]==1}
    mates={m.get('native_feature_id'):m for m in survey.get('mates',[]) if type(m.get('native_feature_id')) is int}
    out=[]
    for entry in survey.get('nonlinear_constraints',[]):
        kind=entry.get('kind')
        fid=entry.get('native_feature_id')
        if (kind not in {'limit_angle','limit_distance'} or type(fid) is not int
                or entry.get('status')!='observed' or entry.get('parameters_in_input_signature') is not True
                or entry.get('suppressed') is True):
            continue
        mate=mates.get(fid)
        if mate is not None and (mate.get('suppressed') is not False or mate.get('error')!=0 or mate.get('warning') is True):
            continue
        names=entry.get('components')
        if not isinstance(names,list) or len(names)!=2 or len(set(names))!=2 or any(n not in by_instance for n in names):
            continue
        if kind=='limit_angle':
            keys=('minimum_angle_rad','current_angle_rad','maximum_angle_rad')
            tol,min_span,unit=1e-6,1e-3,'rad'
        else:
            keys=('minimum_distance_m','distance_m','maximum_distance_m')
            tol,min_span,unit=1e-7,1e-5,'m'
        vals=[entry.get(k) for k in keys]
        if not all(type(v) in (int,float) and math.isfinite(v) for v in vals):continue
        low,cur,high=vals
        if high-low<=min_span or not low-tol<=cur<=high+tol:continue
        position='lower' if cur-low<=tol else 'upper' if high-cur<=tol else None
        if position is None:continue
        out.append({'native_feature_id':fid,'kind':kind,'components':list(names),
                    'component_ids':[by_instance[names[0]],by_instance[names[1]]],'position':position,
                    'minimum':low,'current':cur,'maximum':high,'unit':unit})
    return sorted(out,key=lambda r:r['native_feature_id'])


def coupled_boundary_limits(limits,before_poses,after_poses):
    """Filter boundary limits whose own two components actually moved in the passing trial."""
    coupled=[]
    for limit in limits:
        cid_a,cid_b=limit['component_ids']
        if not all(c in before_poses and c in after_poses for c in (cid_a,cid_b)):continue
        pa0,pb0,pa1,pb1=before_poses[cid_a],before_poses[cid_b],after_poses[cid_a],after_poses[cid_b]
        validate(pa0);validate(pb0);validate(pa1);validate(pb1)
        rel0=g.mm(rotation(pa0),g.transpose(rotation(pb0)))
        rel1=g.mm(rotation(pa1),g.transpose(rotation(pb1)))
        q=g.quat(g.mm(g.transpose(rel1),rel0))
        d_angle=2*math.atan2(g.norm(q[1:]),abs(q[0]))
        pos0=g.mv(rotation(pb0),g.sub(pa0[9:12],pb0[9:12]))
        pos1=g.mv(rotation(pb1),g.sub(pa1[9:12],pb1[9:12]))
        d_dist=g.norm(g.sub(pos1,pos0))
        moved=(d_angle>1e-5 if limit['kind']=='limit_angle' else d_dist>1e-7)
        if moved:
            coupled.append({**limit,'coupled_relative_rotation_rad':d_angle,'coupled_relative_translation_m':d_dist})
    return coupled


def is_restored_overdefined_error(error):
    if getattr(error,'code',None)!='CONNECTION_CREATE_FAILED' or getattr(error,'restoration_status',None)!='restored':
        return False
    diag=getattr(error,'diagnostics',None)
    details=diag.get('details') if isinstance(diag,dict) else None
    return isinstance(details,dict) and details.get('native_error_name')=='swAddMateError_OverDefinedAssembly'


def audit_boundary_limit_stop(blocked_trial,blocked_evidence,passed_evidence,passed_audit,limits,expected_poses=None):
    """Accept one-sided overdefined refusal only with restored poses and coupled boundary-limit proof."""
    if not (blocked_trial.get('allowed') and passed_audit.get('passed') is True and passed_audit.get('allowed_travel_verified') is True):
        return None
    if blocked_evidence.get('restoration_status')!='restored':return None
    failure_details=(blocked_evidence.get('failure') or {}).get('details') or {}
    if failure_details.get('native_error_name')!='swAddMateError_OverDefinedAssembly':return None
    before,restored=blocked_evidence.get('before'),blocked_evidence.get('restored')
    if not isinstance(before,dict) or not isinstance(restored,dict) or set(before)!=set(restored):return None
    for poses in (before,restored):
        for p in poses.values():validate(p)
    def same(x,y):
        q=g.quat(g.mm(g.transpose(rotation(x)),rotation(y)))
        return math.dist(x[9:12],y[9:12])<=POSITION_TOLERANCE_M and 2*math.atan2(g.norm(q[1:]),abs(q[0]))<=ANGLE_TOLERANCE_RAD
    if not all(same(before[k],restored[k]) for k in before):return None
    if expected_poses is not None and (set(expected_poses)!=set(before) or not all(same(expected_poses[k],before[k]) for k in before)):
        return None
    coupled=coupled_boundary_limits(limits,passed_evidence['before'],passed_evidence['after'])
    if not coupled:return None
    return dict(passed=True,trial=blocked_trial['label'],allowed_travel_verified=False,
        boundary_limit_stop_observed=True,boundary_limit_stop_verified=True,
        bidirectional_allowed_travel_verified=False,travel_requirement_applicable=True,
        travel_verification_mode='one_sided_at_native_limit_stop',blocking_limit_mates=coupled,
        native_error_name='swAddMateError_OverDefinedAssembly',all_poses_restored=True,
        initial_pose_scope_matches=True,restoration_status='restored',
        actual_travel=0.0,requested_travel=blocked_trial['requested'],
        requested_travel_unit='rad' if blocked_trial['angular'] else 'm',
        native_return_is_not_verification=True,global_DOF_certified=False,
        whole_travel_certified=False,native_motion_study_solved=False)
