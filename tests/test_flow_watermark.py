"""Ảnh Flow bị xoá watermark TRƯỚC khi có file mang tên 1, 2, 3…

Bộ test khoá lại bốn điều:

* phép xoá trả ảnh về đúng nền gốc — đo trên ảnh tự ghép có đáp án chuẩn;
* trong thư mục lưu KHÔNG bao giờ tồn tại một ``<số>.<đuôi>`` còn nguyên dấu,
  kể cả trong khoảnh khắc giữa lúc tải xong và lúc xoá;
* ảnh nền trắng — nơi watermark không để lại dấu vết nào để dò — vẫn được xử lý
  theo bố cục học từ những ảnh cùng khổ trong chính lô đó;
* video và các model video không bị đụng tới.
"""
from __future__ import annotations

import asyncio
import io
import pathlib
import tempfile
import unittest

import numpy as np
from PIL import Image

from app.automation.platforms.flow import FlowBatchMediaDriver
from app.automation.platforms.flow_api import FlowApiDriver, _Job
from app.core import media_guard
from app.media import watermark

WIDTH, HEIGHT = 1376, 768
MARGIN, GAIN = 73, 0.55


def blend(background: np.ndarray, *, margin: int = MARGIN,
          gain: float = GAIN, variant: str = "48") -> np.ndarray:
    """Đóng dấu lên ảnh đúng cách Gemini làm: trộn alpha về phía trắng."""
    tpl = watermark.templates()[variant]
    size = tpl.shape[0]
    height, width = background.shape[:2]
    x, y = width - margin - size, height - margin - size
    alpha = (tpl * gain)[:, :, None]
    out = background.copy()
    box = background[y:y + size, x:x + size]
    out[y:y + size, x:x + size] = box * (1.0 - alpha) + 255.0 * alpha
    return out


def artwork(seed: int = 7) -> np.ndarray:
    """Một bức tranh nền sáng, có chuyển màu mượt — kiểu ảnh Flow hay ra."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:HEIGHT, 0:WIDTH]
    base = 150.0 + 40.0 * np.sin(xx / 220.0) + 30.0 * np.cos(yy / 180.0)
    canvas = np.repeat(base[:, :, None], 3, axis=2)
    canvas += rng.normal(0.0, 1.5, canvas.shape)
    return np.clip(canvas, 0.0, 255.0)


def as_png(rgb: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(np.rint(rgb).astype(np.uint8)).save(buffer, format="PNG")
    return buffer.getvalue()


def to_array(payload: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(payload)).convert("RGB"),
                      dtype=np.float64)


def box_error(a: np.ndarray, b: np.ndarray, *, margin: int = MARGIN,
              size: int = 48) -> float:
    """Sai số trung bình bên trong ô watermark (đơn vị: mức sáng / 255)."""
    height, width = a.shape[:2]
    x, y = width - margin - size, height - margin - size
    return float(np.abs(a[y:y + size, x:x + size]
                        - b[y:y + size, x:x + size]).mean())


class IsolatedMemory:
    """Bố cục đã học nằm ở đâu là chuyện toàn cục — test phải có bản riêng."""

    def __enter__(self):
        self._dir = tempfile.TemporaryDirectory()
        self._saved = watermark.MEMORY
        watermark.MEMORY = watermark.LayoutMemory(
            pathlib.Path(self._dir.name) / "layouts.json")
        watermark._VOTES.clear()
        with watermark._DEFERRED_LOCK:
            watermark._DEFERRED.clear()
        return watermark.MEMORY

    def __exit__(self, *exc):
        watermark.MEMORY = self._saved
        watermark._VOTES.clear()
        with watermark._DEFERRED_LOCK:
            watermark._DEFERRED.clear()
        self._dir.cleanup()
        return False


# ------------------------------------------------------- phép xoá --------
class RemovalTests(unittest.TestCase):
    def setUp(self) -> None:
        self._memory = IsolatedMemory()
        self._memory.__enter__()
        self.addCleanup(self._memory.__exit__, None, None, None)

    def test_the_watermark_is_undone_back_to_the_original_picture(self):
        original = artwork()
        stamped = blend(original)
        before = box_error(stamped, original)
        self.assertGreater(before, 3.0)

        result = watermark.clean_bytes(as_png(stamped), ".png")

        self.assertTrue(result.found)
        self.assertGreater(result.changed, 0)
        self.assertLess(box_error(to_array(result.data), original), before / 3.0)

    def test_nothing_outside_the_logo_box_is_touched(self):
        payload = as_png(blend(artwork()))

        result = watermark.clean_bytes(payload, ".png")

        cleaned, stamped = to_array(result.data), to_array(payload)
        height, width = cleaned.shape[:2]
        x, y = width - MARGIN - 48, height - MARGIN - 48
        outside = np.ones(cleaned.shape[:2], dtype=bool)
        outside[y:y + 48, x:x + 48] = False
        self.assertTrue(np.array_equal(cleaned[outside], stamped[outside]))

    def test_a_new_margin_takes_over_once_enough_pictures_agree(self):
        """Lề 41 không có trong danh mục engine, cũng không phải lề đã nhớ.

        Một ảnh chỉ vào đó thì chưa đủ — chi tiết của tranh cũng khớp được một
        lần. Đủ ``VOTES_TO_LEARN`` ảnh cùng chỉ một chỗ thì đó là dấu thật.
        """
        pictures = [artwork(seed=seed) for seed in (11, 12, 13, 14)]
        results = [watermark.clean_bytes(as_png(blend(one, margin=41, gain=0.6)),
                                         ".png") for one in pictures]

        # Ảnh đầu mới một phiếu: vẫn xoá ở lề đã biết của khổ này, không nhảy.
        self.assertIn("lề 73px", results[0].note)
        self.assertIn("lề 41px", results[-1].note)
        self.assertLess(
            box_error(to_array(results[-1].data), pictures[-1], margin=41), 1.5)

    def test_a_white_corner_is_reported_done_with_nothing_changed(self):
        """Trộn trắng lên trắng vẫn ra trắng: không mất gì, cũng không xoá gì."""
        white = np.full((HEIGHT, WIDTH, 3), 255.0)
        payload = as_png(blend(white))

        result = watermark.clean_bytes(payload, ".png")

        self.assertTrue(result.found)
        self.assertEqual(result.changed, 0)
        self.assertIs(result.data, payload)     # không mã hoá lại lần nào

    def test_a_jpeg_keeps_its_extension_and_its_file_size(self):
        buffer = io.BytesIO()
        Image.fromarray(np.rint(blend(artwork())).astype(np.uint8)).save(
            buffer, format="JPEG", quality=88)
        payload = buffer.getvalue()

        result = watermark.clean_bytes(payload, ".jpg")

        self.assertEqual(result.suffix, ".jpg")
        self.assertEqual(Image.open(io.BytesIO(result.data)).format, "JPEG")
        self.assertLess(abs(len(result.data) - len(payload)) / len(payload), 0.25)


# ------------------------------------------------- bố cục đã học ---------
class LayoutMemoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._memory = IsolatedMemory()
        self.memory = self._memory.__enter__()
        self.addCleanup(self._memory.__exit__, None, None, None)
        # Khổ lạ: không có trong bảng đo sẵn, phải tự học từ chính lô ảnh.
        self.size = (WIDTH + 8, HEIGHT)

    def artwork(self, seed: int = 3) -> np.ndarray:
        rng = np.random.default_rng(seed)
        yy, xx = np.mgrid[0:self.size[1], 0:self.size[0]]
        base = 160.0 + 35.0 * np.sin(xx / 200.0) + 25.0 * np.cos(yy / 170.0)
        canvas = np.repeat(base[:, :, None], 3, axis=2)
        return np.clip(canvas + rng.normal(0.0, 1.5, canvas.shape), 0.0, 255.0)

    def busy_corner(self) -> np.ndarray:
        """Tranh mà góc dưới–phải là nét đen trắng chi chít: không đo nổi gì."""
        canvas = self.artwork(seed=99)
        yy, xx = np.mgrid[0:self.size[1], 0:self.size[0]]
        stripes = np.where(((xx // 3) + (yy // 3)) % 2 == 0, 12.0, 243.0)
        corner = (xx > self.size[0] - 220) & (yy > self.size[1] - 220)
        return np.where(corner[:, :, None], stripes[:, :, None], canvas)

    def teach(self, margin: int = 57) -> None:
        """Cho lô ăn đủ số ảnh đọc được để nó chốt bố cục."""
        for seed in range(watermark.VOTES_TO_LEARN + 1):
            watermark.clean_bytes(
                as_png(blend(self.artwork(seed), margin=margin)), ".png")

    def test_an_unknown_size_is_learned_once_enough_pictures_agree(self):
        self.assertIsNone(self.memory.get(*self.size))

        self.teach()

        learned = self.memory.get(*self.size)
        self.assertIsNotNone(learned)
        self.assertEqual(learned.margin, 57)

    def test_a_busy_corner_is_cleaned_using_what_the_batch_taught(self):
        """Góc rối không đo nổi, nhưng cùng lô thì cùng ô watermark."""
        busy = self.busy_corner()
        stamped = blend(busy, margin=57)
        before = watermark.clean_bytes(as_png(stamped), ".png")
        self.assertFalse(before.found)          # chưa ảnh nào dạy được gì

        self.teach()
        after = watermark.clean_bytes(as_png(stamped), ".png")

        self.assertTrue(after.found)
        self.assertLess(box_error(to_array(after.data), busy, margin=57), 1.5)

    def test_pictures_skipped_before_the_layout_was_known_are_redone(self):
        with tempfile.TemporaryDirectory() as tmp:
            busy = self.busy_corner()
            path = pathlib.Path(tmp) / "1.png"
            path.write_bytes(as_png(blend(busy, margin=57)))
            result = watermark.clean_bytes(path.read_bytes(), ".png")
            self.assertFalse(result.found)
            watermark.defer(path, result.size)

            self.teach()                        # cả lô dạy ra bố cục…
            done = watermark.retry_deferred(deep=False)   # …rồi mới quét bù

            self.assertEqual(done, 1)
            self.assertLess(
                box_error(to_array(path.read_bytes()), busy, margin=57), 1.5)


# ------------------------------------------- đường API (Flow Fast) -------
class FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.status = 200
        self._body = body
        self.headers = {"content-type": "image/png"}

    async def body(self) -> bytes:
        return self._body


class ApiDownloadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._memory = IsolatedMemory()
        self._memory.__enter__()
        self.addCleanup(self._memory.__exit__, None, None, None)
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.original = artwork()
        self.payload = as_png(blend(self.original))
        self.driver = FlowApiDriver(None)
        self.driver._min_media_bytes = media_guard.min_media_bytes(1)
        self.driver._clean_watermark = True

        async def fetch(url, **kwargs):
            return FakeResponse(self.payload)

        self.driver._fetch = fetch

    async def download(self, *, video: bool = False) -> str | None:
        job = _Job(1, "prompt", {"name": "m1", "fifeUrl": "https://x/y"}, 1)
        return await self.driver._download(
            job, job.entry, self.tmp, "Flow 001", video=video)

    async def test_the_numbered_file_is_already_clean_when_it_appears(self):
        path = await self.download()

        self.assertEqual(pathlib.Path(path).name, "1.png")
        self.assertLess(box_error(to_array(pathlib.Path(path).read_bytes()),
                                  self.original), 1.5)

    async def test_video_is_never_run_through_the_watermark_remover(self):
        calls = []
        original = watermark.clean_bytes

        def spy(raw, suffix):
            calls.append(suffix)
            return original(raw, suffix)

        watermark.clean_bytes = spy
        self.addCleanup(setattr, watermark, "clean_bytes", original)

        await self.download(video=True)

        self.assertEqual(calls, [])

    async def test_turning_the_option_off_leaves_the_bytes_alone(self):
        self.driver._clean_watermark = False

        path = await self.download()

        self.assertEqual(pathlib.Path(path).read_bytes(), self.payload)


# ------------------------------------- đường công cụ (Flow công cụ) ------
class FakeDownload:
    """Bản download của Playwright, có ghi lại nó được bảo ghi vào đâu."""

    def __init__(self, name: str, payload: bytes, seen: list[str]) -> None:
        self.suggested_filename = name
        self._payload = payload
        self._seen = seen

    async def save_as(self, path: str) -> None:
        self._seen.append(pathlib.Path(path).name)
        pathlib.Path(path).write_bytes(self._payload)


class ToolDownloadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._memory = IsolatedMemory()
        self._memory.__enter__()
        self.addCleanup(self._memory.__exit__, None, None, None)
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.original = artwork()
        self.payload = as_png(blend(self.original))
        self.driver = FlowBatchMediaDriver(None)
        self.driver._min_media_bytes = media_guard.min_media_bytes(1)
        self.driver._clean_watermark = True
        self.written: list[str] = []

    async def drain(self, name: str = "1.png") -> dict[int, str]:
        queue: asyncio.Queue = asyncio.Queue()
        queue.put_nowait(FakeDownload(name, self.payload, self.written))
        saved: dict[int, str] = {}
        await self.driver.drain_downloads(queue, saved, self.tmp, "Flow 001")
        return saved

    async def test_the_browser_never_writes_straight_to_the_numbered_name(self):
        """Tên số chỉ xuất hiện SAU khi đã xoá xong — không có cửa sổ hở."""
        saved = await self.drain()

        self.assertEqual(self.written, [".1.dang-tai.png"])
        self.assertEqual(pathlib.Path(saved[1]).name, "1.png")
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["1.png"])

    async def test_the_saved_picture_has_the_watermark_removed(self):
        saved = await self.drain()

        self.assertLess(
            box_error(to_array(pathlib.Path(saved[1]).read_bytes()),
                      self.original), 1.5)

    async def test_a_broken_download_leaves_no_staging_file_behind(self):
        self.driver._min_media_bytes = media_guard.min_media_bytes(10_000)

        saved = await self.drain()

        self.assertEqual(saved, {})
        self.assertEqual(list(self.tmp.iterdir()), [])


# ------------------------------------------------- bật/tắt theo model ----
class ModelGateTests(unittest.TestCase):
    def test_only_image_models_switch_the_remover_on(self):
        for label, wanted in (("Nano Banana 2", True),
                              ("Nano Banana Pro", True),
                              ("Veo 3.1 - Lite", False),
                              ("Omni Flash", False)):
            driver = FlowApiDriver(None)
            kind, _ = driver._resolve_model(label)
            self.assertEqual(kind == "image", wanted, label)


if __name__ == "__main__":
    unittest.main()
