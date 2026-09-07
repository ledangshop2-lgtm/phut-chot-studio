"""7 job lỗi liên tiếp thì đổi IP bằng Urban VPN — và KHÔNG reload trang Flow.

Bộ đếm Failed của Batch Media Master là tín hiệu nhanh nhất cho "Flow đang từ
chối cái IP này": nó nhảy hàng loạt ngay lập tức, trong khi đồng hồ "bao lâu
không có media mới" còn phải đợi hết vài phút mới dám kết luận.

Luật: cứ đủ N job hỏng nối nhau thì đổi IP tại chỗ. Một job chạy xong xen vào
là chuỗi đứt, đếm lại từ 0 — nên phải là N job hỏng LIÊN TIẾP thật, không phải
N job hỏng cộng dồn cả mẻ. Đổi IP xong đếm lại từ đầu, nên muốn đổi lần nữa thì
phải có thêm N job hỏng MỚI.

Trang Flow không bao giờ bị reload trong toàn bộ quá trình này: batch đang
render vẫn chạy tiếp, và IP mới thường làm nó chảy lại mà không mất clip nào.
"""
from __future__ import annotations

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


class _CounterFrame:
    """Phát lại đúng dãy Active/Finished/Failed mà tool sẽ hiển thị."""

    def __init__(self, steps: list[dict]) -> None:
        self.steps = steps
        self.reads = 0

    async def evaluate(self, _js):
        step = self.steps[min(self.reads, len(self.steps) - 1)]
        self.reads += 1
        return step


def _counters(*, active=1, finished=0, failed=0) -> dict:
    return {"active": active, "finished": finished, "failed": failed}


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
        "fail_streak_rotate": 7,
        "stall_reload_page": False,
        "max_stall_recoveries": 0,          # không giới hạn, trừ khi test đặt lại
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


class FailStreakRotateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.events: list[str] = []

    async def _run(self, steps: list[dict], *, deliver_after_rotations: int | None = 1,
                   prompts=((1, "một"),), **options):
        """Chạy driver với đồng hồ giả; trả về (saved, số lần đổi IP)."""
        clock = {"t": 0.0}

        async def fake_sleep(seconds):
            clock["t"] += float(seconds)

        frame = _CounterFrame(steps)
        driver = FlowBatchMediaDriver(_Page())
        driver._goto = AsyncMock()
        driver.open_tool = AsyncMock(return_value=frame)
        driver._configure_and_start_batch = AsyncMock()

        async def fake_rotation():
            self.events.append("rotate")
            return SimpleNamespace(status=SimpleNamespace(value="CHANGED"),
                                   target_country="Colombia",
                                   should_skip_profile=False)

        driver._stall_recovery_cb = fake_rotation

        async def fake_reload(**_kwargs):
            self.events.append("reload")
            return frame

        driver._recover_missing_until_started = fake_reload

        async def fake_drain(_queue, saved, output, _name):
            if deliver_after_rotations is None:
                return 0                      # không bao giờ có file về
            rotations = self.events.count("rotate")
            for number, _text in prompts:
                if number in saved:
                    continue
                # Số nào cần bao nhiêu lần xoay IP mới chịu về: dict cho phép
                # dựng đúng cảnh "file #1 về sau lần xoay 1, #2 sau lần xoay 2".
                needed = (deliver_after_rotations[number]
                          if isinstance(deliver_after_rotations, dict)
                          else deliver_after_rotations)
                if rotations < needed:
                    return 0
                path = pathlib.Path(output) / f"{number}.mp4"
                path.write_bytes(REAL_MEDIA)
                saved[number] = str(path)
                return 1
            return 0

        driver.drain_downloads = fake_drain

        with tempfile.TemporaryDirectory() as td, \
             patch.object(flow_mod.time, "monotonic", side_effect=lambda: clock["t"]), \
             patch.object(flow_mod.asyncio, "sleep", side_effect=fake_sleep):
            saved = await driver.run(
                profile_id="p1", profile_name="Flow 001",
                prompts=list(prompts), output_folder=td,
                options=_options(**options), character_images=None)
        return saved, clock["t"]

    async def test_seven_consecutive_failures_rotate_the_ip(self):
        """Failed bò từ 0 lên 7 -> đổi IP, không đợi hết đồng hồ im lặng."""
        steps = [_counters(failed=n) for n in range(0, 8)]

        saved, elapsed = await self._run(steps)

        self.assertEqual(set(saved), {1})
        self.assertEqual(self.events, ["rotate"])       # KHÔNG có "reload"
        # Nổ ở lượt kiểm tra thứ 8 (~40s), sớm hơn hẳn mốc im lặng 360s.
        self.assertLess(elapsed, 120.0)

    async def test_six_failures_are_not_enough(self):
        """Dừng ở 6 thì chưa đụng gì tới IP; đồng hồ im lặng mới là thứ xử lý."""
        steps = [_counters(failed=min(n, 6)) for n in range(0, 12)]

        _saved, elapsed = await self._run(steps)

        # Có đổi IP, nhưng vì hết hạn im lặng chứ không phải vì chuỗi lỗi.
        self.assertEqual(self.events, ["rotate"])
        self.assertGreaterEqual(elapsed, 360.0)

    async def test_a_success_in_between_breaks_the_streak(self):
        """4 hỏng, 1 xong, 4 hỏng = 8 job hỏng nhưng KHÔNG phải 7 cái liên tiếp."""
        steps = [
            _counters(failed=1), _counters(failed=2),
            _counters(failed=3), _counters(failed=4),
            _counters(failed=4, finished=1),        # chuỗi đứt ở đây
            _counters(failed=5, finished=1), _counters(failed=6, finished=1),
            _counters(failed=7, finished=1), _counters(failed=8, finished=1),
        ]

        _saved, elapsed = await self._run(steps)

        self.assertEqual(self.events, ["rotate"])
        self.assertGreaterEqual(elapsed, 360.0)     # do im lặng, không do chuỗi

    async def test_a_second_streak_after_the_rotation_rotates_again(self):
        """Đổi IP xong, chạy tiếp, lại đủ 7 lỗi mới -> đổi lần nữa.

        Đúng chu kỳ người dùng mô tả: 7 lỗi -> xoay -> nạp tiếp -> 7 lỗi -> xoay.
        """
        steps = ([_counters(failed=n) for n in range(0, 8)]        # chuỗi 1
                 + [_counters(failed=7 + n) for n in range(1, 8)]  # chuỗi 2
                 + [_counters(failed=14)] * 6)

        saved, _elapsed = await self._run(
            steps, deliver_after_rotations=2, prompts=((1, "một"),))

        self.assertEqual(set(saved), {1})
        self.assertEqual(self.events, ["rotate", "rotate"])
        self.assertNotIn("reload", self.events)

    async def test_the_streak_restarts_from_zero_after_each_rotation(self):
        """Sau khi xoay, phải có 7 lỗi MỚI mới xoay tiếp — không xoay dồn dập."""
        # Chuỗi 1 đủ 7. Sau đó chỉ thêm 3 lỗi nữa: không được xoay lần hai vì
        # chuỗi lỗi mới chưa đủ, dù tổng Failed đã là 10.
        steps = ([_counters(failed=n) for n in range(0, 8)]
                 + [_counters(failed=8), _counters(failed=9), _counters(failed=10)]
                 + [_counters(failed=10)] * 4)

        _saved, _elapsed = await self._run(steps, deliver_after_rotations=1)

        self.assertEqual(self.events, ["rotate"])

    async def test_the_page_is_never_reloaded_even_when_rotating_repeatedly(self):
        """Không bao giờ reload: hết đường đổi IP thì trả profile về executor."""
        steps = [_counters(failed=n) for n in range(0, 60)]

        with self.assertRaises(FlowSetupTimeout) as caught:
            await self._run(steps, deliver_after_rotations=None,
                            max_stall_recoveries=3)

        self.assertNotIn("reload", self.events)
        # Trần 3 = đúng 3 lần can thiệp, không phải 3 rồi làm thêm cái thứ tư:
        # ngân sách được kiểm TRƯỚC khi hành động.
        self.assertEqual(self.events.count("rotate"), 3)
        self.assertIn("đóng hẳn profile", str(caught.exception))

    async def test_a_download_clears_the_streak_and_the_rotation_budget(self):
        """Có file về = khoẻ lại: cả chuỗi lỗi lẫn số lần xoay đều về 0."""
        steps = ([_counters(failed=n) for n in range(0, 8)]         # xoay lần 1
                 + [_counters(failed=7, finished=1)] * 2            # rồi có file về
                 + [_counters(failed=7 + n, finished=1) for n in range(1, 8)]
                 + [_counters(failed=14, finished=1)] * 6)

        saved, _elapsed = await self._run(
            steps, deliver_after_rotations={1: 1, 2: 2},
            prompts=((1, "một"), (2, "hai")), max_stall_recoveries=1)

        # Trần 1 lần xoay, nhưng file về giữa chừng nên ngân sách được cấp lại
        # và lần xoay thứ hai không làm profile bị bỏ cuộc.
        self.assertEqual(set(saved), {1, 2})
        self.assertEqual(self.events.count("rotate"), 2)
        self.assertNotIn("reload", self.events)

    async def test_the_trigger_can_be_switched_off(self):
        steps = [_counters(failed=n) for n in range(0, 20)]

        _saved, elapsed = await self._run(steps, fail_streak_rotate=0)

        self.assertEqual(self.events, ["rotate"])   # chỉ do đồng hồ im lặng
        self.assertGreaterEqual(elapsed, 360.0)

    async def test_reload_still_available_when_explicitly_enabled(self):
        """Bật cờ thì bậc reload cũ quay lại, dùng khi cần loại trừ nguyên nhân."""
        steps = [_counters(active=0, failed=0)] * 200

        _saved, _elapsed = await self._run(
            steps, deliver_after_rotations=2, stall_reload_page=True)

        self.assertEqual(self.events[:2], ["rotate", "reload"])


class DefaultsTests(unittest.TestCase):
    """Mặc định của app phải đúng luật người dùng đặt ra."""

    def test_defaults_rotate_on_seven_and_never_reload(self):
        from app.core.config import AppConfig

        flow = AppConfig().flow
        self.assertEqual(flow.fail_streak_rotate, 7)
        self.assertFalse(flow.stall_reload_page)      # không load lại Flow
        self.assertTrue(flow.stall_rotate_before_reload)


if __name__ == "__main__":
    unittest.main()
