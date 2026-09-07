"""Mục CHẠY LỖI (không phải bị người dùng bấm dừng) rồi chạy lại: node đã xong
không được làm lại, chỉ phần hỏng mới chạy.

Bài test đi qua đúng đường thật của ứng dụng — ``run()`` -> ``_run_graph`` ->
``_run_text_stage_multi`` thật — và chỉ thay hai thứ sát trình duyệt: mở tab và
driver AI. Nhờ vậy nó chứng minh được cơ chế chạy tiếp, chứ không phải chứng
minh một bản giả.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item, ItemStatus, RetryPolicy
from app.engine import executor as executor_mod
from app.engine.executor import WorkflowExecutor


class _FakePage:
    def is_closed(self) -> bool:
        return False

    async def close(self) -> None:
        pass

    async def screenshot(self, **_kw) -> None:
        pass


class _FakeDriver:
    """Ghi lại mọi prompt THỰC SỰ gửi tới AI; hỏng ở những prompt được chỉ định.

    Luôn trả về hai kết quả: node hai cổng dùng cả hai, node một cổng chỉ lấy
    cái đầu (đúng như hợp đồng của ``_run_text_stage_multi``).
    """

    def __init__(self, calls: list[str], broken: set[str], hook=None) -> None:
        self.calls = calls
        self.broken = broken
        self.hook = hook

    async def open(self, _url) -> None:
        pass

    async def run_prompt_outputs(self, prompt, timeout=None, **_kw) -> list[str]:
        self.calls.append(prompt)
        if self.hook is not None:
            self.hook(prompt)
        if prompt in self.broken:
            raise RuntimeError("AI trả về rác")
        return [f"ket qua cua {prompt}", f"phu cua {prompt}"]


def _graph_item() -> Item:
    """Prompt -> GPT (2 cổng) -> GPT (1 cổng): đủ điều kiện chạy bằng sơ đồ."""
    prompt = Block(type=BlockType.PROMPT, params={"items": ["p1", "p2"]})
    first = Block(type=BlockType.GPT, params={"outputs": ["chinh", "phu"]})
    second = Block(type=BlockType.GPT, params={"outputs": ["ket"]})
    return Item(
        name="mục hai bước",
        blocks=[prompt, first, second],
        edges=[Edge(source=prompt.id, target=first.id),
               Edge(source=first.id, target=second.id, source_port=0)],
        retry_policy=RetryPolicy(max_attempts=1),
    )


def _run(item: Item, tmp_path: Path, calls: list[str], broken: set[str], *,
         fresh: bool = False, stop_at: str | None = None) -> ItemStatus:
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    cfg.execution.inter_prompt_delay = 0.0
    db = Database(tmp_path / "resume.sqlite3")
    db.upsert_item(item)
    ex = WorkflowExecutor(db=db, gpm=None, pm=None, cfg=cfg, store=None,
                          hub=object())

    profile = SimpleNamespace(id="prof-1", name="GPT 001")
    ex._resolve_pool = lambda _platform: [profile]  # type: ignore[method-assign]

    async def fake_page(_profile, **_kw):
        return None, None, _FakePage()

    ex._new_graph_page = fake_page  # type: ignore[method-assign]

    def hook(prompt):
        # Người dùng bấm Dừng ngay giữa chừng.
        if stop_at is not None and prompt == stop_at:
            ex._cancel.set()

    original = executor_mod.make_driver
    executor_mod.make_driver = lambda *_a, **_k: _FakeDriver(calls, broken, hook)
    try:
        return asyncio.run(ex.run(item, fresh=fresh))
    finally:
        executor_mod.make_driver = original
        db.close()


BOTH_BROKEN = {"ket qua cua p1", "ket qua cua p2"}


def test_failed_item_resumes_at_the_broken_node_instead_of_from_scratch(tmp_path: Path):
    item = _graph_item()

    # Lần 1: node 1 xong, node 2 hỏng -> cả mục FAILED.
    first_calls: list[str] = []
    status = _run(item, tmp_path, first_calls, broken=BOTH_BROKEN)
    assert status == ItemStatus.FAILED
    assert sorted(call for call in first_calls if call in ("p1", "p2")) == ["p1", "p2"]
    assert any(call.startswith("ket qua cua") for call in first_calls)

    # Lần 2: bấm Chạy. Node 1 KHÔNG gọi AI lần nào nữa.
    second_calls: list[str] = []
    status = _run(item, tmp_path, second_calls, broken=set())
    assert status == ItemStatus.COMPLETED
    assert "p1" not in second_calls and "p2" not in second_calls
    assert sorted(second_calls) == ["ket qua cua p1", "ket qua cua p2"]


def test_partially_finished_node_only_reruns_its_missing_prompt(tmp_path: Path):
    item = _graph_item()

    # Lần 1: prompt p2 của node 1 hỏng -> node 1 chết, node 2 chưa từng chạy.
    first_calls: list[str] = []
    status = _run(item, tmp_path, first_calls, broken={"p2"})
    assert status == ItemStatus.FAILED
    assert not any(call.startswith("ket qua cua") for call in first_calls)

    # Lần 2: p1 đã có đủ file hai cổng nên chỉ p2 chạy lại.
    second_calls: list[str] = []
    status = _run(item, tmp_path, second_calls, broken=set())
    assert status == ItemStatus.COMPLETED
    assert second_calls.count("p1") == 0
    assert second_calls.count("p2") == 1
    assert sorted(call for call in second_calls if call.startswith("ket qua")) == [
        "ket qua cua p1", "ket qua cua p2"]


def test_rerun_from_scratch_really_redoes_the_finished_node(tmp_path: Path):
    item = _graph_item()
    _run(item, tmp_path, [], broken=BOTH_BROKEN)

    calls: list[str] = []
    status = _run(item, tmp_path, calls, broken=set(), fresh=True)
    assert status == ItemStatus.COMPLETED
    assert sorted(calls) == ["ket qua cua p1", "ket qua cua p2", "p1", "p2"]


def test_editing_a_prompt_after_a_failure_reruns_only_that_prompt(tmp_path: Path):
    item = _graph_item()
    _run(item, tmp_path, [], broken=BOTH_BROKEN)

    item.blocks[0].params["items"] = ["p1", "p2-đã sửa"]
    calls: list[str] = []
    status = _run(item, tmp_path, calls, broken=set())

    assert status == ItemStatus.COMPLETED
    assert "p1" not in calls               # prompt không đổi -> giữ kết quả cũ
    assert "p2-đã sửa" in calls            # prompt đổi -> chạy lại đúng nó
    assert "p2" not in calls


def test_renaming_the_item_moves_its_folder_so_nothing_can_be_resumed(tmp_path: Path):
    """Cạm bẫy có thật: thư mục lưu đặt theo TÊN mục, đổi tên là mất chỗ dựa."""
    item = _graph_item()
    _run(item, tmp_path, [], broken=BOTH_BROKEN)

    item.name = "tên khác hẳn"
    calls: list[str] = []
    _run(item, tmp_path, calls, broken=set())
    assert "p1" in calls and "p2" in calls


def test_cancelled_run_resumes_the_same_way_a_failed_one_does(tmp_path: Path):
    """Bấm Dừng hay gặp lỗi đều để lại đúng số file đã xong, nên chạy tiếp giống nhau."""
    item = _graph_item()
    first_calls: list[str] = []
    status = _run(item, tmp_path, first_calls, broken=set(),
                  stop_at="ket qua cua p1")
    assert status in (ItemStatus.CANCELLED, ItemStatus.FAILED)
    assert "p1" in first_calls and "p2" in first_calls   # node 1 đã chạy xong

    second_calls: list[str] = []
    status = _run(item, tmp_path, second_calls, broken=set())
    assert status == ItemStatus.COMPLETED
    assert "p1" not in second_calls and "p2" not in second_calls
