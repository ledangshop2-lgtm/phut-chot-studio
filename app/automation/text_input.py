"""Fast browser text entry using the clipboard instead of per-key typing.

The application runs on Windows and attaches Playwright to GPM profiles.  Long
prompts must be inserted as one paste operation so GPT and Gemini do not
spend seconds or minutes emitting individual keyboard events.
"""
from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlsplit


_CLIPBOARD_WRITE_JS = """async text => {
  if (!navigator.clipboard || !navigator.clipboard.writeText) {
    throw new Error('Clipboard API is unavailable');
  }
  await navigator.clipboard.writeText(text);
}"""

_READ_TEXT_JS = """el => {
  if (typeof el.value === 'string') return el.value;
  return el.innerText || el.textContent || '';
}"""


def _origin(url: str) -> str | None:
    """Return an HTTP(S) origin suitable for Playwright permissions."""
    try:
        parsed = urlsplit(url)
    except Exception:  # noqa: BLE001
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


async def _put_browser_clipboard(page: Any, text: str) -> None:
    """Copy *text* into Chromium's clipboard for the active browser profile."""
    origin = _origin(getattr(page, "url", ""))
    if origin:
        try:
            await page.context.grant_permissions(
                ["clipboard-read", "clipboard-write"], origin=origin
            )
        except Exception:  # noqa: BLE001
            # Existing CDP contexts can reject permission changes.  The actual
            # Clipboard API call may still work because the page is focused.
            pass
    await page.evaluate(_CLIPBOARD_WRITE_JS, text)


async def paste_text(page: Any, target: Any, text: str) -> None:
    """Replace a text field/editor with *text* using one Ctrl+V operation.

    Hidden pages use page-local ``fill``/``insert_text`` directly. Visible pages
    try browser Clipboard API -> Ctrl+V with a deadline, then fall back to the
    same page-local APIs. This function never types individual characters.
    """
    value = str(text)
    if getattr(getattr(page, "context", None), "_phutchot_background", False) is True:
        # OS clipboard operations can remain pending while the window is hidden,
        # and parallel profile workers share that clipboard. CDP input is local
        # to this page and fires the editor's normal input events.
        try:
            await target.fill(value, timeout=3000)
            return
        except Exception:
            await target.focus(timeout=2000)
            await target.press("Control+A", timeout=2000)
            await page.keyboard.insert_text(value)
            return
    # Focus the target safely: bounded click, with focus/eval fallbacks so hidden
    # or background windows never stall for 30s on Playwright actionability checks.
    try:
        await target.click(timeout=4000)
    except Exception:
        try:
            await target.focus(timeout=2000)
        except Exception:
            try:
                await target.evaluate("el => el.focus()")
            except Exception:
                try:
                    await target.click(timeout=3000, force=True)
                except Exception:
                    pass

    try:
        await target.press("Control+A")
        await target.press("Delete")
    except Exception:
        pass

    pasted = False
    try:
        await asyncio.wait_for(_put_browser_clipboard(page, value), timeout=3.0)
        await target.press("Control+V")
        pasted = True
    except Exception:  # noqa: BLE001
        pass

    # Give rich editors a moment to process their paste/input event.
    if pasted:
        try:
            await page.wait_for_timeout(80)
        except Exception:  # noqa: BLE001
            pass

    try:
        current = await target.evaluate(_READ_TEXT_JS)
    except Exception:  # noqa: BLE001
        current = value if pasted else ""

    # Some editors swallow Ctrl+V even though writing the clipboard succeeded,
    # or clipboard access was rejected by an unfocused/hidden browser window.
    # Use fill first; if that fails (e.g. contenteditable rich editors),
    # focus the element and inject via CDP keyboard.insert_text without hanging.
    if not current and value:
        try:
            await target.fill(value, timeout=3000)
            current = value
        except Exception:  # noqa: BLE001
            try:
                await target.focus(timeout=2000)
            except Exception:
                try:
                    await target.evaluate("el => el.focus()")
                except Exception:
                    pass
            await page.keyboard.insert_text(value)
