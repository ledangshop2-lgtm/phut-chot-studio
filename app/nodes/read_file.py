"""Node Truyền tệp — đưa MỘT file thật vào sơ đồ (không đọc nội dung file).

Khoá loại vẫn là ``read_file`` vì file lưu cũ ghi thế; ý nghĩa lúc chạy thì
đúng là "truyền tệp".
"""
from __future__ import annotations

import pathlib

from app.engine.stage import StageOutput
from app.nodes.spec import Category, DataKind, NodeSpec


def source_values(block):
    raise ValueError(
        "Khối Truyền tệp không đọc nội dung. Hãy nối nó bằng sơ đồ vào GPT "
        "để gửi file đính kèm thật.")


def file_packet(block) -> StageOutput:
    """Gói file thật, không đọc nội dung: giá trị CHÍNH LÀ đường dẫn."""
    raw_path = str(block.params.get("path") or "").strip()
    if not raw_path:
        raise RuntimeError("Node Truyền tệp chưa chọn tệp.")
    path = pathlib.Path(raw_path).expanduser()
    if not path.is_file():
        raise RuntimeError(f"Node Truyền tệp: tệp không tồn tại: {path}")
    resolved = str(path.resolve())
    return StageOutput(resolved, resolved)


def configured_rows(block) -> list[dict]:
    raw = block.params.get("path") or block.params.get("file") or ""
    values = [str(raw)] if raw else []
    return [{
        "index": index, "status": "pending", "prompt": value, "profile": "",
        "result": "Chưa chạy",
        "paths": [value] if pathlib.Path(value).is_file() else [],
        "preview": value, "error": "",
    } for index, value in enumerate(values, 1)]


async def run(ctx) -> list[list[StageOutput]]:
    return [[file_packet(ctx.block)]]


SPEC = NodeSpec(
    type="read_file",
    label="Truyền tệp",
    category=Category.SOURCE,
    order=20,
    params=(("path", "Tệp cần truyền", "file", "", None),),
    inputs=(),
    accepts=frozenset({DataKind.NONE}),
    produces=DataKind.FILE,
    graph_only=True,
    template_blank={"path": ""},
    required_content_keys=("path",),
    run=run,
    configured_rows=configured_rows,
    source_values=source_values,
)
