from __future__ import annotations

import ctypes
from unittest.mock import MagicMock, patch

from app.core import windows_console


def _kernel32_with_mode(mode: int, *, set_ok: bool = True):
    kernel32 = MagicMock()
    kernel32.GetStdHandle.return_value = 123

    def get_mode(_handle, pointer):
        pointer._obj.value = mode
        return 1

    kernel32.GetConsoleMode.side_effect = get_mode
    kernel32.SetConsoleMode.return_value = int(set_ok)
    return kernel32


def test_disables_quick_edit_and_keeps_extended_flags():
    kernel32 = _kernel32_with_mode(
        windows_console.ENABLE_QUICK_EDIT_MODE | 0x0001)
    with patch.object(windows_console.sys, "platform", "win32"), \
            patch.object(ctypes, "WinDLL", return_value=kernel32):
        assert windows_console.disable_quick_edit() is True

    kernel32.SetConsoleMode.assert_called_once_with(
        123, 0x0001 | windows_console.ENABLE_EXTENDED_FLAGS)


def test_already_safe_console_does_not_write_mode_again():
    safe = windows_console.ENABLE_EXTENDED_FLAGS | 0x0001
    kernel32 = _kernel32_with_mode(safe)
    with patch.object(windows_console.sys, "platform", "win32"), \
            patch.object(ctypes, "WinDLL", return_value=kernel32):
        assert windows_console.disable_quick_edit() is True

    kernel32.SetConsoleMode.assert_not_called()


def test_no_console_is_a_non_fatal_noop():
    kernel32 = _kernel32_with_mode(0)
    kernel32.GetStdHandle.return_value = 0
    with patch.object(windows_console.sys, "platform", "win32"), \
            patch.object(ctypes, "WinDLL", return_value=kernel32):
        assert windows_console.disable_quick_edit() is False

    kernel32.GetConsoleMode.assert_not_called()
    kernel32.SetConsoleMode.assert_not_called()
