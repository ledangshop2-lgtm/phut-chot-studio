"""Disk-backed completion for the local, useful end of a workflow.

The card status is presentation state.  It can remain ``completed`` after the
user edits a prompt or renames an item, so Run All must never use it as proof
that the current workflow is finished.  This module records and validates the
real local deliverable instead:

* the folder is resolved again from the item's *current* name;
* the last Edit/Rename node(s) are the completion anchors;
* the marker fingerprints only the graph that feeds those anchors, therefore
  YouTube and branches used exclusively for posting do not affect completion;
* every recorded output must still exist and be non-empty.

Existing output folders created before markers were introduced are migrated
conservatively from Edit checkpoints plus in-place Rename alias files.
"""
from __future__ import annotations

import json
import os
import pathlib
from collections import defaultdict
from typing import Any, Iterable

from app import nodes
from app.blocks.base import item_output_dir
from app.core.models import Block, Item
from app.engine.resume import (
    RENAME_ALIASES_NAME, NodeCheckpoint, digest, is_usable,
)


MARKER_VERSION = 1
MARKER_DIR = ".local_completion"
# File nội bộ của app, không phải kết quả người dùng đợi. Bảng chi tiết node
# dùng lại đúng bộ này (``app/ui/node_details.py``).
INTERNAL_FILES = frozenset({
    "manifest.json", "manifest.csv", "checkpoint.json", "voice_spec.json",
    "edit_spec.json", "timeline.txt", "audio_mix_graph.txt", "overlay_graph.txt",
})
# Node là "đích" của một nhánh vật liệu, và node tạo ra file bền làm bằng chứng.
# Cả hai tập lấy từ khai báo trong ``app/nodes/`` nên node mới tự vào đúng chỗ.
_MATERIAL_TYPES = nodes.types_where(lambda spec: spec.completion_anchor)
_DURABLE_PRODUCERS = nodes.types_where(lambda spec: spec.durable_producer)


def completion_anchors(item: Item) -> list[Block]:
    """Return the last enabled Edit/Rename nodes, ignoring YouTube.

    An Edit followed by Rename has only Rename as an anchor.  Independent
    material branches each remain anchors and all of them must be complete.
    """
    item_blocks = list(getattr(item, "blocks", ()) or ())
    item_edges = list(getattr(item, "edges", ()) or ())
    if not item_blocks:
        return []
    blocks = {block.id: block for block in item_blocks if block.enabled}
    outgoing: dict[str, list[str]] = defaultdict(list)
    for edge in item_edges:
        if edge.source in blocks and edge.target in blocks:
            outgoing[edge.source].append(edge.target)

    candidates = {
        block.id for block in blocks.values() if block.type in _MATERIAL_TYPES
    }
    if not candidates:
        # Sơ đồ không có Ghép video/Đổi tên — vd chỉ chạy Flow lấy video, hoặc
        # GPT ghi tiếp vào một file .txt. Trước đây những mục này KHÔNG có đích
        # vật liệu nào, nên "đã xong" luôn là False và "Chạy tất cả" chạy lại
        # chúng mãi mãi dù đủ file trên đĩa. Đích của chúng là node BỀN cuối
        # cùng của mỗi nhánh (Flow/Voice/GPT…), lọc bằng đúng phép duyệt dưới.
        candidates = {
            block.id for block in blocks.values()
            if block.type in _DURABLE_PRODUCERS
        }

    def reaches_later_material(start: str) -> bool:
        pending = list(outgoing.get(start, ()))
        seen: set[str] = set()
        while pending:
            node_id = pending.pop()
            if node_id in seen:
                continue
            seen.add(node_id)
            block = blocks.get(node_id)
            # Node đăng bài đẩy kết quả ra ngoài, không phải đích vật liệu.
            if block is None or nodes.attr(block.type, "is_publisher", False):
                continue
            if node_id in candidates:
                return True
            pending.extend(outgoing.get(node_id, ()))
        return False

    return [
        block for block in item_blocks
        if block.enabled and block.id in candidates
        and not reaches_later_material(block.id)
    ]


def _required_subgraph(item: Item, anchor_id: str) -> tuple[list[dict], list[dict]]:
    blocks = {block.id: block for block in item.blocks if block.enabled}
    incoming: dict[str, list[Any]] = defaultdict(list)
    for edge in item.edges:
        if edge.source in blocks and edge.target in blocks:
            incoming[edge.target].append(edge)

    required: set[str] = set()

    def visit(node_id: str) -> None:
        if node_id in required or node_id not in blocks:
            return
        required.add(node_id)
        for edge in incoming.get(node_id, ()):
            visit(edge.source)

    visit(anchor_id)
    block_rows = sorted(
        ({"id": block.id, "type": block.type.value, "params": block.params}
         for block in blocks.values() if block.id in required),
        key=lambda row: row["id"],
    )
    edge_rows = sorted(
        (edge.model_dump(mode="json") for edge in item.edges
         if edge.source in required and edge.target in required),
        key=lambda row: row["id"],
    )
    return block_rows, edge_rows


def anchor_fingerprint(item: Item, anchor_id: str) -> str:
    blocks, edges = _required_subgraph(item, anchor_id)
    return digest({"blocks": blocks, "edges": edges, "anchor": anchor_id})


def _marker_path(item: Item, cfg: Any, anchor_id: str) -> pathlib.Path:
    root = item_output_dir(item, cfg, platform="graph")
    return root / MARKER_DIR / f"{anchor_id}.json"


def _inside(root: pathlib.Path, path: pathlib.Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def record_anchor_completion(
        item: Item, cfg: Any, anchor: Block, outputs: Iterable[Any]) -> bool:
    """Record a completed local anchor if it is terminal for useful media."""
    if anchor.id not in {block.id for block in completion_anchors(item)}:
        return False
    root = item_output_dir(item, cfg, platform="graph")
    paths: list[pathlib.Path] = []
    for value in outputs:
        if not value:
            continue
        path = pathlib.Path(str(value))
        if is_usable(path) and _inside(root, path) and path not in paths:
            paths.append(path)
    if not paths:
        return False

    marker = _marker_path(item, cfg, anchor.id)
    marker.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": MARKER_VERSION,
        "anchor": anchor.id,
        "type": anchor.type.value,
        "fingerprint": anchor_fingerprint(item, anchor.id),
        "outputs": [str(path.resolve()) for path in paths],
    }
    temp = marker.with_suffix(".tmp")
    try:
        temp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, marker)
        return True
    except OSError:
        try:
            temp.unlink()
        except OSError:
            pass
        return False


def _valid_marker(item: Item, cfg: Any, anchor: Block) -> bool:
    marker = _marker_path(item, cfg, anchor.id)
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    if (data.get("version") != MARKER_VERSION
            or data.get("anchor") != anchor.id
            or data.get("type") != anchor.type.value
            or data.get("fingerprint") != anchor_fingerprint(item, anchor.id)):
        return False
    outputs = data.get("outputs")
    if not isinstance(outputs, list) or not outputs:
        return False
    root = item_output_dir(item, cfg, platform="graph")
    return all(
        _inside(root, pathlib.Path(str(path))) and is_usable(path)
        for path in outputs
    )


def node_result_dirs(item: Item, block: Block, cfg: Any) -> list[pathlib.Path]:
    """Thư mục kết quả bền của một node — công thức nằm trong file node."""
    return nodes.result_dirs(item, block, cfg)


def checkpoint_done(directory: pathlib.Path, block: Block) -> bool:
    """Checkpoint trong thư mục này báo node đã chạy xong hẳn."""
    return bool(NodeCheckpoint(
        directory, node_id=block.id,
        node_type=nodes.checkpoint_type(block)).read().get("done"))


def checkpoint_matches(directory: pathlib.Path, block: Block) -> bool:
    """The directory checkpoint belongs to this current graph node.

    GPT/Gemini/Claude checkpoints intentionally keep ``done=false`` because
    they support prompt-by-prompt partial resume.  For a renamed AI image, the
    matching checkpoint plus alias and real target file is the durable proof.
    """
    return bool(NodeCheckpoint(
        directory, node_id=block.id,
        node_type=nodes.checkpoint_type(block)).read())


def checkpoint_proves_done(directory: pathlib.Path, block: Block) -> bool:
    """Bằng chứng "node này đã chạy xong", đúng theo cách node đó ghi checkpoint."""
    if nodes.attr(block.type, "checkpoint_marks_done", False):
        return checkpoint_done(directory, block)
    return checkpoint_matches(directory, block)


def alias_outputs(directory: pathlib.Path) -> list[pathlib.Path]:
    try:
        data = json.loads(
            (directory / RENAME_ALIASES_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    aliases = data.get("aliases") if isinstance(data, dict) else None
    if not isinstance(aliases, dict) or not aliases:
        return []
    outputs: list[pathlib.Path] = []
    for target in aliases.values():
        # Alias files are deliberately basename-only; never follow a damaged
        # sidecar outside the producer directory.
        if pathlib.Path(str(target)).name != str(target):
            return []
        path = directory / str(target)
        if is_usable(path) and path not in outputs:
            outputs.append(path)
    return outputs


def upstream_durable_blocks(item: Item, start_ids: Iterable[str]) -> list[Block]:
    blocks = {block.id: block for block in item.blocks if block.enabled}
    incoming: dict[str, list[str]] = defaultdict(list)
    for edge in item.edges:
        if edge.source in blocks and edge.target in blocks:
            incoming[edge.target].append(edge.source)
    found: dict[str, Block] = {}
    pending = list(start_ids)
    seen: set[str] = set()
    while pending:
        node_id = pending.pop()
        if node_id in seen:
            continue
        seen.add(node_id)
        block = blocks.get(node_id)
        if block is None:
            continue
        if block.type in _DURABLE_PRODUCERS:
            found[block.id] = block
        else:
            pending.extend(incoming.get(node_id, ()))
    return list(found.values())


def _legacy_anchor_outputs(item: Item, cfg: Any, anchor: Block) -> list[pathlib.Path]:
    """Bằng chứng dè dặt cho thư mục tạo trước khi có marker hoàn tất.

    Cách chứng minh khác nhau hẳn giữa các loại node (Ghép video có file render,
    Đổi tên chỉ có file alias), nên mỗi node tự khai ``legacy_outputs`` trong
    file của nó. Node không khai thì không có đường di trú — đúng ý đồ dè dặt.
    """
    hook = nodes.attr(anchor.type, "legacy_outputs")
    return list(hook(item, cfg, anchor)) if hook is not None else []


def item_has_completed_local_output(item: Item, cfg: Any) -> bool:
    """True only when current name + current useful graph match real files."""
    anchors = completion_anchors(item)
    if not anchors:
        return False
    if all(_valid_marker(item, cfg, anchor) for anchor in anchors):
        return True

    # Old folders have no marker.  Migrate only from real producer checkpoints,
    # Rename aliases and non-empty files in the folder resolved from the
    # current item name.  DB timestamps/status are intentionally irrelevant:
    # saving the graph or a failed YouTube node may update them after the local
    # Edit/Rename output was already finished.
    migrated: list[tuple[Block, list[pathlib.Path]]] = []
    for anchor in anchors:
        outputs = _legacy_anchor_outputs(item, cfg, anchor)
        if not outputs:
            return False
        migrated.append((anchor, outputs))
    for anchor, outputs in migrated:
        record_anchor_completion(item, cfg, anchor, outputs)
    return all(_valid_marker(item, cfg, anchor) for anchor in anchors)


def anchor_outputs_on_disk(item: Item, cfg: Any, anchor: Block) -> list[pathlib.Path]:
    """Kết quả thật của một node đích đang nằm trong thư mục của nó."""
    outputs: list[pathlib.Path] = []
    for folder in node_result_dirs(item, anchor, cfg):
        try:
            found = sorted(folder.rglob("*"))
        except OSError:
            continue
        for path in found:
            if not path.is_file() or path.name.startswith("."):
                continue
            if path.name in INTERNAL_FILES or not is_usable(path):
                continue
            outputs.append(path)
    return outputs


def mark_item_completed(item: Item, cfg: Any) -> tuple[bool, str]:
    """Ghi dấu hoàn tất cho mọi node đích từ file ĐANG CÓ trên đĩa.

    Dành cho thư mục có từ trước khi app biết ghi dấu: người dùng nhìn thấy kết
    quả đã đủ, nhưng "Chạy tất cả" thì không có bằng chứng nào để bỏ qua. Đây
    là quyết định của người dùng chứ không phải app tự đoán — app tuyệt đối
    không suy ra "xong" từ trạng thái thẻ hay từ checkpoint dở dang.
    """
    anchors = completion_anchors(item)
    if not anchors:
        return False, ("Sơ đồ này chưa có node nào tạo ra file bền để coi là "
                       "đích (Ghép video, Đổi tên, Flow, Voice, GPT…).")
    missing: list[str] = []
    for anchor in anchors:
        outputs = anchor_outputs_on_disk(item, cfg, anchor)
        if not outputs or not record_anchor_completion(item, cfg, anchor, outputs):
            missing.append(nodes.label_of(anchor.type))
    if missing:
        return False, ("Chưa thấy kết quả trên đĩa của: "
                       + ", ".join(dict.fromkeys(missing))
                       + f". Thư mục đang dò: {item_output_dir(item, cfg, platform='graph')}")
    return True, f"Đã đánh dấu {len(anchors)} node đích là xong."
