"""Node Flow phải LÀM XONG, không được trả về một mục lỗi.

Sau khi lô chính chạy hết, mọi thứ còn thiếu được gom về một chỗ và chia theo
NGUYÊN NHÂN, rồi node bước vào vòng phục hồi:

* lỗi do CHỮ trong prompt (bộ lọc nội dung, 404) đi qua GPT để viết lại — mỗi
  vòng một lần, mỗi vòng một mức mạnh tay hơn;
* lỗi hạ tầng ("hết lượt") giữ nguyên prompt, vì sửa chữ một prompt vốn không
  sai chỉ làm hỏng ý tưởng mà chẳng gỡ được reCAPTCHA/IP;
* xong xuôi mới đóng HẲN mọi profile Flow, chờ, mở lại và nạp toàn bộ phần
  thiếu chạy tiếp;
* số nào vẫn lỗi thì được thử thêm vài lượt nữa với chế độ ép đổi IP;
* còn thiếu thì lặp lại vòng đó, tới khi đủ hoặc người dùng bấm Dừng.
"""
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


class FakeBrowser:
    def __init__(self, context: FakeContext) -> None:
        self.contexts = [context]


class FakeHub:
    def __init__(self) -> None:
        self.context = FakeContext()
        self.browser = FakeBrowser(self.context)

    async def connect(self, cdp_url: str):
        return self.browser


class FakeDb:
    """Chỉ đủ để vòng phục hồi biết phải đóng những profile Flow nào."""

    def __init__(self, profiles) -> None:
        self._profiles = profiles

    def list_profiles(self):
        return list(self._profiles)


def flow_profile(pid: str, name: str):
    return SimpleNamespace(id=pid, name=name, supports=lambda role: True)


class RoundDriver:
    """Driver giả có kịch bản theo LƯỢT GỌI, không theo profile.

    Mỗi phần tử ``plan`` mô tả một lượt: ``"ok"``, ``"blocked"`` (Google chặn vì
    nội dung), ``"none"`` (không ra file, lỗi hạ tầng).
    """

    plan: list[str] = []
    calls: list[dict] = []

    def __init__(self, page, **kwargs):
        self.page = page
        self.blocked: dict = {}
        self.terminal_errors: dict = {}

    async def run(self, *, profile_id, profile_name, prompts, output_folder,
                  options, character_images=None, warm=False, **kwargs):
        numbers = [number for number, _ in prompts]
        index = len(type(self).calls)
        behaviour = (type(self).plan[index]
                     if index < len(type(self).plan) else "ok")
        type(self).calls.append({
            "profile": profile_name,
            "numbers": numbers,
            "prompts": {number: prompt for number, prompt in prompts},
            "fail_streak_rotate": options.get("fail_streak_rotate"),
            "behaviour": behaviour,
        })

        saved: dict[int, str] = {}
        if behaviour == "ok":
            for number in numbers:
                path = pathlib.Path(output_folder) / f"{number}.mp4"
                path.write_bytes(REAL_MEDIA)
                saved[number] = str(path)
        elif behaviour == "blocked":
            self.blocked = {
                number: "PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED"
                for number in numbers}
        return saved


def make_executor(tmp: pathlib.Path, profiles, *, rounds: int = 2,
                  ip_rotations: int = 0):
    cfg = AppConfig()
    cfg.flow.profile_start_stagger_seconds = 0.0
    cfg.flow.profile_reopen_delay_seconds = 0.0
    cfg.flow.close_profile_after_done = False
    cfg.flow.idle_close_grace_seconds = 0.0
    cfg.flow.max_profile_restarts = 1
    cfg.flow.max_recovery_rounds = rounds
    cfg.flow.recovery_close_wait_seconds = 0.0
    cfg.flow.recovery_ip_rotations = ip_rotations
    cfg.gpm.auto_close_after_done = False
    gpm = FakeGpm()
    ex = WorkflowExecutor(FakeDb(profiles), gpm, FakeProfileManager(), cfg,
                          SimpleNamespace(), FakeHub())
    ex._flow_output_dir = lambda item, block: tmp        # type: ignore[assignment]
    ex._flow_character_images = lambda block: []         # type: ignore[assignment]
    ex._resolve_flow_pool = lambda: list(profiles)       # type: ignore[assignment]
    return ex, gpm


def run_flow(ex, prompts: list[str]):
    item = SimpleNamespace(id="item-1", name="Item 1", output_dir=None)
    block = SimpleNamespace(id="blk-rec-1", params={"create_new_project": True},
                            type=BlockType.FLOW_FAST)
    return asyncio.run(ex._run_flow_stage_packets(
        item, block, [StageOutput("\n".join(prompts))]))


class FlowRecoveryRoundTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        RoundDriver.plan = []
        RoundDriver.calls = []
        self.addCleanup(self._tmp.cleanup)

    def test_infrastructure_failure_closes_every_profile_then_finishes(self):
        """Lỗi hạ tầng: đóng hết profile, mở lại, chạy lại — và node XONG."""
        profiles = [flow_profile("p1", "Flow"), flow_profile("p2", "Flow 001")]
        ex, gpm = make_executor(self.tmp, profiles)
        # Lô chính: cả hai profile về tay không. Vòng phục hồi: chạy được.
        RoundDriver.plan = ["none", "none", "none", "ok"]

        with patch.object(executor_module, "FlowApiDriver", RoundDriver):
            packets = run_flow(ex, ["a", "b"])

        self.assertEqual(len(packets), 2)
        # Cả hai profile Flow đều bị đóng hẳn trước lượt chạy lại, không chỉ
        # profile nào đang lỗi.
        self.assertEqual(set(gpm.closed), {"p1", "p2"})
        self.assertTrue((self.tmp / "1.mp4").exists())
        self.assertTrue((self.tmp / "2.mp4").exists())

    def test_content_filter_goes_through_gpt_before_the_profiles_reopen(self):
        """Bộ lọc nội dung: prompt được GPT viết lại rồi mới chạy lại."""
        profiles = [flow_profile("p1", "Flow")]
        ex, _gpm = make_executor(self.tmp, profiles)
        RoundDriver.plan = ["blocked", "ok"]
        seen: list[tuple[int, dict]] = []

        async def rewrite(_item, _block, output_dir, rows, *, round_index=1):
            seen.append((round_index, dict(rows)))
            audit = pathlib.Path(output_dir) / "failed.txt"
            safe = pathlib.Path(output_dir) / "safe.txt"
            audit.write_text("audit", encoding="utf-8")
            safe.write_text("safe", encoding="utf-8")
            return {1: "a calm fictional scene"}, audit, safe

        with patch.object(executor_module, "FlowApiDriver", RoundDriver), \
                patch.object(ex, "_rewrite_failed_flow_prompts", new=rewrite):
            packets = run_flow(ex, ["unsafe celebrity scene"])

        self.assertEqual(len(packets), 1)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], 1)
        self.assertIn("PROMINENT_PEOPLE", seen[0][1][1][1])
        # Lượt chạy lại cầm bản GPT vừa viết, không phải prompt gốc.
        self.assertEqual(RoundDriver.calls[1]["prompts"][1],
                         "a calm fictional scene")

    def test_each_round_asks_gpt_again_with_a_higher_round_number(self):
        """Bản đã sửa vẫn bị chặn thì vòng sau viết lại lần nữa, mạnh tay hơn."""
        profiles = [flow_profile("p1", "Flow")]
        ex, _gpm = make_executor(self.tmp, profiles, rounds=2)
        RoundDriver.plan = ["blocked", "blocked", "ok"]
        rounds: list[int] = []

        async def rewrite(_item, _block, output_dir, rows, *, round_index=1):
            rounds.append(round_index)
            audit = pathlib.Path(output_dir) / f"failed{round_index}.txt"
            safe = pathlib.Path(output_dir) / f"safe{round_index}.txt"
            audit.write_text("audit", encoding="utf-8")
            safe.write_text("safe", encoding="utf-8")
            return {1: f"safe variant {round_index}"}, audit, safe

        with patch.object(executor_module, "FlowApiDriver", RoundDriver), \
                patch.object(ex, "_rewrite_failed_flow_prompts", new=rewrite):
            packets = run_flow(ex, ["unsafe celebrity scene"])

        self.assertEqual(len(packets), 1)
        self.assertEqual(rounds, [1, 2])
        self.assertEqual(RoundDriver.calls[-1]["prompts"][1], "safe variant 2")

    def test_leftovers_get_ip_rotation_passes_after_the_plain_retry(self):
        """Lượt chạy lại trơn không ăn thua thì tới lượt ép đổi IP."""
        profiles = [flow_profile("p1", "Flow")]
        ex, _gpm = make_executor(self.tmp, profiles, rounds=1, ip_rotations=2)
        # Mọi lượt trước lượt đổi IP đều về tay không.
        RoundDriver.plan = ["none"] * 4 + ["ok"]

        with patch.object(executor_module, "FlowApiDriver", RoundDriver):
            packets = run_flow(ex, ["a"])

        self.assertEqual(len(packets), 1)
        rotate_flags = [call["fail_streak_rotate"] for call in RoundDriver.calls]
        # Lượt chạy lại "trơn" đi trước; ép đổi IP chỉ xuất hiện sau nó.
        self.assertIn(1, rotate_flags)
        self.assertNotIn(1, rotate_flags[:3])

    def test_round_ceiling_still_reports_what_is_missing(self):
        """Đặt trần vòng thì node vẫn được phép chịu thua và nói rõ lý do."""
        profiles = [flow_profile("p1", "Flow")]
        ex, _gpm = make_executor(self.tmp, profiles, rounds=1)
        RoundDriver.plan = ["none"] * 10

        with patch.object(executor_module, "FlowApiDriver", RoundDriver):
            with self.assertRaises(RuntimeError) as caught:
                run_flow(ex, ["a"])

        message = str(caught.exception)
        self.assertIn("thiếu 1 output", message)
        self.assertIn("vòng phục hồi", message)


if __name__ == "__main__":
    unittest.main()
