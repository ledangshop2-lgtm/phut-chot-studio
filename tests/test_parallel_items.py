"""Nhiều MỤC chạy cùng lúc, dùng chung profile, và vẫn tôn trọng trần luồng.

Trước đây "Chạy tất cả" thả đúng một mục mỗi lần. Lý do không phải vì sơ đồ
không chạy song song được — nó chạy song song từ lâu — mà vì khoá profile nằm ở
CSDL và mang tính toàn app: mục thứ hai xin đúng profile mà mục thứ nhất đang
giữ, chờ 45 giây rồi chết với "profile đang được workflow khác sử dụng".

Ba việc phải đúng thì mới thả nhiều mục cùng lúc được, và đây là ba bài test:

1. hai mục dùng chung MỘT profile: chỉ mở một Chrome, mỗi node một tab;
2. mục 1 xong KHÔNG được đóng trình duyệt mà mục 2 đang dùng;
3. trần theo loại node vẫn chặn được thứ nặng (Voice/Edit/Flow) kể cả khi hai
   node nặng nằm ở hai mục khác nhau.
"""
from __future__ import annotations

import asyncio

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import (
    Block, BlockType, Edge, Item, ItemStatus, ProfileRecord, ProfileRole,
    ProfileState,
)
from app.engine import executor as executor_module
from app.engine.concurrency import NodeGate
from app.engine.executor import WorkflowExecutor
from app.engine.profile_sessions import SharedProfileSessions
from app.engine.stage import StageOutput
from app.gpm.profiles import ProfileManager

from test_graph_shared_profile_integration import FakeContext, FakeGpm, FakeHub


def _item(name: str, node_type: BlockType = BlockType.GPT) -> Item:
    """Prompt -> một node, hai nhánh ra.

    Hai nhánh là thứ khiến mục chạy bằng ENGINE SƠ ĐỒ thay vì đường tuyến tính
    cũ — đường cũ khoá cứng cả pool profile cho một mục nên không nói được gì
    về chuyện chạy song song.
    """
    source = Block(type=BlockType.PROMPT, params={"text": f"prompt {name}"})
    params = {"outputs": ["File 1", "File 2"]} if node_type != BlockType.VOICE else {}
    worker = Block(type=node_type, params=params)
    return Item(name=name, blocks=[source, worker],
                edges=[Edge(source=source.id, target=worker.id)])


def _setup(tmp_path, cfg: AppConfig):
    """Một CSDL, một profile, và MỘT van + MỘT sổ profile dùng chung.

    Đây đúng là cách Runtime dựng: van và sổ thuộc về app, không thuộc về mục.
    """
    db = Database(tmp_path / "parallel.sqlite3")
    db.upsert_profiles([ProfileRecord(
        id="mixed-1", name="Mixed 1", role=ProfileRole.MIXED)])
    gpm = FakeGpm()
    pm = ProfileManager(db, gpm, cfg)
    context = FakeContext()
    hub = FakeHub(context)
    gate = NodeGate()
    sessions = SharedProfileSessions()

    def make(progress=None) -> WorkflowExecutor:
        return WorkflowExecutor(db, gpm, pm, cfg, store=None, hub=hub,
                                progress=progress, node_gate=gate,
                                sessions=sessions)

    return db, gpm, context, hub, make


def _run(coros):
    async def scenario():
        return await asyncio.gather(*coros())

    return asyncio.run(scenario())


def test_two_items_share_one_browser_and_run_at_the_same_time(tmp_path):
    first, second = _item("item-1"), _item("item-2")
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    cfg.execution.inter_prompt_delay = 0
    cfg.gpm.auto_close_after_done = True
    db, gpm, _context, hub, make = _setup(tmp_path, cfg)
    db.upsert_item(first)
    db.upsert_item(second)

    both_running = asyncio.Event()
    pages: list[int] = []
    when_first_finished: list = []

    class FakeDriver:
        def __init__(self, page) -> None:
            self.page = page

        async def open(self, _url) -> None:
            return None

        async def run_prompt_outputs(self, prompt, timeout, **_kwargs):
            pages.append(self.page.number)
            if len(pages) == 2:
                both_running.set()
            # Cả hai mục phải cùng ở trong đây một lúc, nếu không là chúng chạy
            # nối đuôi nhau chứ không song song.
            await asyncio.wait_for(both_running.wait(), timeout=2.0)
            return [f"trả lời {prompt} A", f"trả lời {prompt} B"]

    def watch(ev):
        if ev.get("type") == "item_done":
            # Đúng khoảnh khắc mục 1 xong: mục 2 vẫn còn cần profile này.
            when_first_finished.append(
                (db.get_profile("mixed-1").state, list(gpm.closed)))

    real_make_driver = executor_module.make_driver
    executor_module.make_driver = lambda platform, page, store: FakeDriver(page)
    try:
        statuses = _run(lambda: (make(progress=watch).run(first),
                                 make().run(second)))
    finally:
        executor_module.make_driver = real_make_driver
        db.close()

    assert statuses == [ItemStatus.COMPLETED, ItemStatus.COMPLETED]
    # Một profile -> đúng một lần start GPM và một lần connect CDP, dù hai mục.
    assert gpm.started == ["mixed-1"]
    assert len(hub.connected) == 1
    # Hai node GPT của hai mục -> hai tab riêng.
    assert sorted(pages) == [1, 2]
    # Mục nào xong trước cũng KHÔNG được đóng trình duyệt của mục còn lại.
    first_done_state, closed_then = when_first_finished[0]
    assert closed_then == []
    assert first_done_state == ProfileState.IN_USE
    # Nhưng khi mục cuối cùng buông ra thì profile phải được đóng và nhả hẳn.
    assert gpm.closed == ["mixed-1"]
    assert db.get_profile("mixed-1").state == ProfileState.FREE


def test_a_heavy_node_in_two_items_never_runs_twice_at_once(tmp_path):
    """Voice ở mục 1 và Voice ở mục 2 phải xếp hàng, không cùng ăn GPU."""
    items = [_item("voice-1", BlockType.VOICE), _item("voice-2", BlockType.VOICE)]
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db, _gpm, _context, _hub, make = _setup(tmp_path, cfg)
    for item in items:
        db.upsert_item(item)

    media = tmp_path / "voice.mp3"
    media.write_bytes(b"mp3" * 100)
    subtitle = tmp_path / "voice.srt"
    subtitle.write_text("1\n", encoding="utf-8")
    live = {"now": 0, "peak": 0}

    async def fake_voice(self, item, prompts, block, **_kwargs):
        live["now"] += 1
        live["peak"] = max(live["peak"], live["now"])
        await asyncio.sleep(0.02)
        live["now"] -= 1
        return [[StageOutput(str(media), str(media))],
                [StageOutput(str(subtitle), str(subtitle))]]

    original = WorkflowExecutor._run_voice_stage_packets
    WorkflowExecutor._run_voice_stage_packets = fake_voice
    try:
        statuses = _run(lambda: [make().run(item) for item in items])
    finally:
        WorkflowExecutor._run_voice_stage_packets = original
        db.close()

    assert statuses == [ItemStatus.COMPLETED, ItemStatus.COMPLETED]
    assert live["peak"] == 1


def test_the_claude_number_in_settings_is_the_number_that_really_runs(tmp_path):
    """Con số là của người dùng: đổi cài đặt là đổi ngay số luồng thật."""
    items = [_item(f"claude-{n}", BlockType.CLAUDE) for n in range(4)]
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    cfg.execution.inter_prompt_delay = 0
    cfg.concurrency.node_limits = {"claude": 2}
    db, _gpm, _context, _hub, make = _setup(tmp_path, cfg)
    for item in items:
        db.upsert_item(item)

    live = {"now": 0, "peak": 0}

    async def fake_stage(self, item, block, prompts, **_kwargs):
        live["now"] += 1
        live["peak"] = max(live["peak"], live["now"])
        await asyncio.sleep(0.02)
        live["now"] -= 1
        return [[StageOutput("xong A", None)], [StageOutput("xong B", None)]]

    original = WorkflowExecutor._run_text_stage_multi
    WorkflowExecutor._run_text_stage_multi = fake_stage
    try:
        statuses = _run(lambda: [make().run(item) for item in items])
    finally:
        WorkflowExecutor._run_text_stage_multi = original
        db.close()

    assert statuses == [ItemStatus.COMPLETED] * 4
    assert live["peak"] == 2


def test_one_item_recycling_a_profile_does_not_orphan_the_other(tmp_path):
    """Mục 1 đóng hẳn profile lỗi -> mục 2 phải mở lại, không dùng tab đã chết."""
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    cfg.flow.profile_reopen_delay_seconds = 0.0
    db, gpm, _context, _hub, make = _setup(tmp_path, cfg)
    profile = db.get_profile("mixed-1")
    one, two = make(), make()

    async def scenario():
        one._begin_graph_profiles()
        two._begin_graph_profiles()
        first = await one._graph_profile_session(profile)
        shared = await two._graph_profile_session(profile)
        assert shared is first          # đúng một trình duyệt cho cả hai mục

        await one._recycle_graph_profile_session(profile, reason="thử nghiệm")
        fresh = await two._graph_profile_session(profile)
        assert fresh is not first       # bản ghi cũ đã bị bỏ cho MỌI mục

        await one._end_graph_profiles()
        await two._end_graph_profiles()

    try:
        asyncio.run(scenario())
    finally:
        db.close()

    assert gpm.started == ["mixed-1", "mixed-1"]
    assert db.get_profile("mixed-1").state == ProfileState.FREE


def test_a_failed_profile_open_is_not_cached_for_the_next_item(tmp_path):
    """Mở hỏng một lần không được biến thành 'hỏng vĩnh viễn' cho mọi mục sau."""
    cfg = AppConfig()
    db, _gpm, _context, _hub, make = _setup(tmp_path, cfg)
    profile = db.get_profile("mixed-1")
    executor = make()
    attempts: list[int] = []

    async def flaky(prof, _start_kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("GPM chưa sẵn sàng")
        return "phiên-thật"

    executor._open_graph_profile = flaky  # type: ignore[method-assign]

    async def scenario():
        executor._begin_graph_profiles()
        try:
            await executor._graph_profile_session(profile)
        except RuntimeError as exc:
            assert "chưa sẵn sàng" in str(exc)
        else:  # pragma: no cover — lỗi phải đi lên tới đây
            raise AssertionError("lượt mở hỏng phải báo lỗi")
        return await executor._graph_profile_session(profile)

    try:
        second = asyncio.run(scenario())
    finally:
        db.close()

    assert second == "phiên-thật"
    assert len(attempts) == 2
