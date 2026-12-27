from __future__ import annotations

import concurrent.futures
import json
import subprocess
import threading
import uuid
from scripts.lease_access import open_lease_file, lock_lease_file, lease_diagnostics, lease_access_instruction
import os
import time
import ctypes
import re
import hashlib
import stat
import math
from pathlib import Path
from sw_mcp.startup import executor_diagnostics


class CadError(RuntimeError):
    def __init__(self, code: str, message: str, restoration_status: str = "unknown", diagnostics: dict | None = None, document_context_restoration_status: str = "not_required"):
        self.code = code
        self.restoration_status = restoration_status
        self.diagnostics = diagnostics or {}
        self.document_context_restoration_status = document_context_restoration_status
        super().__init__(message)


class Bridge:
    """Owns one executor. A timeout never implies that CAD has stopped."""

    LONG_OPERATIONS = frozenset({"_survey_connection_layers", "_select_connection_layer", "_verify_connection_layer", "_test_connection_parameter_readers", "_connection_reference_state", "_survey_assembly_connections", "_preview_assembly_connections", "_apply_assembly_connections", "_probe_assembly_connection_pose", "_test_connection_rollback", "_test_connection_suppression", "_test_connection_deletion", "_import_constraint_assembly", "_import_gear_assembly", "_survey_external_gear_pair", "_preview_external_gear_pair", "_apply_external_gear_pair", "_test_external_gear_rollback", "check_interference_during_motion", "run_parameter_search", "diagnose_gear_phase",
        "import_assembly", "run_user_study", "verify_motion_preservation", "replay_motion_frame", "_run_aperture_cycle", "_finish_aperture_cycle",
        "restore_model_checkpoint", "apply_mate", "create_motion_study", "convert_motion_study", "_preview_part_materials", "_apply_part_materials",
        "_preview_assembly_repair", "_apply_assembly_repair", "_preview_component_setup", "_apply_component_setup", "_test_component_setup_rollback",
        "_preview_multi_drive_replay", "_run_multi_drive_replay",
        "reset_study_time", "create_model_checkpoint", "probe_motion_compatibility", "_preview_gear_transmission", "_apply_gear_transmission", "_test_gear_transmission_rollback"})
    ASYNC_QUERIES = frozenset({"inspect_model", "list_mate_references", "list_drive_candidates"})
    RESTORATION_WAIT_S = 60

    def _bound_request_progress(self, request_id, operation, params, dispatched_at):
        """Offline progress bound to this dispatch, never a second native request."""
        job_id = params.get('job_id')
        if not isinstance(job_id, str) or not re.fullmatch(r'[a-f0-9]{32}', job_id):
            return {}
        try:
            mapping = json.loads((self.root/'runs/jobs'/(job_id+'.request.json')).read_text('utf-8'))
            observed = json.loads((self.root/'runs/progress'/(job_id+'.json')).read_text('utf-8'))
            if mapping != {'job_id':job_id, 'request_id':request_id, 'operation':operation}:
                return {}
            stamp = observed.get('updated_at')
            if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < dispatched_at or stamp > time.time()+1:
                return {}
            if observed.get('job_id') != job_id:
                return {}
            if operation in {'run_user_study','_run_aperture_cycle'}:
                # RunUserStudy progress carries job_id/run_id, not model_id.
                if params.get('run_id') != job_id or observed.get('run_id') != job_id:
                    return {}
            elif observed.get('model_id') != params.get('model_id') or observed.get('plan_id') != params.get('plan_id'):
                return {}
            return {k:observed.get(k) for k in ('stage','checkpoint_id','run_id','updated_at')}
        except (OSError, ValueError, TypeError, AttributeError):
            return {}

    def _record_restoration_wait(self, request_id, observation):
        folder = self.root/'runs/request-waits'
        folder.mkdir(parents=True, exist_ok=True)
        path = folder/(request_id+'.json')
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(observation, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)

    def _wait_budget(self, operation, params):
        queued_query = operation in self.ASYNC_QUERIES and isinstance(params.get("job_id"), str) and re.fullmatch(r"[a-f0-9]{32}", params["job_id"])
        return self.motion_scan_timeout if operation in self.LONG_OPERATIONS or queued_query else self.timeout

    def __init__(self, root: Path, timeout: float = 180, motion_scan_timeout: float | None = None):
        self.root = root
        self.timeout = timeout
        if motion_scan_timeout is None:
            value = float(os.environ.get("SW_MCP_LONG_OPERATION_WAIT_S", "600"))
            if not 60 <= value <= 3600 or not value < float("inf"):
                raise ValueError("SW_MCP_LONG_OPERATION_WAIT_S must be finite and between 60 and 3600 seconds")
            motion_scan_timeout = value
        self.motion_scan_timeout = motion_scan_timeout
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._pending: dict[str, concurrent.futures.Future] = {}
        self._process: subprocess.Popen | None = None
        self._startup = concurrent.futures.Future()
        self._quarantined_request: str | None = None
        self._log = None
        self._journal_lock = threading.Lock()
        self._journal_path = root / "runs" / "executor-state.json"
        self._owner_id = uuid.uuid4().hex
        self._lease = None
        self._reader_thread = None
        self._ever_dispatched = False
        self._selected_startup_pid = None

    def select_startup_session(self, selected):
        """Explicit pre-dispatch correction only. Never release recovery isolation."""
        if not isinstance(selected, str) or (selected.lower() != "auto" and (
                not re.fullmatch(r"[1-9][0-9]{0,9}", selected) or int(selected) > 2147483647)):
            raise CadError("INVALID_SOLIDWORKS_PID", "填写正整数PID字符串或auto。", "not_required")
        selected = selected.lower()
        with self._lock:
            admission = self.session_admission()
            if not admission['startup_selection_pre_dispatch_allowed']:
                raise CadError("STARTUP_SELECTION_NOT_ALLOWED", "当前连接不能重新选择实例；请求空闲与允许换实例是两项独立条件。省略solidworks_pid可读取原连接；prepare会自动交接已核实空闲的本宿主旧执行器。存在未知请求时仍须核对原请求及检查点。", "not_required", admission)
            previous = None
            if self._process is not None:
                if self._process.poll() is None or not self._startup.done():
                    raise CadError("COM_CONNECTION_PENDING", "旧启动进程尚未结束；未停止进程，请稍后核对。", "not_required")
                try:
                    previous = self._startup.result()
                except Exception as exc:
                    raise CadError("STARTUP_SELECTION_NOT_ALLOWED", "旧握手未提供明确连接失败，不能直接重建。", "not_required") from exc
                allowed = {"COM_SESSION_NOT_FOUND", "COM_SESSION_UNAVAILABLE", "COM_SESSION_ID_MISMATCH", "INVALID_SOLIDWORKS_PID", "AMBIGUOUS_COM_SESSION", "AUTO_SESSION_INVENTORY_UNAVAILABLE", "AUTO_SESSION_IDENTITY_CHANGED"}
                if not isinstance(previous, dict) or previous.get("protocol_version") != 1 or previous.get("ready") is not False or previous.get("error", {}).get("code") not in allowed:
                    raise CadError("STARTUP_SELECTION_NOT_ALLOWED", "只有明确的首次连接失败可显式纠正；不重置成功握手或协议异常。", "not_required")
                if self._reader_thread is not None:
                    self._reader_thread.join(timeout=1)
                    if self._reader_thread.is_alive():
                        raise CadError("COM_CONNECTION_PENDING", "旧握手读取尚未结束，请稍后重试。", "not_required")
            self._acquire_lease()
            folder = self.root / "runs" / "startup-selections"
            try:
                current = folder
                while current != self.root:
                    if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
                        raise OSError("Linked startup audit directory refused")
                    if current.parent == current:
                        raise OSError("Startup audit directory outside installation")
                    current = current.parent
                folder.mkdir(exist_ok=True)
                record = {"schema_version": 1, "owner_id": self._owner_id, "selected": selected, "previous_selected": self._selected_startup_pid or os.environ.get("SW_MCP_PROCESS_ID"), "previous_handshake": previous, "cad_requests_dispatched": False, "client_config_changed": False, "time": time.time()}
                (folder / (uuid.uuid4().hex + ".json")).write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            except OSError as exc:
                raise CadError("STARTUP_SELECTION_AUDIT_FAILED", "无法记录连接选择审计，未改变选择。", "not_required") from exc
            if self._process is not None:
                for stream in (self._process.stdin, self._process.stdout):
                    if stream is not None:
                        stream.close()
                if self._log is not None:
                    self._log.close()
                self._process = None
                self._log = None
                self._startup = concurrent.futures.Future()
                self._reader_thread = None
            self._selected_startup_pid = selected
            return {"selection": selected, "client_config_changed": False}

    def session_admission(self, state=None):
        """Offline connection facts; idle never grants permission to switch CAD."""
        state = self.recovery_state() if state is None else state
        with self._state_lock:
            pending = len(self._pending)
            quarantined = self._quarantined_request
        process = self._process
        reasons = []
        if self._ever_dispatched: reasons.append('connection_already_used')
        if pending: reasons.append('requests_pending')
        if quarantined: reasons.append('request_quarantined')
        if state.get('recovery_required'): reasons.append('recovery_required')
        if state.get('journal_derived_fields_consistent') is False: reasons.append('journal_inconsistent')
        pre_dispatch_allowed=not reasons
        if process is not None and not reasons:
            if process.poll() is None or not self._startup.done():reasons.append('startup_process_not_finished')
            else:
                try:hello=self._startup.result() if not self._startup.cancelled() else None
                except Exception:hello=None
                allowed={'COM_SESSION_NOT_FOUND','COM_SESSION_UNAVAILABLE','COM_SESSION_ID_MISMATCH','INVALID_SOLIDWORKS_PID','AMBIGUOUS_COM_SESSION','AUTO_SESSION_INVENTORY_UNAVAILABLE','AUTO_SESSION_IDENTITY_CHANGED'}
                if not isinstance(hello,dict) or hello.get('protocol_version')!=1 or hello.get('ready') is not False or not isinstance(hello.get('error'),dict) or hello['error'].get('code') not in allowed:
                    reasons.append('startup_outcome_not_correctable')
        return {'startup_selection_allowed': not reasons, 'startup_selection_pre_dispatch_allowed':pre_dispatch_allowed,
                'startup_selection_blockers': reasons,
                'cad_requests_dispatched': self._ever_dispatched, 'pending_requests': pending,
                'quarantined_request': quarantined, 'retained_executor_pid': process.pid if process is not None else None,
                'retained_executor_state': ('running' if process.poll() is None else 'exited') if process is not None else 'not_started',
                'journal_owner_matches': state.get('owner_id') == self._owner_id if state.get('owner_id') else None,
                'journal_executor_matches': state.get('executor_pid') == process.pid if process is not None and state.get('executor_pid') else None,
                'last_operation': state.get('operation'), 'last_request_updated_at': state.get('updated_at'),
                'stale_after_upgrade': None, 'ownership_scope': 'retained_bridge_not_client_conversation',
                'native_calls': False}

    def managed_admission(self,state):
        facts=self.session_admission(state)
        blocked=(state.get('status')!='idle' or state.get('recovery_required')
                 or not state.get('journal_derived_fields_consistent',True)
                 or facts['pending_requests'] or facts['quarantined_request'])
        status='no_retained_executor'
        if blocked:status='request_state_blocked'
        elif self._process is not None:
            try:hello=self._startup.result() if self._startup.done() else None
            except Exception:hello=None
            ready=(isinstance(hello,dict) and hello.get('protocol_version')==1 and hello.get('ready') is True
                   and type(hello.get('process_id')) is int and hello['process_id']>0)
            status='retained_identity_unverified'
            if self._lease is not None:
                if facts['retained_executor_state']=='exited' and facts['startup_selection_allowed'] and self._retryable_startup_failure():
                    status='failed_startup_retirable'
                elif ready and (not self._ever_dispatched or (facts['journal_owner_matches'] and
                    facts['journal_executor_matches'] and state.get('solidworks_pid')==hello['process_id'])):
                    status='retained_idle_eligible'
        return dict(status=status,scope='legacy_bridge_only_rechecked_before_prepare',native_calls=False,
                    blocked=status in ('request_state_blocked','retained_identity_unverified'))

    def _acquire_lease(self):
        """OS releases the journal lease if its Python owner crashes."""
        if self._lease is not None:
            return
        directory = self.root / "runs"
        lease = None
        try:
            directory.mkdir(parents=True, exist_ok=True)
            lease = open_lease_file(directory / "executor-owner.lock")
            if lease.seek(0, 2) == 0:
                lease.write(b"0")
                lease.flush()
            lease.seek(0)
        except OSError as exc:
            if lease is not None:
                lease.close()
            diagnostics = {**executor_diagnostics(self.root / "executor/bin/SwExecutor.exe", stage="open_lease", error=exc),
                           **lease_diagnostics(directory / 'executor-owner.lock', exc, 'open_lease')}
            busy = diagnostics['sharing_conflict_proven']
            raise CadError("MCP_OWNER_ALREADY_RUNNING" if busy else "MCP_LEASE_UNAVAILABLE",
                           "锁文件存在原生共享冲突；请停用相关安装目录的服务或检查占用句柄后显式重试，持有者身份未证明。" if busy else
                           "无法打开或初始化服务锁；"+lease_access_instruction(),
                           "not_required", diagnostics) from exc
        try:
            lock_lease_file(lease)
        except OSError as exc:
            lease.close()
            diagnostics = lease_diagnostics(directory / 'executor-owner.lock', exc, 'lock_lease')
            busy = diagnostics['occupied_proven'] or (os.name != 'nt' and isinstance(exc, BlockingIOError))
            raise CadError("MCP_OWNER_ALREADY_RUNNING" if busy else "MCP_LEASE_UNAVAILABLE",
                           "服务锁存在原生锁冲突；请停用相关服务后显式重试，持有者身份未证明。" if busy else "获取服务锁失败；"+lease_access_instruction(),
                           "not_required", diagnostics) from exc
        self._lease = lease

    @staticmethod
    def _validate_hello(hello):
        if not isinstance(hello, dict):
            raise CadError("PROTOCOL_MISMATCH", "执行器握手格式不匹配。", "not_required")
        if hello.get("error"):
            error = hello["error"]
            raise CadError(error.get("code", "COM_CONNECTION_FAILED"), error.get("message", "COM connection failed"), "not_required", error.get("diagnostics"))
        if hello.get("protocol_version") != 1 or hello.get("ready") is not True:
            raise CadError("PROTOCOL_MISMATCH", "执行器版本不匹配。", "not_required")
        pid = hello.get("process_id")
        if type(pid) is not int or pid <= 0:
            raise CadError("COM_IDENTITY_MISSING", "执行器未提供有效 SolidWorks PID；请求没有发送。", "not_required")
        return hello

    def recovery_state(self) -> dict:
        with self._journal_lock:
            if not self._journal_path.exists():
                return {"status": "idle", "recovery_required": False}
            try:
                state = json.loads(self._journal_path.read_text(encoding="utf-8"))
                if not isinstance(state, dict) or state.get("status") not in {"idle", "active", "unknown"}:
                    raise ValueError("Invalid journal")
            except (ValueError, OSError):
                return {"status": "unreadable", "recovery_required": True}
            own_active = state["status"] == "active" and state.get("owner_id") == self._owner_id
            expected_dispatch = {"idle": "completed", "active": "dispatching", "unknown": "unconfirmed"}[state["status"]]
            recovery_consistent = state.get("recovery_required", state["status"] != "idle") == (state["status"] != "idle")
            dispatch_consistent = state.get("dispatch_state", expected_dispatch) == expected_dispatch
            return {**state, "recovery_required": state["status"] != "idle",
                    "dispatch_state": expected_dispatch, "response_schema_version": 4,
                    "journal_schema_version": state.get("schema_version"),
                    "journal_derived_fields_consistent": recovery_consistent and dispatch_consistent,
                    "recovery_field_consistent": recovery_consistent,
                    "dispatch_field_consistent": dispatch_consistent,
                    "observed_dispatch_state": state.get("dispatch_state"),
                    "current_request_state": expected_dispatch,
                    "state_scope": "current_owner_request_in_progress" if own_active else "idle" if state["status"] == "idle" else "prior_or_unknown_operation",
                    "requires_checkpoint_restore": state["status"] != "idle" and not own_active,
                    "cad_request_policy": "wait_for_current_request" if own_active else "available" if state["status"] == "idle" else "recovery_only"}

    def _journal(self, state):
        with self._journal_lock:
            state = {k: v for k, v in state.items() if k not in {"state_scope", "requires_checkpoint_restore", "cad_request_policy", "journal_derived_fields_consistent", "recovery_field_consistent", "dispatch_field_consistent", "observed_dispatch_state", "current_request_state", "response_schema_version", "journal_schema_version"}}
            state = {**state, "recovery_required": state.get("status") != "idle", "schema_version": 3,
                     "dispatch_state": {"idle": "completed", "active": "dispatching", "unknown": "unconfirmed"}.get(state.get("status"), "unconfirmed")}
            self._journal_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._journal_path.with_name(self._journal_path.name + "." + uuid.uuid4().hex + ".tmp")
            temporary.write_text(json.dumps({**state, "updated_at": time.time()}, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self._journal_path)

    def get_request_result(self, request_id):
        """Offline terminal response, including replies received after a timeout."""
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{32}", request_id):
            raise CadError("INVALID_REQUEST_ID", "请求标识无效。", "not_required")
        path = self.root / "runs" / "requests" / (request_id + ".json")
        if not path.exists():
            return None
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            payload = record["response"]
            digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
            if record["request_id"] != request_id or payload["id"] != request_id or digest != record["response_sha256"]:
                raise ValueError("Response identity or hash mismatch")
            return record
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise CadError("REQUEST_RESULT_INVALID", "最终响应文件无法核验；保留未知状态，不重新执行写操作。", diagnostics={"request_id": request_id}) from exc

    def _persist_response(self, state, response):
        identifier = state["request_id"]
        if not re.fullmatch(r"[a-f0-9]{32}", identifier):
            raise ValueError("Invalid response identity")
        result = response.get("result")
        record = {"request_id": identifier, "operation": state.get("operation"), "params": state.get("params"),
                  "model_id": state.get("model_id"), "owner_id": state.get("owner_id"), "received_at": time.time(),
                  "response": response, "response_sha256": hashlib.sha256(json.dumps(response, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()}
        folder = self.root / "runs" / "requests"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (identifier + ".json")
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)
        if state.get("operation") == "preview_mate" and response.get("ok") and isinstance(result, dict):
            plan, model = result.get("plan_id"), result.get("model_id")
            if not isinstance(plan, str) or not re.fullmatch(r"[a-f0-9]{32}", plan) or model != state.get("model_id"):
                raise ValueError("Invalid mate plan identity")
            folder = self.root / "runs" / "mate-plan-bindings"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / (plan + ".json")
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps({"plan_id": plan, "model_id": model, "owner_id": self._owner_id,
                                       "executor_pid": state.get("executor_pid"), "request_id": identifier}), encoding="utf-8")
            temp.replace(path)

    def _mate_model(self, params):
        plan = params.get("plan_id")
        if not isinstance(plan, str) or not re.fullmatch(r"[a-f0-9]{32}", plan):
            raise CadError("INVALID_MATE_PLAN_ID", "配合方案标识无效，请先预览。", "not_required")
        try:
            binding = json.loads((self.root / "runs" / "mate-plan-bindings" / (plan + ".json")).read_text(encoding="utf-8"))
            model = binding["model_id"]
            if binding["plan_id"] != plan or binding["owner_id"] != self._owner_id or binding["executor_pid"] != self._process.pid or not re.fullmatch(r"user_[a-f0-9]{32}", model):
                raise ValueError("Plan belongs to another session")
            if params.get("model_id") and params["model_id"] != model:
                raise ValueError("Model mismatch")
            return model
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise CadError("MATE_PLAN_NOT_BOUND", "配合方案绑定生成它的 MCP 服务会话。服务重启或切换客户端后，请重新 preview_mate 并确认新方案；不能重复未知写操作。", "not_required", {"plan_id": plan, "required_tool": "preview_mate"}) from exc

    @staticmethod
    def _pid_alive(pid):
        if not isinstance(pid, int) or pid <= 0:
            return True  # Missing identity cannot authorize recovery.
        if os.name == "nt":
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.restype = ctypes.c_void_p
            kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                return ctypes.get_last_error() != 87  # Access denied remains blocked.
            try:
                code = ctypes.c_ulong()
                return not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value == 259
            finally:
                kernel.CloseHandle(handle)
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    @property
    def cad_operation_state(self) -> str:
        with self._state_lock:
            if self._quarantined_request:
                return "unknown_after_timeout"
            if self._process and self._process.poll() is not None:
                return "executor_lost"
            return "available"

    def _start(self):
        self._acquire_lease()
        if self._process is not None:
            if self._process.poll() is not None:
                if not self._retryable_startup_failure():
                    raise CadError("EXECUTOR_LOST", "执行器已退出；确认 SolidWorks 状态后重启 MCP 服务。")
                if self._reader_thread is not None:
                    self._reader_thread.join(timeout=1)
                    if self._reader_thread.is_alive():
                        raise CadError("COM_CONNECTION_PENDING", "旧启动响应仍在结束；请稍后重试连接。", "not_required")
                for stream in (self._process.stdin, self._process.stdout):
                    if stream is not None:
                        stream.close()
                if self._log is not None:
                    self._log.close()
                self._process = None
                self._startup = concurrent.futures.Future()
                self._reader_thread = None
            else:
                if not self._startup.done():
                    raise CadError("COM_CONNECTION_PENDING", "执行器尚未确认 COM 连接完成，不接受 CAD 操作。")
                self._validate_hello(self._startup.result())
                return
        exe = self.root / "executor" / "bin" / "SwExecutor.exe"
        try:
            if not stat.S_ISREG(exe.stat().st_mode):
                raise CadError("EXECUTOR_NOT_BUILT", "执行器路径不是文件；先运行 executor/build.ps1 编译。", "not_required", executor_diagnostics(exe, stage="inspect"))
        except FileNotFoundError as exc:
            raise CadError("EXECUTOR_NOT_BUILT", "执行器不存在；先运行 executor/build.ps1 编译。", "not_required", executor_diagnostics(exe, stage="inspect", error=exc)) from exc
        except OSError as exc:
            code = "EXECUTOR_ACCESS_DENIED" if isinstance(exc, PermissionError) else "EXECUTOR_START_FAILED"
            raise CadError(code, "无法检查执行器文件；核对路径权限并保留原始错误。", "not_required", executor_diagnostics(exe, stage="inspect", error=exc)) from exc
        try:
            (self.root / "runs").mkdir(exist_ok=True)
            self._log = (self.root / "runs" / "executor.log").open("a", encoding="utf-8")
        except OSError as exc:
            raise CadError("EXECUTOR_LOG_UNAVAILABLE", "无法创建执行器日志；请检查安装目录的写权限。", "not_required", executor_diagnostics(exe, stage="open_log", error=exc)) from exc
        try:
            selection_env = {**os.environ, "SW_MCP_PROCESS_ID": self._selected_startup_pid} if self._selected_startup_pid is not None else None
            self._process = subprocess.Popen(
                [str(exe)], cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=self._log, text=True, encoding="utf-8", bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env=selection_env,
            )
        except OSError as exc:
            code = "EXECUTOR_NOT_BUILT" if isinstance(exc, FileNotFoundError) else "EXECUTOR_ACCESS_DENIED" if isinstance(exc, PermissionError) else "EXECUTOR_START_FAILED"
            message = "启动时未找到执行器或工作目录；核对路径后重新编译。" if isinstance(exc, FileNotFoundError) else "执行器启动被拒绝；检查权限和宿主运行限制，保留诊断。" if isinstance(exc, PermissionError) else "执行器启动失败；请查看原始系统错误。"
            diagnostics = executor_diagnostics(exe, stage="launch", error=exc)
            try:
                self._log.write(json.dumps({"startup_error": code, "diagnostics": diagnostics}, ensure_ascii=False) + "\n")
            except OSError:
                pass
            finally:
                self._log.close()
                self._log = None
            raise CadError(code, message, "not_required", diagnostics) from exc
        self._reader_thread = threading.Thread(target=self._read, daemon=True, name="cad-responses")
        self._reader_thread.start()
        try:
            hello = self._startup.result(timeout=20)
        except concurrent.futures.TimeoutError as exc:
            raise CadError("COM_CONNECTION_TIMEOUT", "未能连接桌面会话中的 SolidWorks；检查软件状态及执行器会话。") from exc
        try:
            self._validate_hello(hello)
        except CadError as exc:
            if exc.code in {"COM_SESSION_NOT_FOUND", "COM_SESSION_UNAVAILABLE", "AMBIGUOUS_COM_SESSION", "INVALID_SOLIDWORKS_PID", "COM_SESSION_ID_MISMATCH"}:
                owner_env = os.environ.get("SW_MCP_PROCESS_ID")
                source = "bridge_selected_startup_pid" if self._selected_startup_pid is not None else ("owner_process_env" if "SW_MCP_PROCESS_ID" in os.environ else "unset")
                enriched = dict(exc.diagnostics) if isinstance(exc.diagnostics, dict) else {}
                enriched.update({
                    "bridge_selected_startup_pid": self._selected_startup_pid,
                    "owner_env_sw_mcp_process_id": owner_env,
                    "effective_sw_mcp_process_id": self._selected_startup_pid if self._selected_startup_pid is not None else owner_env,
                    "selection_source": source,
                })
                raise CadError(exc.code, str(exc), exc.restoration_status, enriched, exc.document_context_restoration_status) from exc
            raise

    def _retryable_startup_failure(self):
        """Retry only an explicit no-session handshake, before any request dispatch."""
        if self._ever_dispatched or self._pending or self._quarantined_request or self.recovery_state()["recovery_required"]:
            return False
        if not self._startup.done() or self._startup.cancelled():
            return False
        try:
            hello = self._startup.result()
        except Exception:
            return False
        return (isinstance(hello, dict) and hello.get("protocol_version") == 1 and hello.get("ready") is False
                and isinstance(hello.get("error"), dict)
                and hello["error"].get("code") in {"COM_SESSION_NOT_FOUND", "COM_SESSION_UNAVAILABLE"})

    def reconcile_missing_identity(self, *, model_id: str, checkpoint_id: str, solidworks_pid: int, journal_sha256: str, operation_ended_confirmed: bool):
        """Manual CLI only: bind unknown identity, then verify a real checkpoint restore."""
        if operation_ended_confirmed is not True:
            raise CadError("MANUAL_RECONCILIATION_REQUIRED", "须由操作者确认旧操作已经结束；不能以超时或通信失败替代该确认。")
        with self._lock:
            self._acquire_lease()
            raw = self._journal_path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != journal_sha256.lower():
                raise CadError("RECOVERY_JOURNAL_CHANGED", "请求日志已经改变，请重新检查，不能覆盖新记录。")
            state = self.recovery_state()
            if not state["recovery_required"] or type(state.get("solidworks_pid")) is int and state["solidworks_pid"] > 0:
                raise CadError("RECONCILIATION_NOT_APPLICABLE", "仅允许核对历史缺失 SolidWorks PID 的隔离记录。")
            old_executor = state.get("executor_pid")
            if type(old_executor) is not int or old_executor <= 0 or self._pid_alive(old_executor):
                raise CadError("PREVIOUS_EXECUTOR_ALIVE", "旧执行器仍存活或身份无法核实，不允许人工绑定。")
            target = state.get("model_id") or state.get("params", {}).get("model_id")
            if target and target != model_id:
                raise CadError("RECOVERY_MODEL_MISMATCH", "必须恢复故障记录中的同一模型。")
            if not re.fullmatch(r"user_[a-f0-9]{32}", model_id) or not re.fullmatch(r"[a-f0-9]{32}", checkpoint_id):
                raise CadError("INVALID_CHECKPOINT_ID", "必须指定登记模型和有效检查点。")
            model_folder = self.root / "experiments" / "user_assemblies" / model_id[5:]
            model = json.loads((model_folder / "model.json").read_text(encoding="utf-8"))
            checkpoint = json.loads((model_folder / "checkpoints" / checkpoint_id / "checkpoint.json").read_text(encoding="utf-8"))
            if model.get("Id") != model_id or checkpoint.get("model_id") != model_id:
                raise CadError("RECOVERY_MODEL_MISMATCH", "检查点不属于指定登记模型。")
            self._start()  # Native global mutex also rejects another installation's executor.
            hello = self._validate_hello(self._startup.result())
            if type(solidworks_pid) is not int or hello["process_id"] != solidworks_pid:
                raise CadError("RECOVERY_SESSION_MISMATCH", "已连接 SolidWorks PID 与操作者核对的实例不同；请先读取 get_recovery_state 并核对实际实例，再传入对应的 solidworks_pid。此分支不能靠 allow_replacement_session 或首次连接选择入口放行；若连错实例，保留 unknown 日志并停用服务，重新配置 SW_MCP_PROCESS_ID 后再按恢复流程核对。", diagnostics={"required_param": "solidworks_pid", "provided_solidworks_pid": solidworks_pid, "connected_solidworks_pid": hello["process_id"], "next_tool": "get_recovery_state", "automatic_replacement": False})
            archive = self.root / "runs" / "recovery-audit" / (journal_sha256 + ".json")
            archive.parent.mkdir(parents=True, exist_ok=True)
            if not archive.exists():
                archive.write_bytes(raw)
            self._journal({**state, "status": "unknown", "model_id": model_id, "solidworks_pid": solidworks_pid,
                           "manual_identity_reconciliation": {"operation_ended_confirmed_by_operator": True, "previous_journal_sha256": journal_sha256, "previous_journal_archive": str(archive), "observed_solidworks_pid": hello["process_id"], "checkpoint_id": checkpoint_id}})
        # Do not set idle. Only the verified restore response can lift quarantine.
        return self.request("restore_model_checkpoint", model_id=model_id, checkpoint_id=checkpoint_id)

    def _annotate_constraint_review(self, value):
        """Advisory evidence, computed once before persisting terminal replies."""
        if not isinstance(value, dict) or not isinstance(value.get('components'), list) or not isinstance(value.get('mates'), list):
            return value
        from sw_mcp import assembly_constraints
        from sw_mcp.conversation import core
        try:
            report = assembly_constraints.analyze(value['components'], value['mates'],
                inventory_complete=all(c.get('suppressed') is False and c.get('loaded') is True and not c.get('subassembly') and not c.get('speedpak') for c in value['components']),
                structural_relations=value.get('structural_relations'))
            if report['status'] == 'unsupported_inventory':
                return {**value, 'assembly_constraint_review': report}
            path = self.root/'runs'/'constraint-reviews'/(report['input_sha256']+'.json')
            core.no_links(path)
            core.write(path, report)
            return {**value, 'assembly_constraint_review': {
                **assembly_constraints.summary(report),
                'evidence_artifact': {'path': str(path), 'sha256': core.digest(path)},
                'CAD_calls_added': 0, 'scope': 'saved_native_inspection_no_additional_CAD_dispatch',
            }}
        except (OSError, ValueError, TypeError, KeyError, AttributeError, core.StopBatch) as error:
            # A report or artifact failure must not erase the native response,
            # quarantine a successful query or invite a repeated CAD operation.
            return {**value, 'assembly_constraint_review': {
                'status': 'analysis_unavailable', 'error': type(error).__name__,
                'native_inspection_preserved': True, 'write_dispatched': False,
                'motion_verified': False, 'automatic_CAD_retry': False,
            }}

    def _read(self):
        try:
            assert self._process and self._process.stdout
            for line in self._process.stdout:
                response = json.loads(line.lstrip("\ufeff"))
                if "ready" in response:
                    self._startup.set_result(response)
                    continue
                request_id = response.get("id")
                with self._state_lock:
                    future = self._pending.get(request_id)
                state = self.recovery_state()
                if request_id == state.get("request_id") and state.get("owner_id") == self._owner_id:
                    if state.get('operation') == 'inspect_model' and response.get('ok'):
                        response['result'] = self._annotate_constraint_review(response.get('result'))
                    restoration = response.get("error", {}).get("restoration_status", "not_required")
                    if response.get("error", {}).get("code") == "COM_CALL_FAILED" and restoration == "not_required":
                        restoration = "unknown"
                        response["error"]["restoration_status"] = "unknown"
                    if response.get("ok") and isinstance(response.get("result"), dict):
                        value = response["result"]
                        restoration = value.get("restoration_status", value.get("restoration", {}).get("status", "not_required"))
                    self._persist_response(state, response)
                    if state.get("recovering") and (not response.get("ok") or response.get("result", {}).get("restoration_status") != "restored"):
                        self._journal({**state["previous_state"], "status": "unknown", "last_recovery_error": response.get("error"), "last_response_request_id": request_id})
                    else:
                        if state.get("operation") == "probe_motion_compatibility" and restoration in {"unknown", "pending"}:
                            details = response.get("error", {}).get("diagnostics", {}).get("details") or {}
                            affected = details.get("affected_model_id")
                            if isinstance(affected, str) and re.fullmatch(r"user_[a-f0-9]{32}", affected):
                                state = {**state, "original_request_model_id": state.get("model_id"), "model_id": affected}
                        self._journal({**state, "status": "unknown" if restoration in {"unknown", "pending"} else "idle", "restoration_status": restoration, "last_response_request_id": request_id})
                with self._state_lock:
                    if future is not None:
                        future.set_result(response)
                    self._pending.pop(request_id, None)
                    if request_id == self._quarantined_request:
                        self._quarantined_request = None
        except Exception as exc:
            error = CadError("EXECUTOR_PROTOCOL_ERROR", f"执行器响应无法解析：{type(exc).__name__}")
        else:
            error = CadError("EXECUTOR_LOST", "执行器已退出；CAD 操作是否停止需要确认。")
        if not self._startup.done():
            self._startup.set_exception(error)
        with self._state_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for future in pending:
            if not future.done():
                future.set_exception(error)

    def _retire_dead_cad_executor_for_replacement(self, state):
        """EOF-retire a retained executor bound to an exited SolidWorks PID without touching the journal."""
        if self._process is None:
            return False
        if self._pending or self._quarantined_request is not None:
            return False
        prev_sw = state.get("solidworks_pid")
        if type(prev_sw) is not int or prev_sw <= 0 or self._pid_alive(prev_sw):
            return False
        proc = self._process
        if proc.poll() is None:
            try:
                if proc.stdin and not proc.stdin.closed:
                    proc.stdin.close()
                proc.wait(timeout=8)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise CadError(
                    "PREVIOUS_EXECUTOR_ALIVE",
                    "旧执行器未能通过 EOF 退出，未强杀并保留现场。",
                    "unknown",
                    {"previous_executor_pid": proc.pid, "previous_solidworks_pid": prev_sw, "force_kill": False, "error": type(exc).__name__},
                ) from exc
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=2)
            if self._reader_thread.is_alive():
                raise CadError(
                    "PREVIOUS_EXECUTOR_ALIVE",
                    "旧执行器响应读取线程尚未结束，未启动替代会话并保留现场。",
                    "unknown",
                    {"previous_executor_pid": proc.pid, "previous_solidworks_pid": prev_sw, "force_kill": False},
                )
        for stream in (proc.stdin, proc.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        if self._log is not None:
            try:
                self._log.close()
            except OSError:
                pass
            self._log = None
        self._process = None
        self._startup = concurrent.futures.Future()
        self._reader_thread = None
        return True

    def request(self, operation: str, **params):
        with self._lock:
            self._acquire_lease()
            state = self.recovery_state()
            recovering = operation in {"restore_checkpoint", "restore_model_checkpoint"} and state["recovery_required"]
            if self.cad_operation_state == "unknown_after_timeout":
                raise CadError("CAD_BUSY_AFTER_TIMEOUT", "上次调用超时，尚未确认 CAD 操作结束；暂不接受新 CAD 调用。")
            if recovering and operation == "restore_checkpoint" and state.get("model_id"):
                raise CadError("RECOVERY_MODEL_MISMATCH", "通用模型故障须使用该模型的 restore_model_checkpoint，不能用专用机构检查点解除隔离。")
            if recovering and operation == "restore_model_checkpoint":
                target = state.get("model_id") or state.get("params", {}).get("model_id")
                if target and target != params.get("model_id"):
                    raise CadError("RECOVERY_MODEL_MISMATCH", "恢复必须针对故障请求的同一登记模型，不能用其他模型的检查点解除隔离。")
            if state["recovery_required"]:
                if not recovering:
                    raise CadError("RECOVERY_REQUIRED", "存在未确认结束的请求记录；先检查恢复状态，再恢复已登记实验检查点。")
                owned_idle = self._process is not None and self._process.pid == state.get("executor_pid") and not self._pending and self._quarantined_request is None
                if not owned_idle and self._pid_alive(state.get("executor_pid")):
                    raise CadError("PREVIOUS_EXECUTOR_ALIVE", "前一执行器仍存活或身份无法核实，拒绝并行恢复。")
            if recovering and params.get("allow_replacement_session") is True:
                self._retire_dead_cad_executor_for_replacement(state)
            self._start()
            hello = self._validate_hello(self._startup.result())
            if recovering and (type(state.get("solidworks_pid")) is not int or state["solidworks_pid"] <= 0):
                raise CadError("RECOVERY_IDENTITY_MISSING", "历史记录缺少 SolidWorks 身份；请使用 scripts/recover.py 诊断并按官方流程核对，不能直接放行替代会话。", diagnostics={"previous_state": state})
            replacement = recovering and self._startup.result().get("process_id") != state.get("solidworks_pid")
            if replacement:
                if not params.get("allow_replacement_session"):
                    raise CadError("RECOVERY_SESSION_MISMATCH", "恢复默认绑定故障时相同的 SolidWorks 实例；核对旧实例已退出后可显式设置 allow_replacement_session=true。", diagnostics={
                        "required_param": "allow_replacement_session", "required_value": True,
                        "model_id": params.get("model_id"), "checkpoint_id": params.get("checkpoint_id"),
                        "previous_solidworks_pid": state.get("solidworks_pid"), "current_solidworks_pid": hello["process_id"],
                        "preconditions": ["previous_instance_exited_and_identity_verified", "explicit_checkpoint_selection"],
                        "next_tools": ["get_recovery_state", operation], "automatic_replacement": False})
                if self._pid_alive(state.get("solidworks_pid")):
                    raise CadError("PREVIOUS_SOLIDWORKS_ALIVE", "旧SolidWorks实例仍存活或身份无法核实，拒绝替代会话恢复。")
            if operation in {"apply_mate", "_test_mate_rollback"}:
                params = {**params, "model_id": self._mate_model(params)}
            request_id = uuid.uuid4().hex
            future = concurrent.futures.Future()
            wait_observation = None
            restoration_wait_started = False
            with self._state_lock:
                self._pending[request_id] = future
            try:
                assert self._process and self._process.stdin
                model_id = params.get("model_id")
                if operation in {"import_assembly","_import_gear_assembly","_import_constraint_assembly"} and params.get("import_id"):
                    if not isinstance(params["import_id"], str) or not re.fullmatch(r"[a-f0-9]{32}", params["import_id"]):
                        raise CadError("INVALID_IMPORT_ID", "导入标识无效。", "not_required")
                    model_id = "user_" + params["import_id"]
                if operation == "probe_motion_compatibility":
                    probe_run = params.get("run_id")
                    if not isinstance(probe_run, str) or not re.fullmatch(r"[a-f0-9]{32}", probe_run):
                        raise CadError("INVALID_RUN_ID", "探测缺少可核验的运行标识。", "not_required")
                    # The worker has its own model; recovery remains bound to params.model_id.
                run_id = params.get("run_id", "")
                if not model_id and isinstance(run_id, str) and re.fullmatch(r"[a-f0-9]{32}", run_id):
                    try:
                        saved_run = json.loads((self.root / "runs" / run_id / "solve.json").read_text(encoding="utf-8"))
                        model_id = saved_run.get("parent_model_id") or saved_run.get("model_id")
                    except (OSError, ValueError, AttributeError):
                        pass
                wire = json.dumps({"id": request_id, "op": operation, "params": params}) + "\n"
                self._ever_dispatched = True
                self._journal({"status": "active", "owner_id": self._owner_id, "dispatch_state": "dispatching", "request_id": request_id, "operation": operation, "params": params,
                               "model_id": model_id,
                               "executor_pid": self._process.pid, "solidworks_pid": self._startup.result().get("process_id"),
                               "recovering": recovering, "previous_state": state if recovering else None})
                job_id = params.get("job_id")
                if isinstance(job_id, str) and re.fullmatch(r"[a-f0-9]{32}", job_id):
                    directory = self.root / "runs/jobs"
                    directory.mkdir(parents=True, exist_ok=True)
                    mapping = directory / (job_id + ".request.json")
                    temporary = mapping.with_suffix(".tmp")
                    temporary.write_text(json.dumps({"job_id": job_id, "request_id": request_id, "operation": operation}), encoding="utf-8")
                    temporary.replace(mapping)
                self._process.stdin.write(wire)
                self._process.stdin.flush()
                dispatched_at = time.time()
                deadline = self._wait_budget(operation, params)
                try:
                    response = future.result(timeout=deadline)
                except concurrent.futures.TimeoutError:
                    progress = self._bound_request_progress(request_id, operation, params, dispatched_at)
                    if operation != 'run_user_study' or progress.get('stage') not in {'restore_solve_scope','finalize_solve_evidence'}:
                        raise
                    wait_observation = {'request_id':request_id,'operation':operation,'job_id':params['job_id'],
                        'primary_wait_budget_s':deadline,'restoration_wait_budget_s':self.RESTORATION_WAIT_S,
                        'native_progress_at_primary_deadline':progress,'same_original_future':True,
                        'additional_native_dispatches':0,'automatic_recalculate':False,'forcibly_cancelled':False,
                        'status':'waiting_for_original_restoration_response'}
                    try:
                        self._record_restoration_wait(request_id, wait_observation)
                    except OSError as audit_error:
                        wait_observation.update(status='restoration_wait_not_started_audit_unavailable',audit_write_error=type(audit_error).__name__)
                        raise concurrent.futures.TimeoutError() from audit_error
                    restoration_wait_started = True
                    response = future.result(timeout=self.RESTORATION_WAIT_S)
                    wait_observation['status'] = 'original_terminal_response_received'
                    try:
                        self._record_restoration_wait(request_id, wait_observation)
                    except OSError as audit_error:
                        wait_observation['audit_write_error'] = type(audit_error).__name__
            except concurrent.futures.TimeoutError as exc:
                with self._state_lock:
                    # The late response clears quarantine only after the executor actually finishes.
                    if not future.done():
                        self._quarantined_request = request_id
                progress = self._bound_request_progress(request_id, operation, params, dispatched_at)
                job_id = params.get("job_id")
                if isinstance(job_id, str) and re.fullmatch(r"[a-f0-9]{32}", job_id):
                    try:
                        observed = json.loads((self.root / "runs/progress" / (job_id + ".json")).read_text(encoding="utf-8"))
                        if observed.get("job_id") == job_id and observed.get("model_id") == model_id and observed.get("plan_id") == params.get("plan_id"):
                            if not progress: progress = {k: observed.get(k) for k in ("stage", "checkpoint_id")}
                    except (OSError, ValueError, AttributeError):
                        pass
                if wait_observation:
                    if restoration_wait_started:
                        wait_observation['status'] = 'restoration_wait_expired_original_request_still_unconfirmed'
                        try:
                            self._record_restoration_wait(request_id, wait_observation)
                        except OSError as audit_error:
                            wait_observation['audit_write_error'] = type(audit_error).__name__
                raise CadError("CAD_TIMEOUT", "调用超时；CAD 操作可能继续，不能重复写入。查询 get_job 或 get_recovery_state 的最终响应。", diagnostics={"request_id": request_id, "operation": operation, "model_id": model_id, "plan_id": params.get("plan_id"), "job_id": job_id, "wait_budget_s": deadline+(self.RESTORATION_WAIT_S if restoration_wait_started else 0), "primary_wait_budget_s":deadline,"restoration_wait":wait_observation,"client_wait_expired": True, "cad_operation_finished": False, "native_call_forcibly_cancelled": False, "late_response_expected_or_possible": True, "last_native_progress": progress, "next_tools": ["get_job", "get_recovery_state"] if job_id else ["get_recovery_state"], "next_call": {"tool": "get_recovery_state", "arguments": {"request_id": request_id}}, "retry_write_allowed": False}) from exc
            except (BrokenPipeError, OSError) as exc:
                state_after = self.recovery_state()
                if state_after.get("request_id") == request_id and state_after.get("status") == "active":
                    self._journal({**state_after, "status": "unknown", "communication_failure": type(exc).__name__})
                raise CadError("EXECUTOR_LOST", "无法与执行器通信；请确认 SolidWorks 状态。") from exc
            if not response.get("ok"):
                error = response.get("error", {})
                raise CadError(error.get("code", "CAD_ERROR"), error.get("message", "CAD operation failed"), error.get("restoration_status", "unknown"), error.get("diagnostics"), error.get("document_context_restoration_status", "not_required"))
            result = response["result"]
            if wait_observation and isinstance(result, dict):
                result = {**result, 'transport_restoration_wait':wait_observation}
            if replacement:
                result = {**result, "recovery_session": {"previous_solidworks_pid": state.get("solidworks_pid"), "current_solidworks_pid": self._startup.result().get("process_id"), "replacement": True}}
            return result

    def close(self):
        # Never kill SolidWorks. EOF is processed by the executor at its next safe boundary.
        if self._process and self._process.stdin:
            try:
                self._process.stdin.close()
            except OSError:
                pass
        if self._lease is not None:
            self._lease.close()
            self._lease = None
        if self._log is not None:
            self._log.close()
            self._log = None
