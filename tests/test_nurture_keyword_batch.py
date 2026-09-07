"""Năm kênh nuôi song song = MỘT lời gọi Groq xin từ khoá, không phải năm.

Trước đây mỗi phiên tự hỏi Groq lúc kho từ khoá của kênh đó cạn. Năm phiên mở
gần như cùng lúc nghĩa là năm request giống hệt nhau bắn đi trong vài giây —
vừa ăn rate-limit vừa bắt mỗi phiên ngồi chờ lượt của mình.

Giờ vòng nền nạp kho TRƯỚC khi mở phiên: nhóm kênh sắp chạy đi chung một
request, kết quả rơi vào ``keywords_json`` của từng kênh, và phiên chỉ việc lấy
ra dùng.

Ba điều được chốt ở đây:

* một request cho cả nhóm, và mỗi kênh nhận đúng danh sách của mình;
* kênh còn đủ từ khoá thì không bị hỏi lại — kho là bền, không phải hỏi mỗi lượt;
* Groq hỏng cả lô cũng không làm hỏng phiên nào: kênh vào phiên vẫn có đường
  sinh lẻ như cũ.
"""
import asyncio
import json
import unittest
from types import SimpleNamespace

from app.core.config import AppConfig
from app.nurture import prompts as prompts_module
from app.nurture.groq_client import GroqError
from app.nurture.prompts import generate_keywords_batch
from app.nurture.runner import NurtureRunner


class FakeDb:
    def __init__(self, channels) -> None:
        self.channels = {row["id"]: dict(row) for row in channels}
        self.logs: list[tuple] = []

    def list_nurture_channels(self, enabled_only=False):
        return [dict(row) for row in self.channels.values()]

    def update_nurture_channel(self, channel_id, **fields):
        self.channels[channel_id].update(fields)

    def add_nurture_log(self, channel_id, kind, **fields):
        self.logs.append((channel_id, kind, fields))

    def list_profiles(self):
        return []


class FakeGroq:
    """Ghi lại từng request để đếm xem có đúng một lượt gọi hay không."""

    def __init__(self, reply=None, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.reply = reply
        self.error = error

    async def chat_json(self, system, user, **kw):
        self.calls.append((system, user, kw))
        if self.error is not None:
            raise self.error
        return self.reply


def channels(count: int, *, keywords=None) -> list[dict]:
    rows = []
    for index in range(1, count + 1):
        rows.append({
            "id": f"c{index}",
            "profile_id": f"p{index}",
            "profile_name": f"yt 00{index}",
            "country": "US" if index % 2 else "KR",
            "language": "" if index % 2 else "Tiếng Hàn",
            "topic": f"chủ đề {index}",
            "keywords_json": json.dumps(keywords or [], ensure_ascii=False),
            "next_run_at": 0,
        })
    return rows


def build(rows, groq) -> NurtureRunner:
    cfg = AppConfig()
    cfg.nurture.max_parallel_channels = 5
    cfg.nurture.keywords_per_batch = 6
    runner = NurtureRunner(FakeDb(rows), SimpleNamespace(), SimpleNamespace(),
                           cfg, hub=SimpleNamespace())
    runner.groq = groq
    return runner


class KeywordBatchPromptTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_call_carries_every_channel_and_its_own_language(self):
        groq = FakeGroq(reply={"1": ["alpha one", "alpha two"],
                               "2": ["베타 하나", "베타 둘"]})
        result = await generate_keywords_batch(groq, [
            {"id": "c1", "topic": "wild documentary", "country": "US",
             "language": ""},
            {"id": "c2", "topic": "우주", "country": "KR",
             "language": "Tiếng Hàn"},
        ], count=2)

        self.assertEqual(len(groq.calls), 1, "hai kênh phải đi chung 1 request")
        _system, user, kwargs = groq.calls[0]
        self.assertIn("[KÊNH 1]", user)
        self.assertIn("[KÊNH 2]", user)
        self.assertIn("wild documentary", user)
        self.assertIn("Tiếng Hàn", user)
        # Trần token mặc định (512) chỉ đủ một kênh; lô phải tự nới ra.
        self.assertGreater(int(kwargs.get("max_tokens") or 0), 512)
        self.assertEqual(set(result), {"c1", "c2"})
        self.assertEqual(sorted(result["c1"]), ["alpha one", "alpha two"])

    async def test_a_channel_the_model_skipped_is_left_out_not_faked(self):
        groq = FakeGroq(reply={"1": ["alpha one"]})
        result = await generate_keywords_batch(groq, [
            {"id": "c1", "topic": "a", "country": "US", "language": ""},
            {"id": "c2", "topic": "b", "country": "US", "language": ""},
        ], count=2)

        self.assertEqual(set(result), {"c1"})

    async def test_a_non_object_reply_is_an_error_not_silent_garbage(self):
        groq = FakeGroq(reply=["alpha one", "alpha two"])
        with self.assertRaises(GroqError):
            await generate_keywords_batch(
                groq, [{"id": "c1", "topic": "a", "country": "US",
                        "language": ""}], count=2)


class KeywordPoolRefillTests(unittest.IsolatedAsyncioTestCase):
    async def test_five_hungry_channels_cost_exactly_one_request(self):
        rows = channels(5)
        groq = FakeGroq(reply={str(i): [f"kw {i}-{n}" for n in range(1, 7)]
                               for i in range(1, 6)})
        runner = build(rows, groq)

        filled = await runner.refill_keyword_pools()

        self.assertEqual(filled, 5)
        self.assertEqual(len(groq.calls), 1)
        for index in range(1, 6):
            pool = json.loads(runner.db.channels[f"c{index}"]["keywords_json"])
            self.assertEqual(len(pool), 6)
            self.assertTrue(all(word.startswith(f"kw {index}-") for word in pool))

    async def test_a_channel_with_a_full_pool_is_not_asked_again(self):
        stocked = [f"còn {n}" for n in range(1, 9)]
        rows = channels(2, keywords=stocked)
        rows[0]["keywords_json"] = "[]"          # chỉ kênh này còn thiếu
        groq = FakeGroq(reply={"1": ["kw a", "kw b", "kw c",
                                     "kw d", "kw e", "kw f"]})
        runner = build(rows, groq)

        filled = await runner.refill_keyword_pools()

        self.assertEqual(filled, 1)
        self.assertEqual(len(groq.calls), 1)
        _system, user, _kw = groq.calls[0]
        self.assertIn("[KÊNH 1]", user)
        self.assertNotIn("[KÊNH 2]", user, "kênh còn đủ kho không được hỏi lại")
        self.assertEqual(json.loads(runner.db.channels["c2"]["keywords_json"]),
                         stocked)

    async def test_the_batch_never_grows_past_the_lot_ceiling(self):
        rows = channels(12)
        groq = FakeGroq(reply={str(i): [f"kw {i}"] for i in range(1, 13)})
        runner = build(rows, groq)
        runner.cfg.nurture.max_parallel_channels = 12

        await runner.refill_keyword_pools()

        # 12 kênh, trần 6 kênh/lô -> đúng 2 request, không phải 12.
        self.assertEqual(len(groq.calls), 2)

    async def test_a_failed_batch_leaves_the_session_path_untouched(self):
        rows = channels(3)
        groq = FakeGroq(error=GroqError("429 rate limit"))
        runner = build(rows, groq)

        filled = await runner.refill_keyword_pools()

        self.assertEqual(filled, 0)
        for index in range(1, 4):
            self.assertEqual(
                json.loads(runner.db.channels[f"c{index}"]["keywords_json"]), [])

    async def test_the_session_reads_the_pool_instead_of_calling_groq(self):
        rows = channels(1)
        groq = FakeGroq(reply={"1": [f"kw {n}" for n in range(1, 7)]})
        runner = build(rows, groq)
        await runner.refill_keyword_pools()

        async def boom(*args, **kwargs):
            raise AssertionError("phiên không được gọi Groq nữa")

        original = prompts_module.generate_keywords
        try:
            import app.nurture.runner as runner_module
            runner_module.generate_keywords = boom
            channel = runner.db.channels["c1"]
            used = await runner._keywords(channel, "English", budget_s=600.0)
        finally:
            import app.nurture.runner as runner_module
            runner_module.generate_keywords = original

        self.assertTrue(used)
        self.assertTrue(all(word.startswith("kw ") for word in used))


if __name__ == "__main__":
    unittest.main()
