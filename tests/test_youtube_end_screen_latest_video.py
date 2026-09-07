"""End screen chỉ làm ĐÚNG MỘT VIỆC: nhập từ video đăng gần nhất.

Trang giả dưới đây dựng theo đúng cái quan sát được trong một lượt đăng THẬT
(Flow 002, 2026-08-19): nút "Import from video" trên dòng End screen chỉ MỞ
EDITOR, phải bấm nút import thứ hai ở trong editor thì <ytcp-video-pick-dialog>
mới hiện lưới <ytcp-entity-card.card>.

RÚT GỌN 2026-09-01. ``set_end_screen`` bỏ hẳn hai nhánh cũ:

* Đường lui bảng mẫu (bấm "Add" -> lấy mẫu đầu tiên). Gắn một mẫu trống thì
  thà không gắn, nên giờ bảng chọn rỗng — hoặc chỉ có đúng bản nháp đang đăng —
  là trả "" và đi tiếp. Thiếu End screen không phải lỗi.
* Đoạn kéo mép phải của cảnh cuối trên timeline. Không còn thao tác chuột
  down/up nào trong cả bước này nữa.

Còn lại đúng chuỗi: khoá thì bỏ qua -> ép khung nhìn -> "Import from video" ->
"Import from video" trong editor -> bấm ô ĐẦU TIÊN không phải chính bản nháp
đang đăng -> Save. Mọi đường thoát đều phải đóng sạch editor, vì bỏ nó mở là
lớp phủ nuốt luôn cú bấm Next ngay sau đó.
"""
import asyncio

from app.automation.platforms.youtube import YoutubeDriver


class FakeLocator:
    def __init__(self, page, selector: str, index: int = 0):
        self.page = page
        self.selector = selector
        self.index = index

    @property
    def first(self):
        return self

    @property
    def last(self):
        return self

    def nth(self, index):
        # Giữ lại chỉ số thật: bước bỏ qua bản nháp đang đăng chỉ đúng khi cú
        # bấm rơi vào ĐÚNG ô đã chọn, chứ không phải luôn luôn ô đầu.
        return FakeLocator(self.page, self.selector, index)

    async def count(self):
        return self.page.count(self.selector)

    async def wait_for(self, state="visible", timeout=0):
        if not self.page.count(self.selector):
            raise TimeoutError(self.selector)

    async def scroll_into_view_if_needed(self, timeout=0):
        return None

    async def hover(self, timeout=0):
        return None

    async def inner_text(self):
        return self.page.text_of(self.selector)

    async def click(self, timeout=0, force=False):
        if not self.page.count(self.selector):
            raise TimeoutError(self.selector)
        self.page.clicks.append(self.selector)
        self.page.on_click(self.selector, self.index)

    def get_by_text(self, text, exact=False):
        return FakeLocator(self.page, f"text={text}")


class FakeKeyboard:
    def __init__(self, page):
        self.page = page

    async def press(self, key):
        self.page.keys.append(key)
        if key == "Escape":
            self.page.state["editor"] = False
            self.page.state["picker"] = False


class FakeMouse:
    """Ghi lại MỌI thao tác chuột, kể cả loại lẽ ra không bao giờ được dùng.

    Từ 2026-09-01 bước End screen không kéo timeline nữa; ``down``/``up`` có mặt
    ở đây chỉ để một ngày nào đó đoạn kéo lén quay lại thì test bắt được ngay,
    chứ không phải im lặng đi qua.
    """

    def __init__(self, page):
        self.page = page
        self.events: list[tuple] = []

    async def wheel(self, dx, dy):
        self.events.append(("wheel", dx, dy))

    async def move(self, x, y, steps=1):
        self.events.append(("move", x, y))

    async def down(self):
        self.events.append(("down",))

    async def up(self):
        self.events.append(("up",))

    async def click(self, x, y):
        self.events.append(("click", x, y))


class FakePage:
    """Bước "Video elements" tối giản, theo đúng DOM thật đã kiểm chứng."""

    LATEST = "video mới nhất của kênh"

    def __init__(self, *, videos=8, import_disabled=False, short_video=False,
                 card_labels=None, viewport=(1440, 960)):
        self.import_disabled = import_disabled
        self.short_video = short_video
        # Nhãn từng ô trong bảng chọn, đúng thứ tự hiển thị. Mặc định: kênh chỉ
        # toàn video cũ, không có bản nháp đang đăng chen vào.
        self.card_labels = list(card_labels) if card_labels is not None else [
            self.LATEST] * videos
        self.videos = len(self.card_labels)
        self.viewport = viewport
        self.state = {"editor": False, "picker": False, "picked": None}
        self.clicks: list[str] = []
        self.keys: list[str] = []
        self.keyboard = FakeKeyboard(self)
        self.mouse = FakeMouse(self)
        self.url = "https://studio.youtube.com/"

    # -- khớp selector -----------------------------------------------------
    def count(self, selector: str) -> int:
        if "ytcp-entity-card" in selector:
            return self.videos if self.state["picker"] else 0
        if "import-endscreen-from-video" in selector:
            return 1 if self.state["editor"] else 0
        if "import-from-video-button" in selector:
            return 0 if self.import_disabled else 1
        if "endscreens-button" in selector:
            return 1
        if "save-button" in selector:
            return 1 if self.state["editor"] else 0
        if selector.startswith("text="):
            return 0
        return 1

    def text_of(self, selector: str) -> str:
        if "ytcp-entity-card" in selector:
            return self.LATEST
        return ""

    def on_click(self, selector: str, index: int = 0) -> None:
        if "import-from-video-button" in selector:
            self.state["editor"] = True          # CHỈ mở editor, chưa có bảng chọn
        elif "import-endscreen-from-video" in selector:
            if self.videos:
                self.state["picker"] = True
        elif "endscreens-button" in selector:
            self.state["editor"] = True
        elif "ytcp-entity-card" in selector:
            self.state["picked"] = (self.card_labels[index]
                                    if index < len(self.card_labels) else self.LATEST)
            self.state["picker"] = False
        elif "save-button" in selector:
            self.state["editor"] = False

    # -- API playwright ----------------------------------------------------
    def locator(self, selector: str):
        return FakeLocator(self, selector)

    def get_by_text(self, text, exact=False):
        return FakeLocator(self, f"text={text}")

    async def wait_for_timeout(self, ms):
        await asyncio.sleep(0)

    async def wait_for_selector(self, selector, timeout=0, state="visible"):
        if not self.count(selector):
            raise TimeoutError(selector)

    async def evaluate(self, script, arg=None):
        if "window.innerWidth" in script:                       # ensure_viewport
            return list(self.viewport)
        if "ytcp-video-pick-dialog" in script:                  # _PICK_LABELS_JS
            return list(self.card_labels) if self.state["picker"] else []
        if arg is None:
            return ""
        if "querySelectorAll" in script:                       # _has_visible_child
            return {"ytve-endscreen-modal": self.state["editor"]}.get(arg, False)
        if "getBoundingClientRect" in script:                   # _usable
            if "import-from-video-button" in str(arg):
                return not (self.short_video or self.import_disabled)
            return True
        if "hasAttribute('disabled')" in script:                # _disabled
            return self.short_video if "endscreens-button" in str(arg) else False
        return ""


def _driver(page) -> YoutubeDriver:
    return YoutubeDriver(page, human=False)


def test_channel_with_videos_imports_the_latest_one():
    page = FakePage(videos=8)
    label = asyncio.run(_driver(page).set_end_screen())
    assert label == FakePage.LATEST
    assert page.state["picked"] == FakePage.LATEST
    # "Add" chỉ còn dùng để hỏi dòng này có bị khoá không, không bao giờ bấm.
    assert not any("#endscreens-button" in c for c in page.clicks)


def test_the_row_button_alone_is_not_enough_to_reach_the_picker():
    """Bẫy đã cắn một lần: bấm 'Import from video' ở dòng End screen mới chỉ mở
    editor. Thiếu cú bấm thứ hai là bảng chọn không bao giờ hiện."""
    page = FakePage(videos=8)
    asyncio.run(_driver(page).set_end_screen())
    assert page.clicks[0].endswith("#import-from-video-button")
    assert any("import-endscreen-from-video" in c for c in page.clicks)


def test_an_empty_picker_skips_the_end_screen():
    """Kênh chưa có video nào: bảng chọn rỗng thì BỎ QUA.

    Đường lui cũ bấm "Add" rồi gắn mẫu đầu tiên — một mẫu TRỐNG, chẳng trỏ đi
    đâu. Bỏ từ 2026-09-01: thà không có End screen còn hơn có một cái rỗng.
    """
    page = FakePage(videos=0)
    assert asyncio.run(_driver(page).set_end_screen()) == ""
    assert page.state["picked"] is None
    assert not any("#endscreens-button" in c for c in page.clicks)
    assert page.state["editor"] is False, "bỏ editor mở là chặn nút Next sau đó"


def test_no_usable_import_button_skips_the_end_screen():
    """Nút Import không dùng được (video đã sẵn end screen, hoặc kênh trống)
    thì đi tiếp ngay, không mở editor để rồi phải mò đường đóng lại."""
    page = FakePage(videos=8, import_disabled=True)
    assert asyncio.run(_driver(page).set_end_screen()) == ""
    assert page.clicks == []
    assert page.state["editor"] is False


def test_end_screen_is_saved_with_the_id_not_the_word_save():
    """Nút lưu là #save-button của <ytve-modal-host>; bám chữ 'Save' thì hụt."""
    page = FakePage(videos=8)
    asyncio.run(_driver(page).set_end_screen())
    assert "#save-button" in page.clicks
    assert page.state["editor"] is False        # editor đã đóng = đã lưu


def test_short_video_skips_end_screen_entirely():
    page = FakePage(videos=8, short_video=True)
    assert asyncio.run(_driver(page).set_end_screen()) == "bị khoá"
    assert page.clicks == []


def test_the_timeline_is_never_dragged_any_more():
    """Bỏ từ 2026-09-01: ba tay nắm ``ytve-endscreen-marker`` nằm ở LỚP KHÁC
    với ``ytve-endscreen-row``, ghép bằng toạ độ Y là đoán mò — kéo hụt thì
    phần tử đứng yên mà chẳng ai báo lỗi. Một lượt thành công giờ không được
    phát ra cú nhấn giữ chuột nào."""
    page = FakePage(videos=8)
    assert asyncio.run(_driver(page).set_end_screen()) == FakePage.LATEST
    kinds = [event[0] for event in page.mouse.events]
    assert "down" not in kinds and "up" not in kinds, page.mouse.events


# --------------------------------------------------------------------------
# Bản nháp đang đăng CŨNG nằm trong bảng chọn (kiểm chứng 2026-08-28, Flow 002:
# nó chiếm luôn ô đầu tiên). Lấy ô đầu một cách máy móc = nhập end screen từ
# chính nó. YouTube index bản nháp nhanh chậm tuỳ lúc nên lỗi này chập chờn.
# --------------------------------------------------------------------------

MINE = "Orcas in 45 Seconds 1080p"


def test_the_video_being_uploaded_is_never_used_as_the_source():
    page = FakePage(card_labels=[MINE, FakePage.LATEST, "video cũ hơn"])
    label = asyncio.run(_driver(page).set_end_screen(skip_title=MINE))
    assert label == FakePage.LATEST
    assert page.state["picked"] == FakePage.LATEST


def test_only_our_own_draft_in_the_picker_skips_the_end_screen():
    """Bảng chọn chỉ có đúng bản nháp đang đăng cũng là "không có gì để lấy".

    Trỏ về chính mình còn tệ hơn bỏ trắng: bản nháp thì chưa có end screen nào
    để nhập. Trước 2026-09-01 chỗ này rơi về bảng mẫu.
    """
    page = FakePage(card_labels=[MINE])
    assert asyncio.run(_driver(page).set_end_screen(skip_title=MINE)) == ""
    assert page.state["picked"] is None
    assert not any("#endscreens-button" in c for c in page.clicks)
    assert page.state["editor"] is False


def test_self_match_ignores_spacing_and_punctuation():
    """Tiêu đề đi từ tên file qua YouTube là biến dạng: dấu gạch bị nuốt, khoảng
    trắng nhân đôi. So thẳng chuỗi là trượt, và trượt thì lại lấy nhầm chính nó."""
    page = FakePage(card_labels=["Orcas in 45 Seconds   1080p", FakePage.LATEST])
    label = asyncio.run(
        _driver(page).set_end_screen(skip_title="Orcas in 45 Seconds - 1080p"))
    assert label == FakePage.LATEST


def test_without_a_title_the_first_card_is_still_taken():
    """Không biết tiêu đề thì giữ nếp cũ, đừng bỏ trắng End screen."""
    page = FakePage(videos=8)
    assert asyncio.run(_driver(page).set_end_screen()) == FakePage.LATEST


# --------------------------------------------------------------------------
# Khung nhìn
# --------------------------------------------------------------------------

class ViewportPage(FakePage):
    """Cửa sổ tí hon, đúng cái đo được trên Flow 002: 848x315."""

    def __init__(self, **kw):
        super().__init__(viewport=(848, 315), **kw)
        self.overrides: list[dict] = []
        self.context = self

    async def new_cdp_session(self, page):
        return _FakeCdp(self)


class _FakeCdp:
    def __init__(self, page):
        self.page = page

    async def send(self, method, params=None):
        if method == "Emulation.setDeviceMetricsOverride":
            self.page.overrides.append(params or {})
            self.page.viewport = (params["width"], params["height"])
        return {}

    async def detach(self):
        return None


def test_a_cramped_window_is_widened_before_touching_the_end_screen():
    """848x315 là cái đo được thật: nút Save nằm ở x=874 — ngoài vùng nhìn,
    elementFromPoint ra null nên mọi cú bấm đều trượt mà KHÔNG ném lỗi. Đây là
    gốc của kiểu hỏng 'lâu lâu mới bị'."""
    page = ViewportPage(videos=8)
    asyncio.run(_driver(page).set_end_screen())
    assert page.overrides, "không ép khung nhìn"
    assert page.overrides[0]["width"] >= YoutubeDriver.MIN_VIEWPORT[0]
    assert page.overrides[0]["height"] >= YoutubeDriver.MIN_VIEWPORT[1]


def test_a_roomy_window_is_left_alone():
    page = ViewportPage(videos=8)
    page.viewport = (1920, 1080)
    asyncio.run(_driver(page).set_end_screen())
    assert page.overrides == []


def test_a_broken_cdp_session_never_kills_the_upload():
    """Ép khung nhìn là việc phụ. Không ép được thì đăng tiếp bằng khung nhìn
    đang có — ném lỗi ở đây là hỏng chắc chắn cả lượt đăng."""
    page = ViewportPage(videos=8)

    async def boom(_page):
        raise RuntimeError("CDP đóng rồi")

    page.new_cdp_session = boom
    assert asyncio.run(_driver(page).set_end_screen()) == FakePage.LATEST
    assert "#save-button" in page.clicks
