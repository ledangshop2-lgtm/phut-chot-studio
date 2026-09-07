"""Đổi lô prompt thì KHÔNG reload trang Flow nữa.

Tool Batch Media Master vẫn nằm nguyên đó sau khi lô trước chạy xong, nên lô kế
tiếp chỉ cần đúng ba thao tác: nhập danh sách vào ô prompt -> Nạp danh sách ->
Bắt đầu tạo. Reload trang trước mỗi lô vừa tốn cả chục giây chờ Flow dựng lại
giao diện, vừa là dịp để cookie/consent chen vào giữa chừng.

Reload vẫn còn, nhưng lùi xuống làm đường dự phòng: chỉ chạy khi khung tool thật
sự không còn đọc được trên trang (iframe chết, trang bị điều hướng đi nơi khác).
"""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock

from app.automation.platforms.flow import FlowBatchMediaDriver

TOOL_BODY = "DANH SÁCH PROMPT\nNạp danh sách\nBắt đầu tạo"


class _Frame:
    def __init__(self, body: str) -> None:
        self.body = body

    async def evaluate(self, _js):
        return self.body


class _Page:
    def __init__(self, frames) -> None:
        self.frames = frames
        self.url = "https://labs.google/fx/vi/tools/flow/project/p1/tool/t1"

    def is_closed(self):
        return False


def _driver(frames) -> FlowBatchMediaDriver:
    driver = FlowBatchMediaDriver(_Page(frames), log=lambda _t: None)
    driver._warm_profile_id = "profile-1"
    return driver


class WarmBatchWithoutReloadTests(unittest.TestCase):
    def test_open_tool_frame_is_reused_without_reloading_the_page(self):
        tool_frame = _Frame(TOOL_BODY)
        driver = _driver([_Frame("trang Flow bình thường"), tool_frame])
        driver._reload_current_page = AsyncMock()
        driver.verify_tool_frame = AsyncMock()
        driver.open_tool = AsyncMock()

        frame = asyncio.run(driver._reacquire_tool_frame(
            actual_name="Flow", project_id="p1",
            flow_url="https://labs.google/fx/vi/tools/flow",
            delay=0.0, nav_timeout=5.0))

        self.assertIs(frame, tool_frame)
        driver._reload_current_page.assert_not_awaited()
        # Không cần click lại tab "Công cụ" hay mở lại tool đã nhớ.
        driver.verify_tool_frame.assert_not_awaited()
        driver.open_tool.assert_not_awaited()

    def test_reload_is_still_the_fallback_when_the_tool_frame_is_gone(self):
        rebuilt = _Frame(TOOL_BODY)
        driver = _driver([_Frame("chỉ còn trang trắng")])
        driver._reload_current_page = AsyncMock()
        driver.verify_tool_frame = AsyncMock(return_value=rebuilt)
        driver.open_tool = AsyncMock()

        frame = asyncio.run(driver._reacquire_tool_frame(
            actual_name="Flow", project_id="p1",
            flow_url="https://labs.google/fx/vi/tools/flow",
            delay=0.0, nav_timeout=5.0))

        self.assertIs(frame, rebuilt)
        driver._reload_current_page.assert_awaited()
        driver.open_tool.assert_not_awaited()

    def test_probe_gives_up_immediately_when_the_tab_is_closed(self):
        driver = _driver([_Frame(TOOL_BODY)])
        driver.page.is_closed = lambda: True

        self.assertIsNone(asyncio.run(driver._probe_tool_frame(tries=1)))


if __name__ == "__main__":
    unittest.main()
