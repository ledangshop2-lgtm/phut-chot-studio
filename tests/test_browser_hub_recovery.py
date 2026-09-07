"""Dựng lại Playwright driver khi nó chết.

Sự cố thật (log 17:34:26): "Connection closed while reading from the driver" —
tiến trình driver node.js chết, kéo theo mọi profile đang mở. Trước khi sửa,
`_pw` vẫn khác None nên `ensure_started` bỏ qua và MỌI lần connect sau đó đều
hỏng y hệt: app không bao giờ mở lại được cho tới khi khởi động lại tay.
"""
import asyncio

import pytest

from app.automation.browser import BrowserHub, is_driver_dead
from app.native_chrome import native_profile_id, remember_profile_marker


class FakeChromium:
    def __init__(self, driver):
        self.driver = driver

    async def connect_over_cdp(self, url):
        self.driver.connects.append(url)
        if self.driver.dead:
            raise RuntimeError(
                "BrowserType.connect_over_cdp: Connection closed while reading "
                "from the driver")
        return f"browser@{self.driver.serial}"


class FakeDriver:
    """Một 'lần chạy' của tiến trình playwright."""

    counter = 0

    def __init__(self):
        FakeDriver.counter += 1
        self.serial = FakeDriver.counter
        self.dead = False
        self.connects: list[str] = []
        self.stopped = False
        self.chromium = FakeChromium(self)

    async def stop(self):
        self.stopped = True


def _hub(monkeypatch) -> tuple[BrowserHub, list[FakeDriver]]:
    drivers: list[FakeDriver] = []
    hub = BrowserHub()

    async def fake_ensure():
        async with hub._start_lock:
            if hub._pw is None:
                driver = FakeDriver()
                drivers.append(driver)
                hub._pw = driver
                hub._generation += 1
            return hub._generation

    monkeypatch.setattr(hub, "ensure_started", fake_ensure)
    return hub, drivers


# --- nhận diện lỗi --------------------------------------------------------
def test_recognises_a_dead_driver_but_not_an_ordinary_connection_refusal():
    assert is_driver_dead(RuntimeError("Connection closed while reading from the driver"))
    assert is_driver_dead(RuntimeError("Target closed"))
    # CDP chưa kịp mở cổng là chuyện thường, KHÔNG được coi là driver chết:
    # dựng lại driver ở đây chỉ tổ che mất vòng thử lại của bên gọi.
    assert not is_driver_dead(RuntimeError("connect ECONNREFUSED 127.0.0.1:9222"))


# --- dựng lại -------------------------------------------------------------
def test_a_dead_driver_is_rebuilt_and_the_connection_succeeds(monkeypatch):
    hub, drivers = _hub(monkeypatch)

    async def scenario():
        first = await hub.connect("http://127.0.0.1:1111")
        drivers[0].dead = True                 # tiến trình driver chết
        second = await hub.connect("http://127.0.0.1:2222")
        return first, second

    first, second = asyncio.run(scenario())

    assert len(drivers) == 2                   # đã dựng driver mới
    assert drivers[0].stopped                  # driver chết được dọn
    assert first != second                     # kết nối mới, không phải cái cũ
    assert drivers[1].connects == ["http://127.0.0.1:2222"]


def test_an_ordinary_error_is_passed_through_without_rebuilding(monkeypatch):
    hub, drivers = _hub(monkeypatch)

    async def scenario():
        await hub.connect("http://127.0.0.1:1111")

        async def refuse(url):
            raise RuntimeError("connect ECONNREFUSED 127.0.0.1:1111")

        drivers[0].chromium.connect_over_cdp = refuse
        with pytest.raises(RuntimeError, match="ECONNREFUSED"):
            await hub.connect("http://127.0.0.1:1111")

    asyncio.run(scenario())
    assert len(drivers) == 1                   # không đụng gì tới driver


def test_many_workers_hitting_the_dead_driver_rebuild_it_only_once(monkeypatch):
    """Flow chạy nhiều profile song song nên tất cả cùng vấp một lúc. Mỗi worker
    dựng lại một driver thì thành N tiến trình rác."""
    hub, drivers = _hub(monkeypatch)

    async def scenario():
        await hub.connect("http://127.0.0.1:1111")
        drivers[0].dead = True
        await asyncio.gather(*(hub.connect(f"http://127.0.0.1:{2000 + i}")
                               for i in range(6)))

    asyncio.run(scenario())
    assert len(drivers) == 2                   # đúng một lần dựng lại


def test_native_chrome_permission_connection_is_reused_for_every_profile_and_item(
        monkeypatch):
    """One accepted CDP session serves Profile 3/48 and later Run-All items."""
    marker3 = "file:///marker.html#profile3"
    marker48 = "file:///marker.html#profile48"
    pid3 = native_profile_id("Profile 3")
    pid48 = native_profile_id("Profile 48")
    remember_profile_marker(pid3, marker3)
    remember_profile_marker(pid48, marker48)

    class Page:
        def __init__(self, url):
            self.url = url

    class Context:
        def __init__(self, marker):
            self.pages = [Page(marker)]

    class Browser:
        def __init__(self):
            self.contexts = [Context(marker3), Context(marker48)]

        def is_connected(self):
            return True

    browser = Browser()
    connects = []
    hub = BrowserHub()

    class Chromium:
        async def connect_over_cdp(self, url):
            connects.append(url)
            return browser

    class Driver:
        chromium = Chromium()

    async def fake_ensure():
        hub._pw = Driver()
        return 1

    monkeypatch.setattr(hub, "ensure_started", fake_ensure)

    async def scenario():
        first = await hub.connect("ws://127.0.0.1:9222/devtools/browser/x", pid3)
        second_item = await hub.connect(
            "ws://127.0.0.1:9222/devtools/browser/x", pid3)
        other_profile = await hub.connect(
            "ws://127.0.0.1:9222/devtools/browser/x", pid48)
        return first, second_item, other_profile

    first, second_item, other_profile = asyncio.run(scenario())

    assert connects == ["ws://127.0.0.1:9222/devtools/browser/x"]
    assert first.contexts[0].pages[0].url == marker3
    assert second_item.contexts[0].pages[0].url == marker3
    assert other_profile.contexts[0].pages[0].url == marker48
