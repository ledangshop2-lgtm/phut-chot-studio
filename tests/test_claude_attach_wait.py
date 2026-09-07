"""Node Claude phải CHỜ tệp đính kèm hiện đủ thẻ rồi mới gửi prompt.

Bệnh cũ (đo trên claude.ai/new ngày 07/09/2026): ``_THUMBNAILS_JS`` đếm cả
``[data-testid*="file"]``, mà ô nhập của Claude luôn có sẵn
``input[data-testid="file-upload"]`` — chính cái input dùng để upload. Ô nhập
trống mà hàm đã trả về 1, nên vòng chờ so ``>= len(paths)`` thoát ngay vòng đầu
với mọi lần gửi MỘT tệp — lần nào cũng thế, không phải thỉnh thoảng.
"""
import pathlib
import tempfile
import unittest
from unittest.mock import AsyncMock

from app.automation.element_store import ElementStore
from app.automation.platforms.claude import ClaudeDriver


class FakeInput:
    def __init__(self):
        self.uploaded: list[list[str]] = []

    async def set_input_files(self, paths):
        self.uploaded.append(list(paths))


class FakePage:
    def __init__(self, counts):
        self.counts = list(counts)
        self.url = "https://claude.ai/new"
        self.evaluated = 0

    async def evaluate(self, script, arg=None):
        self.evaluated += 1
        if len(self.counts) > 1:
            return self.counts.pop(0)
        return self.counts[0]

    async def wait_for_timeout(self, ms):
        pass


def make_driver(page):
    driver = ClaudeDriver(page, ElementStore())
    driver.try_resolve = AsyncMock(return_value=FakeInput())
    return driver


def temp_files(count: int) -> list[str]:
    folder = pathlib.Path(tempfile.mkdtemp())
    made = []
    for index in range(count):
        path = folder / f"dinh_kem_{index}.txt"
        path.write_bytes(b"x" * 32)
        made.append(str(path))
    return made


class ClaudeAttachWaitTests(unittest.IsolatedAsyncioTestCase):

    async def test_it_waits_for_the_thumbnail_of_a_single_file(self):
        # Đúng cảnh gây bệnh: một tệp, ô nhập chưa có thẻ nào.
        page = FakePage([0, 0, 1])
        await make_driver(page)._attach_files(temp_files(1))
        self.assertEqual(page.evaluated, 3)

    async def test_it_waits_for_every_thumbnail(self):
        page = FakePage([0, 1, 2])
        await make_driver(page)._attach_files(temp_files(2))
        self.assertEqual(page.evaluated, 3)

    async def test_it_gives_up_loudly_instead_of_sending_in_silence(self):
        page = FakePage([0])
        driver = make_driver(page)
        warnings: list[str] = []
        driver.log.warning = lambda msg, *args: warnings.append(msg % args)
        import app.automation.platforms.claude as claude_module
        clock = iter([0.0] + [i * 20.0 for i in range(1, 500)])

        class FakeLoop:
            def time(self):
                return next(clock)

        real_get = claude_module.asyncio.get_event_loop
        claude_module.asyncio.get_event_loop = lambda: FakeLoop()
        try:
            await driver._attach_files(temp_files(1))
        finally:
            claude_module.asyncio.get_event_loop = real_get
        self.assertTrue(any("thẻ tệp" in line for line in warnings), warnings)


class ThumbnailPredicateTests(unittest.TestCase):

    def test_it_does_not_count_the_hidden_upload_input(self):
        # input[data-testid="file-upload"] CHỨA chữ "file"; một selector lỏng
        # như [data-testid*="file"] là đếm trúng nó ngay cả khi ô nhập trống.
        self.assertNotIn('[data-testid*="file"]', ClaudeDriver._THUMBNAILS_JS)

    def test_it_counts_the_real_thumbnail_testid(self):
        self.assertIn('[data-testid="file-thumbnail"]',
                      ClaudeDriver._THUMBNAILS_JS)

    def test_the_remove_button_fallback_anchors_at_the_start(self):
        # "Remove" ở giữa nhãn khớp cả những nút không liên quan; neo đầu chuỗi.
        self.assertIn('aria-label^="Remove "', ClaudeDriver._THUMBNAILS_JS)


if __name__ == "__main__":
    unittest.main()
