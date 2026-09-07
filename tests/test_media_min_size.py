"""Ảnh/video dưới ngưỡng bị xoá và coi như CHƯA TỪNG TỒN TẠI.

Flow thỉnh thoảng tải về một file "thành công" nhưng thật ra là khung đen hoặc
video đứt, chỉ vài chục KB. Trước đây file đó vẫn nằm trên đĩa nên mọi bước
"đã có file thì bỏ qua" nhận nhầm là xong và số thứ tự đó không bao giờ chạy
lại. Bộ test này khoá lại đường xử lý mới:

* file hỏng bị chặn ngay lúc tải, không được ghi vào danh sách đã lưu;
* thư mục lưu được soi lại liên tục trong lúc node đang chạy, file hỏng bị xoá
  và số của nó quay lại hàng chờ chung để profile nào rảnh chạy lại;
* chạy tiếp một mục dở không bao giờ nhận lại media hỏng của lần trước;
* ảnh do GPT vẽ quá nhỏ thì bị xoá và prompt đó được vẽ lại.
"""
from __future__ import annotations

import asyncio
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.automation.platforms.flow import FlowBatchMediaDriver
from app.core import media_guard
from app.core.config import AppConfig
from app.core.models import Block, BlockType, Item
from app.engine import executor as executor_module
from app.engine.executor import StageOutput, WorkflowExecutor

REAL_MEDIA = b"video" * 30_000          # ~146 KB: media thật
BAD_MEDIA = b"video" * 2_000            # ~10 KB: khung đen / video đứt


# --------------------------------------------------------------- ngưỡng --
class MediaGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.min_bytes = media_guard.min_media_bytes(100)

    def write(self, name: str, payload: bytes) -> pathlib.Path:
        path = self.tmp / name
        path.write_bytes(payload)
        return path

    def test_media_under_the_threshold_is_deleted(self):
        bad = self.write("1.mp4", BAD_MEDIA)
        good = self.write("2.mp4", REAL_MEDIA)

        removed = media_guard.drop_undersized(
            [bad, good], min_bytes=self.min_bytes)

        self.assertEqual(removed, [str(bad)])
        self.assertFalse(bad.exists())
        self.assertTrue(good.exists())

    def test_txt_next_to_the_media_is_never_touched(self):
        """Ngưỡng chỉ nói về ảnh/video: prompt hay manifest bé tí vẫn hợp lệ."""
        note = self.write("manifest.json", b"[]")

        media_guard.drop_undersized([note], min_bytes=self.min_bytes)

        self.assertTrue(note.exists())

    def test_a_file_still_being_written_is_left_for_the_next_sweep(self):
        """File vừa xuất hiện có thể đang tải dở, không được xoá vội."""
        fresh = self.write("1.mp4", BAD_MEDIA)

        removed = media_guard.drop_undersized(
            [fresh], min_bytes=self.min_bytes, settle_seconds=60.0)

        self.assertEqual(removed, [])
        self.assertTrue(fresh.exists())

    def test_sweep_reports_the_numbers_it_cleared(self):
        self.write("1.mp4", BAD_MEDIA)
        self.write("2.mp4", REAL_MEDIA)
        self.write("3.webp", BAD_MEDIA)

        dropped = media_guard.sweep_numbered_media(
            self.tmp, min_bytes=self.min_bytes, settle_seconds=0.0)

        self.assertEqual(sorted(dropped), [1, 3])
        self.assertTrue((self.tmp / "2.mp4").exists())

    def test_sweep_only_touches_the_numbers_it_was_given(self):
        """Nhiều profile cùng ghi vào một thư mục: mỗi driver chỉ dọn phần mình."""
        self.write("1.mp4", BAD_MEDIA)
        self.write("9.mp4", BAD_MEDIA)

        dropped = media_guard.sweep_numbered_media(
            self.tmp, [1], min_bytes=self.min_bytes, settle_seconds=0.0)

        self.assertEqual(sorted(dropped), [1])
        self.assertTrue((self.tmp / "9.mp4").exists())

    def test_threshold_can_be_switched_off(self):
        bad = self.write("1.mp4", BAD_MEDIA)

        self.assertEqual(media_guard.min_media_bytes(0), 0)
        self.assertEqual(media_guard.drop_undersized([bad], min_bytes=0), [])
        self.assertTrue(bad.exists())

    def test_flow_uses_a_separate_lower_threshold_for_images(self):
        executor = SimpleNamespace(cfg=AppConfig())

        image_min = WorkflowExecutor._min_media_bytes(executor, {
            "model": "Nano Banana Pro",
            "min_media_kb": 100,
            "min_image_kb": 10,
        })
        video_min = WorkflowExecutor._min_media_bytes(executor, {
            "model": "Veo 3.1 - Lite",
            "min_media_kb": 100,
            "min_image_kb": 10,
        })

        self.assertEqual(image_min, 10 * 1024)
        self.assertEqual(video_min, 100 * 1024)


# ------------------------------------------------------- driver Flow -----
class FakeDownload:
    def __init__(self, name: str, payload: bytes) -> None:
        self.suggested_filename = name
        self.payload = payload

    async def save_as(self, path: str) -> None:
        pathlib.Path(path).write_bytes(self.payload)


class DriverMediaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.driver = FlowBatchMediaDriver(None)
        self.driver._min_media_bytes = media_guard.min_media_bytes(100)

    async def test_undersized_download_is_deleted_and_not_counted(self):
        queue: asyncio.Queue = asyncio.Queue()
        queue.put_nowait(FakeDownload("1.mp4", BAD_MEDIA))
        queue.put_nowait(FakeDownload("2.mp4", REAL_MEDIA))
        saved: dict[int, str] = {}

        count = await self.driver.drain_downloads(
            queue, saved, self.tmp, "Flow 001")

        self.assertEqual(count, 1)
        self.assertEqual(set(saved), {2})            # #1 vẫn là "còn thiếu"
        self.assertFalse((self.tmp / "1.mp4").exists())

    async def test_a_replacement_download_for_the_bad_number_is_accepted(self):
        """Chạy lại số hỏng thì file mới được nhận bình thường."""
        queue: asyncio.Queue = asyncio.Queue()
        queue.put_nowait(FakeDownload("1.mp4", BAD_MEDIA))
        saved: dict[int, str] = {}
        await self.driver.drain_downloads(queue, saved, self.tmp, "Flow 001")

        queue.put_nowait(FakeDownload("1.mp4", REAL_MEDIA))
        count = await self.driver.drain_downloads(
            queue, saved, self.tmp, "Flow 001")

        self.assertEqual(count, 1)
        self.assertEqual(set(saved), {1})

    def test_sweep_forgets_media_that_disappeared_or_shrank(self):
        good = self.tmp / "1.mp4"
        good.write_bytes(REAL_MEDIA)
        bad = self.tmp / "2.mp4"
        bad.write_bytes(BAD_MEDIA)
        gone = self.tmp / "3.mp4"
        gone.write_bytes(REAL_MEDIA)
        saved = {1: str(good), 2: str(bad), 3: str(gone)}
        gone.unlink()                       # người dùng xoá tay giữa chừng

        with patch.object(media_guard, "SETTLE_SECONDS", 0.0):
            lost = self.driver.sweep_bad_media(
                saved, self.tmp, {1, 2, 3}, "Flow 001")

        self.assertEqual(lost, [2, 3])
        self.assertEqual(set(saved), {1})
        self.assertFalse(bad.exists())


# ------------------------------------------------------ chạy tiếp node ---
def _executor(tmp_path: pathlib.Path, cfg: AppConfig | None = None) -> WorkflowExecutor:
    cfg = cfg or AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    return WorkflowExecutor(db=None, gpm=None, pm=None, cfg=cfg, store=None,
                            hub=object())


class FlowResumeMediaTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_corrupt_media_from_an_earlier_run_is_rerun_not_reused(self):
        executor = _executor(self.tmp)
        block = Block(type=BlockType.FLOW, params={})
        item = Item(name="flow", blocks=[block])
        prompts = ["p1", "p2", "p3"]
        output_dir = executor._flow_output_dir(item, block)
        options = executor._flow_options(block)
        executor._flow_resume(item, block, prompts, output_dir, options, [])
        (output_dir / "1.mp4").write_bytes(REAL_MEDIA)
        (output_dir / "2.mp4").write_bytes(BAD_MEDIA)     # khung đen 10 KB
        (output_dir / "3.mp4").write_bytes(REAL_MEDIA)

        plan = executor._flow_resume(item, block, prompts, output_dir, options, [])

        self.assertEqual(plan.todo, [2])
        self.assertEqual(sorted(plan.reuse), [1, 3])
        self.assertFalse((output_dir / "2.mp4").exists())

    def test_salvage_after_a_crash_skips_the_corrupt_file(self):
        """Nhặt lại file sau khi profile lỗi: hàng lỗi bị xoá chứ không nhận."""
        good = self.tmp / "1.mp4"
        good.write_bytes(REAL_MEDIA)
        bad = self.tmp / "2.mp4"
        bad.write_bytes(BAD_MEDIA)

        found = WorkflowExecutor._flow_saved_by_number(
            self.tmp, [1, 2], min_bytes=media_guard.min_media_bytes(100))

        self.assertEqual(set(found), {1})
        self.assertFalse(bad.exists())

    def test_tiny_image_from_gpt_is_deleted_and_redrawn(self):
        executor = _executor(self.tmp)
        block = Block(type=BlockType.GPT,
                      params={"output_kind": "image", "outputs": ["nhân vật"]})
        item = Item(name="minh hoạ", blocks=[block])
        source = self.tmp / "downloaded.png"
        source.write_bytes(BAD_MEDIA)

        with self.assertRaises(RuntimeError) as caught:
            executor._save_branch_image(item, block, 1, 0, "nhân vật", source)

        self.assertIn("hỏng", str(caught.exception))
        branch = executor._branch_dir(item, block)
        self.assertEqual(list(branch.glob("000001_file_01_*")), [])


# ------------------------------------------------ cả node Flow chạy thật -
class FakeProfileManager:
    def acquire(self, profile_id: str) -> bool:
        return True

    def release(self, profile_id: str, **kwargs) -> None:
        return None


class FakeGpm:
    def start(self, profile_id: str, **kwargs) -> dict:
        return {"remote_debugging_port": 9222}

    def close_profile(self, profile_id: str) -> dict:
        return {}


class FakePage:
    def is_closed(self):
        return False

    async def close(self):
        return None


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


class BadMediaDriver:
    """Profile đầu tải về một video hỏng; profile sau chờ nó bị dọn.

    ``bad_numbers`` là những số mà LẦN CHẠY ĐẦU trả về file dưới ngưỡng nhưng
    vẫn báo là đã lưu — đúng kiểu Flow trả khung đen mà tool vẫn ghi "Finished".
    ``permanent_bad`` là những số LẦN NÀO CŨNG hỏng: chạy lại bao nhiêu lượt
    cũng không cứu được, dùng để thử đường "thà báo thiếu".
    """

    output_dir: pathlib.Path = pathlib.Path(".")
    bad_numbers: set[int] = set()
    permanent_bad: set[int] = set()
    calls: list[tuple[str, list[int]]] = []
    wait_until_cleared: dict[str, int] = {}

    def __init__(self, page, **kwargs) -> None:
        self.page = page

    async def run(self, *, profile_id, profile_name, prompts, output_folder,
                  options, character_images=None, warm=False):
        numbers = [number for number, _ in prompts]
        type(self).calls.append((profile_name, numbers))
        folder = pathlib.Path(output_folder)

        watched = type(self).wait_until_cleared.get(profile_name)
        if watched is not None:
            waited = 0.0
            while (folder / f"{watched}.mp4").exists():
                if waited >= 5.0:
                    raise RuntimeError(
                        f"Hết giờ chờ #{watched} bị dọn khỏi thư mục")
                await asyncio.sleep(0.01)
                waited += 0.01

        saved: dict[int, str] = {}
        for number in numbers:
            path = folder / f"{number}.mp4"
            first_try = sum(1 for _, chunk in type(self).calls
                            if number in chunk) == 1
            broken = (number in type(self).permanent_bad
                      or (number in type(self).bad_numbers and first_try))
            path.write_bytes(BAD_MEDIA if broken else REAL_MEDIA)
            saved[number] = str(path)
        return saved


class VanishingMediaDriver:
    """Driver trả về đường dẫn của một file vừa bị dọn khỏi đĩa.

    Đúng cảnh chạy thật: profile tải về một khung đen, vòng quét media dọn nó
    NGAY TRONG LÚC driver còn đang trả kết quả, nên dict trả về trỏ vào một file
    không còn tồn tại. Nhận bừa đường dẫn đó là số ấy coi như xong mãi mãi.
    """

    vanish_numbers: set[int] = set()
    calls: list[tuple[str, list[int]]] = []

    def __init__(self, page, **kwargs) -> None:
        self.page = page

    async def run(self, *, profile_id, profile_name, prompts, output_folder,
                  options, character_images=None, warm=False):
        numbers = [number for number, _ in prompts]
        type(self).calls.append((profile_name, numbers))
        folder = pathlib.Path(output_folder)
        saved: dict[int, str] = {}
        for number in numbers:
            path = folder / f"{number}.mp4"
            first_try = sum(1 for _, chunk in type(self).calls
                            if number in chunk) == 1
            path.write_bytes(REAL_MEDIA)
            if number in type(self).vanish_numbers and first_try:
                path.unlink()                 # vòng quét vừa dọn nó
            saved[number] = str(path)
        return saved


class FlowStageMediaSweepTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        BadMediaDriver.calls = []
        BadMediaDriver.bad_numbers = set()
        BadMediaDriver.permanent_bad = set()
        BadMediaDriver.wait_until_cleared = {}
        VanishingMediaDriver.calls = []
        VanishingMediaDriver.vanish_numbers = set()

    def test_corrupt_download_goes_back_to_the_pool_and_is_regenerated(self):
        cfg = AppConfig()
        cfg.flow.profile_start_stagger_seconds = 0.0
        cfg.flow.profile_reopen_delay_seconds = 0.0
        cfg.flow.close_profile_after_done = False
        cfg.flow.media_sweep_seconds = 0.02
        cfg.gpm.auto_close_after_done = False
        executor = WorkflowExecutor(SimpleNamespace(), FakeGpm(),
                                    FakeProfileManager(), cfg,
                                    SimpleNamespace(), FakeHub())
        executor._flow_output_dir = lambda item, block: self.tmp   # type: ignore[assignment]
        executor._flow_character_images = lambda block: []         # type: ignore[assignment]
        executor._resolve_flow_pool = lambda: [                    # type: ignore[assignment]
            SimpleNamespace(id="p1", name="Flow"),
            SimpleNamespace(id="p2", name="Flow 001"),
        ]
        # "Flow" chạy #1-#2 và trả về #1 là khung đen 10 KB; "Flow 001" chỉ trả
        # kết quả sau khi file hỏng đó thật sự bị dọn khỏi thư mục, nên vòng
        # quét chắc chắn đã chạy trong lúc cả hai profile còn sống.
        BadMediaDriver.bad_numbers = {1}
        BadMediaDriver.wait_until_cleared = {"Flow 001": 1}
        item = SimpleNamespace(id="item-1", name="Item 1", output_dir=None)
        block = SimpleNamespace(id="blk-1", params={"create_new_project": True})

        with patch.object(executor_module, "FlowBatchMediaDriver", BadMediaDriver), \
             patch.object(media_guard, "SETTLE_SECONDS", 0.0):
            packets = asyncio.run(executor._run_flow_stage_packets(
                item, block, [StageOutput("a\nb\nc\nd")]))

        self.assertEqual(len(packets), 4)
        # #1 đã được giao lại và chạy lần hai, lần này ra file thật.
        reruns = [name for name, chunk in BadMediaDriver.calls[2:] if 1 in chunk]
        self.assertTrue(reruns, BadMediaDriver.calls)
        self.assertGreaterEqual((self.tmp / "1.mp4").stat().st_size,
                                media_guard.min_media_bytes(100))

    def test_node_reports_missing_instead_of_shipping_a_corrupt_file(self):
        """Không profile nào chạy lại được thì thà báo thiếu còn hơn giao hàng lỗi."""
        cfg = AppConfig()
        cfg.flow.profile_start_stagger_seconds = 0.0
        cfg.flow.close_profile_after_done = False
        cfg.flow.media_sweep_seconds = 0.0        # chỉ còn lượt soi cuối
        # Test này nói về LƯỢT SOI CUỐI: media hỏng thì báo thiếu chứ không giao
        # hàng. Vòng phục hồi bền bỉ (đóng hết profile, mở lại, chạy lại mãi cho
        # tới khi đủ) là tầng trên nó và có test riêng; bật ở đây thì driver giả
        # cứ sinh ra file hỏng và vòng lặp không bao giờ dừng.
        cfg.flow.persistent_recovery = False
        cfg.gpm.auto_close_after_done = False
        executor = WorkflowExecutor(SimpleNamespace(), FakeGpm(),
                                    FakeProfileManager(), cfg,
                                    SimpleNamespace(), FakeHub())
        executor._flow_output_dir = lambda item, block: self.tmp   # type: ignore[assignment]
        executor._flow_character_images = lambda block: []         # type: ignore[assignment]
        executor._resolve_flow_pool = lambda: [                    # type: ignore[assignment]
            SimpleNamespace(id="p1", name="Flow")]
        BadMediaDriver.permanent_bad = {1}
        item = SimpleNamespace(id="item-2", name="Item 2", output_dir=None)
        block = SimpleNamespace(id="blk-2", params={"create_new_project": True})

        with patch.object(executor_module, "FlowBatchMediaDriver", BadMediaDriver), \
             patch.object(media_guard, "SETTLE_SECONDS", 0.0), \
             self.assertRaises(RuntimeError) as caught:
            asyncio.run(executor._run_flow_stage_packets(
                item, block, [StageOutput("a\nb")]))

        self.assertIn("thiếu", str(caught.exception))
        self.assertFalse((self.tmp / "1.mp4").exists())


    def test_a_file_deleted_while_the_driver_returns_is_not_accepted(self):
        """File bị dọn giữa chừng phải quay lại hàng chờ, không vào manifest.

        Không có bước soi lại này thì node kết thúc với ``saved_by_number`` trỏ
        vào một file đã bị xoá: số đó không bao giờ chạy lại và cả node chết ở
        bước ghi manifest ("Output missing or empty").
        """
        cfg = AppConfig()
        cfg.flow.profile_start_stagger_seconds = 0.0
        cfg.flow.profile_reopen_delay_seconds = 0.0
        cfg.flow.close_profile_after_done = False
        cfg.flow.media_sweep_seconds = 0.0     # chỉ thử đúng cửa vào publish
        cfg.gpm.auto_close_after_done = False
        executor = WorkflowExecutor(SimpleNamespace(), FakeGpm(),
                                    FakeProfileManager(), cfg,
                                    SimpleNamespace(), FakeHub())
        executor._flow_output_dir = lambda item, block: self.tmp   # type: ignore[assignment]
        executor._flow_character_images = lambda block: []         # type: ignore[assignment]
        executor._resolve_flow_pool = lambda: [                    # type: ignore[assignment]
            SimpleNamespace(id="p1", name="Flow"),
            SimpleNamespace(id="p2", name="Flow 001"),
        ]
        VanishingMediaDriver.vanish_numbers = {1}
        item = SimpleNamespace(id="item-3", name="Item 3", output_dir=None)
        block = SimpleNamespace(id="blk-3", params={"create_new_project": True})

        with patch.object(executor_module, "FlowBatchMediaDriver",
                          VanishingMediaDriver):
            with patch.object(media_guard, "SETTLE_SECONDS", 0.0):
                packets = asyncio.run(executor._run_flow_stage_packets(
                    item, block, [StageOutput("a\nb\nc\nd")]))

        self.assertEqual(len(packets), 4)
        reruns = [name for name, chunk in VanishingMediaDriver.calls[2:]
                  if 1 in chunk]
        self.assertTrue(reruns, VanishingMediaDriver.calls)
        self.assertTrue((self.tmp / "1.mp4").is_file())
        for packet in packets:
            self.assertTrue(pathlib.Path(packet.file or packet.value).is_file(),
                            packet)


if __name__ == "__main__":
    unittest.main()
