"""Solve a geared radial slot mechanism in an isolated flat assembly copy."""
import json
import shutil
import subprocess
import uuid
from pathlib import Path

from . import core, mate_worker, sw_install
from .delivery_playback import require_previous_exit, animated_gif
from .process_identity import observe, same_process


def finish_checked_read_failure(tasks,work):
    """Only retire the exact retained instance after an observed read-only playback failure."""
    pending=core.no_links(work/'playback-pending.json')
    if not pending.is_file():
        return
    record=core.read(pending)
    folder=core.no_links(record['directory'])
    if folder.parent!=work.resolve() or not folder.name.startswith('radial-'):
        return
    response=core.no_links(folder/'radial_cycle-control.json')
    helper_exit=core.no_links(folder/'radial_cycle-control-exit.json')
    helper_start=core.no_links(folder/'radial_cycle-control-process.json')
    if (not all(p.is_file() for p in (response,helper_exit,helper_start))
            or any(folder.glob('exit-control*'))):
        return
    failure=core.read(response)
    prefix='System.Exception: PLAYBACK_CLOCK_MISMATCH '
    message=str(failure.get('error','')).partition('\n')[0]
    if failure.get('ok') is not False or not message.startswith(prefix):
        return
    try:
        clock=json.loads(message[len(prefix):])
    except ValueError:
        return
    if not isinstance(clock,dict) or clock.get('stage')!='reopen_mid':
        return
    pid=record['cad']['pid']
    owned=core.read(core.no_links(folder/'owned-instance.json'))
    runtime=core.no_links(owned['root'])
    start, end=core.read(helper_start),core.read(helper_exit)
    if (runtime.parent!=tasks.runtime_base.resolve() or pid!=owned['pid'] or owned.get('started_by_suite') is not True
            or owned.get('no_user_pid_accepted') is not True or not record['cad'].get('created')
            or pid!=start.get('expected_sw_pid') or pid!=end.get('expected_sw_pid')
            or not start.get('pid') or start['pid']!=end.get('helper_pid')
            or end.get('helper_exit_code')!=1 or same_process(record['cad'])['status']!='same'):
        return
    core.control(runtime,pid,'exit',folder,timeout=60)
    import time
    for _ in range(60):
        if same_process(record['cad'])['status']=='exited':
            if core.read(pending)==record:
                pending.unlink()
            return
        time.sleep(.5)


def solve(engine, assembly, roles, action='radial_cycle'):
    if engine.tasks.active or engine.tasks.prior_unfinished:
        raise core.StopBatch('MANAGED_TASK_ACTIVE', '请先收尾当前任务。')
    source = core.no_links(assembly)
    if not source.is_file() or source.suffix.lower() != '.sldasm':
        raise core.StopBatch('INVALID_ASSEMBLY_PATH')
    files = [core.no_links(p) for p in source.parent.iterdir() if
             p.suffix.lower() == '.sldprt' and not p.name.startswith('~$')] + [source]
    hashes = {p.name:core.digest(p) for p in files}
    finish_checked_read_failure(engine.tasks,engine.tasks.work)
    pending = require_previous_exit(engine.tasks.work)
    folder = engine.tasks.work / ('radial-' + uuid.uuid4().hex[:10])
    folder.mkdir()
    runtime = engine.tasks.runtime_base / uuid.uuid4().hex[:6]
    engine.handoff_legacy()
    engine.product.bridge._acquire_lease()
    engine.managed_upgrade_guard = True
    install = Path(sw_install.resolve(engine.tasks.project)['resolved_directory'])
    mate_worker.stage(runtime)
    dest = runtime / 'assembly'
    dest.mkdir()
    for p in files:
        shutil.copyfile(p, dest/p.name)
        if core.digest(dest/p.name) != hashes[p.name]:
            raise core.StopBatch('SOURCE_CHANGED', p.name)
    core.write(runtime/('radial.json' if action=='radial_cycle' else 'scissor.json'), roles)
    mate_worker.compile_runtime(runtime, install, folder)
    proc = core.launch_for_delivery(runtime, install, folder, on_started=lambda p:core.write(
        pending, {'cad':observe(p.pid), 'directory':str(folder)}))
    diagnostics={'directory':str(folder),'runtime':str(runtime),'pending_record_path':str(pending)}
    try:
        result = core.control(runtime,proc.pid,action,folder,timeout=1800 if action=='scissor_cycle' else 540)['result']
        exit_code = proc.wait(timeout=60)
    except subprocess.TimeoutExpired as error:
        raise core.StopBatch('PLAYBACK_EXIT_UNCONFIRMED','专用实例未在等待期内退出。',diagnostics) from error
    except core.StopBatch as error:
        error.diagnostics={**diagnostics,**(error.diagnostics or {})}
        raise
    core.write(folder/'exit.json',{'exit_code':exit_code,'native':result.get('exit'),'rejection':result.get('rejection')})
    pending.unlink()
    diagnostics={'directory':str(folder),'runtime':str(runtime),'exit_record_path':str(folder/'exit.json'),'native_exit_code':exit_code}
    if any(core.digest(p) != hashes[p.name] for p in files):
        raise core.StopBatch('SCISSOR_SOURCE_CHANGED' if action=='scissor_cycle' else 'RADIAL_FINISH_UNVERIFIED', str(folder), diagnostics)
    if result.get('rejection'):
        code='SCISSOR_CYCLE_UNVERIFIED' if action=='scissor_cycle' else 'RADIAL_CYCLE_UNVERIFIED'
        raise core.StopBatch(code, result['rejection'], diagnostics)
    if result['cycle'].get('survey_path') and not result['cycle'].get('study'):
        return {**result['cycle'],**core.startup_receipt(proc),'native_exit_code':exit_code}
    animation=folder/('升降运动.gif' if action=='scissor_cycle' else '五杆伸缩.gif')
    cycle=result['cycle']
    frame_count=cycle['animation_frames']
    frames=runtime/'frames'
    if (type(frame_count) is not int or not 2<=frame_count<=301
            or {p.name for p in frames.glob('*.gif')}!={f'{i:04d}.gif' for i in range(frame_count)}):
        raise core.StopBatch('PLAYBACK_IMAGE_INVALID','动画帧清单与原生回执不一致。',diagnostics)
    try:
        animated_gif(frames,frame_count,cycle['duration_s'],animation)
    except core.StopBatch as error:
        error.diagnostics={**diagnostics,**(error.diagnostics or {})}
        raise
    return {'assembly_path':str(dest/source.name),**result['cycle'],**core.startup_receipt(proc),'directory':str(folder),'animation_path':str(animation),
            'native_exit_code':exit_code,'cleanup_status':'normal_exit' if exit_code==0 else 'exited_nonzero'}
