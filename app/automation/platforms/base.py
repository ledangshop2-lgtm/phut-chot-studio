"""Base async platform driver: resolves stored elements and drives the page.

Subclasses (GPT, Gemini) add platform-specific send/wait/extract logic.
All element access goes through the verified ElementStore; if a required
element cannot be resolved, resolve() raises ElementNotVerified and the driver
stops rather than clicking blindly (spec §15).
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.automation.element_store import (
    ElementNotVerified, ElementSpec, ElementStore, build_locator,
    resolve_async, try_resolve_async,
)
from app.automation.text_input import paste_text
from app.core.logging_setup import get_logger


# Đường dẫn của MỘT đoạn chat đã tồn tại, và trang "chat mới" thay thế nó.
# Mỗi node AI mở tab riêng và gọi open() trước từng prompt, nên chỉ cần URL vào
# luôn là trang chat mới thì hai node GPT không bao giờ rơi vào cùng một đoạn
# chat. Chỗ hở duy nhất là Cài đặt → URL GPT/Gemini/Claude: dán nhầm link một
# đoạn chat đang mở vào đó là MỌI node cùng nền tảng đổ chung vào đúng đoạn đó,
# lịch sử lượt trước nhiễm vào lượt sau và mỗi lượt lại đọc nhầm câu trả lời cũ.
# Cắt về trang chat mới ngay tại đây, không đợi tới lúc chạy mới phát hiện.
_NEW_CHAT_PATHS: dict[str, tuple[re.Pattern[str], str]] = {
    # chatgpt.com/c/<id>. Giữ nguyên /g/<gpt-id> — đó là một GPT tuỳ chỉnh,
    # vào đấy vẫn là chat mới.
    "gpt": (re.compile(r"^/c/", re.I), "/"),
    # gemini.google.com/app/<id>. Giữ /gem/<id> vì cũng là chat mới với một Gem.
    "gemini": (re.compile(r"^/app/[^/]+", re.I), "/app"),
    # claude.ai/chat/<uuid>. Giữ /project/<id> và /new.
    "claude": (re.compile(r"^/chat/", re.I), "/new"),
}


def new_chat_url(platform: str, url: str) -> str:
    """URL vào của ``platform``, đã cắt bỏ phần trỏ vào một đoạn chat cũ."""
    rule = _NEW_CHAT_PATHS.get(str(platform).lower())
    if not rule or not url:
        return url
    pattern, fresh = rule
    parts = urlsplit(url)
    if not pattern.match(parts.path or "/"):
        return url
    # Bỏ luôn query/fragment: chúng chỉ mô tả đoạn chat vừa bị cắt.
    return urlunsplit((parts.scheme, parts.netloc, fresh, "", ""))


class PlatformDriver:
    platform = "base"

    def __init__(self, page: Any, store: ElementStore | None = None) -> None:
        self.page = page
        self.store = store or ElementStore()
        self.pe = self.store.load(self.platform)
        self.log = get_logger(self.platform)

    def spec(self, name: str) -> ElementSpec:
        s = self.pe.elements.get(name)
        if s is None:
            raise ElementNotVerified(self.platform, name, ["not in element store"])
        return s

    async def resolve(self, name: str, *, index: int = 0):
        return await resolve_async(self.page, self.spec(name),
                                   platform=self.platform, index=index)

    async def try_resolve(self, name: str, *, index: int = 0):
        return await try_resolve_async(self.page, self.spec(name),
                                       platform=self.platform, index=index)

    async def wait_resolve(self, name: str, *, index: int = 0,
                           timeout: float = 8.0, interval: float = 0.3):
        """resolve() cho phần tử chỉ xuất hiện SAU một thao tác khác.

        resolve_async() chụp DOM đúng một lần (count() của Playwright không
        chờ). Với element ``state_dependent`` — mục trong menu vừa bấm mở, nút
        chỉ hiện khi đang generate — hỏi ngay sau cú click là hỏi trước khi nó
        kịp vào DOM, và §15 dừng cả node vì "0 matches". Ở đây hỏi lại cho tới
        khi hết lượt; hết lượt thật thì để nguyên ElementNotVerified nổi lên
        với đầy đủ danh sách selector đã thử.
        """
        attempts = max(1, int(max(0.0, timeout) / max(0.05, interval)))
        for attempt in range(attempts):
            try:
                return await self.resolve(name, index=index)
            except ElementNotVerified:
                if attempt == attempts - 1:
                    raise
            await self.page.wait_for_timeout(int(interval * 1000))

    async def goto(self, url: str, wait_ms: int = 3500) -> None:
        await self.page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await self.page.wait_for_timeout(wait_ms)

    async def fill_editor(self, box, text: str) -> None:
        """Paste text into a contenteditable/rich editor in one operation."""
        await paste_text(self.page, box, text)

    async def last_text(self, element_name: str) -> str:
        """innerText of the LAST match of a stored element (e.g. last reply)."""
        spec = self.spec(element_name)
        for sel in spec.selectors:
            loc = build_locator(self.page, sel)
            try:
                c = await loc.count()
            except Exception:  # noqa: BLE001
                continue
            if c:
                return (await loc.nth(c - 1).inner_text()).strip()
        return ""
