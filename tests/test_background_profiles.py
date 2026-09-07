"""Visibility must preserve shared AI sessions and always yield to upload."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.automation.profile_visibility import (
    ProfileVisibilityError, ProfileWindows, keep_page_active,
)
from app.core.config import AppConfig
from app.profile_backends import ProfileBackendClient


class Windows:
    def __init__(self):
        self.shown = {10: True, 20: True}
        self.owners = {100: [10], 200: [20]}
        self.living = {100, 200}
        self.restored = []
        self.closed = []

    def open_process(self, pid):
        return pid

    def alive(self, handle):
        return handle in self.living

    def close_process(self, handle):
        self.closed.append(handle)

    def windows(self, pid):
        return self.owners.get(pid, [])

    def visible(self, hwnd):
        return self.shown[hwnd]

    def hide(self, hwnd):
        self.shown[hwnd] = False

    def show(self, hwnd, geometry):
        self.shown[hwnd] = True
        self.restored.append((hwnd, geometry))


@pytest.fixture
def windows():
    api = Windows()
    manager = ProfileWindows(api)
    yield api, manager
    manager.close()


def test_hides_only_target_process_and_restores_on_shutdown(windows):
    api, manager = windows
    manager.register("ai", 100, (0, 0, 1280, 800), hidden=True)
    assert manager.confirmed_hidden("ai")
    assert api.shown[20]  # another browser must remain untouched
    manager.close()
    assert api.shown[10]
    assert api.closed == [100]


def test_upload_pin_wins_over_new_ai_connections(windows):
    api, manager = windows
    manager.register("shared", 100, (0, 0, 1280, 800), hidden=True)
    manager.reveal("shared")
    assert api.shown[10]
    assert not manager.register("shared", 100, (0, 0, 1280, 800), hidden=True)
    assert api.shown[10]


def test_upload_pin_before_ai_register_handles_race(windows):
    api, manager = windows
    manager.reveal("shared")
    assert not manager.register("shared", 100, (0, 0, 1280, 800), hidden=True)
    assert api.restored == [(10, (0, 0, 1280, 800))]


def test_dead_process_handle_prevents_pid_reuse_from_hiding_window(windows):
    api, manager = windows
    manager.register("ai", 100, (0, 0, 1280, 800), hidden=True)
    api.living.remove(100)
    api.shown[10] = True
    manager._apply(manager._entries["ai"])
    assert api.shown[10]
    assert not manager.confirmed_hidden("ai")


def test_new_window_is_hidden_and_reveal_restores_every_window(windows):
    api, manager = windows
    manager.register("ai", 100, (0, 0, 1280, 800), hidden=True)
    api.owners[100].append(11)
    api.shown[11] = True
    manager._apply(manager._entries["ai"])
    assert not api.shown[11]
    manager.reveal_all()
    assert api.shown[10] and api.shown[11]


def test_closed_profile_can_hide_again_on_its_next_launch(windows):
    api, manager = windows
    manager.reveal("ai")
    manager.forget("ai")
    assert manager.register("ai", 100, (0, 0, 1280, 800), hidden=True)


def test_backend_passes_background_flags_only_for_workflow(monkeypatch):
    backend = ProfileBackendClient(AppConfig())
    calls = []
    monkeypatch.setattr(backend.gpm, "start", lambda pid, **kw: calls.append(kw) or {})
    monkeypatch.setattr("app.profile_backends.os.name", "nt")
    try:
        backend.start("ai", background=True, addition_args="--mute-audio")
        assert calls[0]["window_size"] == "1280,800"
        assert "--disable-background-timer-throttling" in calls[0]["addition_args"]
        assert "--mute-audio" in calls[0]["addition_args"]
        assert "--headless" not in calls[0]["addition_args"]
        backend.start("youtube", skip_proxy_check="true")
        assert "addition_args" not in calls[1]
        assert calls[1]["window_pos"] != "-32000,-32000"
    finally:
        backend.close()


def test_hidden_page_keeps_focus_emulation_session():
    async def run():
        session = SimpleNamespace(send=AsyncMock(), detach=AsyncMock())
        context = SimpleNamespace(_phutchot_background=True,
                                  new_cdp_session=AsyncMock(return_value=session))
        page = SimpleNamespace(context=context)
        await keep_page_active(page)
        await keep_page_active(page)
        session.send.assert_awaited_once_with("Emulation.setFocusEmulationEnabled", {"enabled": True})
        assert page._phutchot_focus_session is session
        session.detach.assert_not_awaited()
    asyncio.run(run())


def test_backend_visibility_failure_is_explicit(monkeypatch):
    backend = ProfileBackendClient(AppConfig())
    backend._background_started.add("ai")
    monkeypatch.setattr("app.profile_backends.prepare_browser", AsyncMock(side_effect=RuntimeError("CDP unavailable")))
    try:
        with pytest.raises(ProfileVisibilityError, match="CDP unavailable"):
            asyncio.run(backend.configure_workflow_browser("ai", object()))
    finally:
        backend.close()
