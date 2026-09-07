"""Node Claude: chạy y hệt GPT, trừ tạo ảnh (spec §11, §15, §16).

Các selector trong đây khớp với ``data/elements/claude.json`` — bản đã kiểm
chứng trực tiếp trên claude.ai qua một profile GPM ngày 15/08/2026.
"""
import asyncio

import pytest

from app.automation.element_store import ElementStore
from app.automation.platforms.claude import ClaudeDriver
from app.blocks.base import BLOCK_IO, produces_images, uses_branched_graph
from app.core.block_schema import BLOCK_LABELS, SCHEMAS
from app.core.config import AppConfig
from app.core.models import Block, BlockType, Edge, Item, ProfileRole
from app.engine.executor import ATTACHMENT_PLATFORMS, BRANCHABLE_TYPES, make_driver


# --- fakes ----------------------------------------------------------------
class FakeLocator:
    """Playwright-locator shape over a fixed list of children."""

    def __init__(self, items):
        self._items = list(items)

    async def count(self):
        return len(self._items)

    def nth(self, index):
        return self._items[index]

    @property
    def first(self):
        return self._items[0]


class FakeText:
    def __init__(self, text):
        self._text = text

    async def inner_text(self):
        return self._text


class FakeButton:
    def __init__(self, cls, on_click=None):
        self._cls = cls
        self._on_click = on_click
        self.clicks = 0

    async def get_attribute(self, name):
        return self._cls if name == "class" else None

    async def click(self, timeout=0):
        self.clicks += 1
        if self._on_click:
            self._on_click()


class FakeArtifactBlock:
    """One artifact card: an overlay 'open' button plus the download button."""

    def __init__(self, page, downloads):
        # downloads: list of (filename, bytes) served one per click
        self.page = page
        self._downloads = list(downloads)
        self.hovered = 0
        self.overlay = FakeButton("absolute inset-0 cursor-pointer")
        self.download = FakeButton("cds-reset group/btn relative", self._serve)

    def _serve(self):
        self.page.pending = self._downloads.pop(0) if self._downloads else (None, None)

    def locator(self, selector):
        assert selector == "button"
        return FakeLocator([self.overlay, self.download])

    async def scroll_into_view_if_needed(self, timeout=0):
        return None

    async def hover(self, timeout=0):
        self.hovered += 1


class FakeRow:
    def __init__(self, blocks):
        self._blocks = list(blocks)

    def locator(self, selector):
        assert "artifact-block" in selector
        return FakeLocator(self._blocks)


class FakeDownload:
    def __init__(self, name, data, tmp_path):
        self.suggested_filename = name
        self._path = None
        if data is not None:
            self._path = tmp_path / name
            self._path.write_bytes(data)
        self.deleted = False

    async def path(self):
        return self._path

    async def delete(self):
        self.deleted = True


class _DownloadCtx:
    def __init__(self, page):
        self._page = page

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def value(self):
        return self._page.take_download()


class FakeClaudePage:
    """Replays scripted SIGNALS_JS states and serves scripted downloads."""

    def __init__(self, states=None, rows=None, texts=None, tmp_path=None):
        self._states = list(states or [])
        self._rows = list(rows or [])
        self._texts = list(texts or [])
        self._tmp = tmp_path
        self.pending = (None, None)
        self.evaluations = 0
        self.uploaded = None

    # signals
    async def evaluate(self, script, arg=None):
        self.evaluations += 1
        if "file-thumbnail" in script:
            return len(self.uploaded or [])
        state = self._states[0]
        if len(self._states) > 1:
            self._states.pop(0)
        return state

    async def wait_for_timeout(self, ms):
        await asyncio.sleep(0)

    # locators
    def locator(self, selector):
        if "transcript-row" in selector:
            return FakeLocator(self._rows)
        if "font-claude-response" in selector:
            return FakeLocator([FakeText(t) for t in self._texts])
        if "file-upload" in selector:
            return self
        raise AssertionError(f"unexpected selector {selector!r}")

    async def set_input_files(self, paths):
        self.uploaded = list(paths)

    # downloads
    def expect_download(self, timeout=0):
        return _DownloadCtx(self)

    async def take_download(self):
        name, data = self.pending
        if name is None:
            raise RuntimeError("no download started")
        return FakeDownload(name, data, self._tmp)


def _signals(**kw):
    base = dict(turns=2, hasTurn=True, streaming=False, len=0, files=0)
    base.update(kw)
    return base


def _driver(page):
    return ClaudeDriver(page)


# --- element store (spec §15) ---------------------------------------------
def test_element_store_ships_the_verified_claude_selectors():
    spec = ElementStore().load("claude")
    assert spec.entry_url == "https://claude.ai/new"
    for name in ("prompt_input", "send_button", "file_input", "file_thumbnail",
                 "assistant_message", "streaming_marker", "artifact_block"):
        assert spec.elements[name].verified, name
    # Ô nhập là contenteditable có data-testid riêng, không phải textarea.
    assert spec.elements["prompt_input"].selectors[0].value == "chat-input"
    # Thẻ artifact phải bám vào transcript, đừng bắt nhầm panel bên phải.
    assert "transcript-list" in spec.elements["artifact_block"].selectors[0].value


# --- hoàn tất (§16): data-is-streaming thay cho nút Dừng -------------------
def test_done_when_streaming_flips_false_and_text_stops_growing():
    page = FakeClaudePage([
        _signals(streaming=True, len=10),
        _signals(streaming=True, len=80),
        _signals(streaming=False, len=120),
        _signals(streaming=False, len=120),
        _signals(streaming=False, len=120),
    ])
    asyncio.run(_driver(page)._wait_until_done(timeout=5, stable=0.0))


def test_still_generating_is_never_treated_as_done():
    page = FakeClaudePage([_signals(streaming=True, len=50)])
    with pytest.raises(TimeoutError):
        asyncio.run(_driver(page)._wait_until_done(timeout=0.4, stable=0.0))


def test_answer_that_is_only_files_still_completes():
    """Claude có thể trả lời gần như không chữ, chỉ đính artifact."""
    page = FakeClaudePage([
        _signals(streaming=True, len=0, files=0),
        _signals(streaming=False, len=0, files=2),
        _signals(streaming=False, len=0, files=2),
    ])
    asyncio.run(_driver(page)._wait_until_done(timeout=5, stable=0.0))


def test_waits_while_new_files_are_still_appearing():
    """Thêm artifact = còn đang ra kết quả, chưa được chốt."""
    page = FakeClaudePage([_signals(streaming=False, len=100, files=1)])
    driver = _driver(page)
    with pytest.raises(TimeoutError):
        # stable lớn hơn timeout -> chỉ dừng được nếu code bỏ qua yêu cầu ổn định
        asyncio.run(driver._wait_until_done(timeout=0.4, stable=30.0))


# --- đọc kết quả ----------------------------------------------------------
def test_downloads_every_artifact_in_display_order(tmp_path):
    blocks = [
        FakeArtifactBlock(None, [("file1.md", b"ALPHA-111")]),
        FakeArtifactBlock(None, [("file2.md", b"BETA-222")]),
    ]
    page = FakeClaudePage(rows=[FakeRow(blocks)], tmp_path=tmp_path)
    for block in blocks:
        block.page = page

    assert asyncio.run(_driver(page).get_responses()) == ["ALPHA-111", "BETA-222"]
    # Nút phủ (mở file) không bao giờ được bấm — nó mở panel, không tải về.
    assert [b.overlay.clicks for b in blocks] == [0, 0]
    assert [b.download.clicks for b in blocks] == [1, 1]


def test_one_flaky_download_is_retried_instead_of_losing_the_answer(tmp_path):
    blocks = [FakeArtifactBlock(None, [("file1.md", None), ("file1.md", b"OK")])]
    page = FakeClaudePage(rows=[FakeRow(blocks)], tmp_path=tmp_path)
    blocks[0].page = page

    assert asyncio.run(_driver(page).get_responses()) == ["OK"]
    assert blocks[0].download.clicks == 2


def test_bom_encoded_artifact_is_decoded(tmp_path):
    blocks = [FakeArtifactBlock(None, [("a.txt", "Xin chào".encode("utf-16"))])]
    page = FakeClaudePage(rows=[FakeRow(blocks)], tmp_path=tmp_path)
    blocks[0].page = page
    assert asyncio.run(_driver(page).get_responses()) == ["Xin chào"]


def test_plain_answer_without_artifacts_falls_back_to_the_reply_text(tmp_path):
    page = FakeClaudePage(rows=[FakeRow([])], texts=["câu trả lời thường"],
                          tmp_path=tmp_path)
    assert asyncio.run(_driver(page).get_responses()) == ["câu trả lời thường"]


def test_upload_waits_for_every_thumbnail(tmp_path):
    one = tmp_path / "a.txt"
    one.write_text("x", encoding="utf-8")
    page = FakeClaudePage(tmp_path=tmp_path)
    asyncio.run(_driver(page)._attach_files([str(one), str(tmp_path / "missing.txt")]))
    # Tệp không tồn tại bị bỏ, tệp thật được nạp vào input ẩn.
    assert page.uploaded == [str(one)]


# --- đấu nối vào app ------------------------------------------------------
def test_executor_builds_a_claude_driver():
    page = FakeClaudePage()
    assert isinstance(make_driver("claude", page, ElementStore()), ClaudeDriver)


def test_claude_is_a_branching_platform_that_accepts_attachments():
    assert BlockType.CLAUDE in BRANCHABLE_TYPES
    assert "claude" in ATTACHMENT_PLATFORMS
    assert BLOCK_IO[BlockType.CLAUDE] == BLOCK_IO[BlockType.GPT]
    assert BLOCK_LABELS[BlockType.CLAUDE] == "Claude"
    assert {key for key, *_ in SCHEMAS[BlockType.CLAUDE]} == {
        "result_timeout", "attachments"}


def test_claude_never_generates_images():
    """Khác GPT đúng một điểm: không có chế độ đầu ra ảnh."""
    block = Block(type=BlockType.CLAUDE, params={"output_kind": "image"})
    assert produces_images(block) is False
    assert not hasattr(ClaudeDriver, "run_prompt_images")
    # Node Claude không có tham số nào cho phép chọn ảnh.
    assert "output_kind" not in {key for key, *_ in SCHEMAS[BlockType.CLAUDE]}


def test_claude_role_and_urls_exist():
    assert ProfileRole("claude") is ProfileRole.CLAUDE
    cfg = AppConfig()
    assert cfg.urls.claude == "https://claude.ai/new"
    assert cfg.folders.claude == "claude"


def test_multi_branch_claude_node_uses_the_graph_executor():
    prompt = Block(type=BlockType.PROMPT, params={"text": "hi"})
    claude = Block(type=BlockType.CLAUDE, params={"outputs": ["Kịch bản", "Mô tả"]})
    item = Item(name="wf", blocks=[prompt, claude],
                edges=[Edge(source=prompt.id, target=claude.id)])
    assert uses_branched_graph(item) is True
