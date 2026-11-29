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


def stage_package(package, destination):
    """Copy only verified result CAD, never extract arbitrary archive members."""
    if not Path(package).is_absolute():
        fail('PLAYBACK_PACKAGE_INVALID', '需要交付 ZIP 或已解压目录的绝对路径。')
    path = core.no_links(package)
    with ExitStack() as stack:
        if path.is_file() and path.suffix.lower() == '.zip':
            archive = stack.enter_context(zipfile.ZipFile(path))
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
            manifest = json.loads(stream.read().decode('utf-8-sig'), object_pairs_hook=unique)
        if not isinstance(manifest, dict) or not 1 <= len(manifest) <= 1024:
            fail('PLAYBACK_MANIFEST_INVALID', '文件校验清单应列出文件及 SHA256。')
        for name, digest in manifest.items():
            relative(name)
            if not isinstance(digest, str) or not re.fullmatch('[a-fA-F0-9]{64}', digest):
                fail('PLAYBACK_MANIFEST_INVALID', '无效 SHA256：' + name)
        selected = [n for n in manifest if n.startswith(RESULT) and Path(n).suffix.lower() in CAD]
        if (sum(n.lower().endswith('.sldasm') for n in selected) != 1
                or any(n.count('/') != 1 for n in selected) or cad_names.difference(manifest)):
            fail('PLAYBACK_MANIFEST_INVALID', '成果目录需要一套已列入清单的平坦装配和引用零件。')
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
        return len(manifest)


def animated_gif(directory, count, duration, output):
    """Combine opaque full-frame GIFs from GDI+, retaining each frame's own palette."""
    seen = set()
    with output.with_suffix('.tmp').open('xb') as dest:
        for i in range(count):
            raw = (directory / f'{i:04d}.gif').read_bytes()
            if raw[:6] not in {b'GIF87a', b'GIF89a'} or not raw[10] & 128:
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
            raise core.StopBatch('PLAYBACK_EXIT_UNCONFIRMED', '上次专用实例仍在运行或身份未确定。', record)
    return pending


def render(engine, package_path, study_name=''):
    if engine.tasks.active or engine.tasks.prior_unfinished:
        fail('MANAGED_TASK_ACTIVE', '先核对并收尾当前任务。')
    pending = require_previous_exit(engine.tasks.work)
    folder = core.no_links(engine.tasks.work / ('playback-' + uuid.uuid4().hex))
    folder.mkdir()
    runtime = engine.tasks.runtime_base / uuid.uuid4().hex[:12]
    try:
        verified = stage_package(package_path, folder/'checked')
        engine.handoff_legacy()
        engine.product.bridge._acquire_lease()
        engine.managed_upgrade_guard = True
        install = Path(sw_install.resolve(engine.tasks.project)['resolved_directory'])
        mate_worker.stage(runtime)
        shutil.copytree(folder/'checked', runtime/'playback-input')
        (runtime/'requested-study.txt').write_text(study_name, encoding='utf-8')
        mate_worker.compile_runtime(runtime, install, folder)
        def record_process(process):
            core.write(pending, {'cad':observe(process.pid), 'directory':str(folder)})
        proc = core.launch(runtime, install, folder, on_started=record_process)
        # This helper reads the full cached timeline, renders every image, and requests CAD exit.
        response = core.control(runtime, proc.pid, 'render_saved_study', folder, timeout=420)['result']
        try:
            proc.wait(timeout=45)
        except subprocess.TimeoutExpired:
            fail('PLAYBACK_EXIT_UNCONFIRMED', str(proc.pid))
        core.write(folder/'exit.json', {'pid':proc.pid, 'exit_code':proc.returncode, 'native':response['exit']})
        pending.unlink()
        if response['rejection']:
            detail = response['rejection']
            fail(detail.split(' ')[0], detail)
        if proc.returncode != 0:
            fail('PLAYBACK_EXIT_UNCONFIRMED', str(proc.returncode))
        result = response['rendered']
        count, duration = result['frames'], result['duration_s']
        if not (2 <= count <= 301 and math.isfinite(duration) and duration > 0):
            fail('PLAYBACK_IMAGE_INVALID', '帧数或时长无效。')
        output = folder/'运动回放.gif'
        animated_gif(runtime/'frames', count, duration, output)
        receipt = {**result, 'manifest_files_verified':verified, 'animation_path':str(output),
                   'animation_sha256':core.digest(output), 'native_exit_code':proc.returncode}
        core.write(folder/'回放结果.json', receipt)
        return receipt
    except (OSError, ValueError, KeyError, IndexError, RuntimeError, zipfile.BadZipFile) as error:
        code = getattr(error, 'code', 'PLAYBACK_PACKAGE_OR_RENDER_FAILED')
        core.write(folder/'回放失败.json', {'code':code, 'message':str(error)})
        raise core.StopBatch(code, str(error).removeprefix(code + ': '), {'directory':str(folder)}) from error
