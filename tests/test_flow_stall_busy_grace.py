"""Không phá một batch Flow đang chạy thật chỉ vì chưa có file nào về.

Watchdog stall cố ý chỉ tính "bao lâu không có media MỚI tải về" — bộ đếm
Active/Finished của tool không được phép reset đồng hồ đó, vì có profile treo
mà bộ đếm vẫn nhảy. Nhưng ngưỡng cứng 120s lại quá ngắn cho một clip Veo: ở
đuôi batch, khi chỉ còn 1-2 clip đang render, im lặng 2 phút là chuyện bình
thường. Recovery lúc đó xoay IP + reload trang và VỨT LUÔN mọi clip đang dở.

Đường xử lý: tool còn khai ``Active > 0`` trong vài lượt kiểm tra gần đây thì
hoãn recovery tới ``stall_timeout * stall_busy_multiplier``. Hết job mà vẫn
không có file nào về thì đúng là batch chết -> giữ nguyên ngưỡng gốc.
"""
from __future__ import annotations

import pathlib
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from app.automation.platforms import flow as flow_mod
from app.automation.platforms.flow import FlowBatchMediaDriver

REAL_MEDIA = b"video" * 30_000


class _Page:
    def __init__(self) -> None:
        self.url = "https://labs.google/fx/vi/tools/flow/project/p1"
        self.download_handler = None

    def on(self, event, handler):
        if event == "download":
            self.download_handler = handler

    def is_closed(self):
        return False


class _Frame:
    """Khung Batch Media Master giả, trả bộ đếm theo kịch bản."""

    def __init__(self, statuses) -> None:
        self.statuses = list(statuses)
        self.reads = 0

    async def evaluate(self, _js):
        value = self.statuses[min(self.reads, len(self.statuses) - 1)]
        self.reads += 1
        return value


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
        # Nhóm test này chỉ nói về HẠN CHỜ, nên tắt hai bậc kia đi để chúng
        # không xen vào: đo thẳng "bao lâu thì driver đụng vào batch".
        "fail_streak_rotate": 0,
        "stall_rotate_before_reload": False,
        "stall_requeue_in_place": False,
        "stall_reload_page": True,
        "navigation_timeout_seconds": 60,
        "create_new_project": False,
        "reuse_tool_id": True,
        "flow_url": "https://labs.google/fx/vi/tools/flow",
        "min_media_kb": 100,
        "media_sweep_seconds": 0,
    }
    options.update(overrides)
    return options


class StallBusyGraceTests(unittest.IsolatedAsyncioTestCase):
    """Mỗi test chạy driver với đồng hồ giả, đếm số lần recovery nổ ra."""

    async def _run(self, statuses, *, deliver_after_recovery=True, **options):
        clock = {"t": 0.0}

        async def fake_sleep(seconds):
            clock["t"] += float(seconds)

        page, frame = _Page(), _Frame(statuses)
        driver = FlowBatchMediaDriver(page)
        driver._goto = AsyncMock()
        driver.open_tool = AsyncMock(return_value=frame)
        driver._configure_and_start_batch = AsyncMock()
        recoveries: list[list[int]] = []

        async def fake_recovery(**kwargs):
            recoveries.append([n for n, _ in kwargs["missing_prompts"]])
            return frame

        driver._recover_missing_until_started = fake_recovery

        async def fake_drain(_queue, saved, output, _name):
            # Không có file nào về cho tới khi recovery chạy — đúng kịch bản
            # "tool đang render, chưa clip nào xong".
            if not (deliver_after_recovery and recoveries):
                return 0
            if 1 in saved:
                return 0
            path = pathlib.Path(output) / "1.mp4"
            path.write_bytes(REAL_MEDIA)
            saved[1] = str(path)
            return 1

        driver.drain_downloads = fake_drain

        with tempfile.TemporaryDirectory() as td, \
             patch.object(flow_mod.time, "monotonic", side_effect=lambda: clock["t"]), \
             patch.object(flow_mod.asyncio, "sleep", side_effect=fake_sleep):
            saved = await driver.run(
                profile_id="p1", profile_name="Flow 001",
                prompts=[(1, "prompt one")], output_folder=td,
                options=_options(**options), character_images=None)
        return saved, recoveries, clock["t"]

    async def test_recovery_is_held_off_while_the_tool_still_has_active_jobs(self):
        """Active > 0: chờ tới 120s × 3 = 360s rồi mới đụng vào batch."""
        _saved, recoveries, elapsed = await self._run(
            [{"active": 1, "finished": 0, "failed": 0}])

        self.assertEqual(len(recoveries), 1)          # vẫn có lối thoát cuối
        self.assertGreaterEqual(elapsed, 360.0)       # đã nhịn đủ 360s
        self.assertLess(elapsed, 420.0)

    async def test_a_dead_batch_still_recovers_at_the_original_deadline(self):
        """Active == 0 mà không file nào về: đúng là chết, không nhịn thêm."""
        _saved, recoveries, elapsed = await self._run(
            [{"active": 0, "finished": 0, "failed": 0}])

        self.assertEqual(len(recoveries), 1)
        self.assertLess(elapsed, 180.0)               # nổ ngay quanh mốc 120s

    async def test_multiplier_one_keeps_the_old_hard_deadline(self):
        """Đặt hệ số = 1 là quay lại đúng hành vi cũ."""
        _saved, recoveries, elapsed = await self._run(
            [{"active": 4, "finished": 0, "failed": 0}], stall_busy_multiplier=1.0)

        self.assertEqual(len(recoveries), 1)
        self.assertLess(elapsed, 180.0)

    async def test_a_page_that_stops_answering_is_not_treated_as_busy(self):
        """Trang chết làm evaluate lỗi; bộ đếm Active cũ không được cứu nó.

        Đây là cái bẫy thật: nếu đọc thẳng ``last_status`` thì một profile treo
        với Active=5 trong bộ nhớ sẽ hoãn recovery mãi mãi.
        """
        class _DyingFrame(_Frame):
            async def evaluate(self, _js):
                self.reads += 1
                if self.reads <= 1:
                    return {"active": 5, "finished": 0, "failed": 0}
                raise RuntimeError("Execution context was destroyed")

        clock = {"t": 0.0}

        async def fake_sleep(seconds):
            clock["t"] += float(seconds)

        page, frame = _Page(), _DyingFrame([])
        driver = FlowBatchMediaDriver(page)
        driver._goto = AsyncMock()
        driver.open_tool = AsyncMock(return_value=frame)
        driver._configure_and_start_batch = AsyncMock()
        recoveries: list[int] = []

        async def fake_recovery(**kwargs):
            recoveries.append(1)
            return frame

        driver._recover_missing_until_started = fake_recovery

        async def fake_drain(_queue, saved, output, _name):
            if not recoveries or 1 in saved:
                return 0
            path = pathlib.Path(output) / "1.mp4"
            path.write_bytes(REAL_MEDIA)
            saved[1] = str(path)
            return 1

        driver.drain_downloads = fake_drain

        with tempfile.TemporaryDirectory() as td, \
             patch.object(flow_mod.time, "monotonic", side_effect=lambda: clock["t"]), \
             patch.object(flow_mod.asyncio, "sleep", side_effect=fake_sleep):
            await driver.run(
                profile_id="p1", profile_name="Flow 001",
                prompts=[(1, "prompt one")], output_folder=td,
                options=_options(), character_images=None)

        # Active=5 chỉ còn giá trị trong ~1 lượt kiểm tra; sau đó trang câm nên
        # deadline trở lại 120s thay vì 360s.
        self.assertEqual(len(recoveries), 1)
        self.assertLess(clock["t"], 200.0)


class CharacterLoadingWaitTests(unittest.IsolatedAsyncioTestCase):
    """Nạp nhân vật chờ theo điều kiện, không ngủ mù."""

    async def test_no_blind_sleep_before_the_waits_that_already_do_the_job(self):
        """Dialog/ảnh/nút hiện ngay thì nạp nhân vật gần như không tốn thời gian.

        Trước đây mỗi nhân vật ngốn cứng 3+5+3+3 giây sleep dù UI đã sẵn sàng.
        """
        slept: list[float] = []

        async def fake_sleep(seconds):
            slept.append(float(seconds))

        class _Element:
            async def click(self, **kwargs):
                return None

            async def fill(self, value):
                return None

            async def press(self, key):
                return None

            async def inner_text(self):
                return ""

        class _CharPage:
            def __init__(self) -> None:
                self.url = "https://labs.google/fx/vi/tools/flow"

            async def wait_for_selector(self, selector, **kwargs):
                return _Element()

            async def set_input_files(self, selector, path):
                return None

            async def evaluate(self, script, *args):
                return "clicked"

        class _CharFrame:
            async def query_selector(self, selector):
                return _Element()

            async def query_selector_all(self, selector):
                return [_Element(), _Element()]

        with tempfile.TemporaryDirectory() as td:
            image = pathlib.Path(td) / "A.png"
            image.write_bytes(b"png" * 40_000)
            driver = FlowBatchMediaDriver(_CharPage())
            driver._step_delay_min_s = 0.0
            driver._step_delay_max_s = 0.0
            with patch.object(flow_mod.asyncio, "sleep", side_effect=fake_sleep):
                await driver.load_characters(
                    _CharFrame(), "Flow 001", [(str(image), "A")], strict=True)

        # Chỉ còn những khoảng nghỉ nhỏ sau khi điền tên; không còn 3s/5s nào.
        self.assertLess(sum(slept), 1.5, slept)
        self.assertFalse([value for value in slept if value >= 3.0], slept)


if __name__ == "__main__":
    unittest.main()
