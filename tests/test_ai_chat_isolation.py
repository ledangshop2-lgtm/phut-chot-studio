"""Mỗi node AI (GPT / Gemini / Claude) phải chạy trong ĐOẠN CHAT RIÊNG.

Hai chỗ giữ điều đó, cả hai đều cần thiết:

* executor mở cho mỗi node một tab riêng — đã có
  ``tests/test_graph_shared_profile_integration.py``;
* driver luôn vào trang "chat mới" ở mỗi lượt ``open()`` — kiểm ở đây.

Chỗ hở duy nhất là ô **Cài đặt → URL GPT/Gemini/Claude**: dán vào đó link của
một đoạn chat đang mở là mọi node cùng nền tảng đổ chung vào đúng đoạn ấy, lịch
sử lượt trước nhiễm sang lượt sau. ``new_chat_url`` cắt phần đó đi.
"""
import asyncio

import pytest

from app.automation.element_store import ElementStore
from app.automation.platforms.base import new_chat_url
from app.automation.platforms.claude import ClaudeDriver
from app.automation.platforms.gemini import GeminiDriver
from app.automation.platforms.gpt import GptDriver


class FakePage:
    """Chỉ đủ để ghi lại driver đã điều hướng tới đâu."""

    def __init__(self) -> None:
        self.visited: list[str] = []
        self.url = "about:blank"

    async def goto(self, url, **kwargs):
        self.visited.append(url)
        self.url = url

    async def wait_for_timeout(self, ms):
        return None


@pytest.mark.parametrize("platform,dirty,clean", [
    # Link một đoạn chat -> trang chat mới.
    ("gpt", "https://chatgpt.com/c/68a1-abc", "https://chatgpt.com/"),
    ("gpt", "https://chatgpt.com/c/68a1-abc?model=gpt-5", "https://chatgpt.com/"),
    ("gemini", "https://gemini.google.com/app/9f2c1d",
     "https://gemini.google.com/app"),
    ("claude", "https://claude.ai/chat/7d0e-1111-2222",
     "https://claude.ai/new"),
])
def test_link_doan_chat_bi_cat_ve_trang_chat_moi(platform, dirty, clean):
    assert new_chat_url(platform, dirty) == clean


@pytest.mark.parametrize("platform,url", [
    ("gpt", "https://chatgpt.com/"),
    # GPT tuỳ chỉnh: vào đấy VẪN là chat mới, không được cắt mất.
    ("gpt", "https://chatgpt.com/g/g-p-abc-tro-ly"),
    ("gemini", "https://gemini.google.com/app"),
    # Gem cũng là chat mới.
    ("gemini", "https://gemini.google.com/gem/writing-editor"),
    ("claude", "https://claude.ai/new"),
    # Dự án Claude: mở ra là ô soạn trống, giữ nguyên.
    ("claude", "https://claude.ai/project/0192-aaaa"),
    # Nền tảng không nằm trong danh sách thì trả nguyên văn.
    ("flow", "https://labs.google/fx/vi/tools/flow"),
])
def test_url_vao_hop_le_duoc_giu_nguyen(platform, url):
    assert new_chat_url(platform, url) == url


def _open(driver_cls, url, monkeypatch=None):
    page = FakePage()
    driver = driver_cls(page, ElementStore())
    if monkeypatch is not None:
        monkeypatch.setattr(driver, "_enable_extended_thinking",
                            lambda: asyncio.sleep(0))
    asyncio.run(driver.open(url))
    return page.visited


def test_gpt_open_luon_vao_chat_moi():
    assert _open(GptDriver, "https://chatgpt.com/c/68a1-abc") == [
        "https://chatgpt.com/"]


def test_claude_open_luon_vao_chat_moi():
    assert _open(ClaudeDriver, "https://claude.ai/chat/7d0e-1111") == [
        "https://claude.ai/new"]


def test_gemini_open_luon_vao_chat_moi(monkeypatch):
    assert _open(GeminiDriver, "https://gemini.google.com/app/9f2c1d",
                 monkeypatch) == ["https://gemini.google.com/app"]


def test_hai_node_cung_nen_tang_cung_vao_mot_url_chat_moi(monkeypatch):
    """Cùng URL "chat mới" nhưng hai TAB -> hai đoạn chat khác nhau.

    Bài này chốt nửa driver: cả hai node đều bắt đầu từ trang chat mới chứ
    không phải từ một đoạn chat có sẵn. Nửa tab do executor lo (xem docstring).
    """
    first = _open(GptDriver, "https://chatgpt.com/c/dang-mo")
    second = _open(GptDriver, "https://chatgpt.com/c/dang-mo")
    assert first == second == ["https://chatgpt.com/"]
