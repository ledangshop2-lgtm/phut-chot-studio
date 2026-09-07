"""Hide only an app-owned GPM browser, identified by its CDP process ID.

Keep the headed renderer and its viewport. Never match by title, never touch
the user's native Chrome, and never minimize a working browser. A process
handle prevents PID reuse from hiding an unrelated window after a crash.
"""
from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import os
import threading
from dataclasses import dataclass, field

from app.core.logging_setup import get_logger

log = get_logger("profile_visibility")

BACKGROUND_FLAGS = (
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
)


class ProfileVisibilityError(RuntimeError):
    """Requested window privacy could not be established."""


class Win32Windows:
    def __init__(self):
        if os.name != "nt":
            raise OSError("Ẩn profile hiện chỉ hỗ trợ Windows.")
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        signatures = [
            (self.user.EnumWindows, [self.callback, wintypes.LPARAM], wintypes.BOOL),
            (self.user.GetWindowThreadProcessId, [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
            (self.user.GetClassNameW, [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
            (self.user.IsWindowVisible, [wintypes.HWND], wintypes.BOOL),
            (self.user.ShowWindowAsync, [wintypes.HWND, ctypes.c_int], wintypes.BOOL),
            (self.user.SetWindowPos, [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT], wintypes.BOOL),
            (self.kernel.OpenProcess, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            (self.kernel.WaitForSingleObject, [wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
            (self.kernel.CloseHandle, [wintypes.HANDLE], wintypes.BOOL),
        ]
        for fn, args, result in signatures:
            fn.argtypes, fn.restype = args, result

    def open_process(self, pid):
        handle = self.kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            raise OSError("Không xác minh được tiến trình trình duyệt.")
        return handle

    def alive(self, handle):
        return self.kernel.WaitForSingleObject(handle, 0) == 258  # WAIT_TIMEOUT

    def close_process(self, handle):
        self.kernel.CloseHandle(handle)

    def windows(self, pid):
        found = []
        def visit(hwnd, _):
            owner = wintypes.DWORD()
            self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == pid:
                name = ctypes.create_unicode_buffer(256)
                self.user.GetClassNameW(hwnd, name, len(name))
                if name.value == "Chrome_WidgetWin_1":
                    found.append(hwnd)
            return True
        if not self.user.EnumWindows(self.callback(visit), 0):
            raise OSError("Không đọc được danh sách cửa sổ Windows.")
        return found

    def visible(self, hwnd):
        return bool(self.user.IsWindowVisible(hwnd))

    def hide(self, hwnd):
        if not self.user.ShowWindowAsync(hwnd, 0):  # SW_HIDE, non-blocking
            raise OSError("Windows không nhận lệnh ẩn cửa sổ.")

    def show(self, hwnd, geometry):
        x, y, width, height = geometry
        # Show at a usable viewport; keep keyboard focus in the user's app.
        self.user.SetWindowPos(hwnd, None, x, y, width, height, 0x0014)
        if not self.user.ShowWindowAsync(hwnd, 4):  # SW_SHOWNOACTIVATE
            raise OSError("Windows không nhận lệnh hiện cửa sổ.")


@dataclass
class _Browser:
    pid: int
    handle: object
    geometry: tuple
    hidden: bool
    windows: set = field(default_factory=set)


class ProfileWindows:
    """Shared across workflow workers and the upload queue via their backend."""
    def __init__(self, windows=None):
        self._windows = windows
        self._entries = {}
        self._visible = set()  # Upload/manual reveal wins until this profile closes.
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None

    def register(self, profile_id, pid, geometry, *, hidden):
        with self._lock:
            if self._windows is None:
                self._windows = Win32Windows()
            entry = self._entries.get(profile_id)
            if entry is not None and (entry.pid != pid or not self._windows.alive(entry.handle)):
                self._release(profile_id)
                entry = None
            if entry is None:
                entry = _Browser(pid, self._windows.open_process(pid), geometry, False)
                entry.windows.update(self._windows.windows(pid))
                self._entries[profile_id] = entry
            entry.hidden = bool(hidden and profile_id not in self._visible)
            self._apply(entry)
            if self._thread is None:
                self._thread = threading.Thread(target=self._watch, daemon=True,
                                                name="profile-visibility")
                self._thread.start()
            return entry.hidden

    def _apply(self, entry):
        if not self._windows.alive(entry.handle):
            return
        live = set(self._windows.windows(entry.pid))
        entry.windows.intersection_update(live)
        for hwnd in live:
            if entry.hidden:
                if self._windows.visible(hwnd):
                    self._windows.hide(hwnd)
                entry.windows.add(hwnd)
            elif hwnd in entry.windows:
                self._windows.show(hwnd, entry.geometry)
        if not entry.hidden:
            entry.windows.clear()

    def reveal(self, profile_id):
        with self._lock:
            self._visible.add(profile_id)
            entry = self._entries.get(profile_id)
            if entry:
                entry.hidden = False
                self._apply(entry)

    def reveal_all(self):
        with self._lock:
            for profile_id in list(self._entries):
                self.reveal(profile_id)

    def is_revealed(self, profile_id):
        with self._lock:
            return profile_id in self._visible

    def confirmed_hidden(self, profile_id):
        with self._lock:
            entry = self._entries.get(profile_id)
            if not entry or not entry.hidden or not self._windows.alive(entry.handle):
                return False
            live = self._windows.windows(entry.pid)
            return bool(live) and all(not self._windows.visible(hwnd) for hwnd in live)

    def _watch(self):
        while not self._stop.wait(0.25):
            with self._lock:
                for profile_id, entry in list(self._entries.items()):
                    try:
                        if not self._windows.alive(entry.handle):
                            self._release(profile_id)
                        elif entry.hidden:
                            self._apply(entry)
                    except OSError as exc:
                        log.warning("Ẩn profile %s: %s", profile_id, exc)

    def _release(self, profile_id):
        entry = self._entries.pop(profile_id, None)
        if entry:
            entry.hidden = False
            try:
                self._apply(entry)
            finally:
                self._windows.close_process(entry.handle)

    def forget(self, profile_id):
        with self._lock:
            self._release(profile_id)
            self._visible.discard(profile_id)

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        with self._lock:
            for profile_id in list(self._entries):
                self._release(profile_id)


async def keep_page_active(page):
    """Chrome's own focus emulation keeps hidden pages painting/ticking."""
    if getattr(getattr(page, "context", None), "_phutchot_background", False) is not True:
        return
    if getattr(page, "_phutchot_focus_session", None) is not None:
        return
    session = await page.context.new_cdp_session(page)
    try:
        await session.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
    except BaseException:
        await session.detach()
        raise
    page._phutchot_focus_session = session


async def prepare_browser(browser):
    session = await browser.new_browser_cdp_session()
    try:
        info = await session.send("SystemInfo.getProcessInfo")
        pid = next(int(p["id"]) for p in info["processInfo"] if p["type"] == "browser")
    finally:
        await session.detach()
    if pid <= 0:
        raise ProfileVisibilityError("CDP không trả về PID trình duyệt hợp lệ.")
    for context in browser.contexts:
        context._phutchot_background = True
        for page in context.pages:
            await keep_page_active(page)
    return pid
