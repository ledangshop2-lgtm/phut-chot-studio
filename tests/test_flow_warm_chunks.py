"""Chia việc theo lô + giữ tab Flow ấm, để không còn "đuôi dài".

Chia hết prompt ngay từ đầu có một tật cố hữu: profile chậm ôm nguyên phần của
nó tới cuối buổi trong khi các profile khác đã xong và ngồi không. Hàng chờ
chung trước đây chỉ được nạp khi có profile LỖI hoặc KẸT quá lâu — một profile
chỉ *chậm* thì không ai đỡ được.

Cách chữa gồm hai nửa, phải đi cùng nhau:

* giao theo lô và giữ phần dư trong hàng chờ chung, nên ai nhanh thì làm nhiều;
* giữ nguyên tab Flow đang mở giữa hai lô, nếu không mỗi lô lại tốn một lần mở
  profile (~1-2 phút) và việc chia nhỏ sẽ lỗ nhiều hơn lãi.
"""
from __future__ import annotations

import asyncio
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.core.config import AppConfig
from app.core.models import BlockType
from app.engine import executor as executor_module
from app.engine.executor import StageOutput, WorkflowExecutor

REAL_MEDIA = b"video" * 30_000


class FakeProfileManager:
    def acquire(self, profile_id: str) -> bool:
        return True

    def release(self, profile_id: str, **kwargs) -> None:
        return None


class FakeGpm:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.closed: list[str] = []

    def start(self, profile_id: str, **kwargs) -> dict:
        self.started.append(profile_id)
        return {"remote_debugging_port": 9222}

    def close_profile(self, profile_id: str) -> dict:
        self.closed.append(profile_id)
        return {}


class FakePage:
    def __init__(self) -> None:
        self.closed = False

    def is_closed(self):
        return self.closed

    async def close(self):
        self.closed = True


class FakeContext:
    def __init__(self) -> None:
        self.pages: list[FakePage] = []

    async def new_page(self) -> FakePage:
        page = FakePage()
        self.pages.append(page)
        return page


class FakeHub:
    def __init__(self) -> None:
        self.context = FakeContext()
        self.browser = SimpleNamespace(contexts=[self.context])

    async def connect(self, cdp_url: str):
        return self.browser


class ChunkDriver:
    """Ghi lại từng lô: ai chạy, số nào, và lô đó có dùng tab ấm không."""

    calls: list[tuple[str, list[int], bool]] = []
    slow_profiles: set[str] = set()
    instances: list["ChunkDriver"] = []

    def __init__(self, page, **kwargs) -> None:
        self.page = page
        type(self).instances.append(self)

    async def run(self, *, profile_id, profile_name, prompts, output_folder,
                  options, character_images=None, warm=False):
        numbers = [number for number, _ in prompts]
        type(self).calls.append((profile_name, numbers, bool(warm)))
        if profile_name in type(self).slow_profiles:
            # Chậm nhưng vẫn chạy tốt: đúng ca mà cơ chế cũ bó tay vì không
            # có lỗi nào để kích hoạt chia lại việc.
            for _ in range(40):
                await asyncio.sleep(0)
        saved: dict[int, str] = {}
        for number in numbers:
            path = pathlib.Path(output_folder) / f"{number}.mp4"
            path.write_bytes(REAL_MEDIA)
            saved[number] = str(path)
        return saved


def make_executor(tmp: pathlib.Path, *, flow_type=BlockType.FLOW, **flow_overrides):
    cfg = AppConfig()
    cfg.flow.profile_start_stagger_seconds = 0.0
    cfg.flow.profile_reopen_delay_seconds = 0.0
    cfg.flow.close_profile_after_done = False
    cfg.flow.media_sweep_seconds = 0.0
    cfg.flow.idle_close_grace_seconds = 0.0
    cfg.gpm.auto_close_after_done = False
    for key, value in flow_overrides.items():
        setattr(cfg.flow, key, value)
    gpm = FakeGpm()
    executor = WorkflowExecutor(SimpleNamespace(), gpm, FakeProfileManager(),
                                cfg, SimpleNamespace(), FakeHub())
    executor._test_flow_type = flow_type
    executor._flow_output_dir = lambda item, block: tmp      # type: ignore[assignment]
    executor._flow_character_images = lambda block: []       # type: ignore[assignment]
    return executor, gpm


def run_flow(executor, prompts: list[str], profiles):
    executor._resolve_flow_pool = lambda: list(profiles)     # type: ignore[assignment]
    item = SimpleNamespace(id="item-1", name="Item 1", output_dir=None)
    block = SimpleNamespace(id="blk-1", type=executor._test_flow_type,
                            params={"create_new_project": True})
    return asyncio.run(executor._run_flow_stage_packets(
        item, block, [StageOutput("\n".join(prompts))]))


class WarmChunkTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        ChunkDriver.calls = []
        ChunkDriver.slow_profiles = set()
        ChunkDriver.instances = []

    def _run(self, prompts, profiles, executor):
        # Thay cả hai driver: các test ở đây đo cách executor CHIA việc, không
        # quan tâm đường nào thực sự tạo media. Thiếu bản vá thứ hai thì test
        # nào bật api_mode sẽ chạy driver thật vào một trang giả và treo.
        with patch.object(executor_module, "FlowBatchMediaDriver", ChunkDriver), \
                patch.object(executor_module, "FlowApiDriver", ChunkDriver):
            return run_flow(executor, prompts, profiles)

    def test_work_is_handed_out_in_batches_not_split_once_up_front(self):
        """Không profile nào ôm sẵn cả phần của mình ngay từ lô đầu."""
        executor, _gpm = make_executor(self.tmp, chunk_prompts=4, concurrency=4)
        profiles = [SimpleNamespace(id="p1", name="Flow"),
                    SimpleNamespace(id="p2", name="Flow 001")]

        packets = self._run([f"p{i}" for i in range(1, 21)], profiles, executor)

        self.assertEqual(len(packets), 20)
        self.assertTrue(all(len(numbers) <= 4 for _, numbers, _ in ChunkDriver.calls),
                        ChunkDriver.calls)
        # 20 prompt / lô 4 = 5 lô, chứ không phải 2 lô 10 chia cứng.
        self.assertEqual(len(ChunkDriver.calls), 5)
        every_number = sorted(n for _, numbers, _ in ChunkDriver.calls for n in numbers)
        self.assertEqual(every_number, list(range(1, 21)))

    def test_a_slow_profile_no_longer_holds_the_whole_node_back(self):
        """Profile chậm chỉ giữ đúng lô đang chạy; phần còn lại ai rảnh thì làm.

        Trước đây profile chậm ôm nửa số prompt và không có gì gỡ ra được, vì
        nó không lỗi và cũng chưa kẹt đủ lâu để watchdog cướp việc.
        """
        executor, _gpm = make_executor(self.tmp, chunk_prompts=2, concurrency=2)
        profiles = [SimpleNamespace(id="p1", name="Flow cham"),
                    SimpleNamespace(id="p2", name="Flow nhanh")]
        ChunkDriver.slow_profiles = {"Flow cham"}

        packets = self._run([f"p{i}" for i in range(1, 21)], profiles, executor)

        self.assertEqual(len(packets), 20)
        done = {"Flow cham": 0, "Flow nhanh": 0}
        for name, numbers, _ in ChunkDriver.calls:
            done[name] += len(numbers)
        # Con nhanh gánh phần lớn công việc thay vì đứng nhìn.
        self.assertGreater(done["Flow nhanh"], done["Flow cham"], done)
        self.assertEqual(sum(done.values()), 20)

    def test_later_batches_reuse_the_open_tab_instead_of_reopening_the_profile(self):
        """Lô thứ hai trở đi chạy ấm: không mở lại GPM, không driver mới."""
        executor, gpm = make_executor(self.tmp, chunk_prompts=3, concurrency=3)
        profiles = [SimpleNamespace(id="p1", name="Flow")]

        packets = self._run([f"p{i}" for i in range(1, 10)], profiles, executor)

        self.assertEqual(len(packets), 9)
        warm_flags = [warm for _, _, warm in ChunkDriver.calls]
        self.assertEqual(warm_flags[0], False)             # lô đầu luôn nguội
        self.assertTrue(all(warm_flags[1:]), ChunkDriver.calls)
        # Mở GPM đúng một lần cho cả 3 lô, và chỉ một driver duy nhất.
        self.assertEqual(gpm.started, ["p1"])
        self.assertEqual(len(ChunkDriver.instances), 1)

    def test_keep_tool_warm_off_reopens_the_profile_for_every_batch(self):
        """Tắt cờ là quay lại đúng hành vi cũ, dùng khi cần loại trừ nguyên nhân."""
        executor, gpm = make_executor(self.tmp, chunk_prompts=3, concurrency=3,
                                      keep_tool_warm=False)
        profiles = [SimpleNamespace(id="p1", name="Flow")]

        packets = self._run([f"p{i}" for i in range(1, 10)], profiles, executor)

        self.assertEqual(len(packets), 9)
        self.assertFalse(any(warm for _, _, warm in ChunkDriver.calls))
        self.assertEqual(gpm.started, ["p1", "p1", "p1"])

    def test_auto_chunk_keeps_a_reserve_for_whoever_finishes_first(self):
        """chunk_prompts = 0: tự chia, và luôn chừa phần dư trong hàng chờ."""
        executor, _gpm = make_executor(self.tmp, chunk_prompts=0, concurrency=5)
        profiles = [SimpleNamespace(id=f"p{i}", name=f"Flow {i}") for i in range(1, 6)]

        packets = self._run([f"p{i}" for i in range(1, 101)], profiles, executor)

        self.assertEqual(len(packets), 100)
        # Lô ĐẦU của mỗi profile (thứ tự gọi đan xen nhau vì profile nào xong
        # trước thì quay lại lấy tiếp ngay).
        first_of: dict[str, list[int]] = {}
        for name, numbers, warm in ChunkDriver.calls:
            if not warm:
                first_of.setdefault(name, numbers)
        # 100 prompt / (5 profile × 2) = lô 10, tức chỉ 50 được giao ngay;
        # 50 còn lại nằm trong hàng chờ cho ai xong trước.
        self.assertEqual(sorted(len(v) for v in first_of.values()), [10] * 5,
                         first_of)
        self.assertGreater(len(ChunkDriver.calls), 5)
        # Phần dư về sau được lấy thành lô nhỏ hơn, không ai vét sạch một lượt.
        later = [len(numbers) for _, numbers, warm in ChunkDriver.calls if warm]
        self.assertTrue(later and max(later) <= 10, later)

    def test_api_mode_sizes_batches_by_its_own_concurrency(self):
        """Sàn cỡ lô phải bám mức song song THẬT của driver đang chạy.

        Chế độ API chạy nhiều job hơn hẳn công cụ (không còn trần 5 của Batch
        Media Master). Lấy nhầm ``concurrency`` của đường DOM là giao lô 10
        prompt cho một driver có 30 chỗ — hai phần ba công suất ngồi không.
        """
        executor, _gpm = make_executor(
            self.tmp, flow_type=BlockType.FLOW_FAST, chunk_prompts=0,
            concurrency=5, api_concurrency=30)
        profiles = [SimpleNamespace(id=f"p{i}", name=f"Flow {i}") for i in range(1, 6)]

        packets = self._run([f"p{i}" for i in range(1, 101)], profiles, executor)

        self.assertEqual(len(packets), 100)
        first_of: dict[str, list[int]] = {}
        for name, numbers, warm in ChunkDriver.calls:
            if not warm:
                first_of.setdefault(name, numbers)
        # ceil(100 / (5 × 2)) = 10, nhưng sàn là api_concurrency = 30, nên mỗi
        # profile nhận 20 (= 100/5, phần chia đều) chứ không phải 10.
        self.assertEqual(sorted(len(v) for v in first_of.values()), [20] * 5,
                         first_of)

    def test_every_prompt_still_lands_exactly_once(self):
        """Chia lô không được sinh trùng hay bỏ sót số nào."""
        executor, _gpm = make_executor(self.tmp, chunk_prompts=3, concurrency=3)
        profiles = [SimpleNamespace(id=f"p{i}", name=f"Flow {i}") for i in range(1, 4)]

        packets = self._run([f"p{i}" for i in range(1, 32)], profiles, executor)

        self.assertEqual(len(packets), 31)
        handed = [n for _, numbers, _ in ChunkDriver.calls for n in numbers]
        self.assertEqual(sorted(handed), list(range(1, 32)))   # không trùng số nào


if __name__ == "__main__":
    unittest.main()
