"""Gemini parity with GPT, verified against the live 2026-08-23 UI."""
from __future__ import annotations

import asyncio
import base64
from pathlib import Path

import pytest

from app.automation.element_store import ElementNotVerified, ElementStore
from app.automation.platforms.gemini import GeminiDriver
from app.blocks.base import produces_images, uses_branched_graph
from app.core.block_schema import SCHEMAS
from app.core.models import Block, BlockType, Edge, Item
from app.engine.executor import ATTACHMENT_PLATFORMS, make_driver


class FakeStatePage:
    def __init__(self, states=None, blobs=None):
        self.states = list(states or [])
        self.blobs = dict(blobs or {})

    async def evaluate(self, _script, arg=None):
        if arg is not None:
            data, mime = self.blobs[arg]
            return {"data": base64.b64encode(data).decode(), "type": mime}
        state = self.states[0]
        if len(self.states) > 1:
            self.states.pop(0)
        return state

    async def wait_for_timeout(self, _ms):
        await asyncio.sleep(0.005)


def _signals(**values):
    state = dict(count=1, busy=False, complete=False, len=0,
                 files=0, images=0)
    state.update(values)
    return state


def _images(**values):
    state = dict(responses=1, count=0, loaded=0, pending=0, overlays=0,
                 pendingOverlays=0, busy=False, complete=False, srcs=[])
    state.update(values)
    return state


def test_verified_element_store_covers_gpt_parity_controls():
    spec = ElementStore().load("gemini")
    for name in (
        "prompt_input", "send_button", "response_container",
        "response_complete_marker", "attach_tools_button", "local_file_upload",
        "image_tool_toggle", "generated_file", "generated_image",
        "image_loading_overlay", "image_download_button",
        "model_picker", "extended_thinking_toggle", "plaintext_code_output",
    ):
        assert spec.elements[name].verified, name
    thinking = spec.elements["extended_thinking_toggle"]
    assert thinking.selectors[0].strategy == "role"
    assert thinking.selectors[0].name == (
        "Tư duy mở rộng Giải quyết vấn đề phức tạp")
    plaintext = spec.elements["plaintext_code_output"]
    assert plaintext.selectors[0].strategy == "xpath"
    assert "normalize-space(.)='Plaintext'" in plaintext.selectors[0].value
    assert "data-test-id='code-content'" in plaintext.selectors[0].value
    assert spec.tested_at == "2026-08-24"


def test_open_enables_extended_thinking_immediately_after_navigation():
    driver = GeminiDriver(object())
    events = []

    async def goto(url, wait_ms=0):
        events.append(("goto", url, wait_ms))

    async def enable():
        events.append(("extended",))

    driver.goto = goto
    driver._enable_extended_thinking = enable
    asyncio.run(driver.open("https://gemini.google.com/app"))

    assert events == [
        ("goto", "https://gemini.google.com/app", 4000),
        ("extended",),
    ]


class FakeMarker:
    def __init__(self, visible=False):
        self.visible = visible

    async def count(self):
        return int(self.visible)

    @property
    def first(self):
        return self

    async def is_visible(self):
        return self.visible


class FakeThinkingToggle:
    def __init__(self, *, selected=False, marker=False):
        self.attrs = {
            "aria-checked": None,
            "class": "ng-star-inserted selected" if selected else "ng-star-inserted",
        }
        self.marker = FakeMarker(marker)
        self.clicks = 0

    async def get_attribute(self, name):
        return self.attrs.get(name)

    def locator(self, _selector):
        return self.marker

    async def click(self):
        self.clicks += 1


def test_live_selected_class_is_used_when_aria_checked_is_absent():
    driver = GeminiDriver(object())
    assert asyncio.run(driver._thinking_is_on(
        FakeThinkingToggle(selected=True))) is True


def test_extended_thinking_click_is_verified_before_open_returns():
    page = FakeUploadPage()
    driver = GeminiDriver(page)
    toggle = FakeThinkingToggle()

    async def open_item(_button, _item):
        return toggle

    async def picker_is_extended():
        return False

    driver._open_menu_item = open_item
    driver._picker_is_extended = picker_is_extended

    with pytest.raises(RuntimeError, match="không chuyển sang"):
        asyncio.run(driver._enable_extended_thinking())
    assert toggle.clicks == 1


def test_selected_extended_thinking_is_not_toggled_off():
    page = FakeUploadPage()
    driver = GeminiDriver(page)
    toggle = FakeThinkingToggle(selected=True)

    async def open_item(_button, _item):
        return toggle

    async def picker_is_extended():
        return True

    driver._open_menu_item = open_item
    driver._picker_is_extended = picker_is_extended
    asyncio.run(driver._enable_extended_thinking())

    assert toggle.clicks == 0
    assert page.keyboard.presses == ["Escape"]


def test_completion_requires_a_new_response_and_raises_on_timeout():
    old = FakeStatePage([_signals(count=1, complete=True, len=20)])
    driver = GeminiDriver(old)
    driver._response_baseline = 1
    with pytest.raises(TimeoutError):
        asyncio.run(driver._wait_until_done(timeout=0.05, stable=0.0))

    new = FakeStatePage([
        _signals(count=2, busy=True, len=10),
        _signals(count=2, complete=True, len=30),
    ])
    driver = GeminiDriver(new)
    driver._response_baseline = 1
    asyncio.run(driver._wait_until_done(timeout=1, stable=0.0))


def test_image_waits_for_decode_overlay_and_footer():
    url = "blob:https://gemini.google.com/one"
    page = FakeStatePage([
        _images(busy=True, overlays=1, pendingOverlays=1),
        _images(count=1, pending=1, overlays=1, pendingOverlays=1,
                srcs=[url]),
        _images(count=1, loaded=1, overlays=1, complete=True, srcs=[url]),
    ])
    found = asyncio.run(
        GeminiDriver(page)._wait_until_images_done(timeout=1, stable=0.0))
    assert found == [url]


def test_completed_answer_without_image_is_a_clear_error():
    page = FakeStatePage([_images(complete=True)])
    with pytest.raises(RuntimeError, match="không có ảnh"):
        asyncio.run(GeminiDriver(page)._wait_until_images_done(
            timeout=1, stable=0.0, stall=0.02))


def test_blob_images_are_saved_in_dom_order():
    urls = ["blob:https://gemini.google.com/a",
            "blob:https://gemini.google.com/b"]
    page = FakeStatePage(blobs={
        urls[0]: (b"PNG-first", "image/png"),
        urls[1]: (b"RIFF-second", "image/webp"),
    })
    saved = asyncio.run(GeminiDriver(page)._save_images(urls))
    assert [Path(path).suffix for path in saved] == [".png", ".webp"]
    assert [Path(path).read_bytes() for path in saved] == [
        b"PNG-first", b"RIFF-second"]


class FakeCollection:
    def __init__(self, items):
        self.items = list(items)

    async def count(self):
        return len(self.items)

    def nth(self, index):
        return self.items[index]

    @property
    def first(self):
        return self.items[0]

    @property
    def last(self):
        return self.items[-1]


class FakeName:
    def __init__(self, name):
        self.name = name

    async def get_attribute(self, attr):
        return self.name if attr == "title" else None


class FakeButton:
    def __init__(self, click=None):
        self.on_click = click
        self.clicks = 0

    async def click(self, timeout=0):
        self.clicks += 1
        if self.on_click:
            self.on_click()

    async def count(self):
        return 1


class FakeCard:
    def __init__(self, page, index, filename):
        self.page = page
        self.index = index
        self.filename = filename
        self.opener = FakeButton(lambda: setattr(page, "active", index))

    def locator(self, selector):
        if "file-name" in selector:
            return FakeCollection([FakeName(self.filename)])
        if "open-button" in selector:
            return FakeCollection([self.opener])
        raise AssertionError(selector)


class FakeDialog:
    def __init__(self, page):
        self.page = page

    async def wait_for(self, **_kwargs):
        return None

    async def inner_text(self):
        text, filename = self.page.viewer[self.page.active]
        return f"{text}\n{filename}"

    def locator(self, _selector):
        return FakeCollection([
            FakeButton(lambda: setattr(self.page, "active", None))])


class FakeRoot:
    def __init__(self, cards):
        self.cards = cards

    def locator(self, selector):
        assert selector == "generated-file"
        return FakeCollection(self.cards)


class FakeKeyboard:
    async def press(self, _key):
        return None


class FakeArtifactPage:
    def __init__(self, viewer):
        self.viewer = list(viewer)
        self.active = None
        self.keyboard = FakeKeyboard()
        self.cards = [FakeCard(self, i, filename)
                      for i, (_text, filename) in enumerate(self.viewer)]

    def locator(self, selector):
        if selector == "model-response":
            return FakeCollection([FakeRoot(self.cards)])
        if selector == "generated-file":
            return FakeCollection(self.cards)
        if "role=\"dialog\"" in selector:
            return FakeCollection([FakeDialog(self)])
        raise AssertionError(selector)

    async def wait_for_timeout(self, _ms):
        return None


def test_generated_text_artifacts_are_read_in_display_order():
    page = FakeArtifactPage([("ONE", "one.txt"), ("TWO", "two.txt")])
    assert asyncio.run(GeminiDriver(page)._artifact_texts()) == ["ONE", "TWO"]
    assert [card.opener.clicks for card in page.cards] == [1, 1]


class FakePlaintextCode:
    def __init__(self, text, *, visible=True):
        self.text = text
        self.visible = visible

    async def is_visible(self):
        return self.visible

    async def text_content(self):
        return self.text


class FakePlaintextPage:
    def __init__(self, blocks):
        self.blocks = list(blocks)

    def locator(self, selector):
        assert selector.startswith("xpath="), selector
        return FakeCollection(self.blocks)


def test_plaintext_code_blocks_are_cleaned_and_kept_in_dom_order():
    page = FakePlaintextPage([
        FakePlaintextCode("  video title\n"),
        FakePlaintextCode("1 | SFX-00010 | -17.9 dB | 00:00:12,460\n"),
        FakePlaintextCode("hidden", visible=False),
    ])
    outputs = asyncio.run(GeminiDriver(page)._plaintext_code_outputs())
    assert outputs == [
        "video title",
        "1 | SFX-00010 | -17.9 dB | 00:00:12,460",
    ]


def test_multi_output_plaintext_does_not_wait_for_missing_file_chips():
    page = FakePlaintextPage([
        FakePlaintextCode("TITLE"),
        FakePlaintextCode("SFX"),
        FakePlaintextCode("BGM"),
    ])
    driver = GeminiDriver(page)

    async def must_not_wait(**_kwargs):
        raise AssertionError("generated-file grace must be skipped")

    driver._artifact_texts = must_not_wait
    assert asyncio.run(driver.get_responses(expected_outputs=3)) == [
        "TITLE", "SFX", "BGM"]


class FakeChooser:
    def __init__(self):
        self.files = None

    async def set_files(self, files):
        self.files = list(files)


class FakeChooserInfo:
    def __init__(self, chooser):
        self.chooser = chooser

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    @property
    def value(self):
        async def get():
            return self.chooser
        return get()


class RecordingKeyboard:
    def __init__(self):
        self.presses = []

    async def press(self, key):
        self.presses.append(key)


class FakeUploadPage:
    def __init__(self):
        self.chooser = FakeChooser()
        self.keyboard = RecordingKeyboard()
        self.waits = 0

    def expect_file_chooser(self, timeout=0):
        return FakeChooserInfo(self.chooser)

    async def wait_for_timeout(self, _ms):
        self.waits += 1
        return None


def _upload_resolver(driver, tools, upload, *, menu_after: int = 0):
    """Nút '+' luôn có; mục 'Tải tệp lên' chỉ hiện sau *menu_after* lần hỏi.

    Đúng hành vi thật của overlay CDK: node vào DOM sau cú click, không cùng
    nhịp với nó.
    """
    seen = {"asks": 0}

    async def resolve(name, **_kwargs):
        if name == "attach_tools_button":
            return tools
        seen["asks"] += 1
        if seen["asks"] <= menu_after:
            raise ElementNotVerified("gemini", name, ["css:... (0 matches)"])
        return upload

    driver.resolve = resolve
    return seen


def test_attachment_upload_filters_missing_paths(tmp_path):
    existing = tmp_path / "probe.txt"
    existing.write_text("safe", encoding="utf-8")
    page = FakeUploadPage()
    driver = GeminiDriver(page)
    tools, upload = FakeButton(), FakeButton()
    _upload_resolver(driver, tools, upload)

    asyncio.run(driver._attach_files(
        [str(existing), str(tmp_path / "missing.txt")]))
    assert page.chooser.files == [str(existing)]
    assert tools.clicks == upload.clicks == 1


def test_upload_menu_is_awaited_instead_of_asked_once(tmp_path):
    """Vết lỗi thật: menu '+' mount sau cú click, hỏi ngay là '0 matches'.

    resolve() chụp DOM đúng một lần, nên trước đây node chết luôn ở đây dù
    menu hiện ra ngay sau đó vài trăm ms.
    """
    existing = tmp_path / "probe.txt"
    existing.write_text("safe", encoding="utf-8")
    page = FakeUploadPage()
    driver = GeminiDriver(page)
    tools, upload = FakeButton(), FakeButton()
    seen = _upload_resolver(driver, tools, upload, menu_after=3)

    asyncio.run(driver._attach_files([str(existing)]))

    assert page.chooser.files == [str(existing)]
    assert seen["asks"] == 4          # hỏi lại tới khi menu hiện
    assert tools.clicks == 1          # không bấm lại nút '+' khi chưa cần
    assert page.keyboard.presses == []


def test_upload_menu_reopens_once_when_the_first_click_only_toggled_it(tmp_path):
    existing = tmp_path / "probe.txt"
    existing.write_text("safe", encoding="utf-8")
    page = FakeUploadPage()
    driver = GeminiDriver(page)
    tools, upload = FakeButton(), FakeButton()
    # Không bao giờ hiện trong lượt đầu (8 giây), chỉ hiện sau khi mở lại.
    seen = _upload_resolver(driver, tools, upload, menu_after=27)

    asyncio.run(driver._attach_files([str(existing)]))

    assert page.chooser.files == [str(existing)]
    assert tools.clicks == 2                    # đóng rồi bấm lại đúng 1 lần
    assert page.keyboard.presses == ["Escape"]
    assert seen["asks"] > 27


def test_upload_menu_still_stops_when_the_element_is_really_gone(tmp_path):
    """Hết giờ chờ thì §15 vẫn phải dừng — không được click mò."""
    existing = tmp_path / "probe.txt"
    existing.write_text("safe", encoding="utf-8")
    page = FakeUploadPage()
    driver = GeminiDriver(page)
    tools, upload = FakeButton(), FakeButton()
    _upload_resolver(driver, tools, upload, menu_after=10**6)

    with pytest.raises(ElementNotVerified):
        asyncio.run(driver._attach_files([str(existing)]))
    assert upload.clicks == 0
    assert page.chooser.files is None


def test_gemini_node_exposes_gpt_style_features_and_graph_wiring():
    assert "gemini" in ATTACHMENT_PLATFORMS
    assert {key for key, *_ in SCHEMAS[BlockType.GEMINI]} == {
        "result_timeout", "output_kind", "attachments"}
    assert isinstance(make_driver("gemini", object(), ElementStore()),
                      GeminiDriver)

    prompt = Block(type=BlockType.PROMPT, params={"text": "draw"})
    gemini = Block(type=BlockType.GEMINI,
                   params={"output_kind": "image"})
    item = Item(blocks=[prompt, gemini],
                edges=[Edge(source=prompt.id, target=gemini.id)])
    assert produces_images(gemini)
    assert uses_branched_graph(item)
    assert hasattr(GeminiDriver, "run_prompt_outputs")
    assert hasattr(GeminiDriver, "run_prompt_images")
