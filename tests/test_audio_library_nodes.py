from pathlib import Path

import pytest

from app.blocks.base import DataKind, BLOCK_IO, uses_branched_graph
from app.core.block_schema import SCHEMAS
from app.core.config import AppConfig
from app.core.models import Block, BlockType, Edge, Item
from app.engine.executor import StageOutput, WorkflowExecutor
from app.ui import graph_editor
from app.ui.graph_editor import in_labels, out_labels


def test_audio_library_nodes_have_folder_picker_and_named_output():
    music = Block(type=BlockType.MUSIC_LIBRARY)
    sfx = Block(type=BlockType.SFX_LIBRARY)

    assert SCHEMAS[music.type][0][2] == "folder"
    assert SCHEMAS[sfx.type][0][2] == "folder"
    assert out_labels(music) == ["Folder nhạc nền"]
    assert out_labels(sfx) == ["Folder SFX"]
    assert BLOCK_IO[music.type][1] == DataKind.FOLDER
    assert BLOCK_IO[sfx.type][1] == DataKind.FOLDER


def test_edit_exposes_library_folder_ports_at_the_end():
    labels = in_labels(Block(type=BlockType.EDIT))

    assert labels[-2:] == ["Folder nhạc nền", "Folder SFX"]
    assert labels.index("Folder nhạc nền") == 5
    assert labels.index("Folder SFX") == 6


def test_library_node_forces_graph_execution():
    source = Block(type=BlockType.MUSIC_LIBRARY, params={"path": "D:/music"})
    edit = Block(type=BlockType.EDIT)
    item = Item(
        blocks=[source, edit],
        edges=[Edge(source=source.id, target=edit.id, target_port=5)],
    )

    assert uses_branched_graph(item)


def test_connected_library_folder_overrides_fallback(tmp_path: Path):
    connected = tmp_path / "connected"
    fallback = tmp_path / "fallback"
    connected.mkdir()
    fallback.mkdir()
    packet = StageOutput(str(connected), str(connected))

    actual = WorkflowExecutor._library_folder(
        [packet], str(fallback), "kho nhạc nền")

    assert Path(actual) == connected.resolve()


def test_library_folder_rejects_missing_path(tmp_path: Path):
    with pytest.raises(RuntimeError, match="không tồn tại"):
        WorkflowExecutor._library_folder(
            [], str(tmp_path / "missing"), "kho SFX")


def test_new_library_node_is_seeded_from_global_default(tmp_path: Path):
    cfg = AppConfig()
    cfg.edit.music_library = str(tmp_path / "music-default")
    node = Block(type=BlockType.MUSIC_LIBRARY)

    changed = graph_editor.seed_library_default(node, cfg)

    assert changed
    assert node.params["path"] == cfg.edit.music_library


def test_existing_node_path_is_not_overwritten_by_default(tmp_path: Path):
    cfg = AppConfig()
    cfg.edit.sfx_library = str(tmp_path / "global-sfx")
    node = Block(
        type=BlockType.SFX_LIBRARY,
        params={"path": str(tmp_path / "workflow-sfx")},
    )

    changed = graph_editor.seed_library_default(node, cfg)

    assert not changed
    assert node.params["path"].endswith("workflow-sfx")


def test_accepting_library_node_saves_new_global_default(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = AppConfig()
    selected = str(tmp_path / "new-sfx")
    node = Block(type=BlockType.SFX_LIBRARY, params={"path": selected})
    saved = []
    monkeypatch.setattr(graph_editor, "save_config", lambda value: saved.append(value))

    changed = graph_editor.save_library_default(node, cfg)

    assert changed
    assert cfg.edit.sfx_library == selected
    assert saved == [cfg]
