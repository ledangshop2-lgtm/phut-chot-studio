"""Dây nối đến từ node bị bỏ qua thì KHÔNG được chạy hoạt ảnh.

Khi node Flow phía sau còn checkpoint, executor cắt luôn nhánh sinh prompt ở
trước nó (``graph_node_skipped``) và Flow chạy bằng prompt đã lưu trong
checkpoint của chính nó. Sơ đồ mà vẫn cho dây từ nhánh bị cắt nhấp nháy chảy
vào Flow thì người dùng đọc thành "Gemini chưa xong đã truyền dữ liệu".
"""
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item
from app.ui.graph_editor import GraphEditor


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def context(tmp_path: Path):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "bypass.sqlite3")
    try:
        yield cfg, db
    finally:
        db.close()


def _chain(db):
    """Prompt -> Gemini -> Chia dữ liệu -> Flow, đúng hình trong sơ đồ thật."""
    prompt = Block(type=BlockType.PROMPT, params={"text": "a"})
    gemini = Block(type=BlockType.GEMINI)
    split = Block(type=BlockType.SPLIT)
    flow = Block(type=BlockType.FLOW)
    item = Item(name="Nhánh bị cắt", blocks=[prompt, gemini, split, flow], edges=[
        Edge(source=prompt.id, target=gemini.id),
        Edge(source=gemini.id, target=split.id),
        Edge(source=split.id, target=flow.id),
    ])
    db.upsert_item(item)
    return item, prompt, gemini, split, flow


def _edge_between(editor, src, dst):
    return next(e for e in editor.edge_items
                if e.edge.source == src.id and e.edge.target == dst.id)


def test_edge_from_a_skipped_node_never_animates(qt_app, context):
    cfg, db = context
    item, prompt, gemini, split, flow = _chain(db)
    editor = GraphEditor(item, db, cfg)
    try:
        editor.handle_engine_event({"type": "item_start", "item": item.id})
        for block in (prompt, gemini, split):
            editor.handle_engine_event(
                {"type": "graph_node_skipped", "item": item.id, "node": block.id})
        editor.handle_engine_event(
            {"type": "graph_node_start", "item": item.id, "node": flow.id})

        into_flow = _edge_between(editor, split, flow)
        assert not into_flow._active        # không nhấp nháy: dây này rỗng
        assert into_flow._bypassed          # vẽ mờ để thấy nhánh bị cắt
        assert editor.nodes[gemini.id]._pct == "dùng lại"
        # Không có dây nào sáng thì đồng hồ hoạt ảnh cũng phải tắt.
        assert not editor._edge_anim_timer.isActive()
    finally:
        editor.close()


def test_a_real_upstream_still_animates_into_the_running_node(qt_app, context):
    cfg, db = context
    item, prompt, gemini, split, flow = _chain(db)
    editor = GraphEditor(item, db, cfg)
    try:
        editor.handle_engine_event({"type": "item_start", "item": item.id})
        editor.handle_engine_event(
            {"type": "graph_node_start", "item": item.id, "node": gemini.id})

        into_gemini = _edge_between(editor, prompt, gemini)
        assert into_gemini._active
        assert not into_gemini._bypassed
        assert editor._edge_anim_timer.isActive()
    finally:
        editor.close()


def test_a_new_run_clears_the_bypass_marks(qt_app, context):
    cfg, db = context
    item, prompt, gemini, split, flow = _chain(db)
    editor = GraphEditor(item, db, cfg)
    try:
        editor.handle_engine_event({"type": "item_start", "item": item.id})
        editor.handle_engine_event(
            {"type": "graph_node_skipped", "item": item.id, "node": gemini.id})
        assert _edge_between(editor, gemini, split)._bypassed

        editor.handle_engine_event({"type": "item_start", "item": item.id})

        assert not _edge_between(editor, gemini, split)._bypassed
        assert editor._skipped_node_ids == set()
        assert editor.nodes[gemini.id]._pct is None
    finally:
        editor.close()
