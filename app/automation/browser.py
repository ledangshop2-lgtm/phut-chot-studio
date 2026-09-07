"""Async browser attachment over CDP to GPM and native Chrome profiles.

GPM opens the profile (sync REST call); we attach Playwright's async API to the
returned remote-debugging port. We never close the browser via Playwright —
GPM owns its lifecycle (close via the API).
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from app.core.logging_setup import get_logger
from app.automation.profile_visibility import keep_page_active

log = get_logger("browser")


class _NativeContextView:
    """A context view with the app-created marker tab safely placed first."""

    def __init__(self, context, marker_page) -> None:
        self._context = context
        self._marker_page = marker_page
        self._owned_pages = [marker_page]

    @property
    def pages(self):
        live = list(self._context.pages)
        # Never expose the user's pre-existing tabs to workflow code. Only the
        # marker and tabs created through this view belong to PHÚT CHÓT.
        self._owned_pages = [page for page in self._owned_pages if page in live]
        return list(self._owned_pages)

    async def new_page(self):
        page = await self._context.new_page()
        self._owned_pages.append(page)
        return page

    def __getattr__(self, name):
        return getattr(self._context, name)


class _NativeBrowserView:
    """Expose only the chosen native Chrome profile to existing drivers."""

    def __init__(self, browser, context_view) -> None:
        self._browser = browser
        self._context_view = context_view

    @property
    def contexts(self):
        return [self._context_view]

    def __getattr__(self, name):
        return getattr(self._browser, name)

# Playwright chạy trên một tiến trình driver node.js. Tiến trình đó chết (hết
# RAM, bị kill, crash) thì MỌI page/browser đang mở đều hỏng theo và báo đúng
# những câu dưới đây. Đây là lỗi của cả cái hub, không phải của một profile.
_DEAD_DRIVER_RE = re.compile(
    r"connection closed while reading from the driver"
    r"|browser has been closed"
    r"|driver has exited"
    r"|target closed",
    re.IGNORECASE,
)


def is_driver_dead(exc: BaseException) -> bool:
    return bool(_DEAD_DRIVER_RE.search(str(exc)))


def cdp_url_from_start(start_data: dict) -> str:
    """Build the CDP http endpoint from a GPM start payload."""
    port = start_data.get("remote_debugging_port")
    if port:
        return f"http://127.0.0.1:{port}"
    ws = start_data.get("websocket_debugging_url")
    if ws:
        return ws.replace("localhost", "127.0.0.1")
    raise RuntimeError(f"No CDP endpoint in GPM start payload: {start_data}")


def cdp_url_from_profile(name: str) -> str:
    """Find a configured profile by name/ID, start it, and return its CDP URL."""
    from app.core.config import load_config
    from app.core.db import Database
    from app.profile_backends import ProfileBackendClient

    cfg = load_config()
    wanted = name.strip().lower()
    match = next(
        (profile for profile in Database(cfg.db_path).list_profiles()
         if wanted in (profile.name or "").lower()
         or wanted == str(profile.id).lower()),
        None,
    )
    if match is None:
        raise SystemExit(f"Không thấy profile nào khớp {name!r} trong Quản lý Profile.")
    profiles = ProfileBackendClient(cfg)
    try:
        return cdp_url_from_start(profiles.start(match.id))
    finally:
        profiles.close()


class BrowserHub:
    """Owns the async Playwright driver and CDP connections."""

    def __init__(self) -> None:
        self._pw: Any = None
        self._start_lock = asyncio.Lock()
        # Tăng mỗi lần driver được dựng lại. Nhiều worker cùng vấp lỗi một lúc
        # thì chỉ worker đầu tiên dựng lại, số còn lại thấy thế hệ đã đổi và
        # dùng luôn driver mới.
        self._generation = 0
        self._native_contexts: dict[str, _NativeContextView] = {}
        # A native Chrome connection is permission-gated. Keep the accepted CDP
        # session for the whole Runtime lifetime so Run All item 2..N never ask
        # the user again. GPM connections retain their existing lifecycle.
        self._native_browsers: dict[str, Any] = {}
        self._native_connect_lock = asyncio.Lock()

    async def ensure_started(self) -> int:
        # Locked so a simultaneous burst of connects (several profiles opening
        # at once) starts the Playwright driver exactly once, not N times.
        async with self._start_lock:
            if self._pw is None:
                from playwright.async_api import async_playwright
                self._pw = await async_playwright().start()
                self._generation += 1
            return self._generation

    async def _restart_driver(self, seen_generation: int) -> None:
        """Dựng lại driver đã chết. Không có bước này thì app treo tới khi khởi
        động lại: `_pw` vẫn khác None nên `ensure_started` bỏ qua, và mọi lần
        connect sau đó đều hỏng y hệt."""
        async with self._start_lock:
            if self._generation != seen_generation:
                return                      # worker khác đã dựng lại rồi
            old, self._pw = self._pw, None
            if old is not None:
                try:
                    await old.stop()
                except Exception:  # noqa: BLE001  (nó đã chết, dọn cho sạch thôi)
                    pass
        log.warning("Playwright driver đã chết -> dựng lại và kết nối lại")
        self._native_browsers.clear()
        self._native_contexts.clear()
        await self.ensure_started()

    async def connect(self, cdp_url: str, profile_id: str | None = None):
        from app.native_chrome import is_native_profile_id, profile_marker

        native = bool(profile_id and is_native_profile_id(profile_id))
        if native:
            # Serialize the very first connection: a workflow and the YouTube
            # queue can reach the same Chrome together, but Chrome must display
            # only one permission request.
            async with self._native_connect_lock:
                cached = self._native_browsers.get(str(cdp_url))
                if cached is not None:
                    try:
                        if cached.is_connected():
                            return await self._native_browser_view(
                                cached, str(profile_id), profile_marker(profile_id))
                    except Exception:  # noqa: BLE001
                        pass
                    self._native_browsers.pop(str(cdp_url), None)
                browser = await self._connect_new(cdp_url)
                # Cache immediately, even if context marker discovery fails.
                # A retry can use a fresh marker without another Allow dialog.
                self._native_browsers[str(cdp_url)] = browser
                return await self._native_browser_view(
                    browser, str(profile_id), profile_marker(profile_id))

        return await self._connect_new(cdp_url)

    async def _connect_new(self, cdp_url: str):
        generation = await self.ensure_started()
        try:
            browser = await self._pw.chromium.connect_over_cdp(cdp_url)
        except Exception as exc:  # noqa: BLE001
            if not is_driver_dead(exc):
                raise                       # CDP chưa sẵn sàng: để bên gọi thử lại
            await self._restart_driver(generation)
            browser = await self._pw.chromium.connect_over_cdp(cdp_url)
        return browser

    async def _native_browser_view(self, browser, profile_id: str, marker: str):
        cached = self._native_contexts.get(profile_id)
        if cached is not None:
            try:
                if cached._context in browser.contexts or cached.pages:
                    return _NativeBrowserView(browser, cached)
            except Exception:  # noqa: BLE001
                self._native_contexts.pop(profile_id, None)

        if not marker:
            raise RuntimeError(
                "Chrome máy chưa có tab nhận diện profile; hãy mở profile lại từ ứng dụng.")
        # Chrome receives the command line through its already-running process;
        # allow a short settle window before declaring the selected context lost.
        for _attempt in range(50):
            for context in browser.contexts:
                for page in context.pages:
                    try:
                        if str(page.url) == marker:
                            view = _NativeContextView(context, page)
                            self._native_contexts[profile_id] = view
                            return _NativeBrowserView(browser, view)
                    except Exception:  # noqa: BLE001
                        continue
            await asyncio.sleep(0.1)
        raise RuntimeError(
            "Không nhận diện được đúng cửa sổ Chrome của profile đã chọn. "
            "Hãy bảo đảm profile đó mở được rồi thử lại.")

    async def stop(self) -> None:
        if self._pw is not None:
            await self._pw.stop()
            self._pw = None
            self._native_contexts.clear()
            self._native_browsers.clear()


async def main_page(browser):
    """Reuse the profile's existing context/page (GPM opens exactly one)."""
    ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
    page = ctx.pages[0] if ctx.pages else await ctx.new_page()
    await keep_page_active(page)
    return ctx, page


async def flow_page(browser, flow_url: str):
    """Return an explicit Flow page without inferring it from a tab index.

    Prefer an already-open Flow page.  Otherwise reuse a known blank/new-tab page,
    or create a dedicated page.  The returned object is retained by the Flow worker
    while VPN/IP helper pages are opened and closed in the same context.
    """
    ctx = next(iter(browser.contexts), None)
    if ctx is None:
        ctx = await browser.new_context()

    pages = list(ctx.pages)
    target = str(flow_url or "").strip().rstrip("/")
    for candidate in pages:
        try:
            url = str(candidate.url or "")
        except Exception:  # noqa: BLE001
            continue
        if target and (url.rstrip("/") == target or url.startswith(target + "?") or url.startswith(target + "#")):
            await keep_page_active(candidate)
            return ctx, candidate
        if "labs.google/fx" in url:
            await keep_page_active(candidate)
            return ctx, candidate
        # ``labs.google/fx/tools/flow`` nay chuyển hướng sang ``flow.google.com``;
        # không nhận tên miền mới thì tab Flow đang mở bị coi như không có và
        # mỗi lượt lại mở thêm một tab nữa.
        if "flow.google.com" in url:
            await keep_page_active(candidate)
            return ctx, candidate

    for candidate in pages:
        try:
            url = str(candidate.url or "")
        except Exception:  # noqa: BLE001
            continue
        if url in {"", "about:blank", "chrome://newtab/", "chrome://new-tab-page/"}:
            await keep_page_active(candidate)
            return ctx, candidate

    page = await ctx.new_page()
    await keep_page_active(page)
    return ctx, page
