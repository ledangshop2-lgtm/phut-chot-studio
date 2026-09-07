"""Windows console safeguards for the long-running desktop workflow."""
from __future__ import annotations

import sys


STD_INPUT_HANDLE = -10
ENABLE_QUICK_EDIT_MODE = 0x0040
ENABLE_EXTENDED_FLAGS = 0x0080


def disable_quick_edit() -> bool:
    """Disable CMD QuickEdit so selecting log text cannot pause the app.

    Classic ``conhost`` enters a modal ``Select`` state when QuickEdit is on.
    While it owns a selection, a console writer can block indefinitely; that
    freezes the workflow scheduler even though the Qt window still says RUNNING.
    The setting belongs to this console session only and is applied on every app
    start. Failure is deliberately non-fatal for redirected/no-console launches.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE,
                                            ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetConsoleMode.restype = wintypes.BOOL
        kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.SetConsoleMode.restype = wintypes.BOOL

        handle = kernel32.GetStdHandle(STD_INPUT_HANDLE)
        invalid = ctypes.c_void_p(-1).value
        if handle in (None, 0, invalid):
            return False
        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        safe_mode = ((int(mode.value) | ENABLE_EXTENDED_FLAGS)
                     & ~ENABLE_QUICK_EDIT_MODE)
        if safe_mode == int(mode.value):
            return True
        return bool(kernel32.SetConsoleMode(handle, safe_mode))
    except (AttributeError, OSError, TypeError, ValueError):
        return False
