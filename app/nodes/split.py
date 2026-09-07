"""Node Chia dữ liệu — cắt một khối văn bản thành danh sách nhiều mục."""
from __future__ import annotations

import json
import re

from app.engine.stage import StageOutput
from app.nodes.spec import Category, DataKind, NodeSpec


def split_text(payload: str | list[str], params: dict) -> list[str]:
    """Cắt *payload* theo kiểu đã chọn, bỏ dòng trắng và số thứ tự đầu dòng."""
    text = payload if isinstance(payload, str) else "\n".join(payload)
    mode = params.get("mode", "lines")
    if mode == "lines":
        parts = text.splitlines()
    elif mode == "blank_line":
        parts = re.split(r"\n\s*\n", text)
    elif mode == "separator":
        parts = text.split(params.get("separator", "---"))
    elif mode == "jsonl":
        field = params.get("field")
        parts = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            parts.append(str(obj[field] if field else obj))
    elif mode == "json":
        field = params.get("field")
        data = json.loads(text)
        parts = [str(x[field] if field and isinstance(x, dict) else x) for x in data]
    else:
        parts = text.splitlines()
    parts = [p.strip() for p in parts if p.strip()]
    if params.get("strip_numbering", True):
        parts = [re.sub(r"^\s*\d+[\.\)]\s*", "", p) for p in parts]
    return parts


async def run(ctx) -> list[list[StageOutput]]:
    packets: list[StageOutput] = []
    for packet in ctx.inputs:
        packets.extend(StageOutput(value)
                       for value in split_text(packet.value, ctx.params))
    return [packets]


SPEC = NodeSpec(
    type="split",
    label="Chia dữ liệu",
    category=Category.TRANSFORM,
    order=140,
    params=(
        ("mode", "Kiểu tách", "choice", "lines",
         ["lines", "blank_line", "separator", "jsonl", "json"]),
        ("separator", "Ký tự phân cách", "text", "---", None),
        ("field", "Trường (json/jsonl)", "text", "", None),
        ("strip_numbering", "Bỏ đánh số đầu dòng", "bool", True, None),
    ),
    accepts=frozenset({DataKind.TEXT}),
    produces=DataKind.TEXT_LIST,
    replayable_repair=True,
    run=run,
)
