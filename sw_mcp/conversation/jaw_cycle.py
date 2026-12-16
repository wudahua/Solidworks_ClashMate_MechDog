"""Finite opening and return of one or two opposed pairs of toothed plates."""
import csv
import json
import math
import uuid
from pathlib import Path

from . import aperture as ap, core, geometry_audit as g, jaw_mounts as mounts, working_stroke as ws
from .. import connection_trials as tr

req = ap.require
EPS_M = 1e-7
MIN_OPENING_CHANGE_MM = .1
SYNC_MM = .05


def crest(vertices, pose, inward, forward):
    """Local support plane, regular longitudinal stations, same material points every frame."""
    req(len(vertices) >= 3 and all(len(p)==3 and all(math.isfinite(x) for x in p) for p in vertices),
        'jaw_vertices_invalid')
    axes = tr.rotation(pose)
    def aligned(direction):
        projections = [g.dot(axis,direction) for axis in axes]
        index = max(range(3),key=lambda k:abs(projections[k]))
        req(abs(projections[index])>.98,'jaw_local_axis_ambiguous')
        return index, math.copysign(1., projections[index])
    face, sign = aligned(inward)
    along, sense = aligned(forward)
    req(face!=along,'jaw_axes_not_distinct')
    plane = max(sign*p[face] for p in vertices)
    tips = sorted([p for p in vertices if plane-sign*p[face]<=EPS_M],key=lambda p:sense*p[along])
    stations = []
    for p in tips:
        if not stations or abs(p[along]-stations[-1][0][along])>EPS_M:
            stations.append([])
        stations[-1].append(p)
    req(len(stations)>=3,'jaw_no_repeated_crests')
    pitch = abs(stations[-1][0][along]-stations[0][0][along])/(len(stations)-1)
    req(pitch>mounts.MATCH_M and all(abs(abs(a[0][along]-b[0][along])-pitch)<=EPS_M
        for a,b in zip(stations,stations[1:])),'jaw_irregular_crests')
    return dict(points=tips,front=stations[-1],stations=len(stations),pitch_m=pitch)


def geometry(v, old, survey, vertices=None):
    q = old['proposal']
    groups = [dict(name=a['name'],members=a['instances']) for a in q['rigid_groups']]
    outputs = q['driven_loop_review']['output_components']
    _, reports = mounts.review(survey,groups,[c['instance'] for c in q['fixed_state_changes']],outputs,
                               [goal for goal in q['goals'] if goal['kind']!='rigid'])
    req(len(reports) in (2,4) and all(r['status']=='confirmed_geometry' for r in reports),
        'jaw_unique_mounting_rows_required',dict(attachment_review=reports))
    inventory = {c['component_id']:c for c in survey['components']}
    identity = v['native_import_identity']['components']
    mapped = {c['original_component_id']:c['component_id'] for c in identity}
    names = {c['component_id']:c['instance'] for c in identity}
    req(set(inventory)==set(mapped) and set(names)==set(v['poses']),'jaw_inventory_mismatch')
    rigid = {frozenset((b['component_a'],b['component_b'])) for b in v['bounds'] if b['kind']=='rigid'}
    drive = g.unit(v['review']['axis_global'])
    origin = mounts.center(inventory[q['driven_loop_review']['primary']['component_a']])
    normal = reports[0]['axis']
    req(origin is not None and abs(g.dot(normal,drive))<1e-5,'jaw_missing_slide_frame')
    transverse = g.unit(g.cross(drive,normal))
    rows = []
    for r in reports:
        cid, output = mapped[r['attachment_id']], mapped[r['output_id']]
        req(frozenset((cid,output)) in rigid and output in v['review']['output_components'],
            'jaw_attachment_rigid_binding_missing')
        c = mounts.center(inventory[r['attachment_id']])
        req(abs(g.dot(r['axis'],normal))>1-1e-8,'jaw_mounting_axes_diverge')
        rows.append(dict(cid=cid,instance=names[cid],output=output,depth=g.dot(c,normal),
                         height=g.dot(c,transverse),length=g.dot(g.sub(c,origin),drive)))
    if vertices is None:
        return [r['cid'] for r in rows]
    points = {a['component_id']:a for a in vertices}
    req(len(points)==len(vertices)==len(rows) and points.keys()=={r['cid'] for r in rows},'jaw_vertex_scope')
    sense = math.copysign(1.,rows[0]['length'])
    req(all(sense*r['length']>mounts.MATCH_M for r in rows),'jaw_front_ambiguous')
    forward = [sense*u for u in drive]
    pairs = []
    while rows:
        a = rows.pop()
        matches = [b for b in rows if abs(b['depth']-a['depth'])<=mounts.MATCH_M]
        req(len(matches)==1 and matches[0]['output']!=a['output'],'jaw_depth_pair_ambiguous')
        rows.remove(matches[0])
        high,low = sorted((a,matches[0]),key=lambda k:-k['height'])
        req(high['height']-low['height']>mounts.MATCH_M and
            (not pairs or pairs[0][0]['output']==high['output']),'jaw_output_order_conflict')
        for item,sign in ((high,-1),(low,1)):
            cid = item['cid']
            req(points[cid]['instance']==item['instance'],'jaw_vertex_identity_changed')
            pose = v['poses'][cid]
            item.update(crest(points[cid]['local_points_m'],pose,[sign*x for x in transverse],forward))
            item['front_m'] = g.dot(tr.point(pose,item['front'][0]),forward)
        req(high['stations']==low['stations'] and abs(high['pitch_m']-low['pitch_m'])<=EPS_M and
            abs(high['front_m']-low['front_m'])<.5*high['pitch_m'],'jaw_opposed_crests_mismatch')
        pairs.append([high,low])
    return dict(pairs=pairs,opening_axis=transverse,front_axis=forward)


def bind(s, summary, old):
    v = ws.load(s,summary)
    req(v['duration_s']==4 and v['output_fps']==10 and .01<=abs(v['requested_input_m'])*500<=10,'jaw_cycle_grid_or_travel')
    req(all(not m.get('suppressed') and not m.get('error') and not m.get('warning')
            for m in s.initial_inspection['mates']),'jaw_unhealthy_mates')
    survey = core.read(core.no_links(Path(old['directory'])/'session/通用配合原生调查.json'))
    ids = geometry(v,old,survey)
    vertices = s.call('_aperture_vertices',model_id=s.model,components_json=json.dumps(ids))['outputs']
    core.write(s.folder/'齿板顶点.json',vertices)
    data = geometry(v,old,survey,vertices)
    initial = measure(v['poses'],data)
    req(all(row['minimum_projected_mm']>0 for row in initial),'jaw_initial_projection_overlap')
    path = s.folder/'齿尖绑定.json'
    core.write(path,data)
    return dict(jaw_cycle=True,scope='sampled_opposed_material_crests',teeth_path=str(path),sha256=core.digest(path),
                stroke_mm=abs(v['requested_input_m'])*500,initial_rows=initial,
                pairs=[[r['instance'] for r in pair] for pair in data['pairs']],duration_s=4,output_fps=10,
                opening_axis=data['opening_axis'],front_axis=data['front_axis'],minimum_opening_change_mm=MIN_OPENING_CHANGE_MM,
                synchronization_tolerance_mm=SYNC_MM,interference_increment_mm3=.01)


def measure(poses,data):
    def edge(item,key,extreme):
        return extreme(g.dot(tr.point(poses[item['cid']],p),data['opening_axis'])*1000 for p in item[key])
    rows = []
    for high,low in data['pairs']:
        upper,lower = edge(high,'front',min),edge(low,'front',max)
        gap = edge(high,'points',min)-edge(low,'points',max)
        rows.append(dict(upper_mm=upper,lower_mm=lower,front_gap_mm=upper-lower,minimum_projected_mm=gap))
    return rows


def same_stroke(observed,requested):
    # .NET JSON can return fewer significant digits. This applies only to command echoes.
    return (type(observed) in (int,float) and math.isfinite(observed)
            and math.isclose(observed,requested,rel_tol=1e-14,abs_tol=0.))


def audit(s,native,v,teeth,dx,step):
    path,clashes=ap.cycle_artifacts(s,native)
    grid=ap.read_cycle_poses(path);hits=core.read(clashes)
    req(native['initial_restored'] is True and native.get('restoration_status')=='restored','jaw_trial_not_restored')
    req(same_stroke(native['stroke_mm'],dx),'jaw_stroke_echo_mismatch',
        dict(requested_mm=dx,observed_mm=native['stroke_mm']))
    req(native['frame_count']==len(grid)==len(range(0,41,step)),'trial_incomplete',
        dict(expected_frames=len(range(0,41,step)),reported_frames=native['frame_count'],observed_frames=len(grid)))
    req(hits['threshold_mm3']==.01 and [x['frame'] for x in hits['rows']]==sorted(grid)==list(range(0,41,step)),'missing_grid')
    ids={r['instance']:r['component_id'] for r in v['native_import_identity']['components']}
    req(len(ids)==len(v['poses']) and set(ids.values())==set(v['poses']),'wrong_scope')
    results=[];initial=v['poses'];primary=v['review']['primary_goal_index']
    for i,h in zip(sorted(grid),hits['rows']):
        req(grid[i].keys()==ids.keys(),'missing_frame_components')
        frame={ids[n]:p for n,p in grid[i].items()}
        for pose in frame.values():
            tr.validate(pose)
        req(isinstance(h['new_or_increased'],dict) and isinstance(hits['baseline_mm3'],dict)
            and all(type(x) in (int,float) and math.isfinite(x) and x>=0
                    for x in [*h['new_or_increased'].values(),*hits['baseline_mm3'].values()]),'invalid_interference_evidence')
        checks=[tr.measure(b,frame) for b in v['bounds']]
        actual=1000*checks[primary]['axial_displacement_m']
        expected=math.copysign(dx,v['requested_input_m'])*.5*(1-math.cos(math.pi*i/20))
        req(abs(actual-expected)<.0001,'wrong_input',dict(frame=i,actual=actual,expected=expected))
        req(all(c['passed'] for c in checks),'joint_drift',dict(frame=i,failed=[j for j,c in enumerate(checks) if not c['passed']]))
        mt=ma=0.
        for cid,p in frame.items():
            old=initial[cid]
            q=g.quat(g.mm(g.transpose(tr.rotation(old)),tr.rotation(p)))
            angle=2*math.atan2(g.norm(q[1:]),abs(q[0]));move=math.dist(old[9:12],p[9:12])
            ma=max(ma,angle);mt=max(mt,move)
            if i in (0,40) or cid in v['review']['grounded_components']:
                req(angle<=tr.ANGLE_TOLERANCE_RAD and move<=tr.POSITION_TOLERANCE_M,'return_or_ground_motion',dict(frame=i,cid=cid,angle=angle,move=move))

        results.append(dict(frame=i,input_mm=actual,outputs=measure(frame,teeth),max_angle_deg=math.degrees(ma),max_translation_mm=mt*1000,checks=len(checks),hits=h['new_or_increased']))
    proof = dict(native=native,rows=results,baseline=hits['baseline_mm3'],first=first_failure(results))
    core.write(s.folder/('试算-'+native['run_id']+'.json'),proof)
    return proof


def first_failure(results):
    # Expected directions per material point, also valid if the opening axis changes sign.
    signs = dict(upper_mm=1,lower_mm=-1,front_gap_mm=1,minimum_projected_mm=1)
    previous = None
    for row in results:
        def failure(reason):
            return dict(reason=reason,frame=row['frame'],input_mm=row['input_mm'],hits=row['hits'])
        if row['hits']:
            return failure('new_or_increased_interference')
        if row['max_translation_mm']>1000*ws.MAX_COMPONENT_TRAVEL_M or row['max_angle_deg']>math.degrees(ws.MAX_COMPONENT_ROTATION_RAD):
            return failure('component_envelope_exceeded')
        changes = []
        for i,output in enumerate(row['outputs']):
            if output['minimum_projected_mm']<=0:
                return failure('projected_crests_overlap')
            start = results[0]['outputs'][i]
            changes.append(output['front_gap_mm']-start['front_gap_mm'])
            if previous is not None:
                direction = 1 if row['frame']<=20 else -1
                if any((output[key]-previous[i][key])*direction*sign<=0 for key,sign in signs.items()):
                    return failure('non_monotonic_or_stationary_output')
            if row['frame']==20 and changes[-1]<MIN_OPENING_CHANGE_MM:
                return failure('insufficient_opening')
            if row['frame']==40 and any(abs(start[key]-output[key])>.001 for key in signs):
                return failure('crest_return_failed')
        if max(changes)-min(changes)>SYNC_MM:
            return failure('opening_changes_out_of_sync')
        previous = row['outputs']
    return None


def search(limit, trial):
    """Probe the authorized interval. Narrow only a known, restored interference or pose boundary."""
    best = 0.
    for stroke in sorted({max(.01,limit*.1),max(.01,limit*.5),limit}):
        reason = trial(stroke,False)['first']
        if not reason:
            best = stroke
        elif reason['reason']=='insufficient_opening':
            continue
        elif reason['reason'] in ('new_or_increased_interference','component_envelope_exceeded','projected_crests_overlap'):
            for _ in range(2):
                mid = (best+stroke)*.5
                if mid-best<.01:
                    break
                failed = trial(mid,False)['first']
                if failed:
                    if failed['reason'] not in ('new_or_increased_interference','component_envelope_exceeded','projected_crests_overlap'):
                        return None
                    stroke = mid
                else:
                    best = mid
            break
        else:
            return None
    return trial(best,True) if best else None


def table(s,proof):
    path = s.folder/('jaw-'+proof['native']['run_id']+'.csv')
    with path.open('x',encoding='utf-8-sig',newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['frame','time_s','input_mm','pair','upper_mm','lower_mm','front_gap_mm','minimum_projected_mm','joint_checks','increased_pairs'])
        for row in proof['rows']:
            for i,out in enumerate(row['outputs'],1):
                writer.writerow([row['frame'],row['frame']/10,row['input_mm'],i,out['upper_mm'],out['lower_mm'],
                                 out['front_gap_mm'],out['minimum_projected_mm'],row['checks'],len(row['hits'])])
    return dict(path=str(path),sha256=core.digest(path))


def run(s,proposal,drive,ref):
    card = proposal['aperture_validation']
    v = ws.load(s,proposal['working_stroke_validation'])
    path = core.no_links(card['teeth_path'])
    req(path.parent==core.no_links(s.folder) and core.digest(path)==card['sha256'],'jaw_binding_changed')
    req(card['stroke_mm']==abs(v['requested_input_m'])*500,'jaw_stroke_changed')
    teeth = core.read(path)
    trials = []

    def trial(dx,keep):
        rid = uuid.uuid4().hex
        step = 1 if keep else 5
        s.state('solving',f'滑座往返及干涉检查 {dx:.5g} mm，{40//step+1} 帧')
        native = s.call('_run_aperture_cycle',model_id=s.model,driver_id=drive['component_id'],reference_id=ref['component_id'],
                        entity_id=drive['entity_id'],reverse=proposal['direction_binding']['native_reverse_direction'],
                        stroke_mm=dx,frame_step=step,candidate=keep,run_id=rid,job_id=rid,discard_checkpoint=None)
        req(native['run_id']==rid,'jaw_run_id_changed')
        try:
            proof = audit(s,native,v,teeth,dx,step)
            trials.append(dict(stroke_mm=dx,run=rid,frames=len(proof['rows']),first=proof['first'],passed=proof['first'] is None,
                               peak=proof['rows'][len(proof['rows'])//2]))
            core.write(s.folder/'齿板分段记录.json',trials)
            if keep:
                proof['table'] = table(s,proof)
        except Exception:
            if keep:
                s.call('_finish_aperture_cycle',model_id=s.model,study=native['Study'],keep=False)
            raise
        return proof

    proof = search(card['stroke_mm'],trial)
    result = dict(declared_scope_passed=False,native_study_saved=False,trials=trials,scope=card['scope'],
                  requested_limit_mm=card['stroke_mm'],requested_limit_reached=False,
                  interference_free_certified=False,contact_force_verified=False,design_full_travel_certified=False)
    if proof is None:
        failure=trials[-1]['first']
        return dict(result,failure_reason=failure['reason'],first_failure=failure)
    native = proof['native']
    passed = proof['first'] is None
    receipt = s.call('_finish_aperture_cycle',model_id=s.model,study=native['Study'],keep=passed)
    req(receipt['saved'] is passed,'jaw_save_receipt_mismatch')
    def openings(frame):
        return [r['front_gap_mm'] for r in proof['rows'][frame]['outputs']]
    return dict(result,declared_scope_passed=passed,study=native['Study'],native_study_saved=passed,
                initial_openings_mm=openings(0),achieved_openings_mm=openings(20),return_openings_mm=openings(40),
                maximum_scope_verified=False,checks_per_frame=len(v['bounds']),
                stroke_mm=native['stroke_mm'],requested_limit_reached=passed and same_stroke(native['stroke_mm'],card['stroke_mm']),
                frames=41,run_id=native['run_id'],saved_assembly_sha256=receipt.get('sha256'),
                baseline_interference_pairs=len(proof['baseline']),first_failure=proof['first'],
                measurement_table=proof['table'],pairs=card['pairs'],opening_samples=[proof['rows'][i] for i in (0,20,40)])
