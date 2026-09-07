"""GPM tự kẹt ở trạng thái 'Starting' -> app phải đóng profile để gỡ.

Bối cảnh thật (26/08/2026): GPM v5.0.8 trả về ``Arg_NullReferenceException``
cho MỌI lượt ``profiles/start`` của một profile đang kẹt. Vòng thử lại cũ chỉ
gọi close khi đã cầm sẵn một CDP URL, mà lỗi này xảy ra ngay ở bước start nên
CDP URL luôn rỗng -> app quay vòng vô hạn suốt 4 phút, qua cả hai lần khởi động
lại, và không bao giờ gọi cái lệnh đóng duy nhất có thể gỡ kẹt.
"""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from app.core.config import AppConfig
from app.engine.executor import WorkflowExecutor
from app.gpm.client import GPMClient, GpmError, GpmProfileMissing

from tests.test_graph_profile_sessions import (
    FakeBrowser, FakeBrowserHub, FakeContext, FakeProfileManager,
)

GPM_STUCK = "Arg_NullReferenceException"


class StuckGpm:
    """Start hỏng cho tới khi profile được đóng đúng một lần."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.closed: list[str] = []

    def start(self, profile_id: str, **_kwargs) -> dict:
        self.started.append(profile_id)
        if not self.closed:
            raise GpmError(GPM_STUCK)
        return {"remote_debugging_port": 9222}

    def close_profile(self, profile_id: str) -> dict:
        self.closed.append(profile_id)
        return {}


def _skip_backoff(monkeypatch) -> None:
    """Bỏ thời gian chờ giữa các lượt thử, giữ nguyên số lượt."""
    real_sleep = asyncio.sleep

    async def instant(_seconds):
        await real_sleep(0)

    import app.engine.executor as executor_module
    monkeypatch.setattr(executor_module.asyncio, "sleep", instant)


def _executor(gpm, hub) -> WorkflowExecutor:
    cfg = AppConfig()
    cfg.flow.profile_reopen_delay_seconds = 0.0
    return WorkflowExecutor(
        SimpleNamespace(), gpm, FakeProfileManager(), cfg,
        SimpleNamespace(), hub,
    )


def test_graph_profile_recycles_when_gpm_start_itself_keeps_failing(monkeypatch):
    async def scenario():
        gpm = StuckGpm()
        hub = FakeBrowserHub(FakeBrowser(FakeContext()))
        executor = _executor(gpm, hub)
        profile = SimpleNamespace(id="p-stuck", name="Flow")

        executor._begin_graph_profiles()
        browser, _ctx, _page = await executor._new_graph_page(profile)

        assert browser is hub.browser
        # Đóng đúng một lần rồi start lại được, chứ không quay vòng mãi.
        assert gpm.closed == [profile.id]
        recycle_after = executor.cfg.flow.cdp_recycle_failures
        assert len(gpm.started) == recycle_after + 1

    _skip_backoff(monkeypatch)
    asyncio.run(scenario())


def test_flow_profile_recycles_when_gpm_start_itself_keeps_failing(monkeypatch):
    async def scenario():
        gpm = StuckGpm()
        hub = FakeBrowserHub(FakeBrowser(FakeContext()))
        executor = _executor(gpm, hub)
        profile = SimpleNamespace(id="p-stuck", name="Flow")

        async def fake_flow_page(browser, _url):
            return browser.contexts[0], object()

        import app.engine.executor as executor_module
        monkeypatch.setattr(executor_module, "flow_page", fake_flow_page)

        browser, _ctx, _page = await executor._open_flow_profile_until_ready(
            profile, start_kwargs={}, flow_url="https://labs.google/fx/tools/flow")

        assert browser is hub.browser
        assert gpm.closed == [profile.id]

    _skip_backoff(monkeypatch)
    asyncio.run(scenario())


# -- endpoint đóng profile -------------------------------------------------

WELCOME = {"success": True, "data": "GPMLogin Global API",
           "message": None, "sender": "GPMLoginGlobal v5.0.8-stable"}


def _client(handler) -> GPMClient:
    client = GPMClient()
    client._client = httpx.Client(
        base_url="http://gpm.test/api/v1/",
        transport=httpx.MockTransport(handler),
    )
    return client


def test_close_profile_uses_the_route_that_actually_stops_chrome():
    """v5.0.8 chỉ hiểu ``profiles/stop``; ``profiles/close`` rơi vào trang gốc."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("/profiles/stop/p1"):
            return httpx.Response(200, json={
                "success": True, "data": None, "message": "OK", "sender": "gpm"})
        return httpx.Response(200, json=WELCOME)

    payload = _client(handler).close_profile("p1")

    assert payload["message"] == "OK"
    assert seen == ["/api/v1/profiles/stop/p1"]


def test_close_profile_handles_v508_success_false_with_ok_message():
    """v5.0.8 thật trả về success=False kèm message='OK'."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("/profiles/stop/p1"):
            return httpx.Response(200, json={
                "success": False, "data": None, "message": "OK", "sender": "GPMLoginGlobal v5.0.8-stable"})
        return httpx.Response(200, json=WELCOME)

    payload = _client(handler).close_profile("p1")

    assert payload["message"] == "OK"
    assert seen == ["/api/v1/profiles/stop/p1"]


def test_close_profile_falls_back_to_the_old_route():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/profiles/close/p1"):
            return httpx.Response(200, json={
                "success": True, "data": {"closed": True},
                "message": None, "sender": "gpm"})
        return httpx.Response(200, json=WELCOME)

    assert _client(handler).close_profile("p1")["data"] == {"closed": True}


def test_close_profile_refuses_to_call_a_welcome_page_a_success():
    """Không route nào tồn tại thì phải BÁO LỖI, đừng im lặng coi như đã đóng."""
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=WELCOME)

    with pytest.raises(GpmError):
        _client(handler).close_profile("p1")


# -- hồ sơ đã bị GPM xoá ---------------------------------------------------
#
# Gốc rễ vụ 26/08/2026: DB còn hàng "Flow" id 13201bd9… mà GPM đã xoá, trùng
# tên với hồ sơ "Flow" thật. Pipeline chọn phải hàng chết và GPM trả về
# Arg_NullReferenceException cho mọi lượt start.

class DeletedProfileGpm:
    """GPM v5.0.8 với một profile đã bị xoá."""

    def __init__(self) -> None:
        self.started = 0

    def start(self, _profile_id: str, **_kwargs) -> dict:
        self.started += 1
        raise GpmError(GPM_STUCK)

    def close_profile(self, profile_id: str) -> dict:
        raise GpmProfileMissing(f"GPM không còn profile {profile_id}")


def test_deleted_profile_fails_fast_with_an_actionable_message(monkeypatch):
    async def scenario():
        gpm = DeletedProfileGpm()
        hub = FakeBrowserHub(FakeBrowser(FakeContext()))
        executor = _executor(gpm, hub)
        profile = SimpleNamespace(id="13201bd9", name="Flow")

        executor._begin_graph_profiles()
        with pytest.raises(RuntimeError, match="không còn trong GPM"):
            await executor._new_graph_page(profile)

        # Dừng hẳn ở lượt recycle đầu tiên chứ không quay vòng vô hạn.
        assert gpm.started == executor.cfg.flow.cdp_recycle_failures

    _skip_backoff(monkeypatch)
    asyncio.run(scenario())


def test_close_profile_reports_a_deleted_profile_as_missing():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "success": False, "data": None,
            "message": "PROFILE_NOT_FOUND", "sender": "gpm"})

    with pytest.raises(GpmProfileMissing):
        _client(handler).close_profile("p-gone")
