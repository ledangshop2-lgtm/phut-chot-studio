from __future__ import annotations

from app.blocks.base import item_output_dir
from app.core.config import AppConfig
from app.core.models import Block, BlockType, Edge, Item, ItemStatus
from app.engine.item_completion import (
    MARKER_DIR, completion_anchors, item_has_completed_local_output,
    record_anchor_completion,
)
from app.engine.resume import NodeCheckpoint, record_rename_alias


def _cfg(tmp_path):
    cfg = AppConfig()
    cfg.folders.output_root = str(tmp_path / "outputs")
    return cfg


def _rename_item(name="Muc 1"):
    content = Block(type=BlockType.PROMPT, params={"text": "noi dung A"})
    edit = Block(type=BlockType.EDIT, params={"resolution": "1080p"})
    names = Block(type=BlockType.PROMPT, params={"text": "ten A"})
    rename = Block(type=BlockType.RENAME)
    seo = Block(type=BlockType.PROMPT, params={"text": "mo ta dang bai"})
    youtube = Block(type=BlockType.YOUTUBE, params={"channel": "A"})
    item = Item(
        name=name,
        blocks=[content, edit, names, rename, seo, youtube],
        edges=[
            Edge(source=content.id, target=edit.id),
            Edge(source=names.id, target=rename.id, target_port=0),
            Edge(source=edit.id, target=rename.id, target_port=1),
            Edge(source=rename.id, target=youtube.id, target_port=0),
            Edge(source=seo.id, target=youtube.id, target_port=2),
        ],
    )
    return item, content, edit, names, rename, seo, youtube


def _record_rename_result(item, rename, cfg):
    root = item_output_dir(item, cfg, platform="graph")
    output = root / "edit_branches" / "edit_result" / "video-final.mp4"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"video")
    assert record_anchor_completion(item, cfg, rename, [output])
    return output


def test_last_edit_before_rename_is_not_a_separate_anchor():
    item, _content, _edit, _names, rename, _seo, _youtube = _rename_item()
    assert [block.id for block in completion_anchors(item)] == [rename.id]


def test_disk_marker_not_completed_label_is_the_source_of_truth(tmp_path):
    cfg = _cfg(tmp_path)
    item, _content, _edit, _names, rename, _seo, _youtube = _rename_item()
    item.status = ItemStatus.FAILED
    _record_rename_result(item, rename, cfg)

    assert item_has_completed_local_output(item, cfg)

    empty = Item(name="Chi co nhan", status=ItemStatus.COMPLETED,
                 blocks=[Block(type=BlockType.EDIT)])
    assert not item_has_completed_local_output(empty, cfg)


def test_editing_a_relevant_prompt_invalidates_completed_output(tmp_path):
    cfg = _cfg(tmp_path)
    item, content, _edit, _names, rename, _seo, _youtube = _rename_item()
    _record_rename_result(item, rename, cfg)
    assert item_has_completed_local_output(item, cfg)

    content.params["text"] = "noi dung B"

    assert not item_has_completed_local_output(item, cfg)


def test_youtube_and_posting_only_changes_do_not_invalidate_local_output(tmp_path):
    cfg = _cfg(tmp_path)
    item, _content, _edit, _names, rename, seo, youtube = _rename_item()
    _record_rename_result(item, rename, cfg)

    seo.params["text"] = "mo ta moi"
    youtube.params["channel"] = "B"

    assert item_has_completed_local_output(item, cfg)


def test_current_item_name_must_point_to_the_folder_with_the_output(tmp_path):
    cfg = _cfg(tmp_path)
    item, _content, _edit, _names, rename, _seo, _youtube = _rename_item("Ngay 23")
    _record_rename_result(item, rename, cfg)
    assert item_has_completed_local_output(item, cfg)

    item.name = "Ngay 24"

    assert not item_has_completed_local_output(item, cfg)


def _make_legacy_renamed_edit(item, edit, cfg):
    root = item_output_dir(item, cfg, platform="graph")
    directory = root / "edit_branches" / f"edit_{edit.id[-6:]}"
    directory.mkdir(parents=True, exist_ok=True)
    canonical = directory / "output.mp4"
    canonical.write_bytes(b"old completed render")
    NodeCheckpoint(directory, node_id=edit.id, node_type="edit").write(
        signature="legacy", done=True)
    renamed = directory / "video da doi ten.mp4"
    canonical.rename(renamed)
    record_rename_alias(canonical, renamed)
    return renamed


def test_existing_edit_and_rename_folder_is_migrated_without_using_status(tmp_path):
    cfg = _cfg(tmp_path)
    item, _content, edit, _names, _rename, _seo, _youtube = _rename_item()
    item.status = ItemStatus.FAILED
    item.ended_at = 100.0
    item.updated_at = 100.0
    _make_legacy_renamed_edit(item, edit, cfg)

    assert item_has_completed_local_output(item, cfg)
    marker_dir = item_output_dir(item, cfg, platform="graph") / MARKER_DIR
    assert any(marker_dir.glob("*.json"))


def test_legacy_folder_uses_real_final_files_not_db_timestamps(tmp_path):
    cfg = _cfg(tmp_path)
    item, _content, edit, _names, _rename, _seo, _youtube = _rename_item()
    item.status = ItemStatus.COMPLETED
    item.ended_at = 100.0
    item.updated_at = 200.0
    _make_legacy_renamed_edit(item, edit, cfg)

    assert item_has_completed_local_output(item, cfg)
