"""Tắt VPN trước khi đăng — và chỉ tắt khi nó đang bật.

Bấm nút play-button lúc VPN đang tắt chính là BẬT nó lên, nên "đang tắt sẵn"
phải là một đường đi không đụng vào nút nào cả.
"""
import unittest
from unittest.mock import AsyncMock, patch

from app.automation.urban_vpn import (
    DISCONNECT_OK_RESULTS,
    SEL_CONSENT_LAYOUT,
    SEL_PLAY_BUTTON_LOADING,
    SEL_STATUS_TEXT,
    VPN_STILL_ON,
    VpnResult,
    turn_off_urban_vpn,
)


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    async def count(self):
        if self.selector == SEL_PLAY_BUTTON_LOADING:
            return 1 if self.page.status in ("Connecting", "Disconnecting") else 0
        if self.selector == SEL_CONSENT_LAYOUT:
            return 1 if self.page.consent else 0
        return 1

    async def click(self, timeout=0):
        self.page.button_clicks += 1
        if self.page.obstinate:
            return
        self.page.status = "Not connected"


class FakePopup:
    def __init__(self, *, status="Connected", consent=False, obstinate=False):
        self.status = status
        self.consent = consent
        self.obstinate = obstinate
        self.button_clicks = 0
        self.closed = False

    def is_closed(self):
        return self.closed

    async def close(self):
        self.closed = True

    async def set_viewport_size(self, size):
        return None

    async def goto(self, url, wait_until=None, timeout=0):
        return None

    async def wait_for_selector(self, selector, timeout=0):
        if self.consent:
            raise TimeoutError(selector)

    async def text_content(self, selector):
        return self.status if selector == SEL_STATUS_TEXT else "Germany"

    def locator(self, selector):
        return FakeLocator(self, selector)


class FakeContext:
    def __init__(self, popup):
        self.popup = popup

    async def new_page(self):
        return self.popup


class TurnOffUrbanVpnTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, popup, installed=True):
        with patch("app.automation.urban_vpn.has_urban_vpn",
                   new=AsyncMock(return_value=installed)):
            return await turn_off_urban_vpn(FakeContext(popup), "Flow 002",
                                            timeout_seconds=3.0)

    async def test_connected_vpn_gets_switched_off(self):
        popup = FakePopup(status="Connected")
        result = await self._run(popup)
        self.assertEqual(result.status, VpnResult.SUCCESS)
        self.assertEqual(popup.button_clicks, 1)
        self.assertIn(result.status, DISCONNECT_OK_RESULTS)
        self.assertTrue(popup.closed)

    async def test_an_already_off_vpn_is_never_touched(self):
        popup = FakePopup(status="Not connected")
        result = await self._run(popup)
        self.assertEqual(result.status, VpnResult.SUCCESS_ALREADY_DISCONNECTED)
        self.assertEqual(popup.button_clicks, 0)

    async def test_consent_screen_counts_as_never_turned_on(self):
        """Popup còn đứng ở màn hình xin đồng ý = profile chưa từng bật VPN."""
        popup = FakePopup(consent=True)
        result = await self._run(popup)
        self.assertEqual(result.status, VpnResult.SUCCESS_ALREADY_DISCONNECTED)
        self.assertEqual(popup.button_clicks, 0)

    async def test_missing_extension_is_not_a_failure(self):
        result = await self._run(FakePopup(), installed=False)
        self.assertEqual(result.status, VpnResult.SKIPPED_NO_VPN)
        self.assertIn(result.status, DISCONNECT_OK_RESULTS)

    async def test_a_vpn_that_refuses_to_switch_off_blocks_the_upload(self):
        popup = FakePopup(status="Connected", obstinate=True)
        result = await self._run(popup)
        self.assertEqual(result.status, VpnResult.FAILED_DISCONNECT_TIMEOUT)
        self.assertIn(result.status, VPN_STILL_ON)
        self.assertNotIn(result.status, DISCONNECT_OK_RESULTS)
        self.assertEqual(popup.button_clicks, 3)      # thử lại 3 lần rồi mới bỏ


if __name__ == "__main__":
    unittest.main()
