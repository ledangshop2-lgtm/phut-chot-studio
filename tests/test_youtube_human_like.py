"""Thao tác giống người thật khi đăng YouTube.

Ba dấu hiệu máy rõ nhất trên một form: gõ từng ký tự với nhịp đều, không nghỉ
giữa các thao tác, và chuỗi hành động chính xác tuyệt đối không thừa một cú
cuộn nào. Test dưới đây khoá cả ba.
"""
import asyncio
import random

from app.automation.platforms.youtube import YoutubeDriver


class FakeKeyboard:
    def __init__(self, page):
        self.page = page

    async def press(self, key):
        self.page.events.append(("press", key))

    async def insert_text(self, text):
        self.page.events.append(("insert_text", text))


class FakeMouse:
    def __init__(self, page):
        self.page = page

    async def wheel(self, dx, dy):
        self.page.events.append(("wheel", dy))


class FakeLocator:
    def __init__(self, page):
        self.page = page

    async def click(self, **kw):
        self.page.events.append(("click", None))

    async def type(self, text):          # nếu code quay lại gõ chữ -> lộ ngay
        self.page.events.append(("type", text))


class FakePage:
    def __init__(self, clipboard_works=True):
        self.events: list[tuple] = []
        self.waits: list[int] = []
        self.keyboard = FakeKeyboard(self)
        self.mouse = FakeMouse(self)
        self.clipboard_works = clipboard_works

    async def wait_for_timeout(self, ms):
        self.waits.append(int(ms))

    async def evaluate(self, script, arg=None):
        if "clipboard" in script:
            if not self.clipboard_works:
                raise RuntimeError("clipboard bị chặn")
            self.events.append(("clipboard", arg))
            return None
        return ""

    def locator(self, selector):
        return FakeLocator(self)


def _driver(page, **kw) -> YoutubeDriver:
    return YoutubeDriver(page, **kw)


# --- dán, không gõ --------------------------------------------------------
def test_text_is_pasted_never_typed_character_by_character():
    page = FakePage()
    driver = _driver(page)
    asyncio.run(driver.paste(page.locator("#box"), "Mô tả dài của video"))

    kinds = [kind for kind, _ in page.events]
    assert "type" not in kinds                       # không gõ từng ký tự
    assert ("clipboard", "Mô tả dài của video") in page.events
    assert ("press", "Control+V") in page.events


def test_blocked_clipboard_falls_back_to_inserting_the_whole_string():
    page = FakePage(clipboard_works=False)
    driver = _driver(page)
    asyncio.run(driver.paste(page.locator("#box"), "abc"))

    kinds = [kind for kind, _ in page.events]
    assert "type" not in kinds                       # vẫn không gõ từng phím
    assert ("insert_text", "abc") in page.events


# --- nghỉ ngẫu nhiên ------------------------------------------------------
def test_pauses_are_random_inside_the_configured_window():
    page = FakePage()
    driver = _driver(page, step_delay=(0.5, 1.5))
    delays = [asyncio.run(driver.pause("thao tác")) for _ in range(40)]

    assert all(0.5 <= d <= 1.5 for d in delays)
    assert len(set(delays)) > 5                      # thật sự ngẫu nhiên


def test_a_reversed_window_is_accepted_instead_of_never_pausing():
    driver = _driver(FakePage(), step_delay=(2.0, 0.5))
    assert (driver._delay_min, driver._delay_max) == (0.5, 2.0)


def test_turning_human_mode_off_removes_every_pause_and_scroll():
    page = FakePage()
    driver = _driver(page, human=False)
    assert asyncio.run(driver.pause("thao tác")) == 0.0
    asyncio.run(driver.wander())
    assert page.events == []


# --- cuộn vu vơ -----------------------------------------------------------
def test_it_sometimes_scrolls_around_before_acting_and_sometimes_does_not():
    page = FakePage()
    driver = _driver(page, step_delay=(0.0, 0.0))
    random.seed(7)
    for _ in range(60):
        asyncio.run(driver.wander())

    wheels = [dy for kind, dy in page.events if kind == "wheel"]
    assert wheels, "chưa bao giờ cuộn -> vẫn còn máy móc"
    assert len(wheels) < 60 * 3, "cuộn mọi lần cũng là một khuôn máy khác"
    assert any(dy > 0 for dy in wheels) and any(dy < 0 for dy in wheels)
