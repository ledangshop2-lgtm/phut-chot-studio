"""Node Prompt — văn bản người dùng gõ tay, điểm bắt đầu của hầu hết sơ đồ."""
from __future__ import annotations

import pathlib

from app.engine.stage import StageOutput
from app.nodes.spec import Category, DataKind, NodeSpec


def source_values(block) -> str | list[str]:
    """Nội dung node: danh sách prompt rời, hoặc cả khối văn bản."""
    if block.params.get("items"):
        return list(block.params["items"])
    return block.params.get("text", "")


def configured_rows(block) -> list[dict]:
    """Bảng chi tiết khi node chưa chạy: hiện luôn prompt đã gõ."""
    raw = block.params.get("items") or block.params.get("text") or ""
    values = [str(value) for value in raw] if isinstance(raw, list) else [str(raw)]
    return [{
        "index": index, "status": "pending", "prompt": value, "profile": "",
        "result": "Chưa chạy",
        "paths": [value] if pathlib.Path(value).is_file() else [],
        "preview": value, "error": "",
    } for index, value in enumerate(values, 1)]


async def run(ctx) -> list[list[StageOutput]]:
    raw = source_values(ctx.block)
    values = raw if isinstance(raw, list) else [raw]
    return [[StageOutput(str(value)) for value in values if str(value).strip()]]


SPEC = NodeSpec(
    type="prompt",
    label="Prompt",
    category=Category.SOURCE,
    order=10,
    params=(
        ("text", "Nội dung (mỗi dòng 1 prompt nếu thêm bước Chia)",
         "multiline", "", None),
    ),
    inputs=(),
    accepts=frozenset({DataKind.NONE}),
    produces=DataKind.TEXT,
    # Gõ tay hay lấy từ bảng — cùng là "nguồn văn bản", đổi qua lại được ngay
    # trên sơ đồ mà không phải nối lại dây.
    swap_group="text_source",
    template_blank={"text": "", "items": []},
    required_content_keys=("text",),
    excel_short_header="text",
    run=run,
    configured_rows=configured_rows,
    source_values=source_values,
)
