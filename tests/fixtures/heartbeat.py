"""Synthetic child/grandchild used to verify process cleanup."""

import subprocess
import sys
import time
from pathlib import Path

heartbeat = Path(sys.argv[2])
if sys.argv[1] == "parent":
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        user = ctypes.WinDLL("user32")
        user.GetThreadDesktop.argtypes = [wintypes.DWORD]
        user.GetThreadDesktop.restype = wintypes.HANDLE
        user.GetUserObjectInformationW.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        desk = user.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())
        name = ctypes.create_unicode_buffer(256)
        required = wintypes.DWORD()
        assert user.GetUserObjectInformationW(
            desk, 2, name, ctypes.sizeof(name), ctypes.byref(required)
        )
        heartbeat.with_name("desktop").write_text(name.value, encoding="utf-8")
    subprocess.Popen([sys.executable, __file__, "child", str(heartbeat)])
    time.sleep(30)
else:
    for value in range(600):
        heartbeat.write_text(str(value), encoding="ascii")
        time.sleep(0.03)
