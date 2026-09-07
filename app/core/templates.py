"""Reusable workflow templates.

A template stores graph structure and reusable technical settings. Per-run
content (prompts, input files, attachments, character assets, edit sources) is
blanked by default, but the user may tick individual nodes when saving to keep
everything they configured for those nodes exactly as-is.
"""
from __future__ import annotations

import copy

from app import nodes
from app.core.block_schema import BLOCK_LABELS, SCHEMAS
from app.core.models import Block, BlockType, Edge, Item, WorkflowTemplate

# Node có các cổng ra do người dùng tự đặt tên (mỗi cổng một file sinh ra).
_BRANCHABLE = nodes.types_where(lambda spec: spec.branchable)

# Tham số nào là NỘI DUNG của lần chạy chứ không phải cài đặt tái dùng được.
# Mỗi loại node tự khai trong ``template_blank`` ở file node của nó; nhãn nhánh
# (``outputs``), lựa chọn model, thời gian chờ, cài đặt encoder… đều giữ lại.
_CLEAR_BY_TYPE: dict[BlockType, dict[str, object]] = nodes.template_blanks()


def alpha_suffix(n: int) -> str:
    """1 -> A, 26 -> Z, 27 -> AA (same node naming the Excel workbook uses)."""
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def block_display_names(blocks: list[Block]) -> list[str]:
    """Human node names ("Prompt A", "GPT B"), matching the Excel columns."""
    counters: dict[BlockType, int] = {}
    names: list[str] = []
    for block in blocks:
        counters[block.type] = counters.get(block.type, 0) + 1
        label = BLOCK_LABELS.get(block.type, block.type.value)
        names.append(f"{label} {alpha_suffix(counters[block.type])}")
    return names


# Keys the parameter editor never shows, so they have no schema label.
_EXTRA_LABELS = {"items": "Danh sách prompt", "outputs": "Tên nhánh"}


def param_labels(block_type: BlockType) -> dict[str, str]:
    """Nhãn người đọc được của từng ô tham số, kể cả ô không hiện trong bảng."""
    labels = {key: label for key, label, *_ in SCHEMAS.get(block_type, [])}
    return {**_EXTRA_LABELS, **labels}


# Tên cũ, giữ cho phần còn lại của file.
_param_labels = param_labels


def content_keys(block: Block) -> list[str]:
    """Param keys of this block that a template blanks unless the node is kept."""
    keys = [k for k in _CLEAR_BY_TYPE.get(block.type, {}) if k in block.params]
    if block.type in _BRANCHABLE and block.params.get("outputs"):
        keys.append("outputs")
    return keys


def content_summary(block: Block) -> str:
    """Short description of the user-entered content this node currently holds.

    Empty string = nothing that a template would drop, i.e. ticking the node
    changes nothing because all of its settings are saved either way.
    """
    labels = _param_labels(block.type)
    parts: list[str] = []
    for key in content_keys(block):
        value = block.params.get(key)
        label = labels.get(key, key)
        if isinstance(value, (list, tuple)):
            if not value:
                continue
            if key == "outputs":
                parts.append(f"{label}: " + ", ".join(str(x) for x in value))
            elif key == "items":
                parts.append(f"{label}: {len(value)} prompt")
            else:
                parts.append(f"{label}: {len(value)} tệp")
            continue
        text = str(value or "").strip()
        if not text:
            continue
        text = " ".join(text.split())
        if len(text) > 48:
            text = text[:48] + "…"
        parts.append(f"{label}: {text}")
    return "  •  ".join(parts)


def sanitized_blocks(blocks: list[Block], keep_ids: set[str] | None = None) -> list[Block]:
    """Clone blocks, blanking input content except for explicitly kept nodes."""
    keep_ids = keep_ids or set()
    result: list[Block] = []
    for block in blocks:
        params = copy.deepcopy(block.params)
        if block.id not in keep_ids:
            for key, blank in _CLEAR_BY_TYPE.get(block.type, {}).items():
                if key in params:
                    params[key] = copy.deepcopy(blank)
            # Branch count is structural, but branch descriptions are user-entered.
            # Preserve only the number of ports with neutral labels.
            if block.type in _BRANCHABLE and params.get("outputs"):
                count = len(list(params.get("outputs") or []))
                params["outputs"] = [f"File {i + 1}" for i in range(count)]
        result.append(Block(
            id=block.id,
            type=block.type,
            enabled=block.enabled,
            params=params,
            x=block.x,
            y=block.y,
        ))
    return result


def template_from_item(item: Item, name: str, *, keep_block_ids: set[str] | None = None,
                       template_id: str | None = None,
                       created_at: float | None = None) -> WorkflowTemplate:
    data = {
        "name": name.strip() or "Mẫu sơ đồ",
        "blocks": sanitized_blocks(item.blocks, keep_block_ids),
        "edges": [Edge.model_validate(e.model_dump()) for e in item.edges],
        "retry_policy": item.retry_policy.model_copy(deep=True),
    }
    if template_id:
        data["id"] = template_id
    if created_at is not None:
        data["created_at"] = created_at
    return WorkflowTemplate(**data)


def item_from_template(template: WorkflowTemplate, *, name: str | None = None) -> Item:
    """Create a fresh workflow with fresh node/edge IDs from a saved template."""
    idmap: dict[str, str] = {}
    blocks: list[Block] = []
    for block in template.blocks:
        new_block = Block(
            type=block.type,
            enabled=block.enabled,
            params=copy.deepcopy(block.params),
            x=block.x,
            y=block.y,
        )
        idmap[block.id] = new_block.id
        blocks.append(new_block)

    edges: list[Edge] = []
    for edge in template.edges:
        if edge.source not in idmap or edge.target not in idmap:
            continue
        edges.append(Edge(
            source=idmap[edge.source],
            target=idmap[edge.target],
            source_port=edge.source_port,
            target_port=edge.target_port,
        ))

    return Item(
        name=(name or template.name).strip() or "Workflow",
        blocks=blocks,
        edges=edges,
        retry_policy=template.retry_policy.model_copy(deep=True),
    )
