"""Detect a grounded slide, two links, two rockers and two guided jaws.

Read-only topology hints never authorize mate edits. A missing reference
cannot be replaced by a cached circle, even if the centers coincide.
"""
import csv
import json
import math
import uuid
from collections import defaultdict

from . import geometry_audit as g, core
from ..connection_trials import point


def circle(entity):
    geom = entity.get('geometry') or {}
    if (geom.get('kind') != 'circular_edge' or geom.get('full_circle') is not True
            or geom.get('native_reference_roundtrip_verified') is not True
            or geom.get('component_id') != entity.get('component_id')):
        return None
    center = geom['reference_point_global_m']
    radius = geom['circle_radius_m']
    if (not math.isfinite(radius) or radius <= 0 or
            any(len(v) != 3 or not all(math.isfinite(x) for x in v)
                for v in (center, geom['axis_global']))):
        return None
    return center, g.unit(geom['axis_global']), radius


def root_review(mate, fixed):
    if mate['type'] != 0 or len(mate['entities']) != 2:
        return None
    for root, other in (mate['entities'], mate['entities'][::-1]):
        hint = root.get('unresolved_root_edge_hint') or {}
        if (root.get('reference_owner_scope') != 'assembly_root' or root.get('reference_kind') != 'null'
                or root.get('reference_type_name') != 'swSelEDGES' or other.get('component_id') != fixed
                or hint.get('source') != 'IMateEntity2.EntityParams' or hint.get('identity_proven') is not False
                or hint.get('usable_for_writes') is not False):
            continue
        point, axis, radius = circle(other)
        if (math.dist(hint['point_m'], point) <= 1e-7 and abs(g.dot(g.unit(hint['axis']),axis)) >= 1-1e-7
                and abs(hint['radius_m']-radius) <= 1e-7 and radius > 0):
            return dict(mate=mate['name'], native_feature_id=mate['native_feature_id'],
                        observed_fixed_part=other['instance'], radius_mm=1000*radius,
                        scope='fixed_to_root_cached_circle_only', reference_identity_verified=False,
                        mate_writes_allowed=False, automatic_reference_substitution=False)


def recommend(inspection):
    try:
        return _detect(inspection)
    except (ValueError, TypeError, KeyError, IndexError, ArithmeticError, AttributeError):
        return None


def _detect(inspection):
    if inspection.get('in_place_mates'):
        return None
    parts = {c['component_id']:c for c in inspection['components']}
    if (not 10 <= len(parts) <= 128 or len(parts)!=len(inspection['components'])
            or len({c['instance'] for c in parts.values()})!=len(parts)
            or any(c['subassembly'] or c['suppressed'] or c['speedpak'] or not c['loaded']
                   or type(c['fixed_component']) is not bool for c in parts.values())):
        return None
    ground, = [k for k,c in parts.items() if c['fixed_component']]
    pins = defaultdict(dict)
    axes = []
    warnings = []
    for m in inspection['mates']:
        if m.get('suppressed') is not False or m.get('warning') is not False or m.get('error') != 0:
            return None
        a,b = m['entities']
        u,v = a['component_id'],b['component_id']
        if u not in parts or v not in parts or any(e.get('reference_kind')=='null' for e in (a,b)):
            warning = root_review(m,ground)
            if not warning:
                return None
            warnings.append(warning)
            continue
        if m['type'] not in (0,1):
            continue
        left,right = circle(a),circle(b)
        if not left or not right:
            continue
        p,n,_ = left
        q,t,_ = right
        if abs(g.dot(n,t))<1-1e-6 or g.norm(g.cross(g.sub(p,q),n))>1e-6:
            return None
        if m['type']==1:
            if ground in (u,v) and (m.get('rotation_lock_observation') or {}).get('locked') is False:
                axes.append((u if v==ground else v, p,n))
        elif math.dist(p,q)<=1e-6:
            if v in pins[u]:
                return None
            pins[u][v]=pins[v][u]=(p,n)
    # A slide transmits to a crosshead through a coaxial circular shoulder.
    # Follow both planar pin chains. A support link must close each loop.
    solutions=[]
    for driver,center,axis in axes:
        for carriage,(shoulder,normal) in pins[driver].items():
            if (carriage==ground or abs(g.dot(axis,normal))<1-1e-6
                    or g.norm(g.cross(g.sub(center,shoulder),axis))>1e-6):
                continue
            links=set(pins[carriage])-{driver}
            if len(links)!=2:
                continue
            branches=[]
            for link in sorted(links):
                rocker,=set(pins[link])-{carriage}
                jaw,=set(pins[rocker])-{ground,link}
                if ground not in pins[rocker]:
                    return None
                supports=set(pins[jaw])-{rocker}
                if not supports:
                    return None
                chain=[(carriage,link),(link,rocker),(rocker,ground),(rocker,jaw)]
                for s in sorted(supports):
                    if ground not in pins[s]:
                        grounded=[(pt,n) for name,pt,n in axes if name==s]
                        if not grounded:
                            return None
                        pt,n=grounded[0]
                        if any(abs(g.dot(n,u))<1-1e-6 or g.norm(g.cross(g.sub(pt,x),n))>1e-6
                               for x,u in grounded[1:]):
                            return None
                        pins[s][ground]=(pt,n)
                    chain.extend([(jaw,s),(s,ground)])
                hinge=pins[carriage][link][1]
                if abs(g.dot(hinge,axis))>1e-5 or any(abs(g.dot(pins[a][b][1],hinge))<1-1e-6 for a,b in chain):
                    return None
                branches.append(dict(link=link,rocker=rocker,jaw=jaw,supports=sorted(supports),
                                     pivots=[[a,b,pins[a][b][0]] for a,b in chain]))
            ids=[driver,ground,carriage]+[k for r in branches for k in [r['link'],r['rocker'],r['jaw'],*r['supports']]]
            if len(set(ids))!=len(ids):
                return None
            transverse=g.unit(g.sub(branches[0]['pivots'][0][2],branches[1]['pivots'][0][2]))
            if abs(g.dot(axis,transverse))>1e-5:
                return None
            for r,sign in zip(branches,(1,-1)):
                if any(sign*g.dot(g.sub(r['pivots'][i][2],center),transverse)<.001 for i in (0,3)):
                    return None
            solutions.append(dict(driver=driver,ground=ground,carriage=carriage,axis=axis,center=center,
                                  transverse=transverse,branches=branches,unverified_root_references=warnings,
                                  instances={k:parts[k]['instance'] for k in ids}))
    if len(solutions)!=1:
        return None
    spec=solutions[0]
    # Instantaneous link-length equation. Use the two independent rockers
    # to agree on the input sign, then verify actual tips in Motion.
    gains=[]
    for sign,r in zip((1,-1),spec['branches']):
        q,p,o,j=[x[2] for x in r['pivots'][:4]]
        normal=pins[r['link']][r['rocker']][1]
        link=g.unit(g.sub(p,q))
        denominator=g.dot(link,g.cross(normal,g.sub(p,o)))
        if abs(denominator)<1e-5:
            return None
        gains.append(-sign*g.dot(spec['axis'],link)*g.dot(spec['transverse'],g.cross(normal,g.sub(j,o)))/denominator)
    if min(abs(x) for x in gains)<.1 or gains[0]*gains[1]<=0:
        return None
    spec['closing_direction']=[x*(1 if gains[0]>0 else -1) for x in spec['axis']]
    return spec


def offer(inspection):
    spec=recommend(inspection)
    if not spec:
        return None
    from .task_engine import short_name
    names=spec['instances']
    hints=dict(moving_component_hint=short_name(names[spec['driver']]),
               reference_component_hint=short_name(names[spec['ground']]))
    return dict(scope='opposed_pin_linkage_hint_only',**hints,
                prepare_arguments=dict(task_kind='motion',motion='linear',speed=.25,duration_s=4,output_fps=10,**hints),
                plan_arguments=dict(candidate_id='opposed-jaws'),
                instruction='结束体检并确认已收尾后，补入同一 assembly_path 另建任务。核对原生轴线与闭合方向；不一致时停止。规划时补入新 task_id，说明试算范围并在确认后执行。',
                crosshead=short_name(names[spec['carriage']]),
                outputs=[short_name(names[r['jaw']]) for r in spec['branches']],
                closing_direction_hint=spec['closing_direction'],unverified_root_references=spec['unverified_root_references'],
                mate_writes_allowed_by_hint=False,requires_motion_test=True,global_dof_verified=False)


def require(ok,reason):
    if not ok:
        raise core.StopBatch('CONNECTION_EVIDENCE_FAILED','双爪开合核验未通过。',{'reason':reason})


def bind(session,candidate,spec):
    require(candidate['drive']['component_id']==spec['driver'] and
            candidate['reference']['component_id']==spec['ground'],'jaw_candidate_mismatch')
    initial={c['instance']:c['transform'] for c in session.motion_inspection['components']}
    names=spec['instances']
    ids=[r['jaw'] for r in spec['branches']]
    vertices=session.call('_aperture_vertices',model_id=session.model,components_json=json.dumps(ids))
    outputs=vertices['outputs']
    require(len(outputs)==2 and set(ids)=={r['component_id'] for r in outputs},'jaw_vertex_inventory')
    tips={}
    for row in outputs:
        cid=row['component_id']
        name=names[cid]
        require(name==row['instance'],'jaw_vertex_instance')
        sign=1 if cid==ids[0] else -1
        center=spec['center']
        axis=spec['axis']
        hinge=spec['branches'][ids.index(cid)]['pivots'][3][2]
        outward=1 if g.dot(g.sub(hinge,center),axis)>0 else -1
        values=[]
        for local in row['local_points_m']:
            delta=g.sub(point(initial[name],local),center)
            values.append((outward*g.dot(axis,delta),sign*g.dot(spec['transverse'],delta),local))
        lo,hi=min(v[0] for v in values),max(v[0] for v in values)
        require(hi-lo>.001,'jaw_span_unavailable')
        depth,_,local=min((d,-x,p) for x,d,p in values if x>=hi-.25*(hi-lo))
        require(depth>0,'jaw_tip_crosses_center')
        tips[name]=local
    return dict(scope='two_opposed_material_points_projected_gap',opposed=True,topology=spec,
                tip_local_points_m=tips,driver_name=names[spec['driver']],reference_name=names[spec['ground']],
                linked_drive_instance=names[spec['carriage']],stationary_instance_names=[names[spec['ground']]],
                stroke_mm=.5,minimum_gap_reduction_mm=.1,duration_s=4,output_fps=10,
                mate_changes=[],gap_is_minimum_clearance=False)


def measure(frame,initial,card):
    spec=card['topology']
    names=spec['instances']
    # Transport a common point on each pin in the two local frames. This
    # detects a separating link even when the measured tips still converge.
    def carried(cid,p):
        name=names[cid]
        start=initial[name]
        local=g.mv([start[i:i+3] for i in (0,3,6)],g.sub(p,start[9:12]))
        return point(frame[name],local)
    radii={}
    for side,branch in zip((1,-1),spec['branches']):
        for a,b,p in branch['pivots']:
            require(math.dist(carried(a,p),carried(b,p))<=.00005,'pin_center_separation')
        name=names[branch['jaw']]
        tip=point(frame[name],card['tip_local_points_m'][name])
        d=side*1000*g.dot(g.sub(tip,spec['center']),spec['transverse'])
        require(d>0,'jaw_point_crossed_center')
        radii[name]=d
    return [sum(radii.values())],radii


def run(session,proposal,drive,reference):
    from . import aperture
    card=proposal['aperture_validation']
    spec=card['topology']
    require(spec==recommend(session.motion_inspection),'linkage_changed')
    binding=proposal['direction_binding']
    run_id=uuid.uuid4().hex
    session.state('solving','正在核对双爪 41 帧开合、各铰点和新增干涉。')
    native=session.call('_run_aperture_cycle',model_id=session.model,driver_id=drive['component_id'],
        reference_id=reference['component_id'],entity_id=drive['entity_id'],reverse=binding['native_reverse_direction'],
        stroke_mm=card['stroke_mm'],frame_step=1,candidate=True,run_id=run_id,job_id=run_id,discard_checkpoint=None)
    try:
        require(native['run_id']==run_id,'wrong_native_run')
        rows,base=aperture.samples(session,native,card,spec['closing_direction'],card['stroke_mm'],1)
        first=next((r for r in rows if r['interferences_mm3']),None)
        gaps=[row['gaps_mm'][0] for row in rows]
        closed=gaps[0]-gaps[20]>=card['minimum_gap_reduction_mm'] and abs(gaps[0]-gaps[-1])<=.01
        passed=closed and not first
        table=session.folder/'双爪开合测量.csv'
        with table.open('w',encoding='utf-8-sig',newline='') as out:
            w=csv.writer(out)
            w.writerow(['frame','time_s','input_mm','projected_gap_mm',*rows[0]['tip_radii_mm']])
            for r in rows:
                w.writerow([r['frame'],r['time_s'],r['input_mm'],*r['gaps_mm'],*r['tip_radii_mm'].values()])
        result=dict(scope=card['scope'],run_id=run_id,frames=len(rows),study=native['Study'],
            declared_scope_passed=passed,initial_opening_mm=gaps[0],minimum_opening_mm=min(gaps),return_opening_mm=gaps[-1],
            opposed_output_review=dict(kinematics_passed=closed,outputs=list(card['tip_local_points_m']),
                inward_mm={k:d-rows[20]['tip_radii_mm'][k] for k,d in rows[0]['tip_radii_mm'].items()}),
            measurement_table=dict(path=str(table),sha256=core.digest(table)),direction_verified_about_selected_native_axis=True,
            unverified_root_references=spec['unverified_root_references'],mate_changes=[],input_stroke_mm=rows[20]['input_mm'],
            inherited_interferences_mm3=base,first_sample_with_interference=first,sampled_interference_increase_passed=not first,
            interference_increment_threshold_mm3=.01,interference_free_certified=False,
            gap_is_minimum_clearance=False,contact_force_verified=False,design_full_travel_certified=False)
        core.write(session.folder/'双爪逐帧验证.json',dict(rows=rows,baseline_mm3=base))
    except Exception:
        session.call('_finish_aperture_cycle',model_id=session.model,study=native['Study'],keep=False)
        raise
    receipt=session.call('_finish_aperture_cycle',model_id=session.model,study=native['Study'],keep=passed)
    require(receipt['saved'] is passed,'jaw_save_state_unverified')
    result['native_study_saved']=passed
    if passed:
        result['saved_assembly_sha256']=receipt['sha256']
    else:
        result['failure_reason']='new_or_increased_interference' if first else 'opening_or_return_target_not_met'
    return result
