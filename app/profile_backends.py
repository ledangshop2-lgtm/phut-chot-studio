"""One profile facade routing IDs to GPM or the user's current Chrome."""
from __future__ import annotations

import asyncio
import os

from app.automation.profile_visibility import (
    BACKGROUND_FLAGS, ProfileVisibilityError, ProfileWindows, prepare_browser,
)

from app.core.config import AppConfig
from app.core.logging_setup import get_logger
from app.gpm.client import GPMClient
from app.gpm.models import Group
from app.gpm.window_grid import ProfileWindowGrid
from app.native_chrome import (
    NATIVE_GROUP_ID, NATIVE_GROUP_NAME, NativeChromeClient, is_native_profile_id,
)

log = get_logger("profile_backends")


class ProfileBackendClient:
    """GPM-compatible facade used by executors, queues and profile sync."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.visibility = ProfileWindows()
        self._background_started: set[str] = set()
        self.gpm = GPMClient(config.gpm)
        self.native = NativeChromeClient(config.native_chrome)
        self.window_grid = ProfileWindowGrid(
            use_all_screens=bool(getattr(
                config.gpm, "tile_across_all_screens", True)))
        self.last_gpm_sync_error: Exception | None = None

    def ping(self, *, timeout: float | None = 2.0) -> bool:
        return self.gpm.ping(timeout=timeout)

    def gpm_online(self) -> bool:
        return self.gpm.ping()

    def any_backend_ready(self) -> bool:
        return self.gpm_online() or self.native.ready()

    def list_groups(self) -> list[Group]:
        groups: list[Group] = []
        try:
            groups.extend(self.gpm.list_groups())
            self.last_gpm_sync_error = None
        except Exception as exc:  # noqa: BLE001 - local Chrome must still sync
            self.last_gpm_sync_error = exc
            log.warning("GPM offline khi đồng bộ; vẫn nạp Chrome máy: %s", exc)
        if self.native.current_profile() is not None:
            groups.append(Group(id=NATIVE_GROUP_ID, name=NATIVE_GROUP_NAME))
        return groups

    def list_all_profiles(self, *, group_id: str | None = None):
        profiles = []
        # ProfileManager calls list_groups() immediately before this method.
        # If that GPM call already failed, do not repeat the full timeout/retry
        # ladder before showing the locally available Chrome profile.
        if group_id != NATIVE_GROUP_ID and self.last_gpm_sync_error is None:
            try:
                profiles.extend(self.gpm.list_all_profiles(group_id=group_id))
                self.last_gpm_sync_error = None
            except Exception as exc:  # noqa: BLE001
                self.last_gpm_sync_error = exc
                log.warning("Không lấy được profile GPM; dùng phần Chrome máy: %s", exc)
        if group_id in (None, NATIVE_GROUP_ID):
            profiles.extend(self.native.list_profiles())
        return profiles

    def start(self, profile_id: str, *, background: bool = False, **params):
        if is_native_profile_id(profile_id):
            if background and self.config.gpm.hide_workflow_profiles:
                log.warning("Chrome máy %s vẫn hiện; dùng profile GPM riêng để chạy ẩn.", profile_id)
            return self.native.start(profile_id, **params)
        hidden = background and self.config.gpm.hide_workflow_profiles and os.name == "nt"
        if hidden:
            tiled = dict(params)
            tiled.update(window_pos="-32000,-32000", window_size="1280,800", window_scale=1)
            addition = str(tiled.get("addition_args") or "")
            tiled["addition_args"] = " ".join([addition, *BACKGROUND_FLAGS]).strip()
            self._background_started.add(profile_id)
        else:
            tiled = self.window_grid.start_params(profile_id, params)
            if not background:
                self.visibility.reveal(profile_id)
        try:
            return self.gpm.start(profile_id, **tiled)
        except Exception:
            self._background_started.discard(profile_id)
            # A browser that never opened must not reserve a cell forever.
            self.window_grid.release(profile_id)
            raise

    async def configure_workflow_browser(self, profile_id: str, browser):
        if is_native_profile_id(profile_id) or profile_id not in self._background_started:
            return
        try:
            pid = await asyncio.wait_for(prepare_browser(browser), timeout=8)
            from app.gpm.window_grid import primary_work_area
            x, y, width, height = primary_work_area()
            geometry = (x, y, min(1280, width), min(800, height))
            hidden = self.visibility.register(
                profile_id, pid, geometry, hidden=self.config.gpm.hide_workflow_profiles)
            if hidden:
                for _ in range(30):
                    if self.visibility.confirmed_hidden(profile_id):
                        log.info("Profile %s đã ẩn; trình duyệt tiếp tục chạy qua CDP.", profile_id)
                        return
                    if not self.config.gpm.hide_workflow_profiles or self.visibility.is_revealed(profile_id):
                        return
                    await asyncio.sleep(0.1)
                raise ProfileVisibilityError("Windows chưa xác nhận cửa sổ đã ẩn.")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise ProfileVisibilityError(
                f"Không thiết lập được chạy ẩn cho profile {profile_id}: {exc}. "
                "Bấm Hiện profile, tắt Chạy ẩn rồi thử lại.") from exc

    async def show_upload_browser(self, profile_id: str, browser):
        # Upload/manual reveal wins across every worker until the profile closes.
        self.visibility.reveal(profile_id)
        if profile_id in self._background_started:
            await self.configure_workflow_browser(profile_id, browser)
            self.visibility.reveal(profile_id)

    def reveal_profiles(self):
        self.visibility.reveal_all()

    def close_profile(self, profile_id: str):
        if is_native_profile_id(profile_id):
            return self.native.close_profile(profile_id)
        try:
            return self.gpm.close_profile(profile_id)
        finally:
            self._background_started.discard(profile_id)
            self.visibility.forget(profile_id)
            # Kể cả khi GPM báo profile không còn: ô cửa sổ vẫn phải nhả ra,
            # nếu không lưới giữ chỗ cho một trình duyệt vĩnh viễn không mở.
            self.window_grid.release(profile_id)

    def kill_profile_processes(self, profile_id: str) -> int:
        if is_native_profile_id(profile_id):
            return 0
        return self.gpm.kill_profile_processes(profile_id)

    def close(self) -> None:
        self.visibility.close()
        self.gpm.close()
