"""Điện thoại phải nói được "đang làm tới đâu" mà không cần mở máy ở nhà.

Nhóm test này giữ ba lời hứa của màn hình theo dõi:

* mỗi mục kèm theo tiến độ TỪNG công đoạn (Flow bao nhiêu, Voice bao nhiêu %),
* mục chạy bằng sơ đồ — loại không ghi bảng ``tasks`` — vẫn có phần trăm,
* ``/api/state`` kèm một dòng tổng quát: xong bao nhiêu, hỏng bao nhiêu.
"""
from __future__ import annotations

import pytest

import app.nodes  # noqa: F401 - nạp registry trước khi đọc DB
from app.core.models import Block, BlockType, Item
from app.remote.controller import RemoteController
from tests.test_remote_server import FakeRuntime


@pytest.fixture
def controller(tmp_path):
    remote = RemoteController(FakeRuntime(tmp_path))
    try:
        yield remote
    finally:
        remote.shutdown()


def _graph_item(controller, name="Mục sơ đồ"):
    """Một mục Prompt → Flow → Voice, giống sơ đồ thật người dùng hay dựng."""
    blocks = [
        Block(id="b-prompt", type=BlockType.PROMPT, params={"text": "xin chào"}),
        Block(id="b-flow", type=BlockType.FLOW),
        Block(id="b-voice", type=BlockType.VOICE),
    ]
    item = Item(name=name, blocks=blocks, edges=[])
    controller.db.upsert_item(item)
    return item


def _stages(state, item_id):
    row = next(row for row in state["items"] if row["id"] == item_id)
    return row, {stage["label"]: stage for stage in row["stages"]}


def test_state_carries_progress_for_every_stage(controller):
    item = _graph_item(controller)
    controller.record({"type": "item_start"}, item.id)
    controller.record({"type": "graph_node_done", "node": "b-prompt"}, item.id)
    controller.record({"type": "flow_progress", "node": "b-flow",
                       "completed": 3, "total": 10}, item.id)

    row, stages = _stages(controller.state(), item.id)
    flow = stages[app.nodes.label_of(BlockType.FLOW)]
    assert (flow["status"], flow["completed"], flow["total"]) == ("running", 3, 10)
    assert flow["progress"] == 30 and flow["detail"] == "3/10"
    # Node đã báo xong thì thanh phải đầy, node chưa chạy thì rỗng.
    assert stages["Prompt"]["progress"] == 100
    assert stages["Voice"]["progress"] == 0
    assert row["stage_done"] == 1 and row["stage_total"] == 3


def test_graph_items_get_a_percentage_without_task_rows(controller):
    """Sơ đồ không ghi bảng ``tasks``; trước đây thanh ngoài danh sách đứng im."""
    item = _graph_item(controller)
    before = next(row for row in controller.state()["items"] if row["id"] == item.id)
    assert before["total"] == 0 and before["progress"] == 0

    controller.record({"type": "graph_node_done", "node": "b-prompt"}, item.id)
    controller.record({"type": "graph_node_done", "node": "b-flow"}, item.id)
    row, _ = _stages(controller.state(), item.id)
    # Hai trong ba công đoạn xong → hai phần ba, không còn 0%.
    assert row["progress"] == 67


def test_voice_progress_lands_on_its_own_node(controller):
    """voice_cli đếm theo khúc trong một câu; màn hình cần số câu của cả node."""
    item = _graph_item(controller)
    controller.record({"type": "voice_progress", "node": "b-voice",
                       "completed": 2, "total": 8, "detail_percent": 45}, item.id)
    _, stages = _stages(controller.state(), item.id)
    voice = stages["Voice"]
    assert voice["status"] == "running"
    assert voice["detail"] == "2/8 · 45%"      # 2 câu xong, câu thứ 3 được 45%
    assert voice["progress"] == 25


def test_overview_counts_done_and_broken_items(controller):
    good = _graph_item(controller, "Xong")
    broken = _graph_item(controller, "Hỏng")
    broken.last_error = "Flow không trả về video"
    broken.last_step = "Flow"
    controller.db.upsert_item(broken)

    overview = controller.state()["overview"]
    assert overview["items"] == 2
    assert overview["failed"] == 1
    assert [error["name"] for error in overview["errors"]] == ["Hỏng"]
    assert overview["errors"][0]["error"] == "Flow không trả về video"
    assert good.id in {row["id"] for row in controller.state()["items"]}


def test_stage_scan_is_cached_so_the_three_second_poll_stays_cheap(controller):
    """Dò tiến độ phải đọc đĩa, nên không được dò lại ở mọi lượt hỏi."""
    item = _graph_item(controller)
    controller.state()                      # lượt đầu: nạp bộ nhớ đệm
    calls = []
    original = controller._node_summary

    def counting(*args, **kwargs):
        calls.append(args[1].id)
        return original(*args, **kwargs)

    controller._node_summary = counting
    controller.state()
    assert calls == []                      # mục nằm yên: dùng lại số đã dò

    controller._stage_cache.clear()
    controller.state()
    assert calls                            # xóa đệm thì dò lại đủ node
