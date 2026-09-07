"""Tests for background/hidden mode resilience across all platforms (GPT, Claude, Gemini)."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.automation.element_store import ElementSpec, ElementStore, Selector, resolve_async
from app.automation.platforms.claude import ClaudeDriver
from app.automation.platforms.gemini import GeminiDriver
from app.automation.platforms.gpt import GptDriver
from app.automation.text_input import paste_text


@pytest.fixture
def anyio_backend():
    return "asyncio"



def test_gpt_elements_spec_no_hidden_textarea():
    """Verify that gpt.json does NOT target the hidden fallback textarea."""
    store = ElementStore()
    gpt_pe = store.load("gpt")
    prompt_spec = gpt_pe.elements["prompt_input"]

    for sel in prompt_spec.selectors:
        if sel.strategy == "css":
            assert not sel.value.startswith("textarea"), f"CSS selector {sel.value} targets raw textarea"

    assert any("prompt-textarea" in sel.value for sel in prompt_spec.selectors)
    assert any("ProseMirror" in sel.value for sel in prompt_spec.selectors)


def test_claude_elements_spec_valid():
    """Verify that claude.json contains robust selectors for prompt input and send button."""
    store = ElementStore()
    claude_pe = store.load("claude")
    prompt_spec = claude_pe.elements["prompt_input"]
    send_spec = claude_pe.elements["send_button"]

    assert any("contenteditable" in sel.value for sel in prompt_spec.selectors)
    assert len(send_spec.selectors) >= 2


def test_gemini_elements_spec_valid():
    """Verify that gemini.json targets .ql-editor and has send button selectors."""
    store = ElementStore()
    gemini_pe = store.load("gemini")
    prompt_spec = gemini_pe.elements["prompt_input"]
    send_spec = gemini_pe.elements["send_button"]

    assert any(".ql-editor" in sel.value for sel in prompt_spec.selectors)
    # Ensure clipboard mirror is not targeted
    for sel in prompt_spec.selectors:
        assert ".ql-clipboard" not in sel.value
    assert len(send_spec.selectors) >= 2


@pytest.mark.anyio
async def test_resolve_async_rejects_zero_size_element():
    """Verify that resolve_async skips elements with 0x0 or 1x1 bounding box when require_visible=True."""
    mock_loc_hidden = MagicMock()
    mock_loc_hidden.count = AsyncMock(return_value=1)
    mock_loc_hidden.is_visible = AsyncMock(return_value=True)
    mock_loc_hidden.bounding_box = AsyncMock(return_value={"x": 0, "y": 0, "width": 0, "height": 0})
    mock_loc_hidden.is_enabled = AsyncMock(return_value=True)
    mock_loc_hidden.nth = MagicMock(return_value=mock_loc_hidden)

    mock_loc_visible = MagicMock()
    mock_loc_visible.count = AsyncMock(return_value=1)
    mock_loc_visible.is_visible = AsyncMock(return_value=True)
    mock_loc_visible.bounding_box = AsyncMock(return_value={"x": 100, "y": 100, "width": 500, "height": 80})
    mock_loc_visible.is_enabled = AsyncMock(return_value=True)
    mock_loc_visible.nth = MagicMock(return_value=mock_loc_visible)

    page = MagicMock()
    page.locator = MagicMock(side_effect=[mock_loc_hidden, mock_loc_visible])

    spec = ElementSpec(
        name="test_box",
        selectors=[
            Selector(strategy="css", value="#hidden-fallback"),
            Selector(strategy="css", value="#real-editor"),
        ],
        require_visible=True,
    )

    resolved = await resolve_async(page, spec)
    assert resolved is mock_loc_visible


@pytest.mark.anyio
async def test_paste_text_handles_click_failure_gracefully():
    """Verify paste_text falls back to focus and insert_text when click fails or clipboard fails."""
    page = MagicMock()
    page.url = "https://chatgpt.com/"
    page.context = MagicMock()
    page.context.grant_permissions = AsyncMock()
    page.keyboard = MagicMock()
    page.keyboard.insert_text = AsyncMock()
    page.wait_for_timeout = AsyncMock()

    async def mock_evaluate(js, *args):
        if "clipboard" in js:
            raise RuntimeError("DOMException: Document is not focused.")
        if "value" in js:
            return ""
        return None

    page.evaluate = AsyncMock(side_effect=mock_evaluate)

    target = AsyncMock()
    target.click = AsyncMock(side_effect=Exception("element is not visible"))
    target.focus = AsyncMock()
    target.press = AsyncMock()
    target.fill = AsyncMock(side_effect=Exception("contenteditable cannot be filled"))
    target.evaluate = AsyncMock(return_value="")

    await paste_text(page, target, "hello world prompt")

    assert target.focus.called
    page.keyboard.insert_text.assert_called_once_with("hello world prompt")


@pytest.mark.anyio
async def test_claude_send_prompt_fallback():
    """Verify ClaudeDriver.send_prompt uses wait_resolve and falls back if send.click() fails."""
    page = MagicMock()
    page.wait_for_timeout = AsyncMock()
    page.keyboard = MagicMock()
    page.keyboard.press = AsyncMock()

    driver = ClaudeDriver(page, ElementStore())

    mock_box = AsyncMock()
    mock_box.press = AsyncMock()
    driver.wait_resolve = AsyncMock(return_value=mock_box)
    driver.fill_editor = AsyncMock()

    mock_send = AsyncMock()
    # Simulate send.click timing out / failing actionability check in hidden mode
    mock_send.click = AsyncMock(side_effect=Exception("Timeout 5000ms exceeded: element is not visible"))
    mock_send.evaluate = AsyncMock()
    driver.try_resolve = AsyncMock(return_value=mock_send)

    await driver.send_prompt("Test prompt for Claude")

    driver.wait_resolve.assert_called_once_with("prompt_input", timeout=15.0)
    driver.fill_editor.assert_called_once_with(mock_box, "Test prompt for Claude")
    # Verify fallback to evaluate click
    mock_send.evaluate.assert_called_once_with("el => el.click()")


@pytest.mark.anyio
async def test_gemini_send_prompt_fallback():
    """Verify GeminiDriver.send_prompt uses wait_resolve and handles send button in hidden mode."""
    page = MagicMock()
    page.wait_for_timeout = AsyncMock()
    page.locator = MagicMock(return_value=MagicMock(count=AsyncMock(return_value=0)))
    page.keyboard = MagicMock()
    page.keyboard.press = AsyncMock()

    driver = GeminiDriver(page, ElementStore())

    mock_box = AsyncMock()
    mock_box.press = AsyncMock()
    driver.wait_resolve = AsyncMock(return_value=mock_box)
    driver.fill_editor = AsyncMock()

    mock_send = AsyncMock()
    mock_send.is_enabled = AsyncMock(return_value=True)
    mock_send.get_attribute = AsyncMock(return_value=None)
    mock_send.click = AsyncMock(side_effect=Exception("Timeout 5000ms exceeded: element is not visible"))
    mock_send.evaluate = AsyncMock()
    driver._wait_send_ready = AsyncMock(return_value=mock_send)

    await driver.send_prompt("Test prompt for Gemini")

    driver.wait_resolve.assert_called_once_with("prompt_input", timeout=15.0)
    driver.fill_editor.assert_called_once_with(mock_box, "Test prompt for Gemini")
    mock_send.evaluate.assert_called_once_with("el => el.click()")


@pytest.mark.anyio
async def test_gpt_send_prompt_fallback():
    """Verify GptDriver.send_prompt uses wait_resolve and handles send button in hidden mode."""
    page = MagicMock()
    page.wait_for_timeout = AsyncMock()
    page.locator = MagicMock(return_value=MagicMock(count=AsyncMock(return_value=0)))
    page.keyboard = MagicMock()
    page.keyboard.press = AsyncMock()

    driver = GptDriver(page, ElementStore())
    driver.dismiss_rate_limit_dialog = AsyncMock(return_value=False)

    mock_box = AsyncMock()
    mock_box.press = AsyncMock()
    driver.wait_resolve = AsyncMock(return_value=mock_box)
    driver.fill_editor = AsyncMock()

    mock_send = AsyncMock()
    mock_send.click = AsyncMock(side_effect=Exception("Timeout 5000ms exceeded: element is not visible"))
    mock_send.evaluate = AsyncMock()
    driver.try_resolve = AsyncMock(return_value=mock_send)

    await driver.send_prompt("Test prompt for GPT")

    driver.wait_resolve.assert_called_once_with("prompt_input", timeout=15.0)
    driver.fill_editor.assert_called_once_with(mock_box, "Test prompt for GPT")
    mock_send.evaluate.assert_called_once_with("el => el.click()")


@pytest.mark.anyio
async def test_gpt_attach_files_readiness(tmp_path):
    """Verify GPT attachment upload handles readiness and fallback file input without hanging."""
    test_file = tmp_path / "sample.pdf"
    test_file.write_text("dummy content")

    page = MagicMock()
    page.wait_for_timeout = AsyncMock()
    # Hợp đồng của _ATTACH_READY_JS: một object nói rõ đã có mấy thẻ tệp và còn
    # vòng quay nào không, chứ không phải một chữ True trần.
    page.evaluate = AsyncMock(
        return_value={"ready": True, "tiles": 1, "busy": 0, "send": True})

    mock_input = MagicMock()
    mock_input.set_input_files = AsyncMock()
    page.locator = MagicMock(return_value=MagicMock(count=AsyncMock(return_value=1), first=mock_input))

    driver = GptDriver(page, ElementStore())
    driver.dismiss_rate_limit_dialog = AsyncMock(return_value=False)
    driver.try_resolve = AsyncMock(return_value=None)

    await driver._attach_files([str(test_file)])
    mock_input.set_input_files.assert_called_once_with([str(test_file)])


@pytest.mark.anyio
async def test_claude_download_block_fallback():
    """Verify Claude artifact download button click falls back to evaluate on failure."""
    page = MagicMock()
    page.wait_for_timeout = AsyncMock()

    mock_download = MagicMock()
    mock_download.path = AsyncMock(return_value=None)
    mock_download.suggested_filename = "test.txt"
    mock_download.delete = AsyncMock()

    class AwaitableDownload:
        def __await__(self):
            async def _get():
                return mock_download
            return _get().__await__()

    mock_info = MagicMock()
    mock_info.value = AwaitableDownload()

    class MockExpectDownload:
        async def __aenter__(self):
            return mock_info
        async def __aexit__(self, *args):
            pass

    page.expect_download = MagicMock(return_value=MockExpectDownload())

    driver = ClaudeDriver(page, ElementStore())

    mock_target = MagicMock()
    mock_target.get_attribute = AsyncMock(return_value="")
    mock_target.click = AsyncMock(side_effect=Exception("Timeout 3000ms: element is not visible"))
    mock_target.evaluate = AsyncMock()

    mock_buttons = MagicMock()
    mock_buttons.count = AsyncMock(return_value=1)
    mock_buttons.nth = MagicMock(return_value=mock_target)

    mock_block = MagicMock()
    mock_block.locator = MagicMock(return_value=mock_buttons)
    mock_block.scroll_into_view_if_needed = AsyncMock()
    mock_block.hover = AsyncMock()

    text, name = await driver._download_block(mock_block)
    assert mock_target.evaluate.called
    assert name == "test.txt"


@pytest.mark.anyio
async def test_flow_load_and_start_batch_hidden_mode_fallback():
    """Verify Flow batch start uses evaluate fallbacks when click is intercepted or fails."""
    from app.automation.platforms.flow import FlowBatchMediaDriver

    page = MagicMock()
    driver = FlowBatchMediaDriver(page)
    driver._flow_step_delay = AsyncMock(return_value=0.0)

    mock_textarea = MagicMock()
    mock_textarea.fill = AsyncMock(side_effect=Exception("Element is not visible"))
    mock_textarea.evaluate = AsyncMock()

    mock_load_btn = MagicMock()
    mock_load_btn.click = AsyncMock(side_effect=Exception("Element is not visible"))
    mock_load_btn.evaluate = AsyncMock()

    mock_card = MagicMock()
    mock_card.inner_text = AsyncMock(return_value="Veo 2")
    mock_card.click = AsyncMock(side_effect=Exception("Element is not visible"))
    mock_card.evaluate = AsyncMock()

    mock_start_btn = MagicMock()
    mock_start_btn.click = AsyncMock(side_effect=Exception("Element is not visible"))
    mock_start_btn.evaluate = AsyncMock()

    frame = MagicMock()
    def mock_query_selector(sel):
        if "textarea" in sel:
            return mock_textarea
        if "Nạp danh sách" in sel:
            return mock_load_btn
        if "Bắt đầu tạo" in sel:
            return mock_start_btn
        return None

    frame.query_selector = AsyncMock(side_effect=mock_query_selector)
    frame.query_selector_all = AsyncMock(side_effect=lambda sel: [mock_card] if "model-card" in sel else [])
    frame.evaluate = AsyncMock(return_value=[1])

    await driver._configure_and_start_batch(
        frame,
        actual_name="Flow-Profile",
        prompts=[(1, "A cute cat running")],
        model="Veo 2",
        concurrency=1,
        character_images=None,
    )

    # Verify fallback evaluate was called on textarea, load_btn, card, and start_btn
    assert mock_textarea.evaluate.called
    assert mock_load_btn.evaluate.called
    assert mock_card.evaluate.called
    assert mock_start_btn.evaluate.called



