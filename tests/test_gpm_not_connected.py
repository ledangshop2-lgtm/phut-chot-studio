"""GPMLogin chưa đăng nhập thì DỪNG, đừng thử lại vô hạn.

Khi GPMLogin chạy mà chưa nối được cơ sở dữ liệu của nó, API vẫn trả lời nhưng
mọi lệnh mở profile đều bị chặn với "Local database not connected. Call
ConnectAsync() first". Đóng/mở profile không gỡ được gì — chỉ người dùng đăng
nhập lại mới xong. Trước đây mỗi profile tự thử lại mãi, log chạy hàng nghìn
dòng giống hệt nhau trong khi không có gì nhúc nhích.
"""
from __future__ import annotations

import threading
import unittest
from types import SimpleNamespace

import httpx

from app.core.config import GpmConfig
from app.engine.executor import WorkflowExecutor
from app.gpm.client import GPMClient, GpmError, GpmNotConnected

MESSAGE = "Local database not connected. Call ConnectAsync() first"


def client_answering(response: httpx.Response) -> GPMClient:
    gpm = GPMClient(GpmConfig(retries=1, retry_backoff=0.0))
    gpm._client = httpx.Client(
        base_url="http://gpm.test/",
        transport=httpx.MockTransport(lambda request: response))
    return gpm


class ClientTests(unittest.TestCase):
    def test_a_success_false_body_becomes_its_own_error(self):
        gpm = client_answering(
            httpx.Response(200, json={"success": False, "message": MESSAGE}))

        with self.assertRaises(GpmNotConnected) as caught:
            gpm.start("profile-1")

        self.assertIn("Local database not connected", str(caught.exception))

    def test_the_same_message_behind_an_http_error_is_recognised(self):
        """Vài bản GPM trả 500 kèm câu đó trong thân phản hồi."""
        gpm = client_answering(httpx.Response(500, text=MESSAGE))

        with self.assertRaises(GpmNotConnected):
            gpm.start("profile-1")

    def test_an_ordinary_failure_is_still_an_ordinary_error(self):
        gpm = client_answering(
            httpx.Response(200, json={"success": False, "message": "ProfileInUse"}))

        with self.assertRaises(GpmError) as caught:
            gpm.start("profile-1")

        self.assertNotIsInstance(caught.exception, GpmNotConnected)

    def test_it_is_a_gpm_error_so_old_handlers_still_catch_it(self):
        gpm = client_answering(
            httpx.Response(200, json={"success": False, "message": MESSAGE}))

        with self.assertRaises(GpmError):
            gpm.start("profile-1")


class ExecutorMessageTests(unittest.TestCase):
    def test_the_message_says_what_the_user_has_to_do(self):
        error = WorkflowExecutor._gpm_not_connected_error(
            GpmNotConnected(MESSAGE))

        text = str(error)
        self.assertIn("GPMLogin", text)
        self.assertIn("đăng nhập", text)
        self.assertIn("Local database not connected", text)


class ProfileOpenTests(unittest.IsolatedAsyncioTestCase):
    """Vòng mở profile phải bỏ cuộc ngay, không đóng/mở lại lần nào."""

    def setUp(self) -> None:
        self.released: list[str] = []
        self.recycles: list[str] = []
        self.executor = SimpleNamespace(
            pm=SimpleNamespace(release=self.released.append),
            cfg=SimpleNamespace(flow=SimpleNamespace(cdp_recycle_failures=6)),
            _cancel=threading.Event(),
            _acquire_profile_waiting=self.acquire,
            _gpm_start=self.fail_to_start,
            _recycle_gpm_profile=self.recycle,
            _gpm_not_connected_error=WorkflowExecutor._gpm_not_connected_error,
        )

    async def acquire(self, profile) -> bool:
        return True

    async def fail_to_start(self, profile_id, **kwargs):
        raise GpmNotConnected(MESSAGE)

    async def recycle(self, profile, *, reason, prefix="Profile"):
        self.recycles.append(reason)

    async def test_opening_a_profile_gives_up_at_once(self):
        profile = SimpleNamespace(id="p1", name="Flow 001")

        with self.assertRaises(RuntimeError) as caught:
            await WorkflowExecutor._open_graph_profile(
                self.executor, profile, {})

        self.assertIn("GPMLogin", str(caught.exception))
        self.assertEqual(self.recycles, [])      # không đóng/mở lại lần nào
        self.assertEqual(self.released, ["p1"])  # khoá profile được nhả ra


if __name__ == "__main__":
    unittest.main()
