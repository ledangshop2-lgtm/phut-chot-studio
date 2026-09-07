"""Mũi tên ▾ trên node AI: đổi GPT ⇄ Gemini ⇄ Claude mà không phải nối lại dây."""
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMenu, QMessageBox

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Block, BlockType, Edge, Item
from app.ui import graph_editor
from app.ui.graph_editor import (
    SWAP_CHOICES, GraphEditor, dropped_content_labels, out_labels,
    swap_block_type,
)


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def context(tmp_path: Path):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    db = Database(tmp_path / "swap.sqlite3")
    try:
        yield cfg, db
    finally:
        db.close()


def test_three_ai_nodes_offer_each_other():
    for bt in (BlockType.GPT, BlockType.GEMINI, BlockType.CLAUDE):
        assert SWAP_CHOICES[bt] == [BlockType.GPT, BlockType.GEMINI, BlockType.CLAUDE]
    # Những node khác không có mũi tên: hợp đồng vào/ra của chúng khác hẳn.
    assert BlockType.FLOW not in SWAP_CHOICES
    assert BlockType.EDIT not in SWAP_CHOICES


def test_swap_keeps_id_branches_and_shared_params():
    block = Block(type=BlockType.GPT, x=120.0, y=64.0, params={
        "result_timeout": 600, "attachments": ["a.txt"],
        "outputs": ["kịch bản", "tiêu đề"]})
    block_id = block.id

    assert swap_block_type(block, BlockType.CLAUDE)

    assert block.type is BlockType.CLAUDE
    assert block.id == block_id          # dây nối trỏ theo id nên không đứt
    assert (block.x, block.y) == (120.0, 64.0)
    assert block.params["result_timeout"] == 600
    assert block.params["attachments"] == ["a.txt"]
    assert out_labels(block) == ["kịch bản", "tiêu đề"]


def test_swap_to_claude_drops_the_image_output_setting():
    block = Block(type=BlockType.GPT, params={"output_kind": "image"})

    assert swap_block_type(block, BlockType.CLAUDE)
    assert "output_kind" not in block.params      # Claude không tạo ảnh

    assert swap_block_type(block, BlockType.GEMINI)
    assert "output_kind" not in block.params      # không tự bật lại


def test_swap_refuses_types_outside_the_group():
    assert not swap_block_type(Block(type=BlockType.GPT), BlockType.GPT)
    assert not swap_block_type(Block(type=BlockType.GPT), BlockType.FLOW)
    assert not swap_block_type(Block(type=BlockType.EDIT), BlockType.GPT)


def test_editor_swap_keeps_edges_and_saves(qt_app, context):
    cfg, db = context
    prompt = Block(type=BlockType.PROMPT, params={"text": "xin chào"})
    ai = Block(type=BlockType.GPT, params={"result_timeout": 300})
    voice = Block(type=BlockType.VOICE)
    item = Item(name="Đổi loại node", blocks=[prompt, ai, voice], edges=[
        Edge(source=prompt.id, target=ai.id),
        Edge(source=ai.id, target=voice.id),
    ])
    db.upsert_item(item)
    editor = GraphEditor(item, db, cfg)
    try:
        editor.swap_node_type(editor.nodes[ai.id], BlockType.GEMINI)

        assert ai.type is BlockType.GEMINI
        assert len(editor.edge_items) == 2
        assert {(e.edge.source, e.edge.target) for e in editor.edge_items} == {
            (prompt.id, ai.id), (ai.id, voice.id)}
        saved = next(b for b in db.list_items()[0].blocks if b.id == ai.id)
        assert saved.type is BlockType.GEMINI
        assert saved.params["result_timeout"] == 300
    finally:
        editor.close()


def test_editor_swap_asks_before_losing_image_output(qt_app, context, monkeypatch):
    cfg, db = context
    ai = Block(type=BlockType.GPT, params={"output_kind": "image"})
    item = Item(name="Ảnh sang Claude", blocks=[ai])
    db.upsert_item(item)
    editor = GraphEditor(item, db, cfg)
    try:
        monkeypatch.setattr(graph_editor.QMessageBox, "question",
                            staticmethod(lambda *a, **k: QMessageBox.No))
        editor.swap_node_type(editor.nodes[ai.id], BlockType.CLAUDE)
        assert ai.type is BlockType.GPT          # từ chối thì giữ nguyên
        assert ai.params["output_kind"] == "image"

        monkeypatch.setattr(graph_editor.QMessageBox, "question",
                            staticmethod(lambda *a, **k: QMessageBox.Yes))
        editor.swap_node_type(editor.nodes[ai.id], BlockType.CLAUDE)
        assert ai.type is BlockType.CLAUDE
        assert "output_kind" not in ai.params
    finally:
        editor.close()


def test_prompt_and_read_list_offer_each_other():
    """Gõ tay hay lấy từ bảng: đổi được mà không phải nối lại dây."""
    for bt in (BlockType.PROMPT, BlockType("read_list")):
        assert SWAP_CHOICES[bt] == [BlockType.PROMPT, BlockType("read_list")]
    # Chỗ chứa nội dung của hai loại khác nhau, và app biết trước sẽ mất gì.
    typed = Block(type=BlockType.PROMPT, params={"text": "xin chào"})
    assert dropped_content_labels(typed, BlockType("read_list"))
    assert not dropped_content_labels(Block(type=BlockType.PROMPT),
                                      BlockType("read_list"))


def test_swap_between_the_two_sources_keeps_the_wiring(qt_app, context):
    cfg, db = context
    source = Block(type=BlockType.PROMPT, params={"text": "xin chào"})
    ai = Block(type=BlockType.GPT)
    item = Item(name="Nguồn văn bản", blocks=[source, ai],
                edges=[Edge(source=source.id, target=ai.id)])
    db.upsert_item(item)
    editor = GraphEditor(item, db, cfg)
    try:
        assert swap_block_type(source, BlockType("read_list"))

        assert source.type is BlockType("read_list")
        assert "text" not in source.params        # Đọc danh sách không có ô đó
        assert len(editor.edge_items) == 1
    finally:
        editor.close()


def test_editor_asks_before_throwing_away_a_typed_prompt(qt_app, context,
                                                         monkeypatch):
    cfg, db = context
    source = Block(type=BlockType.PROMPT, params={"text": "xin chào"})
    item = Item(name="Hỏi trước khi mất chữ", blocks=[source])
    db.upsert_item(item)
    editor = GraphEditor(item, db, cfg)
    try:
        asked: list = []
        monkeypatch.setattr(
            graph_editor.QMessageBox, "question",
            staticmethod(lambda *a, **k: asked.append(a) or QMessageBox.No))
        editor.swap_node_type(editor.nodes[source.id], BlockType("read_list"))

        assert source.type is BlockType.PROMPT     # từ chối thì giữ nguyên
        assert source.params["text"] == "xin chào"
        assert asked                               # và có hỏi, không im lặng

        monkeypatch.setattr(graph_editor.QMessageBox, "question",
                            staticmethod(lambda *a, **k: QMessageBox.Yes))
        editor.swap_node_type(editor.nodes[source.id], BlockType("read_list"))
        assert source.type is BlockType("read_list")
    finally:
        editor.close()


def test_an_empty_source_node_swaps_without_a_question(qt_app, context,
                                                       monkeypatch):
    """Chưa gõ gì thì chẳng mất gì — đừng bắt bấm thêm một hộp thoại."""
    cfg, db = context
    source = Block(type=BlockType.PROMPT, params={"text": ""})
    item = Item(name="Nguồn trống", blocks=[source])
    db.upsert_item(item)
    editor = GraphEditor(item, db, cfg)
    try:
        monkeypatch.setattr(
            graph_editor.QMessageBox, "question",
            staticmethod(lambda *a, **k: pytest.fail("không được hỏi")))
        editor.swap_node_type(editor.nodes[source.id], BlockType("read_list"))

        assert source.type is BlockType("read_list")
    finally:
        editor.close()


def test_swap_is_refused_while_that_node_is_running(qt_app, context, monkeypatch):
    cfg, db = context
    ai = Block(type=BlockType.GPT)
    item = Item(name="Đang chạy", blocks=[ai])
    db.upsert_item(item)
    editor = GraphEditor(item, db, cfg)
    try:
        seen: list = []
        monkeypatch.setattr(graph_editor.QMessageBox, "information",
                            staticmethod(lambda *a, **k: seen.append(a)))
        editor.handle_engine_event({"type": "graph_node_start", "node": ai.id})

        editor.swap_node_type(editor.nodes[ai.id], BlockType.CLAUDE)

        assert ai.type is BlockType.GPT
        assert seen                                   # có báo lý do, không im lặng

        editor.handle_engine_event({"type": "graph_node_done", "node": ai.id})
        editor.swap_node_type(editor.nodes[ai.id], BlockType.CLAUDE)
        assert ai.type is BlockType.CLAUDE
    finally:
        editor.close()


def test_swap_button_only_on_ai_nodes_and_clear_of_the_other_controls(qt_app, context):
    cfg, db = context
    ai = Block(type=BlockType.CLAUDE)
    edit = Block(type=BlockType.EDIT)
    item = Item(name="Vị trí mũi tên", blocks=[ai, edit])
    db.upsert_item(item)
    editor = GraphEditor(item, db, cfg)
    try:
        node = editor.nodes[ai.id]
        rect = node.swap_rect()

        assert rect is not None
        assert editor.nodes[edit.id].swap_rect() is None
        assert not rect.intersects(node.details_rect())      # không đè nút Chi tiết
        assert rect.right() < graph_editor.NODE_W - 24       # chừa chỗ chấm trạng thái

        menu = QMenu()
        editor._fill_swap_menu(menu, node)
        actions = menu.actions()
        assert [a.text() for a in actions] == ["GPT", "Gemini", "Claude"]
        current = next(a for a in actions if a.text() == "Claude")
        assert current.isChecked() and not current.isEnabled()
    finally:
        editor.close()
