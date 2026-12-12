"""Two measured revolute drives with rigid followers, one mirrored command."""
import csv
import json
import math
import time
import uuid

from . import core, geometry_audit as g, task_execution
from .drive_replay import angle, pose, require, rotation


def validate_request(request):
    require(isinstance(request, dict) and set(request)-{'kinematic_only_peak_limits_mm3'} == {'schema', 'ground', 'swing_deg', 'branches'}
            and request['schema'] == 'clashmate-paired-rotary-v1', 'paired_schema')
    if 'kinematic_only_peak_limits_mm3' in request:
        limits=request['kinematic_only_peak_limits_mm3']
        require(isinstance(limits,dict) and 1<=len(limits)<=12 and all(
            isinstance(k,str) and 0<len(k)<=513 and k.count('|')==1 and type(v) in (int,float)
            and 0<v<=1e6 for k,v in limits.items()),'invalid_disclosed_overlap_limits')
    swing = request['swing_deg']
    require(type(swing) in (int, float) and 1 <= abs(swing) <= 45, 'swing_degrees')
    branches = request['branches']
    require(isinstance(branches, list) and len(branches) == 2, 'two_branches')
    names = [request['ground']]
    for branch in branches:
        require(isinstance(branch, dict) and set(branch) == {'moving', 'reference', 'outputs'}
                and isinstance(branch['outputs'], list) and 1 <= len(branch['outputs']) <= 6, 'branch_fields')
        names.extend([branch['moving'], branch['reference'], *branch['outputs']])
    require(all(type(n) is str and 0 < len(n) <= 256 for n in names) and len(set(names)) == len(names),
            'independent_drive_and_output_names')


def bind(request, survey, files):
    validate_request(request)
    require(survey['inventory_complete'] and not survey['nonlinear_constraints'], 'incomplete_or_nonlinear')
    components = {c['instance']: c for c in survey['components']}
    require(len(components) == len(survey['components']) <= 128 and request['ground'] in components
            and components[request['ground']]['fixed_component'], 'ground_not_observed')
    initial = {k:c['transform'] for k,c in components.items()}
    require(all(pose(p) for p in initial.values()), 'invalid_initial_poses')
    drives, outputs = [], []
    for i, branch in enumerate(request['branches']):
        moving, ref = branch['moving'], branch['reference']
        require(ref in components and all(n in components and not components[n]['fixed_component']
                                         for n in [moving,*branch['outputs']]), 'unknown_or_fixed_branch')
        mates = [m for m in survey['mates'] if not m['suppressed'] and m['type']==1 and
                 {e.get('instance') for e in m['entities']} == {moving,ref} and len(m['entities'])==2]
        require(len(mates)==1 and not mates[0]['warning'] and not mates[0]['error'] and
                (mates[0].get('rotation_lock_observation') or {}).get('locked') is False, 'need_one_unlocked_concentric')
        face = next(e for e in mates[0]['entities'] if e['instance']==moving).get('geometry') or {}
        require(face.get('kind')=='cylindrical_axis' and face.get('instance')==moving and
                face.get('component_id')==components[moving]['component_id'], 'missing_drive_cylinder')
        axis = g.unit(face['axis_global'])
        # Orient the second rotation relative to the first material axis.
        alignment = g.dot(axis, drives[0]['axis']) if i else 1
        require(abs(alignment)>.7, 'axes_not_compatible')
        sign = (-1 if i and alignment>0 else 1) * (1 if request['swing_deg']>0 else -1)
        amplitude = math.radians(abs(request['swing_deg']))
        drives.append(dict(name='CM_Servo_'+str(i+1), moving=moving, reference=ref, reverse=sign<0,
                           entity=face['entity_id'],axis=axis,point=face['reference_point_global_m'],
                           radius=face['cylinder_radius_m'],area=face['area_m2'],
                           radians=[amplitude*(1-math.cos(math.pi*k/30))/2 for k in range(61)]))
        outputs.extend(branch['outputs'])
    return dict(source_files=files,initial=initial,ground=request['ground'],flexible=[],outputs=outputs,drives=drives)


def rotation_delta(a,b):
    return math.degrees(math.acos(max(-1.,min(1.,(g.dot(a[:9],b[:9])-1)/2))))


def audit(request, native, frames, baseline):
    validate_request(request)
    require(len(frames)==31, 'incomplete_native_frames')
    initial = native['initial']
    errors, rows, violations = [], [], []
    max_base_mm = max_base_deg = max_position = max_rotation = 0.
    def check_pairs(pairs):
        require(isinstance(pairs,dict) and all(type(v) in (int,float) and math.isfinite(v) and v>=0
                                              for v in pairs.values()), 'invalid_pair_volumes')
    check_pairs(baseline)
    for i, frame in enumerate(frames):
        values=frame['poses']
        require(abs(frame['time_s']-i/15)<1e-6 and set(values)==set(initial)
                and all(pose(v) for v in values.values()),'invalid_time_or_pose_inventory')
        check_pairs(frame['pairs_mm3'])
        for key,v in frame['pairs_mm3'].items():
            increase=v-baseline.get(key,0.)
            if increase>.01:
                violations.append(dict(frame=i,pair=key,increase_mm3=increase,total_mm3=v))
        ground=native['ground']
        for n in [ground,*[d['reference'] for d in native['drives']]]:
            max_base_mm=max(max_base_mm,math.dist(initial[n][9:12],values[n][9:12])*1000)
            max_base_deg=max(max_base_deg,rotation_delta(initial[n],values[n]))
        row={'frame':i,'time_s':frame['time_s']}
        for branch,d in zip(request['branches'],native['drives']):
            axis=d['axis']
            command=math.degrees(d['radians'][i*2])*(-1 if d['reverse'] else 1)
            row[d['name']+'_command_deg']=command
            for name in [d['moving'],*branch['outputs']]:
                p=initial[name]
                q=values[name]
                start=g.mm(rotation(p),g.transpose(rotation(initial[ground])))
                end=g.mm(rotation(q),g.transpose(rotation(values[ground])))
                actual=angle(start,end,g.mv(rotation(initial[ground]),axis))
                row[name+'_deg']=actual
                errors.append(abs(actual-command))
                # Each output must rotate on the true hinge, with no sliding or tilt.
                a=math.radians(command)
                def turn(v):
                    return [x*math.cos(a)+y*math.sin(a)+z*g.dot(axis,v)*(1-math.cos(a))
                            for x,y,z in zip(v,g.cross(axis,v),axis)]
                predicted=[x+y for x,y in zip(d['point'],turn(g.sub(p[9:12],d['point'])))]
                max_position=max(max_position,math.dist(predicted,q[9:12])*1000)
                max_rotation=max(max_rotation,rotation_delta([x for v in rotation(p) for x in turn(v)],q))
        rows.append(row)
    ok=max(errors)<=.1 and max_position<=.05 and max_rotation<=.1 and max_base_mm<=.05 and max_base_deg<=.1
    peaks={k:max(f['pairs_mm3'].get(k,0) for f in frames) for k in sorted({r['pair'] for r in violations})}
    limits=request.get('kinematic_only_peak_limits_mm3',{})
    # Only named pre-existing overlaps can be accepted for viewing. Newly
    # intersecting pairs, higher peaks and motion errors still block retention.
    limited=bool(limits) and all(k in baseline and baseline[k]>.001 and baseline[k]<=v for k,v in limits.items())
    bounded=limited and all(v<=limits.get(k,0) for k,v in peaks.items())
    return dict(scope='paired_rotary_kinematics_only' if limits else 'paired_rotary_sampled_cycle',
                declared_scope_passed=ok and (bounded if limits else not violations),
                kinematics_only=bool(limits),measured_increased_peaks_mm3=peaks,
                interference_warning='采样干涉增加，禁止用作无碰撞或实物行程依据。' if violations else None,
                paired_output_review={'kinematics_passed':ok,'outputs':native['outputs'],'swing_deg':request['swing_deg']},
                frames=31,drive_count=2,single_mechanical_input=False,max_angle_error_deg=max(errors),
                max_pose_error_mm=max_position,max_rotation_error_deg=max_rotation,base_mm=max_base_mm,base_deg=max_base_deg,
                sampled_interference_passed=not violations,baseline_mm3=baseline,first_increases=violations[:12],
                increase_count=len(violations),continuous_clearance_verified=False), rows


def propose(engine,task,session,request):
    native=bind(request,session.connection_survey,task['source_hashes'])
    def operation():
        note=session.call('_preview_multi_drive_replay',model_id=session.model,paired_cycle=True,
                          recipe_json=json.dumps(native,ensure_ascii=False,separators=(',',':')))
        require(note.get('model_id')==session.model and note.get('drive_count')==2
                and note.get('write_dispatched') is False and note.get('outputs')==native['outputs'],'preview_receipt')
        frozen=session.folder/('paired-'+note['plan_id']+'.json')
        core.write(frozen,{'request':request,'native':native})
        proposal={**note,'task_operation':'paired_rotary_cycle','request':request,
                  'axes':[dict(moving=d['moving'],axis=d['axis'],reverse=d['reverse']) for d in native['drives']],
                  'recipe':{'path':str(frozen),'sha256':core.digest(frozen)}}
        task.update(phase='awaiting_confirmation',plan_token=uuid.uuid4().hex,plan_token_revoked=False,proposal=proposal,
                    next_action={'tool':'execute_mechanism_task','arguments':{'task_id':task['task_id']},
                                 'instruction':('仅供运动展示。逐对说明已知重叠与峰值上限，必须取得用户明确同意才能保留有干涉的运动副本。'
                                    if 'kinematic_only_peak_limits_mm3' in request else
                                    '确认两台驱动的方向、往复角度及随动件，在隔离副本创建算例并逐帧检查新增干涉。')})
    return engine._submit(task,'planning_assembly_repair',operation)


def execute(engine,task,token,confirmed,scope_confirmed,alignment_confirmed):
    tid=task['task_id']
    engine._require_session(tid)
    if confirmed is not True or scope_confirmed is not True:
        raise core.StopBatch('CONFIRMATION_REQUIRED')
    if alignment_confirmed is not False:
        raise core.StopBatch('PARAMETER_NOT_APPLICABLE')
    task_execution.require_plan_token(task,token)
    session=engine.sessions[tid]
    proposal=task['proposal']
    path=core.no_links(proposal['recipe']['path'])
    path.relative_to(core.no_links(session.folder))
    require(core.digest(path)==proposal['recipe']['sha256'],'frozen_recipe_changed')
    spec=core.read(path)
    require(spec['request']==proposal['request'] and
            bind(spec['request'],session.connection_survey,task['source_hashes'])==spec['native'],'paired_bindings_changed')
    task.update(execution_consumed=True,confirmation={'confirmed':True,'scope_confirmed':True,'at':time.time()})
    engine.save(task)
    def operation():
        session.temporary_motion_created=True
        session.import_restored=False
        note=session.call('_run_multi_drive_replay',plan_id=proposal['plan_id'],paired_cycle=True,confirmed=True)
        require(note.get('model_id')==session.model and note.get('plan_id')==proposal['plan_id'] and
                note.get('native_inputs_verified') is True and note.get('source_files_unchanged') is True and
                note.get('study_saved') is True and note.get('drive_count')==2,'paired_native_receipt')
        artifact=core.no_links(note['artifact_path'])
        artifact.relative_to(core.no_links(session.runtime))
        require(core.digest(artifact)==note['artifact_sha256'],'native_frames_changed')
        data=core.read(artifact)
        require(data.get('model_id')==session.model and data.get('plan_id')==proposal['plan_id'] and
                data.get('study')==note['study'],'native_frames_wrong_task')
        review,rows=audit(spec['request'],spec['native'],data['frames'],data['baseline_mm3'])
        table=session.folder/'同步摆动测量.csv'
        with table.open('w',encoding='utf-8-sig',newline='') as dest:
            writer=csv.DictWriter(dest,fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        result={**note,**review,'curve_path':str(table),'curve_sha256':core.digest(table)}
        core.write(session.folder/'双驱动核对.json',result)
        task.update(phase='verified' if review['declared_scope_passed'] else 'verification_failed',verification=result,
                    next_action={'tool':'finish_mechanism_task','arguments':{'task_id':tid},
                                 'instruction':('仅运动展示通过，采样干涉未通过。报告全部干涉峰值。仅按已确认的展示范围保留副本。'
                                     if review['declared_scope_passed'] and review['interference_warning'] else
                                     '报告双驱动与随动输出实测值、采样干涉以及回程。通过且获授权才保留成果，否则恢复原副本。')})
    return engine._submit(task,'solving_motion',operation)
