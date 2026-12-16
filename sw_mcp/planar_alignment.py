"""Bounded planar initialization for explicit zero-mate revolute linkages.
Select material axes before solving. Preserve the input stroke, the internal
poses of every rigid group, and the axial position of each revolute body.
"""
from itertools import product
import copy
import math
from . import initial_translation as init, connection_trials as trial
from . import assembly_constraints as ac
from .conversation import geometry_audit as geo
from .initial_translation import InitialTranslationError as Invalid

ANGLE_LIMIT=math.radians(.01)
MAX_SURFACE_M=2e-5


def _rotate(axis,angle,p):
    c,s=math.cos(angle),math.sin(angle)
    cross=ac.cross(axis,p);along=ac.dot(axis,p)*(1-c)
    return [c*x+s*y+along*z for x,y,z in zip(p,cross,axis)]


def _plain_sleeve(c,axis,goals):
    # A zero-mate leaf sleeve with no angular datum has no intrinsic clocking.
    # Keep its saved orientation before locking it. Never relax the motion audit.
    cid=c['component_id']
    if (c.get('geometry_complete') is not True or c.get('geometry_status')!='resolved_solid'
        or c.get('solid_face_count')!=4 or len(c.get('cylinders',[]))!=2 or len(c.get('planes',[]))!=2
        or c['transform'][:9]!=[1,0,0,0,1,0,0,0,1]):return False
    used=[g for g in goals if cid in (g['component_a'],g['component_b'])]
    if len(used)!=1 or used[0]['kind']!='rigid' or used[0]['component_a']!=cid or used[0].get('axis_hint'):return False
    walls=c['cylinders'];ends=c['planes']
    for f in walls+ends:
        if (f.get('reference_owner_component_id')!=cid or not math.isfinite(f.get('area_m2') or 0) or
            not (f.get('area_m2') or 0)>0 or math.hypot(*ac.cross(axis,ac.unit(f['axis_global'])))>1e-10):return False
    origin=c['transform'][9:12]
    for f in walls:
        if math.hypot(*ac.cross(axis,geo.sub(origin,f['reference_point_global_m'])))>1e-12:return False
    radii=[f.get('cylinder_radius_m') or 0 for f in walls]
    if not min(radii)>0 or not max(radii)>min(radii):return False
    length=abs(ac.dot(axis,geo.sub(*(f['reference_point_global_m'] for f in ends))))
    if not length>1e-10:return False
    area=math.pi*(max(radii)**2-min(radii)**2)
    return (all(math.isclose(f['area_m2'],area,rel_tol=1e-8) for f in ends)
            and all(math.isclose(f['area_m2'],2*math.pi*r*length,rel_tol=1e-8) for f,r in zip(walls,radii)))


def _step(rows,n):
    # Reorthogonalize independent rows. Dependent equations are checked
    # against the final nonlinear residual, not silently dropped.
    basis=[]
    for row,b in rows:
        for _ in range(2):
            for q,y in basis:
                t=sum(i*j for i,j in zip(row,q))
                row=[i-t*j for i,j in zip(row,q)]
                b-=t*y
        norm=math.hypot(*row)
        if norm>1e-10:basis.append(([v/norm for v in row],b/norm))
    if len(basis)!=n:raise Invalid('planar_initialization_underconstrained',unknowns=n,rank=len(basis))
    return [sum(q[i]*y for q,y in basis) for i in range(n)]


def propose(survey,intents,maximum_translation_mm):
    cs,ids,by,fixed=init._inventory(survey,intents,maximum_translation_mm)
    budget=maximum_translation_mm/1000
    group={i:i for i in ids}
    lines=[];axes=[];guides=[]
    for index,g in enumerate(intents):
        a,b,k=g['component_a'],g['component_b'],g['kind']
        if a==b or a not in by or b not in by or k not in ('rigid','prismatic','revolute'):
            raise Invalid('planar_goal_invalid',goal_index=index)
        if k=='rigid' and not g.get('axis_hint'):
            left,right=group[a],group[b]
            group={i:left if j==right else j for i,j in group.items()}
            continue
        choices=init._lines(by[a],by[b],g.get('axis_hint'),budget)
        selection=g.get('candidate_id')
        matched=[x for x in choices if not selection or x['candidate_id']==selection]
        if len(matched)!=1:
            raise Invalid('initial_translation_material_axis_selection_required',goal_index=index,
                instance_a=by[a]['instance'],instance_b=by[b]['instance'],
                choices=[dict(candidate_id=x['candidate_id'],radial_gap_m=x['radial_gap_m'],
                    points_m=[x['point_a'],x['point_b']],radii_m=[x['geometry_'+v].get('cylinder_radius_m') for v in 'ab']) for x in choices])
        line=matched[0]
        lines.append((a,b,line))
        if k=='revolute':axes.append(line['axis_global'])
        else:guides.append((a,b,line,k))
    if not axes or sum(k=='prismatic' for _,_,_,k in guides)!=1:raise Invalid('planar_primary_or_pivots_missing')
    axis=axes[0]
    if any(math.hypot(*ac.cross(axis,y))>1e-10 for y in axes):raise Invalid('planar_nonparallel_pivots')
    base={group[c] for c in fixed}
    if any(group[c] in base and c not in fixed for c in ids):raise Invalid('planar_partial_fixed_group')
    offsets={i:[0.]*3 for i in base}
    for a,b,line,k in guides:
        u=line['axis_global']
        if group[b] not in base or group[a] in offsets or abs(ac.dot(axis,u))>1e-10:
            raise Invalid('planar_guide_requires_distinct_floating_body_and_perpendicular_ground_axis')
        delta=geo.sub(line['point_b'],line['point_a'])
        offsets[group[a]]=[v-w*ac.dot(delta,u) for v,w in zip(delta,u)]
    hinges=[(group[a],group[b],l['point_a'],l['point_b']) for a,b,l in lines if math.hypot(*ac.cross(axis,l['axis_global']))<=1e-10]
    mobile=sorted(set(group.values())-offsets.keys())
    if not 1<=len(mobile)<=32:raise Invalid('planar_moving_group_budget')
    ix={cid:i*3 for i,cid in enumerate(mobile)}
    centers={cid:by[cid]['transform'][9:12] for cid in set(group.values())}
    x=[0.]*(len(ix)*3)
    u,v=ac.perpendiculars(axis)
    def angle(i):return x[ix[i]+2] if i in ix else 0.
    def shift(i):
        if i in offsets:return offsets[i]
        j=ix[i];return [x[j]*s+x[j+1]*t for s,t in zip(u,v)]
    def move(i,p):
        return [r+s+t for r,s,t in zip(centers[i],shift(i),_rotate(axis,angle(i),geo.sub(p,centers[i])))]
    for step in range(8):
        rows=[]
        for a,b,pa,pb in hinges:
            gap=geo.sub(move(b,pb),move(a,pa))
            for direction in (u,v):
                jac=[0.]*len(x)
                for i,p,sign in [(a,pa,1),(b,pb,-1)]:
                    if i not in ix:continue
                    j=ix[i]
                    arm=_rotate(axis,angle(i),geo.sub(p,centers[i]))
                    for d,w in enumerate((u,v,ac.cross(axis,arm))):jac[j+d]+=sign*ac.dot(w,direction)
                rows.append((jac,ac.dot(direction,gap)))
        delta=_step(rows,len(x))
        x=[a+b for a,b in zip(x,delta)]
        if max(map(abs,x))>1:raise Invalid('planar_step_diverged')
        if max(map(abs,delta))<1e-13:break
    residual=max(math.hypot(*ac.cross(geo.sub(move(group[a],l['point_a']),move(group[b],l['point_b'])),l['axis_global'])) for a,b,l in lines)
    if not math.isfinite(residual) or residual>1e-11:raise Invalid('planar_closure_residual',residual_m=residual)
    virtual=copy.deepcopy(survey);entries=[]
    for c in virtual['components']:
        cid=c['component_id'];i=group[cid];before=c['transform'][:]
        phi=angle(i)
        if abs(phi)>ANGLE_LIMIT:raise Invalid('planar_angle_budget_exceeded',instance=c['instance'],angle_rad=phi)
        after=trial.target(before,axis,phi,True,centers[i]) if phi else before[:]
        after[9:12]=[a+b for a,b in zip(after[9:12],shift(i))]
        preserve_spin=bool(phi) and _plain_sleeve(c,axis,intents)
        if preserve_spin:
            after[:9]=before[:9]
            phi=0.
        trial.validate(after)
        vec=geo.sub(after[9:12],before[9:12])
        distance=math.hypot(*vec)
        if distance>budget+1e-15:raise Invalid('initial_translation_budget_exceeded',instance=c['instance'],maximum_translation_m=distance,budget_m=budget)
        c['transform']=after
        box=c.get('box')
        if not box or len(box)!=6 or not all(math.isfinite(a) for a in box) or any(a>b for a,b in zip(box,box[3:])):
            raise Invalid('planar_missing_box',instance=c['instance'])
        corners=list(product(*zip(box,box[3:])))
        def placed(p):
            return [v+d for v,d in zip(p,vec)] if preserve_spin else move(i,p)
        moved=[placed(p) for p in corners]
        bound=max(math.dist(a,b) for a,b in zip(corners,moved))
        if bound>MAX_SURFACE_M:raise Invalid('planar_material_budget_exceeded',instance=c['instance'],bound_m=bound)
        c['box']=[op(d) for op in (min,max) for d in zip(*moved)]
        seen=set()
        for shape in c.get('cylinders',[])+c.get('planes',[])+c.get('completion_planes',[]):
            if id(shape) in seen:continue
            seen.add(id(shape))
            shape['reference_point_global_m']=placed(shape['reference_point_global_m'])
            shape['axis_global']=_rotate(axis,phi,shape['axis_global'])
        entries.append(dict(component_id=cid,instance=c['instance'],before=before,after=after[:],
            fixed=c['fixed_component'],delta_m=vec,angle_rad=phi,material_bound_m=bound,box_before_m=box,
            plain_sleeve_saved_orientation=preserve_spin))
    peak=max(math.hypot(*e['delta_m']) for e in entries)
    turn=max(abs(e['angle_rad']) for e in entries)
    return virtual,dict(schema_version=2,mode='bounded_planar',entries=entries,maximum_translation_m=peak,
        moved_components=sum(bool(e['angle_rad'] or any(e['delta_m'])) for e in entries),
        translation_budget_m=budget,maximum_rotation_rad=turn,rotation_budget_rad=ANGLE_LIMIT,rotation_axis=axis,
        preserved_sleeve_orientations=[e['instance'] for e in entries if e['plain_sleeve_saved_orientation']],
        material_budget_m=MAX_SURFACE_M,maximum_material_bound_m=max(e['material_bound_m'] for e in entries),
        equation_residual_m=residual,requires_alignment_confirmation=bool(peak or turn),native_pose_verified=False,
        coaxial_tolerance_relaxed=False,source_files_written=False,
        selected_axes=[dict(component_a=a,component_b=b,candidate_id=l['candidate_id'],gap_m=l['radial_gap_m']) for a,b,l in lines])
