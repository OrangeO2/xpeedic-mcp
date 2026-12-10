"""Start one native process on a private Windows desktop."""

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from uuid import uuid4

if sys.platform == "win32":
    import msvcrt

    class _StartupInfo(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class _ProcessInfo(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    def launch(command: list[str]) -> int:
        user = ctypes.WinDLL("user32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        for module, name, arguments, restype in (
            (
                user,
                "CreateDesktopW",
                [
                    wintypes.LPCWSTR,
                    wintypes.LPCWSTR,
                    wintypes.LPVOID,
                    wintypes.DWORD,
                    wintypes.DWORD,
                    wintypes.LPVOID,
                ],
                wintypes.HANDLE,
            ),
            (user, "CloseDesktop", [wintypes.HANDLE], wintypes.BOOL),
            (
                kernel,
                "CreateProcessW",
                [
                    wintypes.LPCWSTR,
                    wintypes.LPWSTR,
                    wintypes.LPVOID,
                    wintypes.LPVOID,
                    wintypes.BOOL,
                    wintypes.DWORD,
                    wintypes.LPVOID,
                    wintypes.LPCWSTR,
                    ctypes.POINTER(_StartupInfo),
                    ctypes.POINTER(_ProcessInfo),
                ],
                wintypes.BOOL,
            ),
            (kernel, "WaitForSingleObject", [wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
            (
                kernel,
                "GetExitCodeProcess",
                [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)],
                wintypes.BOOL,
            ),
            (kernel, "CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
        ):
            api = getattr(module, name)
            api.argtypes, api.restype = arguments, restype

        kernel.SetErrorMode(0x8003)
        desktop_name = "XpeedicMCP-" + uuid4().hex
        desktop = user.CreateDesktopW(desktop_name, None, None, 0, 0xC3, None)
        if not desktop:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            with open(os.devnull, "rb") as stdin:
                startup = _StartupInfo()
                startup.cb = ctypes.sizeof(startup)
                startup.lpDesktop = desktop_name
                startup.dwFlags = 0x101  # STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW
                startup.hStdInput = msvcrt.get_osfhandle(stdin.fileno())
                startup.hStdOutput = msvcrt.get_osfhandle(sys.stdout.fileno())
                startup.hStdError = msvcrt.get_osfhandle(sys.stderr.fileno())
                for handle in {startup.hStdInput, startup.hStdOutput, startup.hStdError}:
                    os.set_handle_inheritable(handle, True)
                child = _ProcessInfo()
                argline = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
                if not kernel.CreateProcessW(
                    command[0],
                    argline,
                    None,
                    None,
                    True,
                    subprocess.CREATE_NO_WINDOW,
                    None,
                    None,
                    ctypes.byref(startup),
                    ctypes.byref(child),
                ):
                    raise ctypes.WinError(ctypes.get_last_error())
            kernel.CloseHandle(child.hThread)
            try:
                code = wintypes.DWORD()
                if kernel.WaitForSingleObject(child.hProcess, 0xFFFFFFFF) != 0 or not (
                    kernel.GetExitCodeProcess(child.hProcess, ctypes.byref(code))
                ):
                    raise ctypes.WinError(ctypes.get_last_error())
                return int(code.value if code.value < 2**31 else code.value - 2**32)
            finally:
                kernel.CloseHandle(child.hProcess)
        finally:
            user.CloseDesktop(desktop)

    if __name__ == "__main__":
        if sys.stdin.buffer.read(1) != b"1":
            raise SystemExit(125)
        raise SystemExit(launch(sys.argv[1:]))
