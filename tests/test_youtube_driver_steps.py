"""Ba bất biến của driver YouTube, đều rút ra từ sự cố thật khi chạy thử.

1. Hộp thoại playlist phải được đóng trên MỌI đường thoát. Bỏ nó mở thì lớp phủ
   nuốt hết click, nút Next bấm không ăn mà không báo gì, và lỗi chỉ lộ ra ba
   bước sau dưới dạng "không bấm được PUBLIC".
2. next_step phải xác nhận đã sang bước mới, chứ không bấm rồi tin là xong.
3. Bằng chứng "đã đăng" KHÁC NHAU theo chế độ hiển thị. Public có hộp thoại
   "Video published"; private/unlisted thì không có hộp nào — hộp thoại upload
   chỉ lặng lẽ đóng lại. Kiểm chứng 2026-08-31 trên Flow 002 bằng một lượt đăng
   private chạy trọn qua hàng đợi: video nằm đúng trên kênh ở chế độ Private,
   nhưng app đứng chờ chữ "published" 90 giây rồi ghi lượt đăng là THẤT BẠI.
"""
import asyncio

import pytest

from app.automation.platforms.youtube import YoutubeDriver, YoutubeUploadError


class FakeLocator:
    def __init__(self, page, selector: str):
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    @property
    def last(self):
        return self

    async def count(self):
        return 1 if self.page.exists(self.selector) else 0

    async def wait_for(self, state="visible", timeout=0):
        if not self.page.exists(self.selector):
            raise TimeoutError(self.selector)

    async def scroll_into_view_if_needed(self, timeout=0):
        return None

    async def click(self, timeout=0, force=False):
        if not self.page.exists(self.selector):
            raise TimeoutError(self.selector)
        self.page.clicks.append(self.selector)
        self.page.on_click(self.selector)

    async def type(self, text):
        self.page.typed.append(text)

    def locator(self, selector: str):
        return FakeLocator(self.page, selector)

    def get_by_text(self, text, exact=False):
        return FakeLocator(self.page, f"text={text}")


class FakeKeyboard:
    def __init__(self, page):
        self.page = page

    async def press(self, key):
        self.page.keys.append(key)
        if key == "Escape":
            self.page.on_escape()


class FakePage:
    """Trang giả tối thiểu: chỉ đủ cho logic bước và hộp thoại playlist."""

    def __init__(self, *, playlists=("Nhạc hay",), dialog_closes=True,
                 next_works=True):
        self.state = {"step": 0, "dialog_open": False, "expanded": False}
        self.playlists = list(playlists)
        self.dialog_closes = dialog_closes
        self.next_works = next_works
        self.clicks: list[str] = []
        self.typed: list[str] = []
        self.keys: list[str] = []
        self.keyboard = FakeKeyboard(self)
        self.url = "https://studio.youtube.com/"

    # -- khớp selector -----------------------------------------------------
    def exists(self, selector: str) -> bool:
        if "dropdown-trigger" in selector:
            return True
        if "checkbox-0" in selector:
            return bool(self.playlists) and self.state["dialog_open"]
        if selector.startswith("text=Done"):
            return self.state["dialog_open"]
        if "#next-button" in selector:
            return True
        return True

    def on_click(self, selector: str) -> None:
        if "dropdown-trigger" in selector:
            self.state["dialog_open"] = True
        elif selector.startswith("text=Done"):
            if self.dialog_closes:
                self.state["dialog_open"] = False
        elif "#next-button" in selector:
            # Lớp phủ của hộp thoại playlist nuốt click, y như trên UI thật.
            if self.next_works and not self.state["dialog_open"]:
                self.state["step"] += 1

    def on_escape(self) -> None:
        if self.dialog_closes:
            self.state["dialog_open"] = False

    # -- API playwright ----------------------------------------------------
    def locator(self, selector: str):
        return FakeLocator(self, selector)

    def get_by_text(self, text, exact=False):
        return FakeLocator(self, f"text={text}")

    def get_by_role(self, role, name="", exact=False):
        return FakeLocator(self, f"role={role}:{name}")

    async def wait_for_timeout(self, ms):
        await asyncio.sleep(0)

    async def evaluate(self, script, arg=None):
        # _has_visible_child(selector) — phép đo dùng chung cho hộp thoại có vỏ
        # cao 0px; nhận diện qua việc có tham số selector đi kèm.
        if arg is not None:
            return {"ytcp-playlist-dialog": self.state["dialog_open"],
                    "ytve-endscreen-modal": self.state.get("endscreen_open", False),
                    }.get(arg, False)
        if "step-badge" in script:
            return self.state["step"]
        if "checkbox-0" in script:
            return self.playlists[0] if self.playlists else ""
        if "tags-container" in script:
            return self.state["expanded"]
        return ""


def _driver(page) -> YoutubeDriver:
    return YoutubeDriver(page)


# --- hộp thoại playlist ---------------------------------------------------
def test_playlist_dialog_is_closed_after_picking_the_first_one():
    page = FakePage(playlists=["Nhạc hay", "Khác"])
    name = asyncio.run(_driver(page).select_first_playlist())
    assert name == "Nhạc hay"
    assert page.state["dialog_open"] is False


def test_playlist_dialog_is_closed_even_when_the_channel_has_none():
    """Đây chính là ca đã làm hỏng lượt đăng thật: không có playlist thì hàm
    thoát sớm, và trước khi sửa nó bỏ lại hộp thoại đang mở."""
    page = FakePage(playlists=[])
    name = asyncio.run(_driver(page).select_first_playlist())
    assert name == ""
    assert page.state["dialog_open"] is False


def test_a_dialog_that_refuses_to_close_fails_loudly_right_there():
    page = FakePage(playlists=[], dialog_closes=False)
    with pytest.raises(YoutubeUploadError, match="hộp thoại playlist"):
        asyncio.run(_driver(page).select_first_playlist())


def test_next_still_advances_after_the_playlist_step():
    page = FakePage(playlists=["Nhạc hay"])
    driver = _driver(page)

    async def scenario():
        await driver.select_first_playlist()
        return await driver.next_step(expect=1)

    assert asyncio.run(scenario()) == 1


def test_a_zero_height_host_still_counts_as_an_open_dialog():
    """Cái bẫy đã cắn hai lần: <ytcp-playlist-dialog> và <ytve-endscreen-modal>
    đều là vỏ cao 0px, nên phải đo qua CON của chúng. Nếu ai đó quay lại đo trên
    chính cái vỏ, hai test dưới đây sẽ đỏ."""
    page = FakePage()
    driver = _driver(page)
    page.state["dialog_open"] = True
    page.state["endscreen_open"] = True
    assert asyncio.run(driver._playlist_dialog_open()) is True
    assert asyncio.run(driver._end_screen_modal_open()) is True
    page.state["dialog_open"] = False
    page.state["endscreen_open"] = False
    assert asyncio.run(driver._playlist_dialog_open()) is False
    assert asyncio.run(driver._end_screen_modal_open()) is False


# --- xác nhận bước --------------------------------------------------------
def test_next_step_reports_where_it_got_stuck_instead_of_moving_on():
    page = FakePage(next_works=False)
    with pytest.raises(YoutubeUploadError, match="Details"):
        asyncio.run(_driver(page).next_step(expect=1))


def test_next_step_returns_the_new_step_index():
    page = FakePage()
    assert asyncio.run(_driver(page).next_step(expect=1)) == 1


# --- bằng chứng đã đăng ---------------------------------------------------
class PublishPage(FakePage):
    """Chỉ đủ cho _wait_published: hộp thoại upload còn hay đã đóng."""

    def __init__(self, *, dialog_open=True, confirm=None):
        super().__init__()
        self.dialog_open = dialog_open
        self.confirm = confirm          # payload của hộp "Video published"

    async def evaluate(self, script, arg=None):
        if "!!document.querySelector" in script:            # _exists
            return ("ytcp-uploads-dialog" in str(arg)) and self.dialog_open
        if "step-badge" in script and "querySelectorAll" in script:
            return self.confirm
        return await super().evaluate(script, arg)


def test_public_still_needs_the_published_dialog():
    page = PublishPage(confirm={"text": "Video published", "url": "https://youtu.be/x"})
    found = asyncio.run(_driver(page)._wait_published("public", timeout=5))
    assert found["url"].endswith("/x")

    with pytest.raises(YoutubeUploadError, match="không hiện xác nhận"):
        asyncio.run(_driver(PublishPage())._wait_published("public", timeout=0.1))


def test_private_counts_the_closed_dialog_as_proof():
    """Không có hộp xác nhận nào ở chế độ private — chờ nó là ghi sai kết quả
    cho một lượt đăng đã thành công."""
    page = PublishPage(dialog_open=False)
    found = asyncio.run(_driver(page)._wait_published("private", timeout=5))
    assert "private" in found["text"]
    assert found["url"] == ""            # link lấy từ trước lúc bấm


def test_a_private_click_that_missed_still_fails_loudly():
    """Hộp thoại còn nguyên = cú bấm trượt. Đó mới là thất bại thật."""
    with pytest.raises(YoutubeUploadError, match="vẫn còn nguyên"):
        asyncio.run(_driver(PublishPage(dialog_open=True))
                    ._wait_published("unlisted", timeout=0.1))
