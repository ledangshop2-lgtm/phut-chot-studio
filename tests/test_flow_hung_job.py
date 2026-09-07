"""Job treo: tool khai "đang chạy" nhưng mãi không xong, cũng không báo lỗi.

Đây là ca mà hai tín hiệu kia đều mù:

* luật "7 job hỏng liên tiếp" không bắt được, vì Failed không hề nhúc nhích;
* ``Active > 0`` lại còn khiến hạn chờ được NỚI lên gấp 3, nên nếu chỉ dựa vào
  đó thì profile ngồi im còn lâu hơn bình thường.

Thứ duy nhất nói lên sự thật là: không có file nào tải về. Nên hạn chờ vẫn tính
từ lần download cuối, và khi hết hạn thì đi thang bậc — trong đó bậc dành riêng
cho ca treo là "nạp lại danh sách vào tool đang mở": danh sách mới thay hàng đợi
cũ nên job treo bị bỏ và chạy lại, mà KHÔNG reload trang, KHÔNG mở lại profile.

Mọi đường đều phải có đáy: hết ngân sách can thiệp thì ném FlowSetupTimeout để
executor đóng hẳn profile và mở lại. Không nhánh nào được phép treo vĩnh viễn.
"""
from __future__ import annotations

import asyncio
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.automation.platforms import flow as flow_mod
from app.automation.platforms.flow import FlowBatchMediaDriver, FlowSetupTimeout

REAL_MEDIA = b"video" * 30_000


class _Page:
    def __init__(self) -> None:
        self.url = "https://labs.google/fx/vi/tools/flow/project/p1"

    def on(self, event, handler):
        return None

    def is_closed(self):
        return False


class _StuckFrame:
    """Tool đứng im ở 'Active: 1' mãi mãi — không Finished, không Failed."""

    def __init__(self, active: int = 1) -> None:
        self.active = active
        self.reads = 0

    async def evaluate(self, _js):
        self.reads += 1
        return {"active": self.active, "finished": 0, "failed": 0}


def _options(**overrides) -> dict:
    options = {
        "model": "Veo 3.1 - Lite",
        "concurrency": 5,
        "delay_seconds": 5,
        "page_delay_seconds": 0,
        "random_step_delay_min_seconds": 0,
        "random_step_delay_max_seconds": 0,
        "check_interval_seconds": 5,
        "download_grace_seconds": 0,
        "stall_timeout_seconds": 120,
        "stall_busy_multiplier": 3.0,
        "stall_rotate_before_reload": True,
        "stall_requeue_in_place": True,
        "stall_reload_page": False,
        "fail_streak_rotate": 7,
        "max_stall_recoveries": 3,
        "stall_vpn_timeout_seconds": 180,
        "setup_timeout_seconds": 300,
        "navigation_timeout_seconds": 60,
        "create_new_project": False,
        "reuse_tool_id": True,
        "flow_url": "https://labs.google/fx/vi/tools/flow",
        "min_media_kb": 100,
        "media_sweep_seconds": 0,
    }
    options.update(overrides)
    return options


class HungJobTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.events: list[str] = []

    def _driver(self, *, frame=None, deliver_after: str | None = None,
                rotate_ok: bool = True, requeue_fails: bool = False):
        clock = {"t": 0.0}

        async def fake_sleep(seconds):
            clock["t"] += float(seconds)

        frame = frame or _StuckFrame()
        driver = FlowBatchMediaDriver(_Page())
        driver._goto = AsyncMock()
        driver.open_tool = AsyncMock(return_value=frame)
        self.first_configure_done = False

        async def fake_configure(*_args, **_kwargs):
            # Lần gọi đầu là lúc nạp batch ban đầu, không phải một bậc phục hồi.
            if not self.first_configure_done:
                self.first_configure_done = True
                return None
            if requeue_fails:
                raise RuntimeError("Không tìm thấy ô nhập prompt")
            self.events.append("requeue")

        driver._configure_and_start_batch = fake_configure

        async def fake_rotation():
            self.events.append("rotate")
            if not rotate_ok:
                return None
            return SimpleNamespace(status=SimpleNamespace(value="CHANGED"),
                                   target_country="Colombia",
                                   should_skip_profile=False)

        driver._stall_recovery_cb = fake_rotation

        async def fake_reload(**_kwargs):
            self.events.append("reload")
            return frame

        driver._recover_missing_until_started = fake_reload

        async def fake_drain(_queue, saved, output, _name):
            if deliver_after is None or deliver_after not in self.events:
                return 0
            if 1 in saved:
                return 0
            path = pathlib.Path(output) / "1.mp4"
            path.write_bytes(REAL_MEDIA)
            saved[1] = str(path)
            return 1

        driver.drain_downloads = fake_drain
        return driver, clock, fake_sleep

    async def _run(self, driver, clock, sleeper, **options):
        with tempfile.TemporaryDirectory() as td, \
             patch.object(flow_mod.time, "monotonic", side_effect=lambda: clock["t"]), \
             patch.object(flow_mod.asyncio, "sleep", side_effect=sleeper):
            return await driver.run(
                profile_id="p1", profile_name="Flow 001",
                prompts=[(1, "prompt một")], output_folder=td,
                options=_options(**options), character_images=None)

    async def test_a_job_stuck_in_active_is_requeued_into_the_open_tool(self):
        """Đổi IP không gỡ được job treo -> nạp lại danh sách, không reload."""
        driver, clock, sleeper = self._driver(deliver_after="requeue")

        saved = await self._run(driver, clock, sleeper)

        self.assertEqual(set(saved), {1})
        self.assertEqual(self.events, ["rotate", "requeue"])
        self.assertNotIn("reload", self.events)

    async def test_active_forever_does_not_hang_the_profile_for_good(self):
        """Không bậc nào cứu được thì trả profile về, chứ không đứng mãi."""
        driver, clock, sleeper = self._driver(deliver_after=None)

        with self.assertRaises(FlowSetupTimeout) as caught:
            await self._run(driver, clock, sleeper)

        self.assertIn("đóng hẳn profile", str(caught.exception))
        # Đúng trần 3 lần can thiệp, xen kẽ hai bậc, và không reload lần nào.
        self.assertEqual(self.events, ["rotate", "requeue", "rotate"])
        # Bị chặn trong khoảng thời gian hữu hạn, không phải vô hạn.
        self.assertLess(clock["t"], 3600.0)

    async def test_a_hung_vpn_extension_cannot_freeze_the_driver(self):
        """Extension Urban VPN đơ thì bậc đổi IP bỏ cuộc, không kéo cả driver theo.

        Đây là một đường treo rất dễ bỏ sót: chính hàm phục hồi lại treo, và
        vòng lặp chính đứng chờ mãi trong khi profile vẫn hiện "đang chạy".
        """
        driver = FlowBatchMediaDriver(_Page())
        started = asyncio.Event()

        async def never_returns():
            started.set()
            await asyncio.Event().wait()     # không bao giờ xong

        driver._stall_recovery_cb = never_returns

        ok = await driver.rotate_ip_only("Flow 001", timeout_s=1.0)

        self.assertFalse(ok)                 # bỏ qua bậc này, đi tiếp
        self.assertTrue(started.is_set())    # đã thật sự gọi vào VPN

    async def test_a_failed_requeue_falls_through_to_the_next_step(self):
        """Nạp lại tại chỗ hỏng thì đi tiếp, không kẹt lại ở bậc đó."""
        driver, clock, sleeper = self._driver(
            deliver_after="reload", requeue_fails=True)

        saved = await self._run(driver, clock, sleeper, stall_reload_page=True)

        self.assertEqual(set(saved), {1})
        self.assertEqual(self.events, ["rotate", "reload"])

    async def test_requeue_can_be_switched_off(self):
        """Tắt bậc nạp lại thì thang bậc chỉ còn đổi IP."""
        driver, clock, sleeper = self._driver(deliver_after=None)

        with self.assertRaises(FlowSetupTimeout):
            await self._run(driver, clock, sleeper,
                            stall_requeue_in_place=False)

        self.assertEqual(self.events, ["rotate", "rotate", "rotate"])

    async def test_every_recovery_path_disabled_still_gives_the_profile_back(self):
        """Tắt sạch mọi bậc: vẫn phải thoát, không được treo vòng lặp."""
        driver, clock, sleeper = self._driver(deliver_after=None)

        with self.assertRaises(FlowSetupTimeout) as caught:
            await self._run(driver, clock, sleeper,
                            stall_rotate_before_reload=False,
                            stall_requeue_in_place=False,
                            stall_reload_page=False)

        self.assertEqual(self.events, [])
        self.assertIn("mọi bậc tự chữa đều bị tắt", str(caught.exception))

    async def test_a_download_between_stalls_restores_the_full_budget(self):
        """Job treo được gỡ, file về -> ngân sách can thiệp cấp lại từ đầu."""
        driver, clock, sleeper = self._driver(deliver_after="requeue")

        saved = await self._run(driver, clock, sleeper, max_stall_recoveries=2)

        # Trần 2, đã dùng 2 (rotate + requeue) rồi file về; nếu ngân sách không
        # được cấp lại thì lần kẹt sau sẽ ném lỗi ngay thay vì chạy tiếp.
        self.assertEqual(set(saved), {1})
        self.assertEqual(self.events, ["rotate", "requeue"])


if __name__ == "__main__":
    unittest.main()
