"""Test GPT element selectors and text pasting behavior in background/hidden mode."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.automation.element_store import ElementSpec, ElementStore, Selector, resolve_async
from app.automation.text_input import paste_text


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_hidden_prompt_never_uses_shared_clipboard():
    page = MagicMock()
    page.context._phutchot_background = True
    page.evaluate = AsyncMock(side_effect=AssertionError("clipboard must not run"))
    target = AsyncMock()
    await paste_text(page, target, "prompt with attached text file")
    target.fill.assert_awaited_once_with("prompt with attached text file", timeout=3000)
    target.press.assert_not_awaited()
    page.evaluate.assert_not_awaited()


@pytest.mark.anyio
async def test_hidden_rich_editor_uses_page_input_when_fill_fails():
    page = MagicMock()
    page.context._phutchot_background = True
    page.keyboard.insert_text = AsyncMock()
    target = AsyncMock()
    target.fill.side_effect = RuntimeError("unsupported editor")
    await paste_text(page, target, "prompt")
    target.focus.assert_awaited_once()
    target.press.assert_awaited_once_with("Control+A", timeout=2000)
    page.keyboard.insert_text.assert_awaited_once_with("prompt")

def test_gpt_elements_spec_no_hidden_textarea():
    """Verify that gpt.json does NOT target the hidden fallback textarea."""
    store = ElementStore()
    gpt_pe = store.load("gpt")
    prompt_spec = gpt_pe.elements["prompt_input"]

    # Ensure no selector targets raw textarea (e.g. textarea[name="prompt-textarea"])
    for sel in prompt_spec.selectors:
        if sel.strategy == "css":
            assert not sel.value.startswith("textarea"), f"CSS selector {sel.value} targets raw textarea"

    # Ensure valid selectors exist
    assert any("prompt-textarea" in sel.value for sel in prompt_spec.selectors)
    assert any("ProseMirror" in sel.value for sel in prompt_spec.selectors)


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

    # Make clipboard evaluate throw Document is not focused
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

    # Verify target.focus was called as fallback
    assert target.focus.called
    # Verify page.keyboard.insert_text was called with the value
    page.keyboard.insert_text.assert_called_once_with("hello world prompt")
