"""Verify a delivery manifest, then render the saved Motion cache in a private instance."""
import hashlib
import json
import math
import re
import shutil
import struct
import subprocess
import uuid
import zipfile
from contextlib import ExitStack
from pathlib import Path, PureWindowsPath

from . import core, mate_worker, sw_install
from .process_identity import observe, same_process

MANIFEST = '文件校验.json'
ROOT_ENTRY = '主装配.txt'
RESULT = '02_播放成果/'
CAD = {'.sldasm', '.sldprt'}
MAX_BYTES = 512 * 1024 * 1024


def fail(code, detail):
    raise core.StopBatch(code, detail)


def relative(name):
    parts = name.split('/')
    if (len(name) > 240 or any(not p or p in {'.', '..'} or p.endswith((' ', '.'))
            or PureWindowsPath(p).is_reserved() or re.search(r'[\\:<>"|?*\x00-\x1f]', p) for p in parts)):
        fail('PLAYBACK_MANIFEST_INVALID', '清单含无效相对路径。')
    return name


def unique(pairs):
    out = {}
    seen = set()
    for key, value in pairs:
        if key.casefold() in seen:
            fail('PLAYBACK_MANIFEST_INVALID', '清单文件名称重复。')
        seen.add(key.casefold())
        out[key] = value
    return out


def stage_package(package, destination, *, roots=None):
    """Copy only verified result CAD, never extract arbitrary archive members."""
    if not Path(package).is_absolute():
        fail('PLAYBACK_PACKAGE_INVALID', '需要交付 ZIP 或已解压目录的绝对路径。')
    path = core.no_links(package)
    with ExitStack() as stack:
        if path.is_file() and path.suffix.lower() == '.zip':
            try:
                archive = stack.enter_context(zipfile.ZipFile(path))
            except zipfile.BadZipFile as error:
                raise core.StopBatch('PLAYBACK_PACKAGE_INVALID','ZIP 目录损坏。') from error
            rows = [row for row in archive.infolist() if not row.is_dir()]
            if len(rows) > 1024:
                fail('PLAYBACK_PACKAGE_INVALID', '包内文件超过上限。')
            index = unique([(relative(row.filename), row) for row in rows])
            def size(name):
                return index[name].file_size
            def open_file(name):
                return archive.open(index[name])
            cad_names = {n for n in index if Path(n).suffix.lower() in CAD}
        elif path.is_dir():
            def local(name):
                return core.no_links(path / relative(name))
            def size(name):
                return local(name).stat().st_size
            def open_file(name):
                return local(name).open('rb')
            result_folder = local(RESULT.rstrip('/'))
            if not result_folder.is_dir():
                fail('PLAYBACK_FILE_MISSING', RESULT)
            cad_names = {RESULT + p.name for p in result_folder.iterdir() if p.suffix.lower() in CAD}
        else:
            fail('PLAYBACK_PACKAGE_INVALID', '未找到交付 ZIP 或目录。')
        try:
            manifest_bytes = size(MANIFEST)
        except (KeyError, FileNotFoundError):
            fail('PLAYBACK_FILE_MISSING', MANIFEST)
        if manifest_bytes > 256 * 1024:
            fail('PLAYBACK_MANIFEST_INVALID', '文件校验清单过大。')
        with open_file(MANIFEST) as stream:
            try:
                manifest = json.loads(stream.read().decode('utf-8-sig'), object_pairs_hook=unique)
            except ValueError as error:
                raise core.StopBatch('PLAYBACK_MANIFEST_INVALID','清单必须是 UTF-8 JSON。') from error
        if not isinstance(manifest, dict) or not 1 <= len(manifest) <= 1024:
            fail('PLAYBACK_MANIFEST_INVALID', '文件校验清单应列出文件及 SHA256。')
        for name, digest in manifest.items():
            relative(name)
            if not isinstance(digest, str) or not re.fullmatch('[a-fA-F0-9]{64}', digest):
                fail('PLAYBACK_MANIFEST_INVALID', '无效 SHA256：' + name)
        selected = [n for n in manifest if n.startswith(RESULT) and Path(n).suffix.lower() in CAD]
        assemblies = [n for n in selected if n.lower().endswith('.sldasm')]
        if (not assemblies or (len(assemblies)>1 and ROOT_ENTRY not in manifest)
                or any(n.count('/') != 1 for n in selected) or cad_names.difference(manifest)):
            fail('PLAYBACK_MANIFEST_INVALID', '成果目录需平铺装配与引用文件。多装配须在清单中列入主装配.txt，内容为主装配文件名。')
        entry = bytearray()
        destination.mkdir(parents=True, exist_ok=False)
        total = 0
        for name, expected in manifest.items():
            try:
                if total + size(name) > MAX_BYTES:
                    fail('PLAYBACK_PACKAGE_INVALID', '校验内容超过 512 MiB。')
                digest = hashlib.sha256()
                with ExitStack() as files:
                    src = files.enter_context(open_file(name))
                    dest = files.enter_context((destination / Path(name).name).open('xb')) if name in selected else None
                    for chunk in iter(lambda: src.read(1024 * 1024), b''):
                        if name == ROOT_ENTRY:
                            if len(entry)+len(chunk)>1024:
                                fail('PLAYBACK_MANIFEST_INVALID', '主装配文件名过长。')
                            entry.extend(chunk)
                        total += len(chunk)
                        if total > MAX_BYTES:
                            fail('PLAYBACK_PACKAGE_INVALID', '校验内容超过 512 MiB。')
                        digest.update(chunk)
                        if dest:
                            dest.write(chunk)
                if digest.hexdigest() != expected.lower():
                    fail('PLAYBACK_FILE_HASH_MISMATCH', name)
            except (KeyError, FileNotFoundError):
                fail('PLAYBACK_FILE_MISSING', name)
        primary = assemblies[0]
        if ROOT_ENTRY in manifest:
            try:
                primary = RESULT + entry.decode('utf-8-sig').rstrip('\r\n')
            except UnicodeError:
                fail('PLAYBACK_MANIFEST_INVALID', '主装配文件名需使用 UTF-8。')
            if primary not in assemblies:
                fail('PLAYBACK_MANIFEST_INVALID', '主装配文件名必须精确匹配成果目录内的已校验装配。')
        if roots is not None:
            roots.append(Path(primary).name)
        return len(manifest)


def animated_gif(directory, count, duration, output):
    """Combine opaque full-frame GIFs from GDI+, retaining each frame's own palette."""
    seen = set()
    with output.with_suffix('.tmp').open('xb') as dest:
        for i in range(count):
            raw = (directory / f'{i:04d}.gif').read_bytes()
            if len(raw)<14 or raw[:6] not in {b'GIF87a', b'GIF89a'} or not raw[10] & 128:
                fail('PLAYBACK_IMAGE_INVALID', '无有效帧调色板。')
            palette = raw[13:13 + (6 << (raw[10] & 7))]
            pos = 13 + len(palette)
            while raw[pos] == 0x21:
                pos += 2
                while raw[pos]:
                    pos += 1 + raw[pos]
                pos += 1
            if raw[pos] != 0x2c or raw[pos+1:pos+5] != bytes(4) or raw[pos+5:pos+9] != raw[6:10] or raw[pos+9] & 128 or raw[-1] != 0x3b:
                fail('PLAYBACK_IMAGE_INVALID', '原生图像不是完整单帧。')
            if not i:
                shape = raw[6:10]
                dest.write(b'GIF89a' + shape + bytes(3) + b'\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00')
            elif shape != raw[6:10]:
                fail('PLAYBACK_IMAGE_INVALID', '帧尺寸发生变化。')
            delay = max(1, round(100 * duration / (count - 1))) if i < count - 1 else 1
            dest.write(b'\x21\xf9\x04\x04' + struct.pack('<H', delay) + bytes(2))
            dest.write(raw[pos:pos+9] + bytes([128 | (raw[pos+9] & 64) | (raw[10] & 7)]) + palette + raw[pos+10:-1])
            seen.add(hashlib.sha256(raw).digest())
        dest.write(b';')
    if len(seen) < 2:
        fail('PLAYBACK_NO_VISIBLE_CHANGE', '导出的所有图像相同。')
    output.with_suffix('.tmp').replace(output)


def require_previous_exit(work):
    pending = core.no_links(work / 'playback-pending.json')
    if pending.is_file():
        record = core.read(pending)
        status = same_process(record['cad'])['status']
        if status != 'exited' and not (status == 'pid_reused' and record['cad'].get('created')):
            raise core.StopBatch('PLAYBACK_EXIT_UNCONFIRMED', '上次回放的专用实例仍在运行或身份未确定，请核对原回放的退出记录。',
                                 {**record, 'reason':'previous_instance_pending', 'identity_status':status})
    return pending


def collect_playback(runtime, proc, folder, pending, verified):
    response = {}
    control_error = None
    try:
        # The helper renders the cached timeline and then closes the private CAD.
        response = core.control(runtime, proc.pid, 'render_saved_study', folder, timeout=420)['result']
    except core.StopBatch as error:
        control_error = error
    if control_error is None:
        try:
            proc.wait(timeout=45)
        except subprocess.TimeoutExpired:
            pass
    exit_code = proc.poll()
    if exit_code is None or (exit_code == 0 and control_error is not None):
        status = 'exit_unconfirmed'
        reason = ('control_result_unavailable' if control_error else 'cad_exit_wait_expired')
        warning = {'code':'PLAYBACK_EXIT_UNCONFIRMED', 'message':'动画已生成，专用 SolidWorks 的正常收尾尚未认证。'}
    elif exit_code != 0:
        status = 'abnormal_exit'
        reason = 'cad_exited_nonzero'
        warning = {'code':'PLAYBACK_NATIVE_EXIT_NONZERO', 'message':f'动画已生成，专用 SolidWorks 已退出，退出码为 {exit_code}。'}
    else:
        status = 'normal_exit'
        reason = 'cad_exited_zero'
        warning = None
    exit_path = folder/'exit.json'
    exit_record = {'pid':proc.pid, 'exit_code':exit_code, 'native':response.get('exit'),
                   'cleanup_status':status, 'reason':reason}
    if control_error is not None:
        exit_record['control_error'] = {'code':control_error.code, 'message':str(control_error)}
    core.write(exit_path, exit_record)
    if exit_code is not None:
        pending.unlink()
    if warning is not None:
        warning.update(pid=proc.pid, exit_code=exit_code, reason=reason, exit_record_path=str(exit_path))
    if response.get('rejection'):
        detail = response['rejection']
        fail(detail.split(' ')[0], detail)
    completion = runtime/'saved-study-rendered.json'
    result = response.get('rendered')
    if result is None and completion.is_file():
        result = core.read(completion)
    if result is None:
        if control_error is not None:
            raise control_error
        fail('PLAYBACK_PACKAGE_OR_RENDER_FAILED', '缺少完成渲染的原生回执。')
    count, duration = result['frames'], result['duration_s']
    if not (type(count) is int and 2 <= count <= 301 and math.isfinite(duration) and duration > 0):
        fail('PLAYBACK_IMAGE_INVALID', '帧数或时长无效。')
    frames = runtime/'frames'
    output = folder/'运动回放.gif'
    animated_gif(frames, count, duration, output)
    receipt = {**result, **core.startup_receipt(proc), 'manifest_files_verified':verified, 'animation_path':str(output),
               'animation_sha256':core.digest(output), 'frames_path':str(frames),
               'playback_status':'complete', 'cleanup_status':status, 'native_exit_code':exit_code,
               'exit_record_path':str(exit_path), 'warning':warning}
    core.write(folder/'回放结果.json', receipt)
    return receipt


def render(engine, package_path, study_name='', recalculate=False):
    if engine.tasks.active or engine.tasks.prior_unfinished:
        fail('MANAGED_TASK_ACTIVE', '先核对并收尾当前任务。')
    pending = require_previous_exit(engine.tasks.work)
    folder = core.no_links(engine.tasks.work / ('playback-' + uuid.uuid4().hex))
    folder.mkdir()
    runtime = engine.tasks.runtime_base / uuid.uuid4().hex[:12]
    try:
        roots = []
        verified = stage_package(package_path, folder/'checked', roots=roots)
        engine.handoff_legacy()
        engine.product.bridge._acquire_lease()
        engine.managed_upgrade_guard = True
        install = Path(sw_install.resolve(engine.tasks.project)['resolved_directory'])
        mate_worker.stage(runtime)
        shutil.copytree(folder/'checked', runtime/'playback-input')
        (runtime/'requested-assembly.txt').write_text(roots[0], encoding='utf-8')
        (runtime/'requested-study.txt').write_text(study_name, encoding='utf-8')
        if recalculate:
            (runtime/'recalculate-study').touch()
        mate_worker.compile_runtime(runtime, install, folder)
        def record_process(process):
            core.write(pending, {'cad':observe(process.pid), 'directory':str(folder)})
        proc = core.launch_for_delivery(runtime, install, folder, on_started=record_process)
        return collect_playback(runtime, proc, folder, pending, verified)
    except (OSError, ValueError, KeyError, IndexError, RuntimeError, zipfile.BadZipFile) as error:
        code = getattr(error, 'code', 'PLAYBACK_PACKAGE_OR_RENDER_FAILED')
        diagnostics = {**(getattr(error,'diagnostics',None) or {}), 'directory':str(folder)}
        if (folder/'exit.json').is_file():
            diagnostics['exit_record_path'] = str(folder/'exit.json')
        if (runtime/'saved-study-rendered.json').is_file():
            diagnostics['render_receipt_path'] = str(runtime/'saved-study-rendered.json')
            diagnostics['frames_path'] = str(runtime/'frames')
        core.write(folder/'回放失败.json', {'code':code, 'message':str(error), **diagnostics})
        raise core.StopBatch(code, str(error).removeprefix(code + ': '), diagnostics) from error
