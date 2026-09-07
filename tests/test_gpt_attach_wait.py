"""Node GPT phải CHỜ tệp đính kèm tải xong thật rồi mới gửi prompt.

Bệnh cũ (đo trên chatgpt.com ngày 07/09/2026): hàm kiểm tra "đã đính kèm xong
chưa" đếm ``[data-testid*="file"]`` trên toàn trang, mà ChatGPT có sẵn phần tử
``data-testid="accounts-profile-button"`` — chữ "pro-FILE" khớp luôn. Trang vừa
mở, chưa đính kèm gì, hàm đã trả TRUE; vòng chờ thoát ngay vòng đầu và prompt
bay đi sau 600ms trong khi tệp 2 MB còn đang tải (đo thật: mất ~15 giây). GPT
nhận câu hỏi không kèm tệp và vẫn trả lời bình thường, nên hỏng mà không ai
thấy hỏng.
"""
import asyncio
import pathlib
import tempfile
import unittest
from unittest.mock import AsyncMock

from app.automation.element_store import ElementStore
from app.automation.platforms.gpt import GptDriver


class FakeInput:
    def __init__(self):
        self.uploaded: list[list[str]] = []

    async def set_input_files(self, paths):
        self.uploaded.append(list(paths))


class FakePage:
    """Trang ChatGPT giả: ``states`` là chuỗi trạng thái composer trả lần lượt."""

    def __init__(self, states):
        self.states = list(states)
        self.url = "https://chatgpt.com/"
        self.evaluated = 0
        self.expected_args: list[int] = []
        self.waited_ms = 0

    def locator(self, selector):
        raise AssertionError(f"không được dùng locator ở đây: {selector}")

    async def evaluate(self, script, arg=None):
        self.evaluated += 1
        self.expected_args.append(arg)
        if len(self.states) > 1:
            return self.states.pop(0)
        return self.states[0]

    async def wait_for_timeout(self, ms):
        self.waited_ms += ms


def make_driver(page):
    driver = GptDriver(page, ElementStore())
    driver.dismiss_rate_limit_dialog = AsyncMock(return_value=False)
    driver.try_resolve = AsyncMock(return_value=FakeInput())
    return driver


def state(*, tiles=0, busy=0, send=False, expected=1):
    return {"ready": busy == 0 and tiles >= expected,
            "tiles": tiles, "busy": busy, "send": send}


def temp_files(count: int, size: int = 32) -> list[str]:
    made = []
    folder = pathlib.Path(tempfile.mkdtemp())
    for index in range(count):
        path = folder / f"dinh_kem_{index}.txt"
        path.write_bytes(b"x" * size)
        made.append(str(path))
    return made


class AttachWaitTests(unittest.IsolatedAsyncioTestCase):

    async def test_it_waits_while_the_upload_ring_is_still_spinning(self):
        # Vòng tiến trình trong ô nhập = còn đang tải. Thấy nó thì không được về.
        paths = temp_files(1)
        page = FakePage([
            state(tiles=1, busy=1),      # đang tải
            state(tiles=1, busy=1),
            state(tiles=1, busy=0),      # xong
        ])
        await make_driver(page)._attach_files(paths)
        self.assertEqual(page.evaluated, 3)

    async def test_it_waits_until_every_file_has_a_chip(self):
        # Gửi 2 tệp mà mới thấy 1 thẻ là mới lên được một nửa.
        paths = temp_files(2)
        page = FakePage([
            state(tiles=1, busy=0, expected=2),
            state(tiles=2, busy=0, expected=2),
        ])
        await make_driver(page)._attach_files(paths)
        self.assertEqual(page.evaluated, 2)
        self.assertEqual(page.expected_args, [2, 2])

    async def test_an_empty_composer_is_never_mistaken_for_a_finished_upload(self):
        # Đúng cảnh gây bệnh: chưa có thẻ tệp nào nhưng nút Gửi đang bật.
        paths = temp_files(1)
        page = FakePage([
            state(tiles=0, busy=0, send=True),
            state(tiles=0, busy=0, send=True),
            state(tiles=1, busy=0),
        ])
        await make_driver(page)._attach_files(paths)
        self.assertEqual(page.evaluated, 3)

    async def test_it_gives_up_loudly_instead_of_sending_in_silence(self):
        paths = temp_files(1)
        page = FakePage([state(tiles=1, busy=1)])     # tải mãi không xong
        driver = make_driver(page)
        clock = iter([0.0] + [i * 10.0 for i in range(1, 200)])
        import app.automation.platforms.gpt as gpt_module
        real_time = gpt_module.time.time
        gpt_module.time.time = lambda: next(clock)
        try:
            with self.assertRaisesRegex(RuntimeError, "chưa tải xong"):
                await driver._attach_files(paths)
        finally:
            gpt_module.time.time = real_time

    async def test_the_wait_budget_grows_with_the_payload(self):
        small = temp_files(1, size=1024)
        big = temp_files(1, size=8 * 1_048_576)
        seen: list[str] = []

        async def run(paths):
            page = FakePage([state(tiles=1, busy=0)])
            driver = make_driver(page)
            driver.log.info = lambda msg, *args: seen.append(msg % args)
            await driver._attach_files(paths)

        await run(small)
        await run(big)
        self.assertIn("chờ tối đa 45s", seen[0])
        self.assertIn("chờ tối đa 205s", seen[2])

    async def test_enabled_send_without_attachment_never_sends_prompt(self):
        paths = temp_files(1, size=4096)
        page = FakePage([state(tiles=0, busy=0, send=True)])
        driver = make_driver(page)
        driver.fill_editor = AsyncMock()
        from unittest.mock import patch
        clock = iter([0.0] + [i * 10.0 for i in range(1, 200)])
        with patch("app.automation.platforms.gpt.time.time", side_effect=lambda: next(clock)):
            with self.assertRaisesRegex(RuntimeError, "chưa tải xong"):
                await driver.send_prompt("Read attached file", attachments=paths)
        driver.fill_editor.assert_not_awaited()

    async def test_nothing_happens_when_there_is_nothing_to_attach(self):
        page = FakePage([state(tiles=0, busy=0)])
        await make_driver(page)._attach_files([])
        self.assertEqual(page.evaluated, 0)


class ReadyPredicateTests(unittest.TestCase):
    """Chốt lại đúng cái selector đã gây ra bệnh."""

    def test_it_does_not_match_the_account_profile_button(self):
        # "accounts-profile-button" CHỨA chữ "file". Một selector lỏng như
        # [data-testid*="file"] là khớp trúng nó trên mọi trang ChatGPT.
        self.assertNotIn('[data-testid*="file"]', GptDriver._ATTACH_READY_JS)

    def test_it_only_looks_inside_the_composer_form(self):
        self.assertIn("closest('form')", GptDriver._ATTACH_READY_JS)

    def test_it_reports_the_numbers_the_caller_logs(self):
        for field in ("ready", "tiles", "busy", "send"):
            self.assertIn(field, GptDriver._ATTACH_READY_JS)


if __name__ == "__main__":
    unittest.main()
