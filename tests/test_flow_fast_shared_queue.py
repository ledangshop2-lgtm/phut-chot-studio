"""Flow Fast: hàng chờ CHUNG chạy liên tục, không chia hết việc từ đầu.

Cách cũ chia toàn bộ prompt cho các profile ngay lúc bắt đầu. Nó hỏng ở đúng
chỗ dễ thấy nhất: profile nào xong sớm thì ngồi không tới cuối buổi, vì phần
việc còn lại đã nằm trong tay profile khác — mà phần đó phần lớn chỉ đang *xếp
hàng* bên trong một driver, chứ không hề đang chạy.

Đường API mỗi job là một request riêng, nên sửa được tận gốc:

* profile chỉ nhận ĐÚNG số job nó chạy song song được (``api_concurrency``);
* mỗi lần một job xong là driver xin ngay chừng đó prompt mới từ hàng chờ chung;
* nhờ vậy ai xong trước thì tự động làm tiếp phần của cả node, và không profile
  nào ngồi không trong khi hàng chờ vẫn còn việc.

Đường DOM (Batch Media Master) KHÔNG có cửa này: nó nạp cả danh sách vào công cụ
rồi mới bấm chạy, nên vẫn giữ nguyên cách chia lô cũ.
"""
from __future__ import annotations

import asyncio
import pathlib
import tempfile
import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.core.models import BlockType
from app.engine import executor as executor_module

from tests.test_flow_api_driver import BASE_OPTIONS, FakePage, make_driver
from tests.test_flow_warm_chunks import REAL_MEDIA, make_executor, run_flow


class QueueDriver:
    """Driver API giả: chạy từng job một, hết việc thì xin thêm ở hàng chờ chung."""

    supports_pull = True
    runs: list[str] = []                       # mỗi lần ``run`` được gọi
    first_batch: dict[str, list[int]] = {}     # lô ĐẦU của từng profile
    handled: dict[str, list[int]] = {}         # mọi số từng chạy, theo profile
    slow_profiles: set[str] = set()

    def __init__(self, page, **kwargs) -> None:
        self.page = page

    async def run(self, *, profile_id, profile_name, prompts, output_folder,
                  options, character_images=None, warm=False, pull=None):
        cls = type(self)
        cls.runs.append(profile_name)
        cls.first_batch.setdefault(profile_name, [n for n, _ in prompts])
        concurrency = max(1, int(options.get("api_concurrency")
                                 or options.get("concurrency") or 5))
        todo = list(prompts)
        saved: dict[int, str] = {}
        while True:
            if not todo:
                extra = await pull(concurrency) if pull is not None else []
                if not extra:
                    break
                todo.extend(extra)
            number, _text = todo.pop(0)
            # Nhịp chạy giả: profile "chậm" tốn nhiều vòng event loop hơn cho
            # cùng một job, nên profile nhanh có cơ hội xin thêm việc.
            for _ in range(30 if profile_name in cls.slow_profiles else 1):
                await asyncio.sleep(0)
            path = pathlib.Path(output_folder) / f"{number}.mp4"
            path.write_bytes(REAL_MEDIA)
            saved[number] = str(path)
            cls.handled.setdefault(profile_name, []).append(number)
        return saved


class SharedQueueTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        QueueDriver.runs = []
        QueueDriver.first_batch = {}
        QueueDriver.handled = {}
        QueueDriver.slow_profiles = set()

    def _run(self, prompts, profiles, executor):
        with patch.object(executor_module, "FlowApiDriver", QueueDriver), \
                patch.object(executor_module, "FlowBatchMediaDriver", QueueDriver):
            return run_flow(executor, prompts, profiles)

    def test_a_profile_never_holds_more_than_it_can_run_at_once(self):
        """Lô đầu = số job song song, phần còn lại nằm ở hàng chờ chung.

        Chia đều 100 prompt cho 2 profile là mỗi bên ôm 50, trong khi mỗi bên
        chỉ chạy được 5 job cùng lúc: 45 prompt của profile chậm nằm chờ trong
        tay nó, không ai lấy ra được.
        """
        executor, _gpm = make_executor(
            self.tmp, flow_type=BlockType.FLOW_FAST, chunk_prompts=0,
            concurrency=5, api_concurrency=5)
        profiles = [SimpleNamespace(id="p1", name="Flow 1"),
                    SimpleNamespace(id="p2", name="Flow 2")]

        packets = self._run([f"p{i}" for i in range(1, 101)], profiles, executor)

        self.assertEqual(len(packets), 100)
        self.assertEqual(sorted(len(v) for v in QueueDriver.first_batch.values()),
                         [5, 5], QueueDriver.first_batch)
        every = sorted(n for numbers in QueueDriver.handled.values() for n in numbers)
        self.assertEqual(every, list(range(1, 101)))     # không trùng, không sót

    def test_the_fast_profile_takes_over_the_rest_instead_of_idling(self):
        executor, _gpm = make_executor(
            self.tmp, flow_type=BlockType.FLOW_FAST, chunk_prompts=0,
            concurrency=4, api_concurrency=4)
        profiles = [SimpleNamespace(id="p1", name="Flow cham"),
                    SimpleNamespace(id="p2", name="Flow nhanh")]
        QueueDriver.slow_profiles = {"Flow cham"}

        packets = self._run([f"p{i}" for i in range(1, 61)], profiles, executor)

        self.assertEqual(len(packets), 60)
        done = {name: len(numbers) for name, numbers in QueueDriver.handled.items()}
        self.assertGreater(done.get("Flow nhanh", 0), done.get("Flow cham", 0), done)
        # Profile chậm vẫn chạy suốt chứ không bị bỏ rơi.
        self.assertGreater(done.get("Flow cham", 0), 0, done)
        self.assertEqual(sum(done.values()), 60)

    def test_one_continuous_run_per_profile_instead_of_batch_after_batch(self):
        """Xin thêm việc ngay trong lúc chạy = không phải đóng/mở lô liên tục.

        Đây là thứ làm cho lô nhỏ không còn tốn kém: driver không hề dừng lại
        giữa các lô, nó chỉ nhận thêm prompt vào hàng đợi đang chạy.
        """
        executor, _gpm = make_executor(
            self.tmp, flow_type=BlockType.FLOW_FAST, chunk_prompts=0,
            concurrency=3, api_concurrency=3)
        profiles = [SimpleNamespace(id="p1", name="Flow 1"),
                    SimpleNamespace(id="p2", name="Flow 2")]

        packets = self._run([f"p{i}" for i in range(1, 41)], profiles, executor)

        self.assertEqual(len(packets), 40)
        self.assertEqual(sorted(QueueDriver.runs), ["Flow 1", "Flow 2"],
                         QueueDriver.runs)

    def test_fewer_prompts_than_slots_are_split_evenly_across_profiles(self):
        """Thiếu việc thì chia đều — không profile nào bị bỏ trống ngay từ đầu."""
        executor, _gpm = make_executor(
            self.tmp, flow_type=BlockType.FLOW_FAST, chunk_prompts=0,
            concurrency=10, api_concurrency=10)
        profiles = [SimpleNamespace(id=f"p{i}", name=f"Flow {i}") for i in range(1, 4)]

        packets = self._run([f"p{i}" for i in range(1, 8)], profiles, executor)

        self.assertEqual(len(packets), 7)
        sizes = sorted(len(v) for v in QueueDriver.first_batch.values())
        self.assertEqual(len(sizes), 3, QueueDriver.first_batch)   # cả 3 đều chạy
        self.assertEqual(sizes, [2, 2, 3], QueueDriver.first_batch)

    def test_the_dom_path_keeps_its_old_batching(self):
        """Node Flow công cụ không có ``pull``: giữ nguyên cách chia lô cũ."""
        executor, _gpm = make_executor(
            self.tmp, flow_type=BlockType.FLOW, chunk_prompts=0, concurrency=5)
        profiles = [SimpleNamespace(id=f"p{i}", name=f"Flow {i}") for i in range(1, 6)]

        class NoPullDriver(QueueDriver):
            supports_pull = False

        with patch.object(executor_module, "FlowBatchMediaDriver", NoPullDriver), \
                patch.object(executor_module, "FlowApiDriver", NoPullDriver):
            packets = run_flow(executor, [f"p{i}" for i in range(1, 101)], profiles)

        self.assertEqual(len(packets), 100)
        # ceil(100 / (5 profile × 2)) = 10, y như trước.
        self.assertEqual(sorted(len(v) for v in QueueDriver.first_batch.values()),
                         [10] * 5, QueueDriver.first_batch)


class ApiDriverPullTests(unittest.IsolatedAsyncioTestCase):
    """Phía driver: ``pull`` được gọi đúng lúc còn chỗ và đúng số chỗ trống."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.output = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        patcher = patch("app.automation.platforms.flow_api.asyncio.sleep",
                        new=AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_a_freed_slot_is_refilled_from_the_shared_queue(self):
        page = FakePage(statuses={f"media-{n}": ["MEDIA_GENERATION_STATUS_SUCCESSFUL"]
                                  for n in range(1, 10)})
        driver = make_driver(page)
        batches = deque([[(3, "ba"), (4, "bốn")], [(5, "năm")]])
        wants: list[int] = []

        async def pull(free: int):
            wants.append(free)
            return batches.popleft() if batches else []

        options = dict(BASE_OPTIONS)
        options["api_concurrency"] = 2
        saved = await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "một"), (2, "hai")], output_folder=self.output,
            options=options, pull=pull)

        self.assertEqual(sorted(saved), [1, 2, 3, 4, 5])
        self.assertTrue(wants, "driver không hề hỏi hàng chờ chung")
        # Không bao giờ xin nhiều hơn số chỗ song song còn trống.
        self.assertLessEqual(max(wants), 2, wants)

    async def test_without_a_pull_hook_the_batch_ends_as_before(self):
        page = FakePage(statuses={f"media-{n}": ["MEDIA_GENERATION_STATUS_SUCCESSFUL"]
                                  for n in range(1, 4)})
        driver = make_driver(page)
        options = dict(BASE_OPTIONS)
        options["api_concurrency"] = 2

        saved = await driver.run(
            profile_id="p1", profile_name="Flow 001",
            prompts=[(1, "một"), (2, "hai")], output_folder=self.output,
            options=options)

        self.assertEqual(sorted(saved), [1, 2])


if __name__ == "__main__":
    unittest.main()
