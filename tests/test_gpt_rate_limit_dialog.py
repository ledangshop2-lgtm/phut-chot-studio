import asyncio
from unittest.mock import AsyncMock, MagicMock
import pytest

from app.automation.platforms.gpt import GptDriver, RATE_LIMIT_BUTTON_SELECTOR
from app.automation.element_store import ElementStore


class FakeLocator:
    def __init__(self, count_val=0, is_visible_val=False):
        self._count = count_val
        self._is_visible = is_visible_val
        self.clicked = 0
        self.evaluated = 0

    async def count(self):
        return self._count

    async def is_visible(self):
        return self._is_visible

    @property
    def first(self):
        return self

    async def click(self, timeout=None):
        self.clicked += 1

    async def evaluate(self, script):
        self.evaluated += 1


class FakePageWithLocator:
    def __init__(self, has_dialog: bool = False):
        self.has_dialog = has_dialog
        self.button_locator = FakeLocator(
            count_val=1 if has_dialog else 0,
            is_visible_val=has_dialog
        )
        self.url = "https://chatgpt.com/"
        self.visited = []

    def locator(self, selector):
        if 'Đã hiểu' in selector or 'Quá nhiều yêu cầu' in selector:
            return self.button_locator
        return FakeLocator(0, False)

    async def goto(self, url, **kwargs):
        self.visited.append(url)
        self.url = url

    async def wait_for_timeout(self, ms):
        pass


def test_dismiss_rate_limit_dialog_when_present():
    page = FakePageWithLocator(has_dialog=True)
    driver = GptDriver(page, ElementStore())

    result = asyncio.run(driver.dismiss_rate_limit_dialog())

    assert result is True
    assert page.button_locator.clicked == 1


def test_dismiss_rate_limit_dialog_when_absent():
    page = FakePageWithLocator(has_dialog=False)
    driver = GptDriver(page, ElementStore())

    result = asyncio.run(driver.dismiss_rate_limit_dialog())

    assert result is False
    assert page.button_locator.clicked == 0


def test_open_calls_dismiss_rate_limit_dialog():
    page = FakePageWithLocator(has_dialog=True)
    driver = GptDriver(page, ElementStore())

    asyncio.run(driver.open("https://chatgpt.com/"))

    assert page.button_locator.clicked == 1


def test_send_prompt_auto_dismisses_dialog():
    page = FakePageWithLocator(has_dialog=True)
    driver = GptDriver(page, ElementStore())

    # Mock resolve & fill_editor & try_resolve
    mock_box = MagicMock()
    mock_send = MagicMock()
    mock_send.click = AsyncMock()

    driver.resolve = AsyncMock(return_value=mock_box)
    driver.fill_editor = AsyncMock()
    driver.try_resolve = AsyncMock(return_value=mock_send)

    asyncio.run(driver.send_prompt("Xin chào GPT"))

    assert page.button_locator.clicked >= 1
    driver.fill_editor.assert_awaited_once_with(mock_box, "Xin chào GPT")
    mock_send.click.assert_awaited_once()


def test_download_bytes_dismisses_dialog():
    page = FakePageWithLocator(has_dialog=True)
    driver = GptDriver(page, ElementStore())

    fake_btn = MagicMock()
    fake_btn.evaluate = AsyncMock()

    fake_download = MagicMock()
    fake_download.path = AsyncMock(return_value="")

    class DownloadContextManager:
        async def __aenter__(self):
            class Holder:
                value = AsyncMock(return_value=fake_download)()
            return Holder()
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    page.expect_download = MagicMock(return_value=DownloadContextManager())

    asyncio.run(driver._download_bytes(fake_btn))

    assert page.button_locator.clicked >= 1
