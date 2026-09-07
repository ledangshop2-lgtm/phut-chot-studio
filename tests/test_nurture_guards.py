"""Hai cửa kiểm trước mỗi phiên nuôi: IP đúng chưa, và còn đăng nhập không.

Cả hai đều chặn cùng một kiểu thất bại: phiên chạy trơn tru, log đẹp, bộ đếm
tăng đều — mà chẳng có tác dụng gì, hoặc tệ hơn là phá đúng thứ đang gây dựng.

* **Đăng xuất**: YouTube thay ô bình luận bằng lời mời đăng nhập, nên phần
  comment lặng lẽ bỏ lượt còn phần xem thì không dính vào tài khoản nào. Nửa
  tiếng, một suất profile và một mớ quota Groq đổ đi, mà bảng theo dõi vẫn báo
  "đã xem 12 video".
* **IP VPN**: Flow xoay IP lúc chờ render rồi để nguyên. Chính hàng đợi đăng
  YouTube đã biết phải tắt nó trước khi gửi video; vòng nuôi thì trước đây
  không. Một tài khoản gán nước A, nói tiếng nước A, mà mỗi phiên vào từ một
  nước khác thì việc nuôi đang tự phá.

Bám nhờ trình duyệt của mục khác là ca riêng: lúc đó IP nước ngoài có thể là cố
ý (Flow đang gỡ nghẽn), nên chỉ được ĐỌC trạng thái rồi nhường, tuyệt đối không
tắt VPN của người ta.
"""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace

from app.automation.urban_vpn import VpnChangeResult, VpnResult
from app.nurture import runner as runner_module

from test_nurture_pool import (  # cùng bộ đồ giả, khỏi dựng lại
    CLOCK, FakeDriver, _build, _channels, _fake_sleep,
)

_REAL_SLEEP = asyncio.sleep

CHANNEL = "c1"


def _row(db) -> dict:
    return db.channels[CHANNEL]


def _kinds(db) -> list[str]:
    return [kind for _channel_id, kind, _fields in db.logs]


def _watched(db) -> int:
    return int((db.counters.get(CHANNEL) or {}).get("videos") or 0)


class _VpnSpy:
    """Thay hai hàm Urban VPN thật, đếm xem ai được gọi."""

    def __init__(self, *, off_result=VpnResult.SUCCESS, ui_state=("Not connected", "")):
        self.off_result = off_result
        self.ui_state = ui_state
        self.off_calls = 0
        self.read_calls = 0

    async def turn_off(self, ctx, name=""):
        self.off_calls += 1
        return VpnChangeResult(status=self.off_result)

    async def read_state(self, ctx):
        self.read_calls += 1
        return self.ui_state


class NurtureGuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        CLOCK["t"] = 0.0
        self._saved = (runner_module.time, asyncio.sleep,
                       runner_module.NurtureDriver, runner_module.Human,
                       runner_module.turn_off_urban_vpn,
                       runner_module.get_urban_vpn_ui_state)
        runner_module.time = SimpleNamespace(monotonic=lambda: CLOCK["t"])
        asyncio.sleep = _fake_sleep
        runner_module.NurtureDriver = FakeDriver
        runner_module.Human = lambda page, step_delay=None: None
        FakeDriver.signed_in_state = True
        self.vpn = _VpnSpy()
        runner_module.turn_off_urban_vpn = self.vpn.turn_off
        runner_module.get_urban_vpn_ui_state = self.vpn.read_state

    def tearDown(self) -> None:
        (runner_module.time, asyncio.sleep, runner_module.NurtureDriver,
         runner_module.Human, runner_module.turn_off_urban_vpn,
         runner_module.get_urban_vpn_ui_state) = self._saved
        FakeDriver.signed_in_state = True

    # -- đăng nhập ---------------------------------------------------------
    async def test_a_signed_out_profile_ends_the_session_at_once(self):
        FakeDriver.signed_in_state = False
        runner, db, _gpm, _cfg = _build(_channels(1))

        result = await runner.run_session(_row(db))

        self.assertTrue(result.get("signed_out"))
        self.assertEqual(_watched(db), 0)

    async def test_a_signed_out_channel_is_switched_off_not_retried_forever(self):
        FakeDriver.signed_in_state = False
        runner, db, _gpm, _cfg = _build(_channels(1))

        await runner.run_session(_row(db))

        self.assertEqual(_row(db)["enabled"], 0)
        self.assertIn("chưa đăng nhập", _row(db)["last_error"])
        self.assertTrue("signed_out" in _kinds(db))

    async def test_switching_the_channel_off_can_be_disabled(self):
        FakeDriver.signed_in_state = False
        runner, db, _gpm, cfg = _build(_channels(1))
        cfg.nurture.disable_when_signed_out = False

        await runner.run_session(_row(db))

        self.assertNotEqual(_row(db).get("enabled"), 0)
        self.assertIn("chưa đăng nhập", _row(db)["last_error"])

    async def test_an_unreadable_masthead_does_not_kill_a_healthy_channel(self):
        """YouTube đổi giao diện thì mất một cảnh báo, không mất cả đàn kênh."""
        FakeDriver.signed_in_state = None
        runner, db, _gpm, _cfg = _build(_channels(1))

        result = await runner.run_session(_row(db))

        self.assertNotIn("signed_out", result)
        self.assertNotEqual(_row(db).get("enabled"), 0)

    async def test_the_check_can_be_turned_off(self):
        FakeDriver.signed_in_state = False
        runner, db, _gpm, cfg = _build(_channels(1))
        cfg.nurture.require_login = False

        result = await runner.run_session(_row(db))

        self.assertNotIn("signed_out", result)

    # -- IP / VPN ----------------------------------------------------------
    async def test_the_vpn_is_switched_off_before_the_session_starts(self):
        runner, db, _gpm, _cfg = _build(_channels(1))

        result = await runner.run_session(_row(db))

        self.assertEqual(self.vpn.off_calls, 1)
        self.assertNotIn("skipped", result)

    async def test_a_vpn_that_will_not_switch_off_cancels_the_session(self):
        self.vpn.off_result = VpnResult.FAILED_DISCONNECT_TIMEOUT
        runner, db, _gpm, _cfg = _build(_channels(1))

        result = await runner.run_session(_row(db))

        self.assertIn("skipped", result)
        self.assertEqual(_watched(db), 0)
        self.assertTrue("vpn_skip" in _kinds(db))

    async def test_a_cancelled_session_comes_back_soon_and_stays_enabled(self):
        """Bỏ phiên vì IP không phải là kênh hỏng — chỉ là chưa tới lúc."""
        self.vpn.off_result = VpnResult.FAILED_DISCONNECT_TIMEOUT
        runner, db, _gpm, _cfg = _build(_channels(1))

        await runner.run_session(_row(db))

        self.assertNotEqual(_row(db).get("enabled"), 0)
        wait_minutes = (_row(db)["next_run_at"] - _row(db)["last_run_at"]) / 60
        self.assertAlmostEqual(wait_minutes, runner_module.VPN_DEFER_MINUTES, delta=1)

    async def test_no_vpn_extension_is_not_a_problem(self):
        self.vpn.off_result = VpnResult.SKIPPED_NO_VPN
        runner, db, _gpm, _cfg = _build(_channels(1))

        result = await runner.run_session(_row(db))

        self.assertNotIn("skipped", result)

    async def test_the_vpn_step_can_be_turned_off(self):
        runner, db, _gpm, cfg = _build(_channels(1))
        cfg.nurture.vpn_off = False

        await runner.run_session(_row(db))

        self.assertEqual(self.vpn.off_calls, 0)
        self.assertEqual(self.vpn.read_calls, 0)

    # -- bám nhờ trình duyệt của mục khác ----------------------------------
    async def _piggyback_runner(self):
        runner, db, gpm, cfg = _build(_channels(1))
        cfg.nurture.piggyback_when_busy = True
        # Profile đã bị mục khác giữ -> vòng nuôi chỉ được mở thêm tab.
        runner.pm.acquire = lambda _pid: False
        runner.open_profiles.remember(_row(db)["profile_id"], "http://127.0.0.1:9222")
        return runner, db

    async def test_a_busy_profile_on_a_vpn_ip_is_left_alone(self):
        self.vpn.ui_state = ("Connected", "Germany")
        runner, db = await self._piggyback_runner()

        result = await runner.run_session(_row(db))

        self.assertIn("skipped", result)
        self.assertIn("Germany", _row(db)["last_error"])
        # Điểm mấu chốt: KHÔNG được tắt VPN của mục đang chạy dở.
        self.assertEqual(self.vpn.off_calls, 0)
        self.assertEqual(self.vpn.read_calls, 1)

    async def test_a_busy_profile_on_its_real_ip_is_fine_to_nurture(self):
        self.vpn.ui_state = ("Not connected", "")
        runner, db = await self._piggyback_runner()

        result = await runner.run_session(_row(db))

        self.assertNotIn("skipped", result)
        self.assertEqual(self.vpn.off_calls, 0)


if __name__ == "__main__":
    unittest.main()
