"""Ảnh do GPT tạo ra là một loại đầu ra như .txt (spec §11, §13)."""
import asyncio
from pathlib import Path

import pytest

from app.automation.platforms.gpt import GptDriver
from app.blocks.base import produces_images, uses_branched_graph
from app.core.config import AppConfig
from app.core.models import Block, BlockType, Edge, Item
from app.engine.executor import WorkflowExecutor


# --- fakes ----------------------------------------------------------------
class FakeResponse:
    def __init__(self, body: bytes, content_type: str = "image/png", ok: bool = True):
        self._body = body
        self.ok = ok
        self.status = 200 if ok else 403
        # Playwright's APIResponse exposes headers as a plain dict property.
        self.headers = {"Content-Type": content_type}

    async def body(self) -> bytes:
        return self._body


class FakeRequest:
    def __init__(self, by_url: dict):
        self.by_url = by_url
        self.calls: list[str] = []

    async def get(self, url: str, timeout: float = 0):
        self.calls.append(url)
        return self.by_url.get(url) or FakeResponse(b"", ok=False)


class FakeContext:
    def __init__(self, request: FakeRequest):
        self.request = request


class FakePage:
    """Replays a scripted sequence of image states; the last one repeats."""

    def __init__(self, states: list[dict], request: FakeRequest | None = None):
        self._states = list(states)
        self.context = FakeContext(request or FakeRequest({}))
        self.url = "https://chatgpt.com/c/x"

    async def evaluate(self, script, arg=None):
        state = self._states[0]
        if len(self._states) > 1:
            self._states.pop(0)
        return state

    async def wait_for_timeout(self, ms):
        await asyncio.sleep(0.001)


def _driver(page: FakePage) -> GptDriver:
    return GptDriver(page)


def _state(**kw) -> dict:
    base = dict(stop=False, found=True, count=0, loaded=0, pending=0,
                boxes=0, markers=0, len=10, srcs=[])
    base.update(kw)
    return base


# --- wait logic -----------------------------------------------------------
def test_waits_until_every_image_finished_decoding():
    urls = ["https://chatgpt.com/backend-api/estuary/content?id=a&sig=1",
            "https://chatgpt.com/backend-api/estuary/content?id=b&sig=2"]
    page = FakePage([
        _state(stop=True),                                    # đang tạo
        _state(stop=True, count=1, loaded=0, pending=1, srcs=urls[:1]),
        _state(count=2, loaded=1, pending=1, srcs=urls),       # ảnh 2 chưa decode
        _state(count=2, loaded=2, pending=0, srcs=urls),
    ])
    found = asyncio.run(_driver(page)._wait_until_images_done(timeout=5, stable=0.0))
    assert found == urls


def test_keeps_waiting_while_markers_promise_more_images():
    urls = ["https://chatgpt.com/backend-api/estuary/content?id=a&sig=1"]
    page = FakePage([
        _state(stop=True),
        # Câu trả lời hứa 2 ảnh nhưng mới có 1 -> không được chốt theo `stable`,
        # phải chờ hết `stall` rồi mới chấp nhận số ảnh đang có.
        _state(count=1, loaded=1, pending=0, markers=2, srcs=urls),
    ])
    started = asyncio.get_event_loop_policy().new_event_loop()
    try:
        begin = started.time()
        found = started.run_until_complete(
            _driver(page)._wait_until_images_done(timeout=5, stable=0.0, stall=0.2))
        waited = started.time() - begin
    finally:
        started.close()
    assert found == urls
    assert waited >= 0.2


def test_keeps_waiting_while_a_picture_container_is_still_empty():
    """Mỗi ảnh có 1 container div#image-… tạo ra cùng lúc với placeholder, nên
    boxes > count nghĩa là còn ảnh đang về (tín hiệu chắc hơn marker)."""
    urls = ["https://chatgpt.com/backend-api/estuary/content?id=a&sig=1"]
    both = urls + ["https://chatgpt.com/backend-api/estuary/content?id=b&sig=2"]
    page = FakePage([
        _state(stop=True, boxes=2),
        _state(count=1, loaded=1, boxes=2, srcs=urls),      # mới có 1/2
        _state(count=2, loaded=2, boxes=2, srcs=both),
    ])
    found = asyncio.run(
        _driver(page)._wait_until_images_done(timeout=5, stable=0.0, stall=30.0))
    assert found == both


def test_answer_without_any_image_is_a_clear_error():
    page = FakePage([_state(stop=True), _state(count=0)])
    with pytest.raises(RuntimeError, match="không có ảnh"):
        asyncio.run(_driver(page)._wait_until_images_done(
            timeout=5, stable=0.0, stall=0.05))


# --- download -------------------------------------------------------------
def test_downloads_images_in_dom_order_with_extension_from_content_type():
    urls = ["https://chatgpt.com/backend-api/estuary/content?id=a&sig=1",
            "https://chatgpt.com/backend-api/estuary/content?id=b&sig=2"]
    request = FakeRequest({
        urls[0]: FakeResponse(b"\x89PNG-first", "image/png"),
        urls[1]: FakeResponse(b"RIFF-second", "image/webp"),
    })
    page = FakePage([_state(count=2, loaded=2, srcs=urls)], request)

    saved = asyncio.run(_driver(page)._save_images(urls))

    assert [Path(p).suffix for p in saved] == [".png", ".webp"]
    assert Path(saved[0]).read_bytes() == b"\x89PNG-first"
    assert Path(saved[1]).read_bytes() == b"RIFF-second"
    assert request.calls == urls


def test_expired_url_is_re_read_from_the_dom_and_retried():
    stale = "https://chatgpt.com/backend-api/estuary/content?id=a&sig=OLD"
    fresh = "https://chatgpt.com/backend-api/estuary/content?id=a&sig=NEW"
    request = FakeRequest({fresh: FakeResponse(b"png-bytes", "image/png")})
    page = FakePage([_state(count=1, loaded=1, srcs=[fresh])], request)

    saved = asyncio.run(_driver(page)._save_images([stale]))

    assert request.calls == [stale, fresh]          # hỏng -> lấy src mới -> thử lại
    assert Path(saved[0]).read_bytes() == b"png-bytes"


# --- graph wiring ---------------------------------------------------------
def test_image_node_is_recognised_and_forced_onto_the_graph_executor():
    prompt = Block(type=BlockType.PROMPT, params={"text": "vẽ con mèo"})
    gpt = Block(type=BlockType.GPT, params={"output_kind": "image"})
    item = Item(name="img", blocks=[prompt, gpt],
                edges=[Edge(source=prompt.id, target=gpt.id)])

    assert produces_images(gpt)
    assert uses_branched_graph(item)     # ảnh là file thật -> không đi luồng cũ

    gpt.params["output_kind"] = "txt"
    assert not produces_images(gpt)
    assert not uses_branched_graph(item)


def test_saved_image_lands_in_the_node_branch_folder_as_a_file_packet(tmp_path: Path):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    gpt = Block(type=BlockType.GPT, params={"output_kind": "image",
                                            "outputs": ["nhân vật", "bối cảnh"]})
    item = Item(name="minh hoạ", blocks=[gpt])
    executor = WorkflowExecutor(db=None, gpm=None, pm=None, cfg=cfg, store=None,
                                hub=object())

    source = tmp_path / "downloaded.webp"
    # Ảnh thật luôn lớn hơn ngưỡng 100 KB; nhỏ hơn là ảnh lỗi và bị xoá.
    payload = b"image-bytes" * 20_000
    source.write_bytes(payload)
    saved = executor._save_branch_image(item, gpt, 3, 1, "bối cảnh", source)

    assert saved.parent.parent.name == "img_branches"
    assert saved.name == "000003_file_02_bối_cảnh.webp"
    assert saved.read_bytes() == payload
    assert not source.exists()           # đã được chuyển, không nhân bản
