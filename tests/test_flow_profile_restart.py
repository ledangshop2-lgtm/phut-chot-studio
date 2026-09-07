"""A broken Flow profile is closed and reopened, then its work is handed over.

Covers the recovery ladder added after a run where two of five profiles died
silently and 50 of 124 videos never arrived:

* a failing profile is closed COMPLETELY and started again (not just reloaded),
  up to ``flow.max_profile_restarts`` times;
* files an earlier attempt already downloaded are kept, so a restart only asks
  for the numbers that are still missing;
* a profile that never recovers hands its leftover prompts to the profiles that
  are still alive instead of failing the whole Flow node.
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

# Một "video" vài byte giờ bị chính app coi là hàng lỗi và xoá đi, nên driver
# giả phải ghi file vượt ngưỡng media thật (mặc định 100 KB).
REAL_MEDIA = b"video" * 30_000


class FakeProfileManager:
    def __init__(self) -> None:
        self.acquired: list[str] = []
        self.released: list[str] = []

    def acquire(self, profile_id: str) -> bool:
        self.acquired.append(profile_id)
        return True

    def release(self, profile_id: str, **kwargs) -> None:
        self.released.append(profile_id)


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


def make_executor(tmp: pathlib.Path, *, restarts: int = 5, redistribute: bool = True,
                  close_after_done: bool = False, close_grace: float = 0.0,
                  recovery_rounds: int = 1, persistent_recovery: bool = True):
    cfg = AppConfig()
    # Vòng phục hồi cuối node có test riêng (test_flow_recovery_rounds.py). Ở
    # đây nó bị hạ xuống đúng một vòng, không đổi IP và không chờ, để mỗi test
    # còn nhìn thấy tầng mà nó muốn kiểm: khởi động lại trong lượt, chuyền việc
    # giữa profile, và trần số lượt API.
    cfg.flow.persistent_recovery = persistent_recovery
    cfg.flow.max_recovery_rounds = recovery_rounds
    cfg.flow.recovery_close_wait_seconds = 0.0
    cfg.flow.recovery_ip_rotations = 0
    # Mặc định 0 cho nhóm test này: chúng nói về khởi động lại/chuyền việc, còn
    # khoảng nhịn trước khi đóng profile rảnh có test riêng.
    cfg.flow.idle_close_grace_seconds = close_grace
    cfg.flow.max_profile_restarts = restarts
    cfg.flow.redistribute_missing = redistribute
    cfg.flow.profile_start_stagger_seconds = 0.0
    cfg.flow.profile_reopen_delay_seconds = 0.0
    cfg.flow.close_profile_after_done = close_after_done
    cfg.gpm.auto_close_after_done = False
    gpm = FakeGpm()
    pm = FakeProfileManager()
    ex = WorkflowExecutor(SimpleNamespace(), gpm, pm, cfg, SimpleNamespace(), FakeHub())
    ex._flow_output_dir = lambda item, block: tmp            # type: ignore[assignment]
    ex._flow_character_images = lambda block: []             # type: ignore[assignment]
    return ex, gpm, pm


def run_flow(ex, prompts: list[str], profiles, *, fast: bool = False):
    ex._resolve_flow_pool = lambda: list(profiles)           # type: ignore[assignment]
    item = SimpleNamespace(id="item-1", name="Item 1", output_dir=None)
    block = SimpleNamespace(
        id="blk-1", params={"create_new_project": True},
        type=BlockType.FLOW_FAST if fast else BlockType.FLOW)
    inputs = [StageOutput("\n".join(prompts))]
    return asyncio.run(ex._run_flow_stage_packets(item, block, inputs))


class ScriptedDriver:
    """Stands in for FlowBatchMediaDriver: fails on cue, writes real files."""

    plan: dict = {}
    output_dir: pathlib.Path = pathlib.Path(".")
    calls: list[tuple[str, list[int]]] = []
    completed: list[str] = []
    gate: dict = {}                 # profile -> wait for N other profiles to finish
    wait_for_close: tuple | None = None   # (profile name, profile id it waits on)
    gpm = None

    def __init__(self, page, **kwargs):
        self.page = page
        self.blocked: dict = {}
        self.terminal_errors: dict = {}

    @staticmethod
    async def _wait_until(predicate, what: str, timeout: float = 5.0) -> None:
        waited = 0.0
        while not predicate():
            if waited >= timeout:
                raise RuntimeError(f"ScriptedDriver hết giờ chờ {what}")
            await asyncio.sleep(0.01)
            waited += 0.01

    async def run(self, *, profile_id, profile_name, prompts, output_folder,
                  options, character_images=None, warm=False):
        numbers = [number for number, _ in prompts]
        type(self).calls.append((profile_name, numbers))
        script = type(self).plan.get(profile_name, [])
        attempt = sum(1 for name, _ in type(self).calls if name == profile_name)
        behaviour = script[attempt - 1] if attempt <= len(script) else "ok"

        gate = type(self).gate.get(profile_name)
        if gate and attempt == 1:
            await self._wait_until(
                lambda: len(type(self).completed) >= gate,
                f"{gate} profile khác chạy xong")
        watched = type(self).wait_for_close
        if watched and watched[0] == profile_name:
            await self._wait_until(
                lambda: watched[1] in (type(self).gpm.closed if type(self).gpm else []),
                f"profile {watched[1]} được đóng")
        if behaviour == "hang":
            await asyncio.sleep(3600)

        saved: dict[int, str] = {}
        if behaviour == "ok":
            produce = numbers
        elif behaviour.startswith("partial:") or behaviour.startswith("partial_ok:"):
            produce = numbers[:int(behaviour.split(":")[1])]
        elif behaviour == "skip_last":
            # Trả về bình thường nhưng số cuối lô lần nào cũng không ra file, và
            # KHÔNG kèm lý do nào nhận diện được -> đây là ca mà chỉ có trần số
            # vòng chuyền tay mới cắt được.
            produce = numbers[:-1]
        elif behaviour.startswith("blocked:"):
            # Trả về bình thường nhưng khai báo mấy số cuối bị bộ lọc nội dung
            # của Google chặn — đúng như FlowApiDriver làm.
            keep = int(behaviour.split(":")[1])
            produce = numbers[:keep]
            self.blocked = {number: "PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED"
                            for number in numbers[keep:]}
        elif behaviour == "not_found":
            produce = []
            self.terminal_errors = {
                number: "tải media: HTTP 404" for number in numbers}
        else:
            produce = []
        for number in produce:
            path = pathlib.Path(output_folder) / f"{number}.mp4"
            path.write_bytes(REAL_MEDIA)
            saved[number] = str(path)
        if (behaviour != "ok" and behaviour != "skip_last"
                and not behaviour.startswith("partial_ok:")
                and not behaviour.startswith("blocked:")
                and behaviour != "not_found"):
            raise RuntimeError("Kẹt ở bước 'điều hướng Flow' quá 300s")
        type(self).completed.append(profile_name)
        return saved


class FlowProfileRestartTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        ScriptedDriver.calls = []
        ScriptedDriver.plan = {}
        ScriptedDriver.completed = []
        ScriptedDriver.gate = {}
        ScriptedDriver.wait_for_close = None
        ScriptedDriver.gpm = None
        self.addCleanup(self._tmp.cleanup)

    def test_broken_profile_is_fully_closed_and_reopened_then_succeeds(self):
        ex, gpm, pm = make_executor(self.tmp, restarts=5)
        profiles = [SimpleNamespace(id="p1", name="Flow")]
        # Fail twice, then work: the run must survive without losing prompts.
        ScriptedDriver.plan = {"Flow": ["fail", "fail"]}

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            packets = run_flow(ex, ["a", "b", "c"], profiles)

        self.assertEqual(len(packets), 3)
        self.assertEqual([name for name, _ in ScriptedDriver.calls], ["Flow"] * 3)
        # Closing the GPM profile — not just reloading — happened once per retry.
        self.assertEqual(gpm.closed, ["p1", "p1"])
        self.assertEqual(len(gpm.started), 3)

    def test_restart_only_asks_for_numbers_still_missing(self):
        ex, _gpm, _pm = make_executor(self.tmp, restarts=5)
        profiles = [SimpleNamespace(id="p1", name="Flow")]
        # First attempt downloads #1-#2 and then dies.
        ScriptedDriver.plan = {"Flow": ["partial:2"]}

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            packets = run_flow(ex, ["a", "b", "c", "d"], profiles)

        self.assertEqual(len(packets), 4)
        self.assertEqual(ScriptedDriver.calls[0][1], [1, 2, 3, 4])
        self.assertEqual(ScriptedDriver.calls[1][1], [3, 4])   # #1-#2 kept on disk

    def test_gives_up_after_max_restarts_and_hands_work_to_a_live_profile(self):
        ex, gpm, _pm = make_executor(self.tmp, restarts=3)
        profiles = [SimpleNamespace(id="p1", name="Flow"),
                    SimpleNamespace(id="p2", name="Flow 001")]
        # "Flow" is dead in every attempt; "Flow 001" is healthy.
        ScriptedDriver.plan = {"Flow": ["fail"] * 3}

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            packets = run_flow(ex, ["a", "b", "c", "d"], profiles)

        # Nothing is lost: the survivor produced the dead profile's numbers.
        self.assertEqual(len(packets), 4)
        dead_attempts = [n for name, n in ScriptedDriver.calls if name == "Flow"]
        # Profile hỏng được thử lại, nhưng KHÔNG bao giờ quá hạn mức. Con số
        # chính xác phụ thuộc profile lành kịp nhận việc lúc nào — nó nhận sớm
        # thì profile hỏng khỏi đốt hết lượt, và đó là kết quả tốt hơn chứ
        # không phải lỗi, nên đừng chốt cứng một con số.
        self.assertGreaterEqual(len(dead_attempts), 1)
        self.assertLessEqual(len(dead_attempts), 3)
        handover = [n for name, n in ScriptedDriver.calls if name == "Flow 001"]
        # The healthy profile ran its own slice first and then covered #1-#2 as
        # they were handed over — it never waited for the broken profile to burn
        # its whole restart budget first.
        self.assertEqual(handover[0], [3, 4])
        self.assertEqual(sorted(n for chunk in handover[1:] for n in chunk), [1, 2])
        self.assertGreater(len(handover), 1)

    def test_failure_splits_leftovers_evenly_instead_of_keeping_them(self):
        """3 healthy + 1 broken profile: the broken one's prompts are split
        across everyone who is free, not queued behind its restart ladder."""
        ex, _gpm, _pm = make_executor(self.tmp, restarts=4)
        profiles = [SimpleNamespace(id=f"p{i}", name=name) for i, name in enumerate(
            ["Flow", "Flow 001", "Flow 002", "Flow 003"], 1)]
        # "Flow" owns #1-#3 and fails once, after the other three are done.
        ScriptedDriver.plan = {"Flow": ["fail"]}
        ScriptedDriver.gate = {"Flow": 3}     # let the healthy profiles finish first

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            packets = run_flow(ex, [chr(97 + i) for i in range(12)], profiles)

        self.assertEqual(len(packets), 12)
        helpers = {name: [n for who, n in ScriptedDriver.calls[4:] if who == name]
                   for name in ("Flow", "Flow 001", "Flow 002", "Flow 003")}
        # #1-#3 came back to the pool and were split one each.
        self.assertEqual(sorted(n for chunks in helpers.values() for n in sum(chunks, [])),
                         [1, 2, 3])
        self.assertEqual(len([name for name, chunks in helpers.items() if chunks]), 3)

    def test_partial_success_hands_missing_number_to_a_different_profile(self):
        """A driver may return normally but still lack a numbered output.

        The originating profile must not immediately take that same number back;
        a different live profile gets the next attempt.
        """
        ex, _gpm, _pm = make_executor(self.tmp, restarts=4)
        profiles = [SimpleNamespace(id="p1", name="Flow"),
                    SimpleNamespace(id="p2", name="Flow 001")]
        ScriptedDriver.plan = {"Flow": ["partial_ok:1"]}

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            packets = run_flow(ex, ["a", "b", "c", "d"], profiles)

        self.assertEqual(len(packets), 4)
        self.assertEqual([numbers for name, numbers in ScriptedDriver.calls
                          if name == "Flow"], [[1, 2]])
        helper_calls = [numbers for name, numbers in ScriptedDriver.calls
                        if name == "Flow 001"]
        self.assertEqual(helper_calls[0], [3, 4])
        self.assertIn(2, [number for chunk in helper_calls[1:] for number in chunk])

    def test_profile_without_work_left_is_closed_while_others_still_run(self):
        """'Hết nhiệm vụ thì đóng profile': the GPM browser goes away as soon as
        a profile is out of work, not at the end of the whole node."""
        # Nhịn một nhịp rất ngắn trước khi đóng: profile vẫn phải đóng thật,
        # chỉ là không đóng ngay giây đầu tiên hết việc.
        ex, gpm, _pm = make_executor(self.tmp, restarts=3, close_after_done=True,
                                     close_grace=0.05)
        profiles = [SimpleNamespace(id="p1", name="Flow"),
                    SimpleNamespace(id="p2", name="Flow 001")]
        # "Flow" only returns once "Flow 001" has really been closed.
        ScriptedDriver.wait_for_close = ("Flow", "p2")
        ScriptedDriver.gpm = gpm

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            packets = run_flow(ex, ["a", "b", "c", "d"], profiles)

        self.assertEqual(len(packets), 4)
        # "Flow" only finished because "Flow 001" had already been closed while
        # the node was still running.
        self.assertEqual(gpm.closed[0], "p2")

    def test_endless_profile_hands_its_prompts_to_an_idle_profile(self):
        """'Chạy mãi không xong thì chuyển cho profile khác': a profile that
        downloads nothing while another one is idle loses its chunk."""
        ex, _gpm, _pm = make_executor(self.tmp, restarts=3)
        ex.cfg.flow.handoff_stall_seconds = 1.0
        profiles = [SimpleNamespace(id="p1", name="Flow"),
                    SimpleNamespace(id="p2", name="Flow 001")]
        ScriptedDriver.plan = {"Flow": ["hang"]}

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            packets = run_flow(ex, ["a", "b", "c", "d"], profiles)

        self.assertEqual(len(packets), 4)
        handover = [n for name, n in ScriptedDriver.calls if name == "Flow 001"]
        self.assertEqual(handover[0], [3, 4])
        taken_over = sorted(n for chunk in handover[1:] for n in chunk)
        self.assertTrue(taken_over)                     # took over the stuck work
        self.assertTrue(set(taken_over) <= {1, 2})
        # Bằng chứng profile kẹt đã bị cắt việc: lượt chạy đầu của nó treo vô
        # hạn (ScriptedDriver "hang"), vậy mà node vẫn về đích với đủ 4 file.
        # Nếu không cắt được thì hàm run_flow ở trên đã không bao giờ trả về.
        self.assertEqual(ScriptedDriver.calls[0], ("Flow", [1, 2]))
        # Cố ý KHÔNG khẳng định profile kẹt phải được gọi lại: profile lành có
        # thể ôm nốt #1-#2 trước khi nó mở lại xong, và đó là kết quả tốt hơn.

    def test_profile_that_never_opens_hands_its_prompts_over(self):
        """A GPM profile that never finishes starting blocks nothing: its chunk
        goes to a profile that is already free."""
        ex, _gpm, _pm = make_executor(self.tmp, restarts=3)
        ex.cfg.flow.handoff_stall_seconds = 1.0
        profiles = [SimpleNamespace(id="p1", name="Flow"),
                    SimpleNamespace(id="p2", name="Flow 001")]
        real_open = ex._open_flow_profile_until_ready
        opens: list[str] = []

        async def slow_open(profile, **kwargs):
            opens.append(profile.id)
            if profile.id == "p1" and opens.count("p1") == 1:
                await asyncio.sleep(3600)          # GPM never answers
            return await real_open(profile, **kwargs)

        ex._open_flow_profile_until_ready = slow_open   # type: ignore[assignment]

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            packets = run_flow(ex, ["a", "b", "c", "d"], profiles)

        self.assertEqual(len(packets), 4)
        self.assertTrue(any(name == "Flow 001" and set(n) & {1, 2}
                            for name, n in ScriptedDriver.calls))

    def test_node_fails_with_profile_names_when_nothing_can_cover_the_gap(self):
        # Mot vong phuc hoi cuoi node, va no cung hong not: luc ay node moi
        # duoc phep bao thieu output kem ten profile.
        ex, _gpm, _pm = make_executor(self.tmp, restarts=2, recovery_rounds=1)
        profiles = [SimpleNamespace(id="p1", name="Flow")]
        ScriptedDriver.plan = {"Flow": ["fail"] * 12}

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            with self.assertRaises(RuntimeError) as caught:
                run_flow(ex, ["a", "b"], profiles)

        message = str(caught.exception)
        self.assertIn("[Flow]", message)
        self.assertIn("Còn thiếu 2 output", message)

    def test_shared_graph_profile_is_recycled_not_just_re_tabbed(self):
        """Graph runs share one browser per profile; a restart must still close
        the GPM profile and start a brand-new session, otherwise the Flow tab is
        recreated inside the same broken Chrome."""
        ex, gpm, pm = make_executor(self.tmp, restarts=3)
        profiles = [SimpleNamespace(id="p1", name="Flow")]
        ScriptedDriver.plan = {"Flow": ["fail"]}
        ex._begin_graph_profiles()

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            packets = run_flow(ex, ["a", "b"], profiles)

        self.assertEqual(len(packets), 2)
        self.assertEqual(gpm.closed, ["p1"])          # profile really closed
        self.assertEqual(len(gpm.started), 2)         # then started again
        self.assertEqual(pm.acquired, ["p1", "p1"])   # lock released and retaken
        self.assertEqual(pm.released, ["p1"])

    def test_redistribute_can_be_switched_off(self):
        ex, _gpm, _pm = make_executor(self.tmp, restarts=1, redistribute=False,
                                      persistent_recovery=False)
        profiles = [SimpleNamespace(id="p1", name="Flow"),
                    SimpleNamespace(id="p2", name="Flow 001")]
        ScriptedDriver.plan = {"Flow": ["fail"]}

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            with self.assertRaises(RuntimeError):
                run_flow(ex, ["a", "b", "c", "d"], profiles)

        self.assertEqual([n for name, n in ScriptedDriver.calls if name == "Flow 001"],
                         [[3, 4]])


class BlockedPromptTests(unittest.TestCase):
    """Prompt bị Google từ chối vì NỘI DUNG không được chuyền vòng quanh mãi.

    Sự cố thật: ``PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED`` ở #24. Driver bỏ
    nó sau 2 lượt, trả về hàng chờ chung, rồi ``take_share`` phát lại đúng cho
    profile vừa trả — vì lúc đó mọi profile đang sống đều đã thử số đó nên cửa
    thoát "ai cũng thử rồi thì cho thử lại" mở ra. Node chạy từ 12h26 tới lúc
    người dùng tắt, mỗi vòng ~45 giây lại đẻ một dự án Flow mới.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        ScriptedDriver.calls = []
        ScriptedDriver.plan = {}
        ScriptedDriver.completed = []
        ScriptedDriver.gate = {}
        ScriptedDriver.wait_for_close = None
        ScriptedDriver.gpm = None
        self.addCleanup(self._tmp.cleanup)

    def test_a_content_filtered_prompt_is_never_handed_out_again(self):
        ex, _gpm, _pm = make_executor(self.tmp, restarts=5,
                                      persistent_recovery=False)
        profiles = [SimpleNamespace(id="p1", name="Flow"),
                    SimpleNamespace(id="p2", name="Flow 001")]
        # Mỗi profile lấy 2 số; profile nào cũng khai báo số cuối bị chặn.
        ScriptedDriver.plan = {"Flow": ["blocked:1"] * 9,
                               "Flow 001": ["blocked:1"] * 9}

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            with self.assertRaises(RuntimeError) as caught:
                run_flow(ex, ["a", "b", "c", "d"], profiles)

        message = str(caught.exception)
        self.assertIn("bộ lọc nội dung", message)
        # Mỗi profile được gọi đúng một lượt: số bị chặn dừng lại ngay, không có
        # profile nào nhận lại nó.
        self.assertEqual(len(ScriptedDriver.calls), 2, ScriptedDriver.calls)

    def test_an_unexplained_failure_still_stops_after_the_handoff_ceiling(self):
        # Lý do hỏng không nhận diện được cũng phải có trần, nếu không cái vòng
        # vô tận chỉ chuyển sang một nhãn lỗi khác là quay lại y nguyên.
        ex, _gpm, _pm = make_executor(self.tmp, restarts=9,
                                      persistent_recovery=False)
        ex.cfg.flow.max_handoff_rounds = 2
        profiles = [SimpleNamespace(id="p1", name="Flow")]
        ScriptedDriver.plan = {"Flow": ["skip_last"] * 30}

        with patch.object(executor_module, "FlowBatchMediaDriver", ScriptedDriver):
            with self.assertRaises(RuntimeError) as caught:
                run_flow(ex, ["a", "b"], profiles)

        message = str(caught.exception)
        self.assertIn("thiếu 1 output", message)
        # Hết lượt KHÔNG phải lỗi nội dung prompt -> đừng bảo người dùng đi sửa prompt.
        self.assertIn("lỗi hạ tầng", message)
        self.assertNotIn("bộ lọc nội dung", message)
        self.assertLessEqual(len(ScriptedDriver.calls), 3, ScriptedDriver.calls)


    def test_fast_missing_output_gets_exactly_one_api_tail_retry(self):
        ex, _gpm, _pm = make_executor(self.tmp, restarts=9,
                                      persistent_recovery=False)
        profiles = [SimpleNamespace(id="p1", name="Flow")]
        ScriptedDriver.plan = {"Flow": ["skip_last"] * 30}
        budgets: list[int] = []

        class ApiDriver(ScriptedDriver):
            async def run(self, *, options, **kwargs):
                budgets.append(int(options.get("api_max_attempts") or 0))
                return await super().run(options=options, **kwargs)

        with patch.object(executor_module, "FlowApiDriver", ApiDriver):
            with self.assertRaises(RuntimeError) as caught:
                run_flow(ex, ["a", "b"], profiles, fast=True)

        self.assertEqual(len(ScriptedDriver.calls), 2, ScriptedDriver.calls)
        self.assertEqual(budgets, [1, 1])
        self.assertIn("lỗi hạ tầng", str(caught.exception))

    def test_fast_filtered_prompt_is_rewritten_then_rerun_once(self):
        ex, _gpm, _pm = make_executor(self.tmp, restarts=5)
        profiles = [SimpleNamespace(id="p1", name="Flow")]
        ScriptedDriver.plan = {"Flow": ["blocked:0", "ok"]}
        captured: list[dict[int, tuple[str, str]]] = []

        async def rewrite(_item, _block, output_dir, rows, *, round_index=1):
            captured.append(dict(rows))
            audit = pathlib.Path(output_dir) / "flow_failed_prompts.txt"
            safe = pathlib.Path(output_dir) / "flow_safe_prompts.txt"
            audit.write_text("audit", encoding="utf-8")
            safe.write_text("safe", encoding="utf-8")
            return {1: "a fictional adult walking peacefully"}, audit, safe

        with patch.object(executor_module, "FlowApiDriver", ScriptedDriver), \
                patch.object(ex, "_rewrite_failed_flow_prompts", new=rewrite):
            packets = run_flow(ex, ["unsafe celebrity scene"], profiles, fast=True)

        self.assertEqual([numbers for _name, numbers in ScriptedDriver.calls],
                         [[1], [1]])
        self.assertEqual(captured[0][1][0], "unsafe celebrity scene")
        self.assertIn("PROMINENT_PEOPLE", captured[0][1][1])
        self.assertEqual(len(packets), 1)
        self.assertTrue(pathlib.Path(packets[0].file).exists())

    def test_fast_404_skips_old_prompt_retry_then_gpt_rewrites_and_reruns(self):
        ex, _gpm, _pm = make_executor(self.tmp, restarts=9)
        profiles = [SimpleNamespace(id="p1", name="Flow")]
        ScriptedDriver.plan = {"Flow": ["not_found", "ok"]}
        captured: list[dict[int, tuple[str, str]]] = []

        async def rewrite(_item, _block, output_dir, rows, *, round_index=1):
            captured.append(dict(rows))
            audit = pathlib.Path(output_dir) / "flow_failed_prompts.txt"
            safe = pathlib.Path(output_dir) / "flow_safe_prompts.txt"
            audit.write_text("HTTP 404", encoding="utf-8")
            safe.write_text("rewritten", encoding="utf-8")
            return {1: "a rewritten prompt variant"}, audit, safe

        with patch.object(executor_module, "FlowApiDriver", ScriptedDriver), \
                patch.object(ex, "_rewrite_failed_flow_prompts", new=rewrite):
            packets = run_flow(ex, ["a"], profiles, fast=True)

        # Lượt hai là prompt MỚI từ GPT, không phải API retry prompt "a" cũ.
        self.assertEqual([numbers for _name, numbers in ScriptedDriver.calls],
                         [[1], [1]])
        self.assertEqual(captured[0][1], ("a", "tải media: HTTP 404"))
        self.assertEqual(len(packets), 1)
        self.assertTrue(pathlib.Path(packets[0].file).exists())

    def test_fast_404_waiting_for_gpt_survives_run_continue(self):
        ex, _gpm, _pm = make_executor(self.tmp, restarts=9)
        profiles = [SimpleNamespace(id="p1", name="Flow")]
        ScriptedDriver.plan = {"Flow": ["not_found", "ok"]}
        rewrite_calls: list[dict[int, tuple[str, str]]] = []

        async def rewrite(_item, _block, output_dir, rows, *, round_index=1):
            rewrite_calls.append(dict(rows))
            if len(rewrite_calls) == 1:
                raise RuntimeError(
                    "Target page, context or browser has been closed")
            audit = pathlib.Path(output_dir) / "flow_failed_prompts.txt"
            safe = pathlib.Path(output_dir) / "flow_safe_prompts.txt"
            audit.write_text("HTTP 404", encoding="utf-8")
            safe.write_text("rewritten", encoding="utf-8")
            return {1: "a rewritten prompt variant"}, audit, safe

        with patch.object(executor_module, "FlowApiDriver", ScriptedDriver), \
                patch.object(ex, "_rewrite_failed_flow_prompts", new=rewrite):
            # GPT chết giữa chừng không được biến thành cớ để bắn lại prompt
            # 404 cũ: vòng phục hồi giữ số đó lại và node báo thiếu output.
            with self.assertRaisesRegex(RuntimeError, "thiếu 1 output"):
                run_flow(ex, ["original prompt"], profiles, fast=True)
            packets = run_flow(ex, ["original prompt"], profiles, fast=True)

        # Lượt 1 gửi prompt gốc và nhận 404; lượt 2 duy nhất là prompt đã được
        # GPT sửa. Không có lần thứ ba gửi lại "original prompt".
        self.assertEqual([numbers for _name, numbers in ScriptedDriver.calls],
                         [[1], [1]])
        self.assertEqual(len(rewrite_calls), 2)
        self.assertEqual(rewrite_calls[1][1][0], "original prompt")
        self.assertEqual(len(packets), 1)

    def test_safe_retry_preserves_global_prompt_number_320(self):
        ex, _gpm, _pm = make_executor(self.tmp, restarts=5)
        profile = SimpleNamespace(id="p1", name="Flow")
        ex._resolve_flow_pool = lambda: [profile]  # type: ignore[assignment]
        ScriptedDriver.plan = {"Flow": ["ok"]}
        item = SimpleNamespace(id="item-1", name="Item 1", output_dir=None)
        block = SimpleNamespace(
            id="blk-safe-320",
            params={"create_new_project": True, "prompt_mode": "packets",
                    "_safe_rewrite_attempted": True},
            type=BlockType.FLOW_FAST)

        with patch.object(executor_module, "FlowApiDriver", ScriptedDriver):
            packets = asyncio.run(ex._run_flow_stage_packets(
                item, block, [StageOutput("rewritten prompt")],
                prompt_numbers=[320]))

        self.assertEqual(ScriptedDriver.calls, [("Flow", [320])])
        self.assertEqual(pathlib.Path(packets[0].file).name, "320.mp4")


if __name__ == "__main__":
    unittest.main()
