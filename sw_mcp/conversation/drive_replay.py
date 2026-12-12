"""Recreate a previously measured rotary recipe in a fresh managed copy."""
import csv
import json
import math
import re
import time
import uuid
from pathlib import Path

from . import core, geometry_audit as g, task_execution


ANGULAR_TOLERANCE_DEG = .02
OUTPUT_TOLERANCE_MM = .05
FRAMES = 31


def require(condition, reason):
    if not condition:
        raise core.StopBatch('MULTI_DRIVE_REPLAY_UNVERIFIED', '多马达复算的驱动清单、模型身份或原生轨迹未通过核验。', {'reason': reason})


def numbers(row, count, maximum):
    return isinstance(row, list) and len(row) == count and all(
        type(v) in (int, float) and abs(v) <= maximum for v in row)


def pose(row):
    if not numbers(row,16,100) or abs(row[12]-1)>=1e-6:return False
    basis=rotation(row)
    return all(abs(g.dot(x,y)-(i==j))<1e-6 for i,x in enumerate(basis) for j,y in enumerate(basis)) and g.dot(g.cross(basis[0],basis[1]),basis[2])>0


def load(path):
    require(type(path) is str and Path(path).is_absolute(), 'recipe_path_requires_absolute_file')
    file = core.no_links(Path(path))
    require(file.is_file() and file.suffix.lower() == '.json' and file.stat().st_size <= 2000000, 'recipe_file_invalid')
    try:
        recipe = json.loads(file.read_bytes())
        if isinstance(recipe,dict) and recipe.get('schema')=='clashmate-paired-rotary-v1':
            from .paired_rotary import validate_request
            validate_request(recipe)
        else:
            validate(recipe)
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as error:
        raise core.StopBatch('MULTI_DRIVE_REPLAY_UNVERIFIED', '驱动清单格式不完整。', {'reason': type(error).__name__}) from error
    return recipe


def validate(recipe):
    require(isinstance(recipe,dict) and set(recipe)=={'schema','native','baseline'} and recipe['schema']=='clashmate-rotary-replay-v1','recipe_schema')
    native=recipe['native'];require(isinstance(native,dict) and set(native)=={'source_files','initial','drives','ground','flexible','outputs'},'native_recipe_fields')
    files=native['source_files'];initial=native['initial'];drives=native['drives']
    require(isinstance(files,dict) and 1 < len(files) <= 128 and all(Path(k).name == k and Path(k).suffix.lower() in {'.sldasm','.sldprt'}
        and isinstance(v,str) and re.fullmatch(r'[a-f0-9]{64}',v) for k,v in files.items())
        and len({k.casefold() for k in files}) == len(files), 'source_file_hashes')
    require(isinstance(initial,dict) and 2 <= len(initial) <= 128 and all(0<len(name)<=256 and pose(value) for name,value in initial.items()), 'initial_poses')
    require(type(native['ground']) is str and native['ground'] in initial, 'ground')
    for name,limit in (('flexible',16),('outputs',16)):
        group = native[name]
        require(isinstance(group,list) and 1<=len(group)<=limit and len(set(group))==len(group)
            and all(type(v) is str and v in initial for v in group), name)
    require(isinstance(drives,list) and 2<=len(drives)<=18, 'drive_count')
    for drive in drives:
        require(isinstance(drive,dict) and set(drive)=={'name','moving','reference','reverse','entity','axis','point','radius','area','radians'},'drive_fields')
        require(re.fullmatch(r'CM_[A-Za-z0-9_]{1,48}',drive['name']) and type(drive['reverse']) is bool,
                'drive_name_or_direction')
        require(drive['moving'] in initial and drive['reference'] in initial and drive['moving']!=drive['reference'], 'motor_occurrence')
        require(numbers(drive['axis'],3,1.01) and abs(g.norm(drive['axis'])-1)<1e-6 and numbers(drive['point'],3,100)
            and type(drive['radius']) in (float,int) and 0<drive['radius']<=2 and type(drive['area']) in (float,int) and 0<drive['area']<=10
            and re.fullmatch(r'entity_[a-f0-9]{24}',drive['entity']), 'drive_reference_geometry')
        require(numbers(drive['radians'],61,math.pi/4) and 0<max(abs(v) for v in drive['radians'])
            and abs(drive['radians'][0])<1e-8, 'drive_samples')
    require(len({d['name'] for d in drives})==len(drives) and len({d['moving'] for d in drives})==len(drives), 'duplicate_drive')
    baseline=recipe['baseline']; observations=set(native['outputs'])|{native['ground']}|{d[k] for d in drives for k in ('moving','reference')}
    require(isinstance(baseline,list) and len(baseline)==FRAMES and all(isinstance(row,dict) and set(row)==observations and all(pose(v) for v in row.values())
        for row in baseline), 'reference_frame_inventory')
    return observations


def rotation(p):
    return [p[i:i+3] for i in (0,3,6)]


def relative(row, drive):
    return g.mm(rotation(row[drive['moving']]),g.transpose(rotation(row[drive['reference']])))


def angle(first, other, axis):
    matrix=g.mm(g.transpose(first),other)
    vector=[matrix[1][2]-matrix[2][1],matrix[2][0]-matrix[0][2],matrix[0][1]-matrix[1][0]]
    length=g.norm(vector)
    return math.degrees(g.dot(vector,axis)*math.atan2(length,sum(matrix[i][i] for i in range(3))-1)/length) if length else 0.


def audit(recipe, frames):
    from .motion_tasks import require_same_poses
    expected=validate(recipe);native=recipe['native'];baseline=recipe['baseline'];ground=native['ground']
    require(len(frames)==FRAMES,'incomplete_native_frames')
    require(all(type(f.get('time_s')) in (int,float) and abs(f['time_s']-i/15)<1e-6 and set(f['poses'])==expected
                and all(pose(v) for v in f['poses'].values()) for i,f in enumerate(frames)), 'invalid_native_grid_or_pose_inventory')
    require_same_poses({k:v[:12] for k,v in baseline[0].items()},{k:v[:12] for k,v in frames[0]['poses'].items()},'multi_drive_replay_frame_zero')
    bases={d['name']:(relative(baseline[0],d),g.mv(rotation(baseline[0][d['reference']]),d['axis'])) for d in native['drives']}
    maxima={d['name']:0. for d in native['drives']}; command_errors=dict(maxima)
    feet={name:0. for name in native['outputs']}; ground_max=0.; rows=[]
    for i,(sample,reference) in enumerate(zip(frames,baseline)):
        values=sample['poses'];when=sample['time_s']
        ground_max=max(ground_max,math.dist(values[ground][9:12],baseline[0][ground][9:12])*1000)
        for drive in native['drives']:
            name=drive['name'];start,axis=bases[name]
            actual=angle(start,relative(values,drive),axis); normal=angle(start,relative(reference,drive),axis)
            command=math.degrees(drive['radians'][2*i])*(-1 if drive['reverse'] else 1)
            maxima[name]=max(maxima[name],abs(actual-normal));command_errors[name]=max(command_errors[name],abs(actual-command))
            rows.append((when,'joint_deg',name,normal,actual,abs(actual-normal)))
        for name in feet:
            base=baseline[0][ground]; orientation=rotation(base)
            current=g.mv(orientation,g.sub(values[name][9:12],values[ground][9:12]))
            original=g.mv(orientation,g.sub(reference[name][9:12],reference[ground][9:12]))
            error=math.dist(current,original)*1000
            feet[name]=max(feet[name],error)
            for k,label in enumerate('XYZ'):
                rows.append((when,'output_'+label+'_mm',name,original[k]*1000,current[k]*1000,abs(original[k]-current[k])*1000))
    passed=max(maxima.values())<=ANGULAR_TOLERANCE_DEG and max(command_errors.values())<=ANGULAR_TOLERANCE_DEG and max(feet.values())<=OUTPUT_TOLERANCE_MM and ground_max<=OUTPUT_TOLERANCE_MM
    return {'declared_scope_passed':passed,'scope':'recreated_multi_drive_native_sampled_motion',
            'native_study_recreated':True,'saved_native_study_recalculation_verified':False,'frames':FRAMES,
            'drive_count':len(maxima),'output_count':len(feet),'joint_errors_deg':maxima,'command_errors_deg':command_errors,
            'output_errors_mm':feet,'max_joint_error_deg':max(maxima.values()),'max_output_error_mm':max(feet.values()),
            'ground_travel_mm':ground_max,'joint_tolerance_deg':ANGULAR_TOLERANCE_DEG,'output_tolerance_mm':OUTPUT_TOLERANCE_MM},rows


def propose(engine, task, recipe_path):
    tid=task['task_id']; engine._require_session(tid)
    session=engine.sessions[tid]
    require(task['phase'] in {'constraint_review_ready','awaiting_confirmation'} and not task.get('connection_batch_history')
            and not task.get('assembly_sequence_id') and not getattr(session,'selected_assembly_layer',None),'requires_root_assembly_review')
    recipe=load(recipe_path)
    if recipe['schema']=='clashmate-paired-rotary-v1':
        from .paired_rotary import propose as paired_proposal
        return paired_proposal(engine,task,session,recipe)

    def operation():
        note=session.call('_preview_multi_drive_replay',model_id=session.model,recipe_json=json.dumps(recipe['native'],ensure_ascii=False,separators=(',',':')))
        require(note.get('model_id')==session.model and note.get('drive_count')==len(recipe['native']['drives'])
                and note.get('write_dispatched') is False,'native_preview_receipt_mismatch')
        folder=session.folder/'drive-replay-recipes';folder.mkdir(exist_ok=True)
        frozen=folder/(note['plan_id']+'.json');core.write(frozen,recipe)
        proposal={**note,'task_operation':'multi_drive_replay','recipe':{'path':str(frozen),'sha256':core.digest(frozen)}}
        task.update(phase='awaiting_confirmation',plan_token=uuid.uuid4().hex,plan_token_revoked=False,proposal=proposal,
                    next_action={'tool':'execute_mechanism_task','arguments':{'task_id':tid},
                        'instruction':'说明将按原清单在隔离副本重建马达并求解，核对全部输出。用户确认范围后执行。'})
        core.write(session.folder/'多马达复算方案.json',proposal)

    return engine._submit(task,'planning_assembly_repair',operation)


def execute(engine, task, token, confirmed, scope_confirmed, alignment_confirmed):
    tid=task['task_id'];engine._require_session(tid)
    if confirmed is not True or scope_confirmed is not True:
        raise core.StopBatch('CONFIRMATION_REQUIRED')
    if alignment_confirmed is not False:
        raise core.StopBatch('PARAMETER_NOT_APPLICABLE')
    task_execution.require_plan_token(task,token)
    session=engine.sessions[tid];proposal=task['proposal']
    frozen=core.no_links(proposal['recipe']['path']);frozen.relative_to(core.no_links(session.folder))
    require(core.digest(frozen)==proposal['recipe']['sha256'],'frozen_recipe_changed')
    recipe=load(str(frozen));task.update(execution_consumed=True,confirmation={'confirmed':True,'scope_confirmed':True,'at':time.time()});engine.save(task)

    def operation():
        session.temporary_motion_created=True;session.import_restored=False
        note=session.call('_run_multi_drive_replay',plan_id=proposal['plan_id'],confirmed=True)
        require(note.get('model_id')==session.model and note.get('plan_id')==proposal['plan_id'] and note.get('native_inputs_verified') is True
                and note.get('source_files_unchanged') is True and note.get('study_saved') is False,'native_replay_receipt_mismatch')
        artifact=core.no_links(note['artifact_path']);artifact.relative_to(core.no_links(session.runtime))
        require(core.digest(artifact)==note['artifact_sha256'],'native_frames_changed')
        data=core.read(artifact);require(data.get('model_id')==session.model and data.get('plan_id')==proposal['plan_id'],'native_frames_wrong_task')
        result,rows=audit(recipe,data['frames']);table=session.folder/'多马达复算轨迹.csv'
        with table.open('w',encoding='utf-8-sig',newline='') as dest:
            writer=csv.writer(dest);writer.writerow(['time_s','quantity','instance','baseline','observed','absolute_error']);writer.writerows(rows)
        result.update(curve_path=str(table),curve_sha256=core.digest(table));core.write(session.folder/'多马达复算核对.json',result)
        task.update(phase='verified' if result['declared_scope_passed'] else 'verification_failed',verification=result,
                    next_action={'tool':'finish_mechanism_task','arguments':{'task_id':tid},
                                 'instruction':'按逐帧结果报告复算结论，再恢复本次导入状态并收尾。'})

    return engine._submit(task,'solving_motion',operation)
