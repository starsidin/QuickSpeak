"""
Silent Frontend-Managed Local Backend Process Manager.
- Launches backend/main.py completely silently (Windows CREATE_NO_WINDOW, zero CMD window).
- Binds child process to a Windows Job Object (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
  so closing or killing the frontend ALWAYS terminates the backend and frees 100% VRAM.
- Streams all logs to app/data/logs/backend.log; user only opens the log on error or on demand.
"""

import ctypes
import ctypes.wintypes as wintypes
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import requests
from PySide6.QtCore import QObject, QTimer, Signal

from config import get_data_dir

IS_WINDOWS = sys.platform == "win32"


def is_local_backend_url(url: str) -> bool:
    """Return True if the URL points to this machine (localhost / 127.0.0.1)."""
    try:
        parsed = urlparse((url or "").strip())
        host = (parsed.hostname or "").lower()
        return host in ("localhost", "127.0.0.1", "0.0.0.0", "::1")
    except Exception:
        return True


def extract_port_from_url(url: str, default_port: int = 8000) -> int:
    try:
        parsed = urlparse((url or "").strip())
        return int(parsed.port or default_port)
    except Exception:
        return default_port


def _create_kill_on_close_job():
    """Create a Windows Job Object that automatically kills all attached child processes on exit."""
    if not IS_WINDOWS:
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
        JobObjectExtendedLimitInformation = 9

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(job)
            return None
        return job
    except Exception:
        return None


def _assign_process_to_job(job_handle, pid: int) -> None:
    if not IS_WINDOWS or not job_handle or not pid:
        return
    try:
        kernel32 = ctypes.windll.kernel32
        PROCESS_SET_QUOTA = 0x0100
        PROCESS_TERMINATE = 0x0001
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        proc_h = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
        if proc_h:
            kernel32.AssignProcessToJobObject(job_handle, proc_h)
            kernel32.CloseHandle(proc_h)
    except Exception:
        pass


class BackendProcessManager(QObject):
    """Manages silent background lifecycle of backend/main.py."""

    started = Signal()
    stopped = Signal()
    crashed = Signal(int, str)  # (exit_code, last_error_preview)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._proc: Optional[subprocess.Popen] = None
        self._log_file = None
        self._job_handle = _create_kill_on_close_job()
        self._stopping_intentionally = False

        self.log_dir = get_data_dir() / "logs"
        os.makedirs(self.log_dir, exist_ok=True)
        self.log_path = self.log_dir / "backend.log"

        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(1500)
        self._watch_timer.timeout.connect(self._check_process_alive)

    def _project_root(self) -> Path:
        if getattr(sys, "frozen", False):
            return Path(os.path.dirname(sys.executable))
        return Path(__file__).resolve().parent.parent

    def _resolve_backend_script(self) -> Optional[Path]:
        root = self._project_root()
        for candidate in (root / "backend" / "main.py", root / "main.py"):
            if candidate.is_file():
                return candidate
        return None

    def _resolve_python_exe(self) -> str:
        root = self._project_root()
        candidates = [
            root / "runtime" / "python.exe",                 # Portable release bundled Python runtime
            root / ".venv" / "Scripts" / "python.exe",       # Unified dev virtual environment
            root / "backend" / ".venv" / "Scripts" / "python.exe",
        ]
        for exe in candidates:
            if exe.is_file():
                return str(exe)
        cur = Path(sys.executable)
        if cur.name.lower() == "pythonw.exe":
            sib = cur.with_name("python.exe")
            if sib.is_file():
                return str(sib)
        return sys.executable

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @staticmethod
    def is_port_alive(backend_url: str) -> bool:
        base = (backend_url or "http://127.0.0.1:8000").rstrip("/")
        sess = requests.Session()
        if is_local_backend_url(base):
            sess.trust_env = False
        for path in ("/v1/health", "/health", "/v1/models", "/models"):
            try:
                r = sess.get(f"{base}{path}", timeout=0.6)
                if r.status_code == 200:
                    return True
            except Exception:
                continue
        return False

    def ensure_started(self, backend_url: str, model_name: str = "Qwen3-ASR-0.6B") -> bool:
        """
        Silently start local backend if backend_url is localhost and not already running.
        Returns True if already alive or successfully spawned.
        """
        if not is_local_backend_url(backend_url):
            return True
        if self.is_running():
            return True
        if self.is_port_alive(backend_url):
            return True
        return self.start(backend_url=backend_url, model_name=model_name)

    def start(self, backend_url: str = "http://127.0.0.1:8000", model_name: str = "Qwen3-ASR-0.6B") -> bool:
        if self.is_running():
            return True

        script = self._resolve_backend_script()
        if not script:
            self._write_log_header("未找到 backend/main.py，无法自动启动本地后端。")
            self.crashed.emit(-1, "未找到 backend/main.py")
            return False

        py_exe = self._resolve_python_exe()
        port = extract_port_from_url(backend_url, 8000)

        env = os.environ.copy()
        env["QUICKSPEAK_MODEL"] = model_name
        env["QUICKSPEAK_PRECISION"] = "bf16"
        env["QUICKSPEAK_HOST"] = "127.0.0.1"
        env["QUICKSPEAK_PORT"] = str(port)
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"

        self._close_log_handle()
        self._log_file = open(self.log_path, "w", encoding="utf-8", errors="replace")
        self._log_file.write(
            f"=== QuickSpeak Backend Log ===\n"
            f"Python: {py_exe}\n"
            f"Script: {script}\n"
            f"Model : {model_name} (bf16)\n"
            f"Port  : {port}\n"
            f"==============================\n"
        )
        self._log_file.flush()

        creationflags = 0
        if IS_WINDOWS:
            creationflags = subprocess.CREATE_NO_WINDOW

        self._stopping_intentionally = False
        try:
            self._proc = subprocess.Popen(
                [py_exe, str(script)],
                cwd=str(script.parent),
                env=env,
                stdout=self._log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            if self._job_handle and self._proc.pid:
                _assign_process_to_job(self._job_handle, self._proc.pid)
            self._watch_timer.start()
            self.started.emit()
            return True
        except Exception as exc:
            self._write_log_header(f"拉起后端进程失败: {exc}")
            self.crashed.emit(-1, str(exc))
            return False

    def stop(self) -> None:
        self._stopping_intentionally = True
        self._watch_timer.stop()
        proc = self._proc
        self._proc = None

        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass

        self._close_log_handle()
        self.stopped.emit()

    def restart(self, backend_url: str, model_name: str) -> bool:
        self.stop()
        return self.start(backend_url=backend_url, model_name=model_name)

    def _check_process_alive(self) -> None:
        if self._proc is None:
            self._watch_timer.stop()
            return
        code = self._proc.poll()
        if code is not None:
            self._watch_timer.stop()
            self._proc = None
            self._close_log_handle()
            if not self._stopping_intentionally:
                tail = self.read_last_error_line()
                self.crashed.emit(code, tail)

    def read_last_error_line(self) -> str:
        try:
            if not self.log_path.is_file():
                return "后端意外退出"
            lines = [
                ln.strip()
                for ln in self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                if ln.strip()
            ]
            return lines[-1][:120] if lines else "后端意外退出，请查看日志"
        except Exception:
            return "后端意外退出，请查看日志"

    def open_log_file(self) -> None:
        if not self.log_path.exists():
            self.log_path.write_text("暂无后端日志。\n", encoding="utf-8")
        try:
            if IS_WINDOWS:
                os.startfile(str(self.log_path))
            else:
                from PySide6.QtCore import QUrl
                from PySide6.QtGui import QDesktopServices

                QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.log_path)))
        except Exception as exc:
            print(f"[QuickSpeak] 打开日志失败: {exc}")

    def _write_log_header(self, msg: str) -> None:
        try:
            with open(self.log_path, "a", encoding="utf-8", errors="replace") as f:
                f.write(msg + "\n")
        except Exception:
            pass

    def _close_log_handle(self) -> None:
        if self._log_file is not None:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None
