"""Verified source upgrade with local backup; preserve CAD data and recovery journal."""
import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path
try:
    from .verify_release import public_sources, safe_relative, reject_links, validate_manifest, verify, PATH_POLICY_VERSION
    from .install_preflight import preflight
    from .lease_access import open_lease_file, lock_lease_file, lease_diagnostics, lease_access_instruction
    from .host_maintenance import audit_backup_hosts
except ImportError:
    from verify_release import public_sources, safe_relative, reject_links, validate_manifest, verify, PATH_POLICY_VERSION
    from install_preflight import preflight
    from lease_access import open_lease_file, lock_lease_file, lease_diagnostics, lease_access_instruction
    from host_maintenance import audit_backup_hosts


class UpgradeFailure(RuntimeError):
    def __init__(self, code, message, state=None, diagnostics=None):
        super().__init__(message)
        self.code, self.state, self.diagnostics = code, dict(state or {}), diagnostics or {}

    def payload(self):
        state = self.state
        rollback = state.get('rollback_status', 'not_required')
        instruction = ('源码或二进制回滚未完整核验；不要启动 MCP。保留备份、回执和恢复日志，人工核对后修复安装。'
                       if rollback in {'incomplete', 'unknown'} else
                       '按 receipt_path 核对已验证的源码/二进制回滚；依赖环境不在快照回滚范围，不自动重试。' if rollback == 'verified' else
                       '核对 code、stage 和诊断后显式处理；未强制结束进程、修改权限或重试升级。')
        if self.code in {'UPGRADE_LEASE_BUSY', 'UPGRADE_EXECUTOR_ACTIVE'}:
            instruction = '停用目标安装目录及其他客户端中的本项目 MCP，等待执行器退出后显式重新预检；不删除锁或恢复日志，不结束不明进程。'
        if self.code == 'UPGRADE_EXECUTOR_ABANDONED':
            instruction = '原生互斥体返回 WAIT_ABANDONED；保留并检查恢复日志，不能视为正常空闲或直接重试升级。'
        if self.code == 'UPGRADE_LEASE_ACCESS_FAILED':
            instruction += ' '+lease_access_instruction()
        if self.code == 'UPGRADE_LOCAL_SOURCES_REQUIRE_REVIEW':
            instruction = '核对 local_sources 中的文件及哈希。保留本地修改可停止升级。确认移出这些文件后，使用同一官方包和目录，传入 -QuarantineDigest 对应摘要；隔离文件保存在本次备份内，不会编译。'
        if self.code == 'UPGRADE_PACKAGE_INVALID':
            instruction += ' 请使用Release的Assets中官方_source.zip及同名.sha256；GitHub自动生成的Source code (zip/tar.gz)不是升级资产。不要删除文件或手工改清单绕过校验。'
        if self.code == 'UPGRADE_FILE_API_CHECK_FAILED':
            instruction = '外部包装或来源未知的文件API未通过自建小文件检查，升级在源码写入前停止。请AI核对python_runtime、file_api_checks和预检记录，通过宿主支持的授权维护渠道处理兼容性；不自动清除PYTHONPATH、不替换API、不绕过删除保护或重试升级。'
            runtime = self.diagnostics.get('python_runtime') or {}
            code_path = ((runtime.get('path_unlink') or {}).get('code_file') or '').replace('\\','/').casefold().split('/')
            if any(code_path[i:i+3]==['sandbox-center-runtime-kit','shim','sitecustomize.py'] for i in range(len(code_path)-2)):
                instruction += ' 检查记录指向宿主运行时文件保护层。若宿主日志显示锁等待超时，请由宿主支持渠道确认文件保护恢复，再显式执行升级预检。失败探测及回执保留于 runs/upgrade-api-checks，交由该渠道处理。'
        stage = state.get('stage') or self.diagnostics.get('stage')
        return {'ok': False, 'schema_version': 2, 'receipt_schema_version': 2, 'upgrade_result_schema_version': 1, 'code': self.code,
                **{key: state.get(key) for key in ('stage','failure_stage','python_started','target_mutation_started','backup_created','receipt_path','receipt_stage_persisted','receipt_write_error','committed','rollback_attempted','rollback_verified','rollback_status','recovery_journal_unchanged','installation_state')},
                'processes_stopped': any(x.get('cooperative_shutdown_requested') for x in state.get('retired_host_tasks',[])), 'automatic_retry': False,
                'retired_host_tasks':state.get('retired_host_tasks',[]),'backup_host_review':state.get('backup_host_review'),
                'dry_run': state.get('dry_run'), 'target_directory': state.get('target_directory'),
                'local_sources': self.diagnostics.get('local_sources',state.get('local_sources')),
                'python_runtime': state.get('python_runtime'),
                'file_api_checks': state.get('file_api_checks',[]),
                'stage': stage, 'failure_stage': state.get('failure_stage') or stage,
                'safe_to_start_mcp': False if state.get('target_mutation_started') else None,
                'mcp_start_admission': 'not_evaluated_use_normal_lease_recovery_and_COM_handshake',
                'managed_files_consistent': not state.get('target_mutation_started', False) or rollback == 'verified' or bool(state.get('committed')),
                'error': {'code': self.code, 'message': str(self), 'stage': stage,
                          'diagnostics': {**self.diagnostics, 'rollback_errors': state.get('rollback_errors', []),
                                          'original_failure_message': state.get('error'), 'original_failure': state.get('original_failure'),
                                          'rollback_failures': state.get('rollback_failures', []), 'target_directory': state.get('target_directory'),
                                          'mutation_scope': 'managed_source_and_executor_binaries_not_dependency_environment'},
                          'next_action': {'automatic_retry': False, 'instruction': instruction,
                                          'read_only_executor_review':self.diagnostics.get('executor_journal_hint'),
                                          'receipt_path': state.get('receipt_path')}}}


def exception_details(error):
    """Include termination exceptions without treating them as successful work."""
    result={'type':type(error).__name__,'message':str(error)}
    if isinstance(error,SystemExit):result['exit_code']=error.code if isinstance(error.code,(str,int,type(None))) else repr(error.code)
    return result


def file_api_observation():
    """Provenance observation, not a sandbox or a guarantee about all hooks.

    Keep host policies intact. Observe external wrappers and check them through
    the same API on an owned small file; never select a lower-level delete API.
    A benign sitecustomize or PYTHONPATH by itself is not a reason to refuse.
    """
    function=Path.unlink
    module_name=getattr(function,'__module__',None)
    module=sys.modules.get(module_name) if isinstance(module_name,str) else None
    origin=getattr(getattr(module,'__spec__',None),'origin',None)
    code_file=getattr(getattr(function,'__code__',None),'co_filename',None)
    def canonical(value):return os.path.normcase(os.path.abspath(value)) if isinstance(value,str) else None
    standard_module=isinstance(module_name,str) and (module_name=='pathlib' or module_name.startswith('pathlib.'))
    supported=bool(standard_module and origin and code_file and canonical(origin)==canonical(code_file))
    return {'path_unlink':{'module':module_name,'name':getattr(function,'__qualname__',type(function).__name__),
                           'code_file':code_file,'module_origin':origin,'standard_library_provenance_observed':supported},
            'standard_path_unlink_observed':supported,'sitecustomize_loaded':'sitecustomize' in sys.modules,
            'pythonpath_present':bool(os.environ.get('PYTHONPATH')),'pythonhome_present':bool(os.environ.get('PYTHONHOME')),
            'host_guards_bypassed':False,'python_environment_modified':False,
            'scope':'Path.unlink_implementation_provenance_only_not_all_runtime_hooks'}


def require_file_api(state,target):
    state['python_runtime']=file_api_observation()
    if state['python_runtime']['standard_path_unlink_observed']:
        state['python_runtime']['file_api_admission']='native_provenance_observed'
        return
    function=Path.unlink
    folder=target/'runs/upgrade-api-checks'/uuid.uuid4().hex
    probe=folder/'owned-probe.bin';record=folder/'result.json'
    check={'stage':state['stage'],'record_path':str(record),'probe_path':str(probe),
           'status':'pending','same_host_api_used':True,'probe_bytes':32,'managed_source_written':False,
           'host_guards_bypassed':False,'python_environment_modified':False}
    state.setdefault('file_api_checks',[]).append(check)
    try:
        reject_links(folder,target);folder.mkdir(parents=True)
        reject_links(probe,target);probe.write_bytes(uuid.uuid4().hex.encode('ascii'))
        check['host_delete_called']=True
        probe.unlink()  # Respect the active host wrapper and any approval/denial.
        reject_links(probe,target)
        if probe.exists():raise RuntimeError('Host API returned without removing the owned probe')
        if Path.unlink is not function:raise RuntimeError('Path.unlink implementation changed during the owned probe')
        check.update(status='pass',probe_removed=True)
        state['python_runtime']['file_api_admission']='guarded_probe_passed'
        record.write_text(json.dumps(check,ensure_ascii=False,indent=2),encoding='utf-8')
    except (Exception,SystemExit,KeyboardInterrupt) as error:
        check.update(status='failed',failure=exception_details(error))
        state['python_runtime']['file_api_admission']='guarded_probe_failed'
        # No alternate removal, retry or cleanup: a denied probe is evidence.
        try:
            reject_links(record,target)
            record.write_text(json.dumps(check,ensure_ascii=False,indent=2),encoding='utf-8')
        except (Exception,SystemExit,KeyboardInterrupt) as receipt_error:
            check['record_write_failure']=exception_details(receipt_error)
        raise UpgradeFailure('UPGRADE_FILE_API_CHECK_FAILED','Host file API did not complete the owned small-file check; managed sources were not changed.',diagnostics={'python_runtime':state['python_runtime'],'file_api_checks':state['file_api_checks']}) from error

def package_files(package):
    package=Path(package);sidecar=package.with_suffix(package.suffix+'.sha256')
    try:text=sidecar.read_text(encoding='utf-8-sig').strip()
    except FileNotFoundError as error:
        raise UpgradeFailure('UPGRADE_SIDECAR_MISSING', '缺少同名同目录的 ZIP.sha256；请从可信发布页取得 ZIP 与匹配边车。', diagnostics={'package':str(package),'required_sidecar':str(sidecar)}) from error
    parts=text.split()
    if not parts or not re.fullmatch(r'[a-fA-F0-9]{64}',parts[0]):raise ValueError('Invalid ZIP SHA256 sidecar')
    if len(parts)>1 and ' '.join(parts[1:]).lstrip('*')!=package.name:
        expected=' '.join(parts[1:]).lstrip('*')
        raise ValueError('SHA256 filename mismatch: expected '+expected+'; actual '+package.name+'. Rename the local ZIP to the expected filename, retain the matching .sha256 sidecar, and retry. Filename and digest checks remain strict.')
    if package.stat().st_size>50_000_000:raise ValueError('ZIP exceeds source package budget')
    digest=hashlib.sha256(package.read_bytes()).hexdigest()
    if digest!=parts[0].lower():raise ValueError('ZIP SHA256 mismatch')
    contents={};total=0;archive_root=None
    with zipfile.ZipFile(package) as z:
        if len(z.infolist())>1000:raise ValueError('Too many source entries')
        for entry in z.infolist():
            if entry.is_dir():continue
            name=entry.filename
            prefix, separator, remainder=name.partition('/')
            if not separator or prefix not in {'Solidworks_ClashMate_MechDog','SolidWorksMotionMCP'}:
                raise UpgradeFailure('UPGRADE_PACKAGE_INVALID','Unexpected ZIP root: '+prefix,
                    diagnostics={'archive_root':prefix,'expected_roots':['Solidworks_ClashMate_MechDog','SolidWorksMotionMCP'],
                                 'required_distribution':'official_release_asset_source_zip_and_matching_sha256','embedded_validator_executed':False})
            if archive_root is not None and archive_root!=prefix:raise ValueError('Mixed ZIP roots refused')
            archive_root=prefix
            relative=safe_relative(remainder).as_posix()
            if entry.external_attr>>16&0o170000==0o120000:raise ValueError('Linked ZIP entry refused')
            if relative.casefold() in {n.casefold() for n in contents}:raise ValueError('Duplicate ZIP path')
            total+=entry.file_size
            if entry.file_size>8_000_000 or total>100_000_000:raise ValueError('Expanded source package exceeds budget')
            contents[relative]=z.read(entry)
    manifest=json.loads(contents['发布清单.json'].decode('utf-8-sig'));names=validate_manifest(manifest,contents.__getitem__)
    extra=sorted(set(contents)-(names|{'发布清单.json'}))
    if extra:
        raise UpgradeFailure('UPGRADE_PACKAGE_INVALID','ZIP has unlisted files: '+', '.join(extra[:10]),
            diagnostics={'unlisted_count':len(extra),'unlisted_files':extra[:10],'unlisted_files_truncated':len(extra)>10,
                         'required_distribution':'official_release_asset_source_zip_and_matching_sha256',
                         'manifest_not_relaxed':True,'embedded_validator_executed':False})
    return manifest,contents,digest


def executor_journal_hint(root):
    """Read existing metadata only; a PID in a journal is not a proven holder."""
    path=root/'runs/executor-state.json'
    value={'journal_path':str(path),'holder_identity_proven':False,'CAD_calls':0,
           'instruction':'AI只读核对原服务的executor_pid是否仍存活及进程身份；只有原服务无活动受管任务、无运行中旧请求且恢复确认空闲，才调用finish_motion_session安全收尾。不依据PID记录结束进程。'}
    try:
        reject_links(path,root)
        if not path.exists():return {**value,'status':'missing'}
        if path.stat().st_size>65536:return {**value,'status':'too_large'}
        data=json.loads(path.read_text('utf-8-sig'))
        return {**value,'status':'existing_record_not_live_proof',
                'record':{k:data.get(k) for k in ('executor_pid','solidworks_pid','status','dispatch_state','restoration_status','request_id')}}
    except (OSError,ValueError,TypeError,AttributeError) as error:return {**value,'status':'unavailable','error_type':type(error).__name__}

@contextmanager
def idle_installation(root):
    """Take the same per-installation lease; never kill or stop the existing owner."""
    if os.name!='nt':raise RuntimeError('Upgrade requires Windows')
    folder=root/'runs';reject_links(folder,root);folder.mkdir(exist_ok=True)
    path=folder/'executor-owner.lock';reject_links(path,root)
    try:file=open_lease_file(path)
    except OSError as error:
        diagnostics={**lease_diagnostics(path,error,'open_lease'),'executor_journal_hint':executor_journal_hint(root)}
        raise UpgradeFailure('UPGRADE_LEASE_BUSY' if diagnostics['sharing_conflict_proven'] else 'UPGRADE_LEASE_ACCESS_FAILED',
                             '锁文件存在共享冲突；停用相关服务或检查占用句柄。' if diagnostics['sharing_conflict_proven'] else '无法打开升级锁；服务句柄拓扑、权限、属性或过滤器原因尚未区分，不证明具体持有者。',diagnostics=diagnostics) from error
    mutex=None;owned=False;locked=False
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p];kernel.CreateMutexW.restype=ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes=[ctypes.c_void_p,ctypes.c_uint];kernel.WaitForSingleObject.restype=ctypes.c_uint
    kernel.ReleaseMutex.argtypes=[ctypes.c_void_p];kernel.CloseHandle.argtypes=[ctypes.c_void_p]
    try:
        if file.seek(0,2)==0:file.write(b'0');file.flush()
        file.seek(0)
        try:lock_lease_file(file);locked=True
        except OSError as error:
            diagnostics={**lease_diagnostics(path,error,'lock_lease'),'executor_journal_hint':executor_journal_hint(root)}
            raise UpgradeFailure('UPGRADE_LEASE_BUSY' if diagnostics['occupied_proven'] else 'UPGRADE_LEASE_ACCESS_FAILED',
                                 '服务锁存在原生锁冲突；停用相关服务后显式重试。' if diagnostics['occupied_proven'] else '获取升级锁失败；未证明存在占用者。',diagnostics=diagnostics) from error
        mutex=kernel.CreateMutexW(None,False,'Local\\SolidWorksClashMate_MechDog_Executor')
        if not mutex:raise RuntimeError('Cannot verify executor mutex')
        status=kernel.WaitForSingleObject(mutex,0);owned=status in (0,0x80)
        if status!=0:
            code='UPGRADE_EXECUTOR_ACTIVE' if status==0x102 else 'UPGRADE_EXECUTOR_ABANDONED' if status==0x80 else 'UPGRADE_MUTEX_WAIT_FAILED'
            raise UpgradeFailure(code,'Executor active or previously abandoned; preserve journal and inspect before upgrading',diagnostics={'stage':'executor_mutex','wait_status':status,'wait_status_name':{0x102:'WAIT_TIMEOUT',0x80:'WAIT_ABANDONED'}.get(status,'WAIT_FAILED_OR_UNKNOWN'),'lease_path':str(path),'owner_pid':None,'owner_identity_status':'not_proven'})
        yield
    finally:
        if owned:kernel.ReleaseMutex(mutex)
        if mutex:kernel.CloseHandle(mutex)
        if locked:lock_lease_file(file,unlock=True)
        file.close()

def local_sources(target,contents,digest,approved):
    files=[]
    for name in sorted(set(public_sources(target))-set(contents)):
        path=target/safe_relative(name)
        if name.casefold() in {key.casefold() for key in contents} or path.stat().st_nlink!=1:
            raise UpgradeFailure('UPGRADE_TARGET_INVALID','本地源文件重名或多重链接，不能隔离。',diagnostics={'path':name})
        files.append({'path':name,'bytes':path.stat().st_size,'sha256':file_digest(path),
                      'stored_as':'quarantine/'+str(len(files))+'.bak'})
    token=None
    if files:
        token=hashlib.sha256(json.dumps([str(target),digest,files],sort_keys=True).encode()).hexdigest()
    review={'files':files,'quarantine_digest':token,'approved':bool(files and approved==token)}
    if approved!=token:
        raise UpgradeFailure('UPGRADE_LOCAL_SOURCES_REQUIRE_REVIEW','目标安装目录有未列入新包的源码，或已确认清单发生变化。未复制源码。',
                             diagnostics={'local_sources':review})
    return review


def file_digest(path):
    digest=hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda:source.read(1024*1024),b''):digest.update(chunk)
    return digest.hexdigest()


def upgrade(package,target,python,solidworks_dir='',dry_run=False,install=True,quarantine_digest=None):
    state={'schema_version':2,'receipt_schema_version':2,'upgrade_result_schema_version':1,'stage':'validating_target','python_started':True,'target_mutation_started':False,
           'backup_created':False,'receipt_path':None,'committed':False,'rollback_attempted':False,
           'rollback_verified':None,'rollback_status':'not_required','installation_state':'unchanged',
           'recovery_journal_unchanged':None,'receipt_stage_persisted':None,'receipt_write_error':None,
           'safe_to_start_mcp':None,'managed_files_consistent':True,
           'mcp_start_admission':'not_evaluated_use_normal_lease_recovery_and_COM_handshake',
           'target_directory':str(Path(target).absolute()), 'dry_run':dry_run,
           'upgrade_entry':str(Path(__file__).resolve()),'path_policy_source':'running_upgrade_entry',
           'path_policy_version':PATH_POLICY_VERSION,'embedded_validator_executed':False,
           'retired_host_tasks':[],'backup_host_review':None}
    try:return _upgrade(package,target,python,solidworks_dir,dry_run,install,state,quarantine_digest)
    except (Exception,SystemExit,KeyboardInterrupt) as error:
        code=error.code if isinstance(error,UpgradeFailure) else {
            'validating_target':'UPGRADE_TARGET_INVALID','validating_package':'UPGRADE_PACKAGE_INVALID',
            'installation_preflight':'UPGRADE_PREFLIGHT_FAILED'}.get(state['stage'],'UPGRADE_FAILED')
        if isinstance(error,ValueError) and re.match(r'^[A-Z][A-Z0-9_]+:',str(error)):
            code=str(error).split(':',1)[0]
        raise UpgradeFailure(code,str(error),state,{**state.get('path_resolution', {}), **getattr(error,'diagnostics',{'exception':exception_details(error),'error_type':type(error).__name__,'errno':getattr(error,'errno',None),'winerror':getattr(error,'winerror',None)})}) from error


def installation_target(target, state):
    supplied = Path(target).absolute()
    resolved = supplied.resolve()
    diagnostics = {'provided_directory': str(supplied), 'resolved_directory': str(resolved),
                   'aliasing_kind': 'none', 'automatic_retry': False}
    state['path_resolution'] = diagnostics
    # Check the supplied spelling and EVERY ancestor before normalization. An
    # 8.3 name denotes the same directory; a junction can redirect future writes.
    for ancestor in (supplied, *supplied.parents):
        if ancestor.is_symlink() or getattr(ancestor, 'is_junction', lambda: False)() or (
                ancestor.exists() and getattr(ancestor.stat(follow_symlinks=False), 'st_file_attributes', 0) & 0x400):
            diagnostics.update(aliasing_kind='reparse_point', reparse_directory=str(ancestor))
            raise UpgradeFailure('UPGRADE_TARGET_INVALID', '目标路径含链接或联接点，拒绝升级；请核对解析后的真实安装目录并显式重新预检。', diagnostics=diagnostics)
    if not supplied.is_dir():
        raise UpgradeFailure('UPGRADE_TARGET_MISSING', '目标安装目录不存在；请核对 TargetDir。', diagnostics=diagnostics)
    if resolved != supplied:
        if not resolved.is_dir() or not supplied.samefile(resolved):
            diagnostics['aliasing_kind'] = 'unverified_alias'
            raise UpgradeFailure('UPGRADE_TARGET_INVALID', 'Aliased installation root refused；无法证明输入路径与解析后目录为同一目录，请人工核对。', diagnostics=diagnostics)
        diagnostics['aliasing_kind'] = 'same_directory_spelling'
    diagnostics['canonical_directory_used'] = True
    state['target_directory'] = str(resolved)
    return resolved


def managed_history_review(target):
    """Upgrade advisory only: never move records, dispatch CAD or infer exit."""
    folder=target/'runs/dialogue'
    result={'scope':'saved_task_inventory_not_native_admission','unfinished_tasks':[],
            'unreadable_records':[],'scan_complete':True,'records_modified':False,
            'instruction':'升级不清除旧任务。AI在正式MCP中读取列出的task_id，按资源证据及必要确认收尾；不要搬走任务目录或重放写入。'}
    if not folder.exists():return result
    if folder.is_symlink() or getattr(folder,'is_junction',lambda:False)():
        result.update(scan_complete=False,reason='linked_history_not_read');return result
    for i,path in enumerate(folder.glob('task-*/任务状态.json')):
        if i>=256:result.update(scan_complete=False,reason='history_scan_budget');break
        try:
            if path.is_symlink() or path.parent.is_symlink() or getattr(path.parent,'is_junction',lambda:False)():raise ValueError('linked_record')
            if path.stat().st_size>4000000:raise ValueError('record_read_budget')
            task=json.loads(path.read_text('utf-8-sig'))
            if task.get('closed') is not True:
                result['unfinished_tasks'].append({'task_id':task.get('task_id'),'phase':task.get('phase'),
                    'native_outcome':'not_inferred_from_snapshot',
                    'next_action':{'tool':'get_mechanism_task','arguments':{'task_id':task.get('task_id')}}})
        except (OSError,ValueError,TypeError,AttributeError) as error:
            result['unreadable_records'].append({'path':str(path),'reason':type(error).__name__})
            result['scan_complete']=False
    return result


def _upgrade(package,target,python,solidworks_dir,dry_run,install,state,approved):
    target=installation_target(target,state)
    state['managed_task_history_review']=managed_history_review(target)
    if not (target/'motion_server.py').is_file() or not (target/'executor').is_dir():raise UpgradeFailure('UPGRADE_TARGET_NOT_INSTALLATION','所选目录不是可识别的 MCP 安装目录。')
    reject_links(target,target)
    # Check every destination and its ancestors before changing any source file.
    state['stage']='validating_package'
    manifest,contents,digest=package_files(package)
    for name in contents:reject_links(target/safe_relative(name),target)
    for protected in ('.venv','runs','experiments','upgrade-backups','executor/bin'):reject_links(target/protected,target)
    state['stage']='checking_local_sources'
    review=state['local_sources']=local_sources(target,contents,digest,approved)
    state['stage']='checking_python_file_api'
    require_file_api(state,target)
    plan={'version':manifest['version'],'zip_sha256':digest,'source_files':len(manifest['files']),'preserved_directories':['.venv','runs','experiments'],'dry_run':dry_run}
    state['stage']='installation_preflight'
    if install:
        plan['installation_preflight']=preflight(target,python,solidworks_dir)
        solidworks_dir=plan['installation_preflight']['solidworks_install_dir']
    else:
        plan['installation_preflight']={'prerequisites_checked':False,'scope':'source_only_install_false'}
    if install:
        state['stage']='checking_backup_hosts' if dry_run else 'retiring_backup_hosts'
        maintenance=audit_backup_hosts(target,target/'runs/host-maintenance'/uuid.uuid4().hex,apply=not dry_run)
        state['backup_host_review']=maintenance
        state['retired_host_tasks']=maintenance['retired_host_tasks']
        if maintenance['status']!='pass':
            raise UpgradeFailure('UPGRADE_BACKUP_HOSTS_REQUIRE_REVIEW','旧备份宿主仍活动、身份或原生结果未知，已保留证据；未写入安装源码。',diagnostics={'host_maintenance':maintenance})
    if dry_run:
        state['stage']='checking_installation_lease'
        with idle_installation(target):
            local_sources(target,contents,digest,approved)
            plan['executor_lease_available']=True
        return {**state,**plan,'stage':'dry_run_complete'}
    state['stage']='checking_installation_lease'
    with idle_installation(target):
        state['stage']='checking_python_file_api_under_lease'
        require_file_api(state,target)
        if install:
            state['stage']='installation_preflight_under_lease'
            preflight(target,python,solidworks_dir)
        state['stage']='checking_local_sources_under_lease'
        local_sources(target,contents,digest,approved)
        state['stage']='read_recovery_journal'
        journal=target/'runs/executor-state.json';before=journal.read_bytes() if journal.exists() else None
        state['stage']='creating_backup'
        backup=target/'upgrade-backups'/uuid.uuid4().hex;backup.mkdir(parents=True)
        state.update(plan,backup_directory=str(backup),backup_created=True,receipt_path=str(backup/'receipt.json'),rollback_verified=None,stage='backing_up')
        status=state
        def receipt(stage):
            status['stage']=stage
            temporary=backup/'receipt.tmp'
            try:
                temporary.write_text(json.dumps({**status,'receipt_stage_persisted':stage},ensure_ascii=False,indent=2),encoding='utf-8')
                temporary.replace(backup/'receipt.json')
            except (Exception,SystemExit,KeyboardInterrupt) as error:
                status['receipt_write_error']=str(error)
                status['receipt_write_error_details']=exception_details(error)
                raise
            status['receipt_stage_persisted']=stage
        receipt('backing_up')
        managed={n:target/safe_relative(n) for n in contents};existing=set()
        bin_dir=target/'executor/bin'
        for name in ('SwExecutor.exe','build-manifest.json','SolidWorks.Interop.sldworks.dll','SolidWorks.Interop.swconst.dll','SolidWorks.Interop.swmotionstudy.dll'):
            managed['executor/bin/'+name]=bin_dir/name
        if bin_dir.exists():
            for p in bin_dir.iterdir():
                reject_links(p,target)
                if p.is_file():managed[p.relative_to(target).as_posix()]=p
        for name,p in managed.items():
            reject_links(p,target)
            if p.exists() and not p.is_file():raise ValueError('Source destination is not a file: '+name)
        # A flat source tree would execute the old generation even if the new
        # scheduler has a path guard. Store original bytes as data instead.
        archive=backup/'managed-files.zip';index={}
        with zipfile.ZipFile(archive,'x',zipfile.ZIP_DEFLATED) as z:
            for name,p in managed.items():
                if not p.exists():continue
                blob=p.read_bytes();z.writestr(name,blob);existing.add(name)
                index[name]={'bytes':len(blob),'sha256':hashlib.sha256(blob).hexdigest()}
        marker={'kind':'clashmate_recovery_snapshot','format':'managed-source-zip-v1','executable_installation':False}
        (backup/'.clashmate-recovery-snapshot.json').write_text(json.dumps(marker),encoding='utf8')
        (backup/'backup-index.json').write_text(json.dumps(index,ensure_ascii=False,indent=2),encoding='utf8')
        state.update(backup_format='managed-source-zip-v1',backup_archive=str(archive),
            backup_archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
            backup_index_sha256=hashlib.sha256((backup/'backup-index.json').read_bytes()).hexdigest())
        read_backup(state)  # Validate every saved byte before modifying the installation.
        receipt('backup_complete')
        moved=[]
        try:
            status['target_mutation_started']=True
            status['installation_state']='changing_managed_files'
            if review['files']:
                receipt('quarantining_local_sources')
                (backup/'quarantine').mkdir()
                for row in review['files']:
                    path=target/row['path']
                    saved=backup/row['stored_as']
                    reject_links(path,target)
                    reject_links(saved,target)
                    if path.stat().st_nlink!=1 or file_digest(path)!=row['sha256'] or saved.exists():
                        raise ValueError('Local source changed: '+row['path'])
                    path.rename(saved)
                    moved.append((path,saved,row))
                    if file_digest(saved)!=row['sha256']:raise ValueError('Quarantine mismatch: '+row['path'])
            receipt('copying_sources')
            for name,data in contents.items():
                p=target/safe_relative(name);reject_links(p,target);p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data)
            verify(target)
            receipt('sources_verified')
            if install:
                receipt('installing_and_compiling')
                if not Path(python).is_file():raise ValueError('Specify an existing base Python runtime')
                command=['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(target/'install.ps1'),'-PythonPath',str(python)]
                if solidworks_dir:command+=['-SolidWorksInstallDir',solidworks_dir]
                subprocess.run(command,check=True,stdout=sys.stderr)
            final_integrity=verify(target)
            receipt('verifying_commit')
            after=journal.read_bytes() if journal.exists() else None
            if before!=after:raise RuntimeError('Recovery journal changed unexpectedly; preserve backup and inspect')
            status.update(committed=True,installation_state='upgraded',rollback_status='not_required',recovery_journal_unchanged=True,source_integrity_verified=True,final_source_files=final_integrity['source_files'],environment_scope='existing_venv_validated_by_install_not_snapshot_rollback',executor_compiled=install)
        except (Exception,SystemExit,KeyboardInterrupt) as error:
            # Restore originals first, then remove only newly introduced managed
            # files. A host denial never selects an alternate deletion API.
            status.update(failure_stage=status['stage'],rollback_attempted=True,rollback_status='unknown')
            rollback_errors=[];rollback_failures=[]
            def failed(operation,name,failure):
                detail={'operation':operation,'path':name,**exception_details(failure)}
                rollback_failures.append(detail)
                rollback_errors.append(operation+' '+str(name)+': '+detail['type']+': '+detail['message'])
            try:originals=read_backup(state)
            except (Exception,SystemExit,KeyboardInterrupt) as failure:originals={};failed('read_backup',str(backup),failure)
            for name,p in managed.items():
                if name not in existing:continue
                try:
                    reject_links(p,target)
                    write_restored_file(p,originals[name])
                except (Exception,SystemExit,KeyboardInterrupt) as failure:failed('restore_original',name,failure)
            for name,p in managed.items():
                if name in existing:continue
                try:
                    reject_links(p,target)
                    if p.is_file():p.unlink()
                except (Exception,SystemExit,KeyboardInterrupt) as failure:failed('remove_new_managed_file',name,failure)
            for name,p in managed.items():
                try:
                    reject_links(p,target)
                    if name in existing:
                        if p.read_bytes()!=originals[name]:raise RuntimeError('Restored bytes mismatch: '+name)
                    elif p.exists():raise RuntimeError('New managed file remains: '+name)
                except (Exception,SystemExit,KeyboardInterrupt) as failure:failed('verify_restoration',name,failure)
            for path,saved,row in reversed(moved):
                try:
                    reject_links(saved,target)
                    reject_links(path,target)
                    if path.exists() or file_digest(saved)!=row['sha256']:
                        raise ValueError('Review conflicting local source before restoration')
                    saved.rename(path)
                    if file_digest(path)!=row['sha256']:raise ValueError('Local source restoration mismatch')
                except (Exception,SystemExit,KeyboardInterrupt) as failure:failed('restore_local_source',row['path'],failure)
            try:journal_unchanged=(journal.read_bytes() if journal.exists() else None)==before
            except (Exception,SystemExit,KeyboardInterrupt) as journal_error:
                journal_unchanged=None;status['journal_observation_error']=str(journal_error)
                failed('observe_recovery_journal','runs/executor-state.json',journal_error)
            status.update(error=str(error),original_failure=exception_details(error),rollback_verified=not rollback_errors,rollback_errors=rollback_errors,rollback_failures=rollback_failures,
                          rollback_status='verified' if not rollback_errors else 'incomplete',installation_state='restored_managed_files' if not rollback_errors else 'mixed_or_unknown',
                          recovery_journal_unchanged=journal_unchanged)
            try:receipt('failed_rollback_verified' if not rollback_errors else 'failed_rollback_incomplete')
            except (Exception,SystemExit,KeyboardInterrupt) as failure:
                # Keep the last persisted receipt and the actual byte verdict.
                # The stdout envelope must not silently claim receipt success.
                raise UpgradeFailure('UPGRADE_RECOVERY_RECEIPT_FAILED','Upgrade failed; recovery receipt could not be persisted. Preserve backup and inspect byte verdict and receipt_write_error.',diagnostics={'receipt_failure':exception_details(failure)}) from failure
            raise UpgradeFailure('UPGRADE_FAILED_ROLLBACK_VERIFIED' if not rollback_errors else 'UPGRADE_FAILED_ROLLBACK_INCOMPLETE',
                                 'Upgrade failed; source/binary rollback verified; inspect receipt before retry' if not rollback_errors else 'Upgrade failed; rollback INCOMPLETE. Do not start MCP; preserve backup and receipt for manual repair') from error
        if install:
            try:status['post_upgrade_host_review']=audit_backup_hosts(target,target/'runs/host-maintenance'/uuid.uuid4().hex,apply=True)
            except (Exception,SystemExit,KeyboardInterrupt) as error:
                status['post_upgrade_host_review']={'status':'review_required','retired_host_tasks':[],
                    'reason':str(error),'exception':exception_details(error),'automatic_retry':False,'force_termination':False}
            status['retired_host_tasks']+=status['post_upgrade_host_review']['retired_host_tasks']
            status['host_cleanup_status']=status['post_upgrade_host_review']['status']
        else:status['host_cleanup_status']='not_requested_source_only_install_false'
        receipt('completed');return status


def read_backup(state):
    """Read-only byte verification; never extracts or executes snapshot files."""
    archive=Path(state['backup_archive']);index_path=archive.parent/'backup-index.json'
    reject_links(archive,archive.parent);reject_links(index_path,archive.parent)
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=state['backup_archive_sha256'] or hashlib.sha256(index_path.read_bytes()).hexdigest()!=state['backup_index_sha256']:
        raise ValueError('Recovery snapshot checksum mismatch')
    index=json.loads(index_path.read_text(encoding='utf8'));result={}
    with zipfile.ZipFile(archive) as z:
        if z.testzip() is not None or len(z.namelist())!=len(index) or set(z.namelist())!=set(index):raise ValueError('Recovery snapshot member mismatch')
        for name,row in index.items():
            safe_relative(name);blob=z.read(name)
            if len(blob)!=row['bytes'] or hashlib.sha256(blob).hexdigest()!=row['sha256']:raise ValueError('Recovery snapshot byte mismatch: '+name)
            result[name]=blob
    return result


def write_restored_file(path,data):
    path.write_bytes(data)

def main():
    # CLI wire contract is independent of Windows console code page or caller env.
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8',errors='strict')
    if hasattr(sys.stderr,'reconfigure'):sys.stderr.reconfigure(encoding='utf-8',errors='strict')
    parser=argparse.ArgumentParser();parser.add_argument('--package',required=True);parser.add_argument('--target',required=True);parser.add_argument('--python',required=True);parser.add_argument('--solidworks-install-dir',default='');parser.add_argument('--dry-run',action='store_true');parser.add_argument('--ascii-json',action='store_true',help='Escape non-ASCII JSON characters for legacy native-process capture');parser.add_argument('--quarantine-digest');args=parser.parse_args()
    try:result=upgrade(args.package,args.target,args.python,args.solidworks_install_dir,args.dry_run,quarantine_digest=args.quarantine_digest)
    except UpgradeFailure as error:print(json.dumps(error.payload(),ensure_ascii=args.ascii_json));return 1
    print(json.dumps({'ok':True,**result},ensure_ascii=args.ascii_json,indent=2));return 0
if __name__=='__main__':raise SystemExit(main())
