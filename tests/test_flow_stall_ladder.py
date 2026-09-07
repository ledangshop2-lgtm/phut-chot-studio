"""Kẹt thì đổi IP trước; reload trang đang chạy là bậc sau, và có trần.

Nghẽn Flow phần lớn là nghẽn đường ra, nên bậc đầu tiên phải là đổi IP mà KHÔNG
đụng vào trang: batch trong tool vẫn render tiếp, và nếu IP mới làm nó chảy lại
thì không mất clip nào. Trước đây driver đổi IP xong reload luôn, tức là lúc nào
cũng vứt phần đang render dù nguyên nhân chỉ là cái IP.

Bậc hai — reload + nạp lại phần thiếu — vẫn còn, nhưng có trần. Vòng lặp cũ ghi
thẳng trong docstring là "reload/rebuild Flow forever": không giới hạn lần, chỉ
thoát khi tải đủ file hoặc người dùng bấm dừng. Giờ chạm trần thì profile được
trả về cho executor đóng hẳn và mở lại.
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
        self.reloads = 0

    def on(self, event, handler):
        return None

    def is_closed(self):
        return False


class _Frame:
    def __init__(self, active: int = 2) -> None:
        self.active = active

    async def evaluate(self, _js):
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
        # Bậc reload nay mặc định TẮT (xem test_flow_fail_streak_rotate). Nhóm
        # test này nói về chính bậc đó nên phải bật tường minh.
        "stall_reload_page": True,
        "fail_streak_rotate": 0,
        # Bậc "nạp lại tại chỗ" có bộ test riêng (test_flow_hung_job); tắt ở đây
        # để nhóm này chỉ nói về cặp đổi-IP / reload.
        "stall_requeue_in_place": False,
        "max_stall_recoveries": 3,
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


class StallLadderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.events: list[str] = []
        self.rotations = 0
        self.reloads = 0

    def _build(self, *, deliver_after: str | None, rotate_ok: bool = True,
               frame_active: int = 2):
        """Driver giả lập với đồng hồ giả; ghi lại đúng thứ tự các bậc.

        ``deliver_after`` = "rotate" nghĩa là file bắt đầu về ngay sau khi đổi
        IP — tức bậc 1 đã cứu được, không được có lần reload nào.
        """
        clock = {"t": 0.0}

        async def fake_sleep(seconds):
            clock["t"] += float(seconds)

        page, frame = _Page(), _Frame(frame_active)
        driver = FlowBatchMediaDriver(page)
        driver._goto = AsyncMock()
        driver.open_tool = AsyncMock(return_value=frame)
        driver._configure_and_start_batch = AsyncMock()

        async def fake_rotation():
            self.rotations += 1
            self.events.append("rotate")
            if not rotate_ok:
                return None
            return SimpleNamespace(status=SimpleNamespace(value="CHANGED"),
                                   target_country="Colombia",
                                   should_skip_profile=False)

        driver._stall_recovery_cb = fake_rotation

        async def fake_recover(**_kwargs):
            self.reloads += 1
            self.events.append("reload")
            return frame

        driver._recover_missing_until_started = fake_recover

        async def fake_drain(_queue, saved, output, _name):
            done = {"rotate": "rotate" in self.events,
                    "reload": "reload" in self.events}.get(deliver_after or "", False)
            if not done or 1 in saved:
                return 0
            path = pathlib.Path(output) / "1.mp4"
            path.write_bytes(REAL_MEDIA)
            saved[1] = str(path)
            return 1

        driver.drain_downloads = fake_drain
        return driver, clock, fake_sleep

    async def _run(self, driver, clock, fake_sleep, **options):
        with tempfile.TemporaryDirectory() as td, \
             patch.object(flow_mod.time, "monotonic", side_effect=lambda: clock["t"]), \
             patch.object(flow_mod.asyncio, "sleep", side_effect=fake_sleep):
            return await driver.run(
                profile_id="p1", profile_name="Flow 001",
                prompts=[(1, "prompt one")], output_folder=td,
                options=_options(**options), character_images=None)

    async def test_ip_is_rotated_first_and_the_running_page_is_left_alone(self):
        """IP mới cứu được batch -> không có lần reload nào."""
        driver, clock, sleeper = self._build(deliver_after="rotate")

        saved = await self._run(driver, clock, sleeper)

        self.assertEqual(set(saved), {1})
        self.assertEqual(self.events, ["rotate"])       # KHÔNG reload
        self.assertEqual(self.reloads, 0)

    async def test_reload_only_happens_after_the_new_ip_is_given_a_full_window(self):
        """Đổi IP xong phải chờ trọn một hạn nữa rồi mới được reload."""
        driver, clock, sleeper = self._build(deliver_after="reload")

        saved = await self._run(driver, clock, sleeper)

        self.assertEqual(set(saved), {1})
        self.assertEqual(self.events[:2], ["rotate", "reload"])
        # 360s chờ ban đầu + 360s nữa cho IP mới trước khi động vào trang.
        self.assertGreaterEqual(clock["t"], 720.0)

    async def test_without_a_vpn_it_falls_straight_through_to_reload(self):
        """Không có đường đổi IP thì đừng đứng chờ vô ích, reload luôn."""
        driver, clock, sleeper = self._build(deliver_after="reload", rotate_ok=False)

        saved = await self._run(driver, clock, sleeper)

        self.assertEqual(set(saved), {1})
        self.assertEqual(self.events, ["rotate", "reload"])
        # Chỉ một hạn chờ, vì lần "đổi IP" bất thành không được cấp thêm giờ.
        self.assertLess(clock["t"], 500.0)

    async def test_rotation_is_disabled_by_the_flag(self):
        driver, clock, sleeper = self._build(deliver_after="reload")

        saved = await self._run(driver, clock, sleeper,
                                stall_rotate_before_reload=False)

        self.assertEqual(set(saved), {1})
        self.assertEqual(self.events, ["reload"])
        self.assertEqual(self.rotations, 0)

    async def test_endless_reloading_now_hits_a_ceiling(self):
        """Đây là câu trả lời cho 'cứ nạp đi nạp lại đến bao giờ'.

        Trần đếm MỌI lần can thiệp liên tiếp không cứu được — đổi IP cũng tính,
        vì nó cũng là một lần thử mà không ra file nào.
        """
        driver, clock, sleeper = self._build(deliver_after=None)   # không bao giờ có file

        with self.assertRaises(FlowSetupTimeout) as caught:
            await self._run(driver, clock, sleeper, max_stall_recoveries=3)

        self.assertIn("đóng hẳn profile", str(caught.exception))
        self.assertEqual(self.rotations + self.reloads, 3)   # đúng trần, không hơn
        # Thang bậc đan xen: đổi IP -> reload -> đổi IP (nước khác) -> dừng.
        self.assertEqual(self.events, ["rotate", "reload", "rotate"])

    async def test_ceiling_zero_keeps_the_old_unbounded_behaviour(self):
        """Đặt 0 là quay lại kiểu cũ, dùng khi cần loại trừ nguyên nhân."""
        driver, clock, sleeper = self._build(deliver_after=None)

        async def stop_after_many(**_kwargs):
            self.reloads += 1
            self.events.append("reload")
            if self.reloads >= 8:
                raise asyncio.CancelledError
            return _Frame(2)

        driver._recover_missing_until_started = stop_after_many

        with self.assertRaises(asyncio.CancelledError):
            await self._run(driver, clock, sleeper, max_stall_recoveries=0)

        self.assertEqual(self.reloads, 8)          # không có trần nào chặn lại

    async def test_a_download_wipes_the_ladder_so_the_next_stall_starts_over(self):
        """Có file về = khoẻ lại: lần kẹt sau lại bắt đầu từ bậc đổi IP."""
        driver, clock, sleeper = self._build(deliver_after="rotate")
        delivered = {"n": 0}

        async def drain_twice(_queue, saved, output, _name):
            # File #1 về sau lần đổi IP đầu; #2 chỉ về sau lần đổi IP thứ hai.
            need = 1 if delivered["n"] == 0 else 2
            if self.rotations < need or need in saved:
                return 0
            path = pathlib.Path(output) / f"{need}.mp4"
            path.write_bytes(REAL_MEDIA)
            saved[need] = str(path)
            delivered["n"] += 1
            return 1

        driver.drain_downloads = drain_twice

        with tempfile.TemporaryDirectory() as td, \
             patch.object(flow_mod.time, "monotonic", side_effect=lambda: clock["t"]), \
             patch.object(flow_mod.asyncio, "sleep", side_effect=sleeper):
            saved = await driver.run(
                profile_id="p1", profile_name="Flow 001",
                prompts=[(1, "một"), (2, "hai")], output_folder=td,
                options=_options(), character_images=None)

        self.assertEqual(set(saved), {1, 2})
        # Hai lần kẹt, hai lần đổi IP, không lần reload nào.
        self.assertEqual(self.events, ["rotate", "rotate"])
        self.assertEqual(self.reloads, 0)


if __name__ == "__main__":
    unittest.main()
