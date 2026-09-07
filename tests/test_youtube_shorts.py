"""Đăng Short: nhận ra Short, rẽ đúng nhánh, và chặn sai loại từ lúc xếp lịch.

YouTube không có luồng đăng Short riêng — cùng hộp thoại upload, cùng bốn bước,
chính Studio tự xếp video DỌC dài không quá 3 phút vào Shorts. Mọi điều dưới đây
đo được bằng các bản nháp THẬT trên profile GPM "Flow 002" ngày 2026-08-31:

* ``ytcp-uploads-dialog a#video-link`` cuối cùng thành ``youtube.com/shorts/<id>``;
  hai selector cũ (``youtu.be`` / ``youtube.com/watch``) KHÔNG khớp gì cả, nên
  trước bản vá này mọi Short đăng xong đều trả về link rỗng.
* Nhưng ô đó đi qua HAI đời giá trị: rỗng, rồi ``youtu.be/<id>``, rồi mới
  ``/shorts/<id>``. Hỏi ở giây thứ 8 của một lượt đăng thật thì ra "video
  thường"; hỏi lại sau đó ra Short — cùng một file. Nên KHÔNG được quyết định
  gì ở bước Details dựa vào link, kể cả có chờ.
* Bước "Video elements" của Short KHÔNG CÓ ``#endscreens-button`` trong DOM —
  chỗ đó là dòng "Related video" với ``#shorts-content-links-add-button``.
* Nút đó mở THẲNG bảng "Choose specific video"; bấm một ô là Studio lưu ngay,
  không có nút Save nào.
* Và bảng chọn KHÔNG BAO GIỜ biến khỏi DOM sau đó: đo liên tục 12 giây thì lưới
  vẫn đủ 8 ô trong khi hộp thoại upload đã trở lại bình thường. Dọn dẹp "cho
  chắc" ở đó là gõ Escape vào hộp thoại upload và đóng cả lượt đăng.
"""
import asyncio
import json
from pathlib import Path

import pytest

from app.automation.platforms.youtube import YoutubeDriver, YoutubeUploadError
from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item
from app.engine.executor import WorkflowExecutor
from app.media import shorts


# --------------------------------------------------------------------------
# Đo file trước khi gửi đi
# --------------------------------------------------------------------------
def test_a_vertical_clip_under_three_minutes_is_a_short():
    assert shorts.VideoShape(1080, 1920, 40).is_short
    assert shorts.VideoShape(1080, 1080, 40).is_short      # vuông cũng vào Shorts
    assert not shorts.VideoShape(1920, 1080, 40).is_short  # ngang
    assert not shorts.VideoShape(1080, 1920, 200).is_short  # quá 3 phút


def test_kind_labels_from_the_node_map_onto_the_internal_names():
    assert shorts.normalize_kind("short") == "short"
    assert shorts.normalize_kind("video thường") == "long"
    assert shorts.normalize_kind("tự nhận") == "auto"
    assert shorts.normalize_kind("") == "auto"
    assert shorts.normalize_kind("cái gì đó") == "auto"


def test_auto_never_complains(monkeypatch):
    monkeypatch.setattr(shorts, "probe_shape",
                        lambda *a, **k: shorts.VideoShape(1920, 1080, 600))
    assert shorts.kind_mismatch("phim.mp4", "tự nhận") == ""


def test_a_landscape_file_cannot_be_posted_as_a_short(monkeypatch):
    monkeypatch.setattr(shorts, "probe_shape",
                        lambda *a, **k: shorts.VideoShape(1920, 1080, 40))
    assert "VIDEO THƯỜNG" in shorts.kind_mismatch("phim.mp4", "short")
    assert shorts.kind_mismatch("phim.mp4", "video thường") == ""


def test_a_vertical_file_cannot_be_posted_as_a_normal_video(monkeypatch):
    monkeypatch.setattr(shorts, "probe_shape",
                        lambda *a, **k: shorts.VideoShape(1080, 1920, 40))
    assert "SHORTS" in shorts.kind_mismatch("phim.mp4", "video thường")
    assert shorts.kind_mismatch("phim.mp4", "short") == ""


def test_an_unreadable_file_does_not_block_the_queue(monkeypatch):
    """Thước hỏng thì đăng như cũ. Chặn cả hàng đợi vì thiếu ffprobe là hỏng
    nặng hơn nhiều so với cái nó đang chữa."""
    monkeypatch.setattr(shorts, "probe_shape", lambda *a, **k: None)
    assert shorts.kind_mismatch("phim.mp4", "short") == ""


def test_a_phone_clip_rotated_by_metadata_counts_as_vertical(tmp_path: Path):
    """File 1920x1080 kèm rotation 90 hiện DỌC trên mọi trình phát — đo theo
    khổ thô là gạt oan đúng những video sinh ra để làm Short."""
    ffmpeg = pytest.importorskip("shutil").which("ffmpeg")
    if not ffmpeg:
        pytest.skip("máy này không có ffmpeg")
    import subprocess
    flat = tmp_path / "ngang.mp4"
    subprocess.run([ffmpeg, "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=1920x1080:rate=15:duration=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset",
                    "ultrafast", str(flat)], capture_output=True, timeout=120)
    turned = tmp_path / "doc.mp4"
    subprocess.run([ffmpeg, "-y", "-display_rotation", "90", "-i", str(flat),
                    "-c", "copy", str(turned)], capture_output=True, timeout=120)
    if not turned.is_file():
        pytest.skip("bản ffmpeg này không nhận -display_rotation")
    shape = shorts.probe_shape(turned)
    assert shape is not None and shape.vertical and shape.is_short


# --------------------------------------------------------------------------
# Driver: nhận ra Short và rẽ sang "Video liên quan"
# --------------------------------------------------------------------------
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

    def nth(self, index):
        located = FakeLocator(self.page, self.selector)
        located.index = index
        return located

    async def count(self):
        return self.page.count(self.selector)

    async def wait_for(self, state="visible", timeout=0):
        if not self.page.count(self.selector):
            raise TimeoutError(self.selector)

    async def scroll_into_view_if_needed(self, timeout=0):
        return None

    async def hover(self, timeout=0):
        return None

    async def click(self, timeout=0, force=False):
        if not self.page.count(self.selector):
            raise TimeoutError(self.selector)
        self.page.clicks.append(self.selector)
        self.page.on_click(self.selector, getattr(self, "index", 0))


class FakeKeyboard:
    def __init__(self, page):
        self.page = page

    async def press(self, key):
        self.page.keys.append(key)


class FakeMouse:
    def __init__(self, page):
        self.page = page

    async def wheel(self, dx, dy):
        return None


class ShortPage:
    """Bước "Video elements" của một SHORT, dựng theo DOM thật đã kiểm chứng."""

    LATEST = "video mới nhất của kênh"

    def __init__(self, *, card_labels=None, has_button=True,
                 link="https://youtube.com/shorts/BJbOVNhbSxI", row="short"):
        self.card_labels = list(card_labels if card_labels is not None
                                else [self.LATEST, "video cũ hơn"])
        self.has_button = has_button
        # Dòng nào đang bày ở bước "Video elements": Short có "Related video",
        # video thường có End screen — không bao giờ có cả hai.
        self.row = row
        self.link = link
        # Bảng chọn mở ra rồi thì Ở LẠI DOM mãi mãi, kể cả sau khi đã bấm một ô
        # (đo được trên trang thật: 8 ô còn nguyên suốt 12 giây sau cú bấm).
        self.opened = False
        self.picked = ""
        self.clicks: list[str] = []
        self.keys: list[str] = []
        self.keyboard = FakeKeyboard(self)
        self.mouse = FakeMouse(self)
        self.url = "https://studio.youtube.com/"

    # -- khớp selector -----------------------------------------------------
    def count(self, selector: str) -> int:
        if "ytcp-entity-card" in selector:
            return len(self.card_labels) if self.opened else 0
        if "video-pick-dialog #close" in selector:
            return 1 if self.opened else 0
        if "shorts-content-links-add-button" in selector:
            return 1 if (self.has_button and self.row == "short") else 0
        # Short KHÔNG có ba nút này trong DOM (không phải bị disabled).
        if any(name in selector for name in
               ("endscreens-button", "import-from-video", "cards-button")):
            return 1 if self.row == "video" else 0
        return 1

    def on_click(self, selector: str, index: int = 0) -> None:
        if "shorts-content-links-add-button" in selector:
            self.opened = True                     # mở THẲNG bảng chọn
        elif "video-pick-dialog #close" in selector:
            self.opened = False
        elif "ytcp-entity-card" in selector:
            self.picked = self.card_labels[index]  # lưới ô vẫn ở lại DOM

    def row_text(self) -> str:
        if not self.picked:
            return "Related video Connect another of your videos to your video Add"
        return f"Related video {self.picked} Edit"

    def button_text(self) -> str:
        return "Edit" if self.picked else "Add"

    # -- API playwright ----------------------------------------------------
    def locator(self, selector: str):
        return FakeLocator(self, selector)

    async def wait_for_timeout(self, ms):
        await asyncio.sleep(0)

    async def evaluate(self, script, arg=None):
        if "window.innerWidth" in script:                  # ensure_viewport
            return [1440, 960]
        if "ytcp-video-pick-dialog" in script:             # _PICK_LABELS_JS
            return list(self.card_labels) if self.opened else []
        if "querySelectorAll" in script:                   # _has_visible_child
            return False
        if "getBoundingClientRect" in script:              # _usable
            return self.count(str(arg)) > 0
        if "hasAttribute('disabled')" in script:           # _disabled
            return self.count(str(arg)) == 0
        if "!!document.querySelector" in script:           # _exists
            return self.count(str(arg)) > 0
        if "a.href" in script or "video-link" in str(arg):  # video_link
            return self.link
        if "innerText" in script:                          # _text
            if "upload-container" in str(arg):
                return self.row_text()
            if "shorts-content-links-add-button" in str(arg):
                return self.button_text()
            return ""
        return ""


def _driver(page) -> YoutubeDriver:
    return YoutubeDriver(page, human=False)


def test_the_link_is_only_read_at_the_very_end():
    """Link là thứ ``publish`` trả về, KHÔNG phải thứ để nhận dạng Short: nó đi
    qua ``youtu.be/<id>`` trước khi thành ``/shorts/<id>``, nên hỏi sớm là nhận
    một câu trả lời sai mà vẫn trông như đúng."""
    assert asyncio.run(_driver(ShortPage()).video_link()).endswith("BJbOVNhbSxI")
    assert not hasattr(YoutubeDriver, "is_short")
    assert not hasattr(YoutubeDriver, "wait_video_link")


def test_the_row_that_exists_decides_the_branch_not_the_link():
    """Hai nút loại trừ nhau tuyệt đối, nên DOM là câu trả lời không thể sai —
    kể cả khi ô Video link đến trễ hoặc không bao giờ đến."""
    assert asyncio.run(
        _driver(ShortPage(row="short", link="")).video_elements_kind()) == "short"
    assert asyncio.run(
        _driver(ShortPage(row="video", link="")).video_elements_kind()) == "video"
    assert asyncio.run(
        _driver(ShortPage(row="none")).video_elements_kind(timeout=1)) == ""


def test_a_short_links_the_latest_video_in_one_click():
    """Nút Related video mở THẲNG bảng chọn — không có editor trung gian như
    End screen, và cũng không có nút Save nào để bấm."""
    page = ShortPage()
    label = asyncio.run(_driver(page).set_related_video())
    assert label == ShortPage.LATEST
    assert page.picked == ShortPage.LATEST
    assert page.clicks[0].endswith("#shorts-content-links-add-button")
    assert not any("save-button" in click for click in page.clicks)
    assert not any("import-endscreen" in click for click in page.clicks)


def test_the_short_being_uploaded_is_never_linked_to_itself():
    mine = "short test 40s"
    page = ShortPage(card_labels=[mine, ShortPage.LATEST])
    label = asyncio.run(_driver(page).set_related_video(skip_title=mine))
    assert label == ShortPage.LATEST
    assert page.picked == ShortPage.LATEST


def test_a_channel_with_nothing_else_just_skips_the_related_video():
    page = ShortPage(card_labels=[])
    assert asyncio.run(_driver(page).set_related_video()) == ""
    assert page.picked == ""


def test_a_missing_related_button_is_skipped_not_an_error():
    page = ShortPage(has_button=False)
    assert asyncio.run(_driver(page).set_related_video()) == ""
    assert page.clicks == []


def test_nothing_is_tidied_up_after_a_card_is_picked():
    """Bấm một ô xong thì lưới ô VẪN nằm trong DOM (đo được: đủ 8 ô suốt 12
    giây), nên không phép đo nào phân biệt được "đã đóng" với "còn mở". Mọi
    thao tác dọn dẹp "cho chắc" ở đó đều rơi vào HỘP THOẠI UPLOAD và đóng cả
    lượt đăng — đã mất hai bản nháp thật trên Flow 002 ngày 2026-08-31."""
    page = ShortPage()
    asyncio.run(_driver(page).set_related_video())
    assert page.keys == []                       # không một cú Escape nào
    assert not any("#close" in click for click in page.clicks)


def test_an_untouched_picker_is_closed_by_its_own_x_button():
    """Hai đường thoát thì bảng CHẮC CHẮN đang mở (vừa tự mở, chưa chọn gì) —
    bỏ nó lại là lớp phủ nuốt cú bấm Next mà không báo lỗi gì."""
    page = ShortPage(card_labels=["chính nó"])
    assert asyncio.run(_driver(page).set_related_video(skip_title="chính nó")) == ""
    assert any("#close" in click for click in page.clicks)
    assert page.opened is False
    assert page.keys == []


# --------------------------------------------------------------------------
# Mô tả và chốt chặn loại video
# --------------------------------------------------------------------------
def test_the_shorts_hashtag_is_appended_once():
    assert YoutubeDriver.with_short_hashtag("mô tả").endswith("#Shorts")
    assert YoutubeDriver.with_short_hashtag("").strip() == "#Shorts"
    already = "mô tả #shorts"
    assert YoutubeDriver.with_short_hashtag(already) == already


def test_the_driver_stops_when_youtube_disagrees_with_the_chosen_kind():
    """Đối chiếu bằng DOM của bước Video elements, không bằng link."""
    driver = _driver(ShortPage())
    with pytest.raises(YoutubeUploadError, match="Short"):
        driver._require_kind("long", "short")
    with pytest.raises(YoutubeUploadError, match="video thường"):
        driver._require_kind("short", "video")
    driver._require_kind("short", "short")       # khớp thì im lặng đi tiếp
    driver._require_kind("auto", "short")        # auto thì không bao giờ cản
    driver._require_kind("auto", "video")
    # Không đọc ra dòng nào thì đừng huỷ: ffprobe lúc xếp lịch đã gác cửa rồi.
    driver._require_kind("short", "")
    driver._require_kind("long", "")


def _fake_upload(*, row: str, **kwargs) -> dict:
    """Chạy upload() với mọi bước phụ bị thay bằng no-op; ghi lại nhánh đã đi."""
    seen: dict = {"called": [], "description": None}
    driver = _driver(ShortPage(row=row))

    async def _noop(*args, **kw):
        return ""

    for name in ("ensure_viewport", "open_upload_dialog", "select_video",
                 "set_thumbnail", "select_first_playlist", "add_tags",
                 "set_ai_disclosure", "wait_checks", "publish"):
        setattr(driver, name, _noop)
    driver.next_step = _noop

    async def _description(text):
        seen["description"] = text

    async def _end_screen(*a, **kw):
        seen["called"].append("end_screen")
        return "end screen"

    async def _related(*a, **kw):
        seen["called"].append("related_video")
        return "related"

    driver.set_description = _description
    driver.set_end_screen = _end_screen
    driver.set_related_video = _related
    seen["report"] = asyncio.run(driver.upload(video="phim.mp4", **kwargs))
    return seen


def test_upload_takes_the_related_video_branch_for_a_short():
    """Rẽ nhánh theo DOM có thật ở bước Video elements, không theo phỏng đoán."""
    assert _fake_upload(row="short")["called"] == ["related_video"]
    assert _fake_upload(row="video")["called"] == ["end_screen"]
    assert _fake_upload(row="short")["report"]["short"] is True
    assert _fake_upload(row="video")["report"]["short"] is False


def test_the_hashtag_follows_the_ffprobe_measurement_not_the_page():
    """Mô tả phải điền ở bước Details, mà trang thì chưa nói thật về loại video
    cho tới bước sau — nên #Shorts đi theo phép đo file, thứ duy nhất đã biết
    chắc từ trước khi mở trình duyệt."""
    with_tag = _fake_upload(row="short", description="mô tả", expect_short=True)
    assert with_tag["description"].endswith("#Shorts")

    # Không đo được, hoặc file không phải Short: đừng gắn bừa.
    for expect in (None, False):
        plain = _fake_upload(row="short", description="mô tả", expect_short=expect)
        assert plain["description"] == "mô tả"

    off = _fake_upload(row="short", description="mô tả", expect_short=True,
                       short_hashtag=False)
    assert off["description"] == "mô tả"


def test_upload_refuses_to_publish_a_short_when_the_node_asked_for_a_long_video():
    """Chốt chặn nằm SAU bước Video elements nhưng vẫn TRƯỚC nút Publish: bản
    nháp riêng tư thì xoá được, video đã đăng nhầm loại thì không."""
    with pytest.raises(YoutubeUploadError, match="Short"):
        _fake_upload(row="short", video_kind="long")
    with pytest.raises(YoutubeUploadError, match="video thường"):
        _fake_upload(row="video", video_kind="short")
    assert _fake_upload(row="short", video_kind="short")["called"] ==         ["related_video"]


# --------------------------------------------------------------------------
# Node: chặn sai loại NGAY LÚC XẾP LỊCH, khi chưa gửi gì lên YouTube
# --------------------------------------------------------------------------
def _executor(tmp_path: Path):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "youtube.sqlite3")
    return WorkflowExecutor(db=db, gpm=None, pm=None, cfg=cfg, store=None,
                            hub=object()), db


def _item(tmp_path: Path, params: dict):
    video = tmp_path / "phim.mp4"
    video.write_bytes(b"fake-video")
    src = Block(type=BlockType.PROMPT, params={"text": str(video)})
    node = Block(type=BlockType.YOUTUBE, params={"profile": "Flow 002", **params})
    item = Item(name="đăng", blocks=[src, node],
                edges=[Edge(source=src.id, target=node.id)])
    packet = type("P", (), {"value": str(video), "file": str(video)})()
    return item, node, [packet]


def test_queueing_a_landscape_file_as_a_short_fails_before_anything_is_sent(
        tmp_path: Path, monkeypatch):
    monkeypatch.setattr(shorts, "probe_shape",
                        lambda *a, **k: shorts.VideoShape(1920, 1080, 600))
    ex, db = _executor(tmp_path)
    item, node, packets = _item(tmp_path, {"video_kind": "short"})
    try:
        with pytest.raises(RuntimeError, match="Loại video"):
            ex._queue_youtube_uploads(item, node, packets, [], [], [])
        assert db.list_youtube_jobs() == []      # không việc nào được xếp
    finally:
        db.close()


def test_the_chosen_kind_travels_with_the_job(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(shorts, "probe_shape",
                        lambda *a, **k: shorts.VideoShape(1080, 1920, 40))
    ex, db = _executor(tmp_path)
    item, node, packets = _item(tmp_path, {"video_kind": "short",
                                           "short_hashtag": False})
    try:
        ex._queue_youtube_uploads(item, node, packets, [], [], [])
        params = json.loads(db.list_youtube_jobs()[0]["params_json"])
    finally:
        db.close()
    assert params["video_kind"] == "short"
    assert params["short_hashtag"] is False


def test_existing_workflows_keep_posting_exactly_as_before(tmp_path: Path):
    """Node cũ không có ô này -> 'tự nhận': không đo, không chặn, không đổi gì."""
    ex, db = _executor(tmp_path)
    item, node, packets = _item(tmp_path, {})
    try:
        ex._queue_youtube_uploads(item, node, packets, [], [], [])
        params = json.loads(db.list_youtube_jobs()[0]["params_json"])
    finally:
        db.close()
    assert params["video_kind"] == "auto"


def test_the_queue_measures_the_file_before_opening_the_browser(monkeypatch):
    """``expect_short`` phải là phép đo FILE, không phải phỏng đoán từ trang."""
    from app.engine import youtube_queue

    monkeypatch.setattr(shorts, "probe_shape",
                        lambda *a, **k: shorts.VideoShape(1080, 1920, 40))
    assert youtube_queue.short_shaped("phim.mp4") is True
    monkeypatch.setattr(shorts, "probe_shape",
                        lambda *a, **k: shorts.VideoShape(1920, 1080, 40))
    assert youtube_queue.short_shaped("phim.mp4") is False
    monkeypatch.setattr(shorts, "probe_shape", lambda *a, **k: None)
    assert youtube_queue.short_shaped("phim.mp4") is None
