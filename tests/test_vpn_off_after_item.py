"""Xong một mục là VPN trên mọi profile mục đó dùng phải tắt.

Flow bật/xoay Urban VPN khi bị nghẽn lúc chờ render và không có gì tắt nó đi;
để nguyên thì profile ngồi lại trên IP nước ngoài sang cả lần chạy sau. Lượt
đăng YouTube KHÔNG tính: nó chạy ở hàng đợi riêng và tự tắt VPN trước khi upload.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import app.engine.executor as executor_module
from app.automation.urban_vpn import VpnChangeResult, VpnResult
from app.core.config import AppConfig
from app.engine.executor import WorkflowExecutor


class FakeProfileManager:
    def __init__(self) -> None:
        self.released: list[tuple[str, dict]] = []

    def acquire(self, profile_id: str) -> bool:
        return True

    def release(self, profile_id: str, **kwargs) -> None:
        self.released.append((profile_id, kwargs))


class FakeGpm:
    def __init__(self) -> None:
        self.closed: list[str] = []

    def start(self, profile_id: str, **kwargs) -> dict:
        return {"remote_debugging_port": 9222}

    def close_profile(self, profile_id: str) -> dict:
        self.closed.append(profile_id)
        return {}


class FakeContext:
    async def new_page(self):
        return SimpleNamespace()


class FakeBrowser:
    def __init__(self, context) -> None:
        self.contexts = [context]


class FakeHub:
    def __init__(self, browser) -> None:
        self.browser = browser

    async def connect(self, cdp_url: str):
        return self.browser


class VpnSpy:
    """Thay chỗ ``turn_off_urban_vpn`` và ghi lại nó được gọi trên context nào."""

    def __init__(self, status: VpnResult = VpnResult.SUCCESS) -> None:
        self.calls: list[tuple[object, str]] = []
        self.status = status

    async def __call__(self, ctx, profile_name="", **kwargs) -> VpnChangeResult:
        self.calls.append((ctx, profile_name))
        return VpnChangeResult(status=self.status)


def _executor(cfg: AppConfig, context: FakeContext, gpm: FakeGpm,
              profile_manager: FakeProfileManager) -> WorkflowExecutor:
    return WorkflowExecutor(
        SimpleNamespace(), gpm, profile_manager, cfg, SimpleNamespace(),
        FakeHub(FakeBrowser(context)))


def _run_one_item(cfg: AppConfig, spy: VpnSpy, *, profiles=("Profile 1",)):
    """Mở các profile như engine sơ đồ vẫn làm, rồi kết thúc mục."""
    gpm, manager, context = FakeGpm(), FakeProfileManager(), FakeContext()

    async def scenario():
        executor = _executor(cfg, context, gpm, manager)
        executor._begin_graph_profiles()
        for index, name in enumerate(profiles, 1):
            await executor._new_graph_page(
                SimpleNamespace(id=f"profile-{index}", name=name))
        await executor._end_graph_profiles()

    saved = executor_module.turn_off_urban_vpn
    executor_module.turn_off_urban_vpn = spy
    original_sleep = asyncio.sleep
    executor_module.asyncio.sleep = lambda _s: original_sleep(0)
    try:
        asyncio.run(scenario())
    finally:
        executor_module.turn_off_urban_vpn = saved
        executor_module.asyncio.sleep = original_sleep
    return gpm, manager, context


def test_finishing_an_item_turns_the_vpn_off_on_every_profile_it_used():
    spy = VpnSpy()

    _gpm, _manager, context = _run_one_item(
        AppConfig(), spy, profiles=("Flow 001", "Flow 002"))

    assert [name for _ctx, name in spy.calls] == ["Flow 001", "Flow 002"]
    assert all(ctx is context for ctx, _name in spy.calls)


def test_vpn_is_turned_off_before_the_profile_is_closed():
    """Đóng trình duyệt trước thì không còn popup nào để bấm nút tắt."""
    order: list[str] = []

    class OrderedGpm(FakeGpm):
        def close_profile(self, profile_id: str) -> dict:
            order.append("close")
            return super().close_profile(profile_id)

    class OrderedSpy(VpnSpy):
        async def __call__(self, ctx, profile_name="", **kwargs):
            order.append("vpn_off")
            return await super().__call__(ctx, profile_name, **kwargs)

    cfg = AppConfig()
    cfg.gpm.auto_close_after_done = True
    gpm, manager, context = OrderedGpm(), FakeProfileManager(), FakeContext()
    spy = OrderedSpy()

    async def scenario():
        executor = _executor(cfg, context, gpm, manager)
        executor._begin_graph_profiles()
        await executor._new_graph_page(
            SimpleNamespace(id="profile-1", name="Flow 001"))
        await executor._end_graph_profiles()

    saved = executor_module.turn_off_urban_vpn
    executor_module.turn_off_urban_vpn = spy
    original_sleep = asyncio.sleep
    executor_module.asyncio.sleep = lambda _s: original_sleep(0)
    try:
        asyncio.run(scenario())
    finally:
        executor_module.turn_off_urban_vpn = saved
        executor_module.asyncio.sleep = original_sleep

    assert order == ["vpn_off", "close"]
    assert gpm.closed == ["profile-1"]


def test_a_failed_vpn_shutdown_still_releases_the_profile():
    class Boom(VpnSpy):
        async def __call__(self, ctx, profile_name="", **kwargs):
            raise RuntimeError("popup không mở được")

    _gpm, manager, _context = _run_one_item(AppConfig(), Boom())

    assert manager.released == [("profile-1", {"success": True})]


def test_vpn_still_on_after_the_attempt_is_only_a_warning():
    spy = VpnSpy(status=VpnResult.FAILED_DISCONNECT_TIMEOUT)

    _gpm, manager, _context = _run_one_item(AppConfig(), spy)

    assert len(spy.calls) == 1
    assert manager.released == [("profile-1", {"success": True})]


def test_the_step_can_be_switched_off_in_settings():
    cfg = AppConfig()
    cfg.urban_vpn_rotation.off_after_item = False
    spy = VpnSpy()

    _run_one_item(cfg, spy)

    assert spy.calls == []
