import json
import os
import asyncio
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item, ItemStatus
from app.ui.graph_editor import DETAIL_H, GraphEditor
from app.ui.node_details import NodeDetailsDialog, load_persisted_node_rows, node_result_dirs


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def context(tmp_path: Path):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "details.sqlite3")
    try:
        yield cfg, db
    finally:
        db.close()


def test_gpt_manifest_restores_prompt_profile_and_all_results(context):
    cfg, db = context
    block = Block(type=BlockType.GPT, params={"outputs": ["kịch bản", "tiêu đề"]})
    item = Item(name="Chi tiết GPT", blocks=[block])
    db.upsert_item(item)
    folder = node_result_dirs(item, block, cfg)
    assert folder == []

    folder = (Path(cfg.folders.output_root) / item.name / "txt_branches"
              / f"gpt_{block.id[-6:]}")
    folder.mkdir(parents=True)
    first = folder / "000001_file_01_kich_ban.txt"
    second = folder / "000001_file_02_tieu_de.txt"
    first.write_text("Nội dung", encoding="utf-8")
    second.write_text("Tiêu đề", encoding="utf-8")
    (folder / "manifest.json").write_text(json.dumps([
        {"task": 1, "prompt": "Viết video", "profile_id": "p1",
         "profile_name": "GPT 001", "file_number": 1,
         "purpose": "kịch bản", "path": str(first), "status": "success"},
        {"task": 1, "prompt": "Viết video", "profile_id": "p1",
         "profile_name": "GPT 001", "file_number": 2,
         "purpose": "tiêu đề", "path": str(second), "status": "success"},
    ], ensure_ascii=False), encoding="utf-8")

    rows = load_persisted_node_rows(item, block, db, cfg)
    assert len(rows) == 1
    assert rows[0]["prompt"] == "Viết video"
    assert rows[0]["profile"] == "GPT 001"
    assert rows[0]["paths"] == [str(first), str(second)]


def test_flow_live_rows_show_assignment_then_download(context, qt_app, tmp_path: Path):
    cfg, db = context
    block = Block(type=BlockType.FLOW)
    item = Item(name="Chi tiết Flow", blocks=[block])
    db.upsert_item(item)
    output = tmp_path / "1.mp4"
    output.write_bytes(b"video")

    dialog = NodeDetailsDialog(item, block, db, cfg)
    dialog.apply_event({
        "type": "stage_start", "node": block.id, "total": 2,
    })
    dialog.apply_event({
        "type": "flow_task_assigned", "node": block.id, "index": 1,
        "prompt": "Cảnh một", "profile": "Flow 001",
    })
    running = dialog._combined_rows()[0]
    assert running["status"] == "running"
    assert running["profile"] == "Flow 001"

    dialog.apply_event({
        "type": "flow_task_done", "node": block.id, "index": 1,
        "prompt": "Cảnh một", "profile": "Flow 001", "output_file": str(output),
    })
    done = dialog._combined_rows()[0]
    assert done["status"] == "success"
    assert done["paths"] == [str(output)]

    # Bảng chỉ hiển thị: 4 cột phẳng, không nút bấm trong ô nào.
    dialog._repaint()
    assert dialog.COLUMNS == ["Mục (STT)", "Nội dung", "Tên video", "Trạng thái"]
    assert [dialog.table.item(0, column).text() for column in range(4)] == [
        "1", "Cảnh một", "1.mp4", "Hoàn tất"]
    assert all(dialog.table.cellWidget(0, column) is None for column in range(4))
    dialog.close()


def test_every_graph_node_has_an_always_visible_detail_footer(context, qt_app):
    cfg, db = context
    block = Block(type=BlockType.PROMPT, params={"text": "a\nb"})
    item = Item(name="Nút chi tiết", blocks=[block])
    db.upsert_item(item)
    editor = GraphEditor(item, db, cfg)
    node = editor.nodes[block.id]

    assert node.details_rect().height() == DETAIL_H
    assert node.boundingRect().contains(node.details_rect())
    editor.open_node_details(node)
    assert block.id in editor._detail_dialogs
    editor._detail_dialogs[block.id].close()
    editor.close()


def test_graph_done_event_carries_direct_intermediate_results(context):
    from app.engine.executor import WorkflowExecutor

    cfg, db = context
    prompt = Block(type=BlockType.PROMPT, params={"text": "một\nhai"})
    split = Block(type=BlockType.SPLIT, params={"mode": "lines"})
    item = Item(name="Kết quả live", blocks=[prompt, split],
                edges=[Edge(source=prompt.id, target=split.id)])
    db.upsert_item(item)
    events = []
    executor = WorkflowExecutor(
        db=db, gpm=None, pm=None, cfg=cfg, store=None, hub=object(),
        progress=lambda event: events.append(dict(event)))

    status = asyncio.run(executor._run_graph(item))
    assert status == ItemStatus.COMPLETED
    done = next(event for event in events
                if event.get("type") == "graph_node_done"
                and event.get("node") == split.id)
    assert [result["value"] for result in done["results"]] == ["một", "hai"]
