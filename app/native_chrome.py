"""Native Chrome profile discovery and opt-in CDP attachment.

This backend deliberately does *not* launch Chrome with the user's normal
``User Data`` directory.  Modern Chrome blocks that unsafe mode.  The user
enables the permission-gated debugging bridge in the already-running Chrome;
we then attach to the WebSocket endpoint recorded in ``DevToolsActivePort``.
"""
from __future__ import annotations

import json
import os
import pathlib
import socket
import subprocess
import threading
import uuid
from dataclasses import dataclass
from urllib.parse import quote, unquote

from app.core.config import NativeChromeConfig
from app.gpm.models import Profile


NATIVE_PREFIX = "native_chrome:"
NATIVE_GROUP_ID = "__native_chrome__"
NATIVE_GROUP_NAME = "Chrome máy"

# Tên hiển thị của profile Chrome máy TỰ ĐỔI theo việc Chrome đang mở profile
# nào, nên nó KHÔNG dùng làm khoá định danh được. Xem ``stable_profile_name``.
IN_USE_SUFFIX = " — đang dùng"

_MARKERS_LOCK = threading.RLock()
_PROFILE_MARKERS: dict[str, str] = {}


def stable_profile_name(name: str) -> str:
    """Tên profile đã bỏ phần đuôi chỉ có giá trị hiển thị.

    Dùng để tra cứu ánh xạ cũ ghi theo tên: cùng một profile Chrome máy có hai
    tên tuỳ lúc, và một khoá ghi theo tên có đuôi thì lượt sau tra bằng tên
    không đuôi là trượt.
    """
    text = str(name or "")
    return text[:-len(IN_USE_SUFFIX)] if text.endswith(IN_USE_SUFFIX) else text


class NativeChromeError(RuntimeError):
    """Base error for the native Chrome backend."""


class NativeChromeNotReady(NativeChromeError):
    """Chrome exists, but its permission-gated debugging bridge is not ready."""


@dataclass(frozen=True)
class NativeEndpoint:
    port: int
    path: str

    @property
    def websocket_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}{self.path}"


def is_native_profile_id(profile_id: str) -> bool:
    return str(profile_id or "").startswith(NATIVE_PREFIX)


def native_profile_id(directory: str) -> str:
    return NATIVE_PREFIX + quote(str(directory), safe="")


def native_profile_directory(profile_id: str) -> str:
    if not is_native_profile_id(profile_id):
        raise NativeChromeError(f"Không phải profile Chrome máy: {profile_id}")
    return unquote(str(profile_id)[len(NATIVE_PREFIX):])


def remember_profile_marker(profile_id: str, url: str) -> None:
    with _MARKERS_LOCK:
        _PROFILE_MARKERS[str(profile_id)] = str(url)


def profile_marker(profile_id: str) -> str:
    with _MARKERS_LOCK:
        return _PROFILE_MARKERS.get(str(profile_id), "")


def forget_profile_marker(profile_id: str) -> None:
    with _MARKERS_LOCK:
        _PROFILE_MARKERS.pop(str(profile_id), None)


class NativeChromeClient:
    """Read the currently active Chrome profile and attach without owning it."""

    def __init__(self, config: NativeChromeConfig | None = None) -> None:
        self.config = config or NativeChromeConfig()

    @property
    def user_data_dir(self) -> pathlib.Path:
        configured = str(self.config.user_data_dir or "").strip()
        if configured:
            return pathlib.Path(os.path.expandvars(configured)).expanduser()
        local = os.environ.get("LOCALAPPDATA", "")
        return pathlib.Path(local) / "Google" / "Chrome" / "User Data"

    @property
    def local_state_path(self) -> pathlib.Path:
        return self.user_data_dir / "Local State"

    @property
    def devtools_port_path(self) -> pathlib.Path:
        return self.user_data_dir / "DevToolsActivePort"

    def _local_state(self) -> dict:
        try:
            payload = json.loads(self.local_state_path.read_text(encoding="utf-8"))
            return payload if isinstance(payload, dict) else {}
        except (OSError, ValueError):
            return {}

    def current_directory(self) -> str:
        profile = self._local_state().get("profile") or {}
        return str(profile.get("last_used") or "").strip()

    def _profile_from(self, directory: str, info: dict) -> Profile:
        display = str(info.get("name") or directory).strip()
        suffix = IN_USE_SUFFIX if directory == self.current_directory() else ""
        return Profile(
            id=native_profile_id(directory),
            name=f"Chrome máy — {display} ({directory}){suffix}",
            group_id=NATIVE_GROUP_ID,
            storage_path=str(self.user_data_dir / directory),
            note="Profile Chrome thật trên máy; ứng dụng không sở hữu cửa sổ này.",
        )

    def current_profile(self) -> Profile | None:
        if not self.config.enabled or not self.local_state_path.exists():
            return None
        state = self._local_state()
        directory = str((state.get("profile") or {}).get("last_used") or "").strip()
        if not directory:
            return None
        info = ((state.get("profile") or {}).get("info_cache") or {}).get(directory) or {}
        return self._profile_from(directory, info)

    def list_profiles(self) -> list[Profile]:
        """List every real Chrome profile directory registered on this machine."""
        if not self.config.enabled or not self.local_state_path.exists():
            return []
        state = self._local_state()
        profile_state = state.get("profile") or {}
        info_cache = profile_state.get("info_cache") or {}
        current = str(profile_state.get("last_used") or "").strip()
        directories = []
        for directory, info in info_cache.items():
            directory = str(directory).strip()
            if directory and (self.user_data_dir / directory).is_dir():
                directories.append((directory, info if isinstance(info, dict) else {}))
        # Current first, then stable directory order (Profile 3 before Profile 48).
        directories.sort(key=lambda pair: (pair[0] != current, pair[0].casefold()))
        return [self._profile_from(directory, info) for directory, info in directories]

    def endpoint(self) -> NativeEndpoint:
        try:
            lines = [line.strip() for line in
                     self.devtools_port_path.read_text(encoding="utf-8").splitlines()
                     if line.strip()]
            if len(lines) < 2:
                raise ValueError("thiếu port/path")
            port = int(lines[0])
            path = lines[1]
            if not (0 < port <= 65535) or not path.startswith("/"):
                raise ValueError("port/path không hợp lệ")
        except (OSError, ValueError) as exc:
            raise NativeChromeNotReady(
                "Chrome máy chưa cho phép điều khiển. Trong đúng profile Chrome "
                "muốn dùng, mở chrome://inspect/#remote-debugging, bật Remote "
                "Debugging rồi bấm Allow khi Chrome hỏi quyền.") from exc

        # A TCP probe is read-only and avoids creating a CDP permission prompt.
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                pass
        except OSError as exc:
            raise NativeChromeNotReady(
                "Endpoint điều khiển của Chrome máy không còn hoạt động. Hãy mở "
                "chrome://inspect/#remote-debugging và bật lại Remote Debugging.") from exc
        return NativeEndpoint(port, path)

    def ready(self) -> bool:
        if not self.list_profiles():
            return False
        try:
            self.endpoint()
            return True
        except NativeChromeNotReady:
            return False

    def start(self, profile_id: str, **_params) -> dict:
        requested = native_profile_directory(profile_id)
        if not (self.user_data_dir / requested).is_dir():
            raise NativeChromeNotReady(
                f"Không còn thư mục profile Chrome {requested!r}. Hãy Đồng bộ profile lại.")
        endpoint = self.endpoint()
        executable = self.find_executable()
        if executable is None:
            raise NativeChromeNotReady("Không tìm thấy chrome.exe để mở đúng profile đã chọn.")

        # Opening a unique local-file marker in the requested profile lets the
        # Playwright side identify the correct BrowserContext without reading
        # cookies/accounts and without touching an existing personal tab.
        # Chrome 151 strips fragments from command-line ``about:blank`` URLs,
        # so that seemingly simpler marker cannot be used here.
        marker = profile_marker(profile_id)
        if not marker:
            token = uuid.uuid4().hex
            marker_file = pathlib.Path(__file__).resolve().parents[1] / \
                "data" / "native_profile_marker.html"
            if not marker_file.is_file():
                raise NativeChromeNotReady(
                    f"Thiếu file nhận diện profile Chrome máy: {marker_file}")
            marker = (marker_file.as_uri() + "#phut-chot-profile="
                      + quote(requested, safe="") + "&token=" + token)
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(
                [str(executable), f"--profile-directory={requested}", marker],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            remember_profile_marker(profile_id, marker)
        # Return only the WS URL.  Chrome's permission bridge may intentionally
        # return 404 for /json/version, so an HTTP CDP URL cannot discover it.
        return {"websocket_debugging_url": endpoint.websocket_url,
                "native_profile": requested, "native_marker_url": marker}

    def close_profile(self, profile_id: str) -> dict:
        # The browser belongs to the user. Workflow cleanup may close its own
        # tabs, but must never terminate the user's everyday Chrome instance.
        native_profile_directory(profile_id)  # validate only
        return {"native_profile_kept_open": True}

    def find_executable(self) -> pathlib.Path | None:
        configured = str(self.config.executable or "").strip()
        candidates = [configured] if configured else []
        candidates.extend([
            str(pathlib.Path(os.environ.get("PROGRAMFILES", "")) /
                "Google" / "Chrome" / "Application" / "chrome.exe"),
            str(pathlib.Path(os.environ.get("PROGRAMFILES(X86)", "")) /
                "Google" / "Chrome" / "Application" / "chrome.exe"),
            str(pathlib.Path(os.environ.get("LOCALAPPDATA", "")) /
                "Google" / "Chrome" / "Application" / "chrome.exe"),
        ])
        for candidate in candidates:
            if candidate and pathlib.Path(candidate).is_file():
                return pathlib.Path(candidate)
        return None

    def open_debug_settings(self) -> None:
        executable = self.find_executable()
        if executable is None:
            raise NativeChromeError("Không tìm thấy chrome.exe trên máy.")
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(
            [str(executable), "chrome://inspect/#remote-debugging"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
