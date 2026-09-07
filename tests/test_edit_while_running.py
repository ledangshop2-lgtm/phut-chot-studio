"""Sửa node trong lúc workflow đang chạy thì lần chạy này có ăn không?

Trả lời: THAM SỐ thì ăn, CẤU TRÚC thì không. Lý do nằm ở hai chỗ:

* UI mở Sơ đồ bằng chính đối tượng Item đang chạy (`GraphEditor(row.wf, ...)`),
  và hộp tham số ghi thẳng vào `block.params`. Executor đọc `block.params` đúng
  lúc node chạy tới, nên giá trị mới được dùng.
* Nhưng `_graph_plan()` chỉ chạy MỘT LẦN lúc bắt đầu, chốt sẵn node nào tham
  gia, bật/tắt ra sao và nối với nhau thế nào. Thêm/bớt node hay đường nối giữa
  chừng không vào được lần chạy hiện tại.
"""
import asyncio
from pathlib import Path

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item, ItemStatus


def _executor(tmp_path: Path, events: list):
    from app.engine.executor import WorkflowExecutor

    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "live-edit.sqlite3")
    ex = WorkflowExecutor(db=db, gpm=None, pm=None, cfg=cfg, store=None, hub=object(),
                          progress=lambda e: events.append(dict(e)))
    return ex, db


def _chain(wait_seconds: float, filter_params: dict):
    """Prompt -> Chờ -> Chia -> Lọc. Node Chờ giữ chỗ để kịp sửa node phía sau."""
    prompt = Block(type=BlockType.PROMPT, params={"text": "alpha\nbeta\ngamma"})
    wait = Block(type=BlockType.WAIT, params={"seconds": wait_seconds})
    split = Block(type=BlockType.SPLIT, params={"mode": "lines"})
    flt = Block(type=BlockType.FILTER, params=dict(filter_params))
    item = Item(name="sửa khi đang chạy", blocks=[prompt, wait, split, flt],
                edges=[Edge(source=prompt.id, target=wait.id),
                       Edge(source=wait.id, target=split.id),
                       Edge(source=split.id, target=flt.id)])
    return item, flt


def _outputs_of(events: list, node_id: str) -> int:
    return next(e["outputs"] for e in events
                if e.get("type") == "graph_node_done" and e.get("node") == node_id)


def test_a_parameter_changed_before_the_node_runs_takes_effect(tmp_path: Path):
    """Đây là ca của bạn: sửa node chưa chạy tới -> lần chạy này dùng giá trị mới."""
    events: list = []
    ex, db = _executor(tmp_path, events)
    item, flt = _chain(0.6, {"contains": "khong-khop-gi-ca"})
    db.upsert_item(item)

    async def scenario():
        run = asyncio.create_task(ex._run_graph(item))
        await asyncio.sleep(0.2)                 # node Lọc chưa chạy tới
        flt.params["contains"] = "beta"          # y như bấm OK trong hộp tham số
        return await asyncio.wait_for(run, timeout=10)

    try:
        status = asyncio.run(scenario())
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert _outputs_of(events, flt.id) == 1      # lọc theo "beta" -> giá trị MỚI


def test_without_the_edit_the_same_workflow_gives_a_different_result(tmp_path: Path):
    """Đối chứng: không sửa gì thì ra 0 — chứng tỏ test trên đúng là nhờ sửa."""
    events: list = []
    ex, db = _executor(tmp_path, events)
    item, flt = _chain(0.1, {"contains": "khong-khop-gi-ca"})
    db.upsert_item(item)
    try:
        asyncio.run(asyncio.wait_for(ex._run_graph(item), timeout=10))
    finally:
        db.close()

    assert _outputs_of(events, flt.id) == 0


def test_changing_the_prompt_text_mid_run_is_almost_always_too_late(tmp_path: Path):
    """Node Prompt là node gốc: nó chạy ngay giây đầu tiên.

    Nên "sửa prompt đầu vào khi đang chạy" thực tế gần như luôn muộn — dữ liệu
    đã được đọc và đẩy sang node sau rồi. Khác hẳn node nằm sâu phía sau.
    """
    events: list = []
    ex, db = _executor(tmp_path, events)
    prompt = Block(type=BlockType.PROMPT, params={"text": "alpha\nbeta\ngamma"})
    wait = Block(type=BlockType.WAIT, params={"seconds": 0.6})
    split = Block(type=BlockType.SPLIT, params={"mode": "lines"})
    item = Item(name="đổi prompt giữa chừng", blocks=[prompt, wait, split],
                edges=[Edge(source=prompt.id, target=wait.id),
                       Edge(source=wait.id, target=split.id)])
    db.upsert_item(item)

    async def scenario():
        run = asyncio.create_task(ex._run_graph(item))
        await asyncio.sleep(0.2)
        prompt.params["text"] = "mot\nhai"        # đổi khi Prompt đã chạy xong
        return await asyncio.wait_for(run, timeout=10)

    try:
        asyncio.run(scenario())
    finally:
        db.close()

    # Vẫn là 3 dòng của prompt CŨ, không phải 2 dòng vừa nhập.
    assert _outputs_of(events, split.id) == 3


def test_switching_a_gpt_node_to_image_mode_mid_run_is_picked_up(tmp_path: Path):
    """`output_kind` được đọc lúc VÀO stage GPT, nên đổi txt -> ảnh trước khi
    node đó chạy tới là ăn. Kiểm bằng chính hàm executor dùng để quyết định."""
    from app.engine.executor import WorkflowExecutor

    gpt = Block(type=BlockType.GPT, params={"outputs": ["a", "b"]})
    assert WorkflowExecutor._image_output_mode(gpt) is False

    gpt.params["output_kind"] = "image"           # y như đổi trong hộp tham số
    assert WorkflowExecutor._image_output_mode(gpt) is True

    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "kind.sqlite3")
    ex = WorkflowExecutor(db=db, gpm=None, pm=None, cfg=cfg, store=None, hub=object())
    try:
        # Thư mục lưu cũng đổi theo, vì nó hỏi cùng một cờ.
        item = Item(name="doi kind", blocks=[gpt])
        assert ex._branch_dir(item, gpt).parent.name == "img_branches"
        gpt.params["output_kind"] = "txt"
        assert ex._branch_dir(item, gpt).parent.name == "txt_branches"
    finally:
        db.close()


def test_turning_a_node_off_mid_run_does_not_apply_to_this_run(tmp_path: Path):
    """Cấu trúc bị chốt lúc bắt đầu: tắt node giữa chừng thì lần chạy này vẫn
    chạy nó. Muốn bỏ thì phải dừng rồi chạy lại."""
    events: list = []
    ex, db = _executor(tmp_path, events)
    item, flt = _chain(0.6, {})
    db.upsert_item(item)

    async def scenario():
        run = asyncio.create_task(ex._run_graph(item))
        await asyncio.sleep(0.2)
        flt.enabled = False                      # tắt node chưa chạy tới
        return await asyncio.wait_for(run, timeout=10)

    try:
        asyncio.run(scenario())
    finally:
        db.close()

    assert any(e.get("type") == "graph_node_start" and e.get("node") == flt.id
               for e in events), "node đã tắt nhưng lần chạy này vẫn phải chạy nó"


def test_a_node_added_mid_run_is_ignored_by_this_run(tmp_path: Path):
    events: list = []
    ex, db = _executor(tmp_path, events)
    item, flt = _chain(0.6, {})
    db.upsert_item(item)
    extra = Block(type=BlockType.FILTER, params={})

    async def scenario():
        run = asyncio.create_task(ex._run_graph(item))
        await asyncio.sleep(0.2)
        item.blocks.append(extra)                # thêm node + đường nối giữa chừng
        item.edges.append(Edge(source=flt.id, target=extra.id))
        return await asyncio.wait_for(run, timeout=10)

    try:
        status = asyncio.run(scenario())
    finally:
        db.close()

    assert status == ItemStatus.COMPLETED
    assert not any(e.get("node") == extra.id for e in events)
