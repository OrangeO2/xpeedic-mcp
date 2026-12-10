import asyncio
import ctypes
import os
import signal
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

# The Windows launcher blocks before creating the native process. Assign it to the
# Job Object before releasing the gate so even immediately created children are contained.


if sys.platform == "win32":

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", ctypes.c_ulonglong * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _WindowsJob:
        def __init__(self) -> None:
            self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            for name, args, output in (
                ("CreateJobObjectW", [wintypes.LPVOID, wintypes.LPCWSTR], wintypes.HANDLE),
                (
                    "SetInformationJobObject",
                    [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD],
                    wintypes.BOOL,
                ),
                ("OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
                ("AssignProcessToJobObject", [wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
                ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
            ):
                api = getattr(self.kernel, name)
                api.argtypes, api.restype = args, output
            self.handle = self.kernel.CreateJobObjectW(None, None)
            if not self.handle:
                raise ctypes.WinError(ctypes.get_last_error())
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not self.kernel.SetInformationJobObject(
                self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)
            ):
                error = ctypes.get_last_error()
                self.close()
                raise ctypes.WinError(error)

        def attach(self, pid: int) -> None:
            process = self.kernel.OpenProcess(0x0101, False, pid)  # SET_QUOTA | TERMINATE
            if not process:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                if not self.kernel.AssignProcessToJobObject(self.handle, process):
                    raise ctypes.WinError(ctypes.get_last_error())
            finally:
                self.kernel.CloseHandle(process)

        def close(self) -> None:
            self.kernel.CloseHandle(self.handle)


async def run_process(command: list[str], cwd: Path, log: Path, env: dict[str, str]) -> int:
    windows = sys.platform == "win32"
    if sys.platform == "win32":
        job = _WindowsJob()
        launcher = Path(__file__).with_name("windows_launcher.py")
        launch = [sys.executable, "-I", str(launcher), *command]
        flags = subprocess.CREATE_NO_WINDOW
    else:
        job = None
        launch = command
        flags = 0
    process: asyncio.subprocess.Process | None = None
    try:
        with log.open("xb") as output:
            spawn = asyncio.create_task(
                asyncio.create_subprocess_exec(
                    *launch,
                    cwd=cwd,
                    env=env,
                    stdin=asyncio.subprocess.PIPE if windows else asyncio.subprocess.DEVNULL,
                    stdout=output,
                    stderr=asyncio.subprocess.STDOUT,
                    creationflags=flags,
                    start_new_session=not windows,
                )
            )
            try:
                process = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                process = await spawn
                raise
            if job is not None:
                job.attach(process.pid)
                assert process.stdin is not None
                process.stdin.write(b"1")
                await process.stdin.drain()
                process.stdin.close()
            return await process.wait()
    finally:
        if job is not None:
            job.close()
        if process is not None:
            if sys.platform != "win32":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            elif process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()


def solver_environment(exe: Path, run: Path, cores: int) -> dict[str, str]:
    env = os.environ.copy()
    env["PATH"] = str(exe.parent) + os.pathsep + env.get("PATH", "")
    env["TMP"] = env["TEMP"] = env["TMPDIR"] = str(run)
    env["OMP_NUM_THREADS"] = str(cores)
    return env
