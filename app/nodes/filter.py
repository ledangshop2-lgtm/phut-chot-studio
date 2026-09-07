"""Node Lọc — bỏ trùng, giữ dòng chứa từ khoá, giới hạn số lượng."""
from __future__ import annotations

from app.engine.stage import StageOutput
from app.nodes.spec import Category, DataKind, NodeSpec


def filter_list(items: list[str], params: dict) -> list[str]:
    out = [i for i in items if i.strip()]
    if params.get("dedupe"):
        seen: set[str] = set()
        out = [x for x in out if not (x in seen or seen.add(x))]
    if params.get("contains"):
        out = [x for x in out if params["contains"] in x]
    if params.get("limit"):
        out = out[: int(params["limit"])]
    return out


async def run(ctx) -> list[list[StageOutput]]:
    values = filter_list(ctx.values(), ctx.params)
    return [[StageOutput(value) for value in values]]


SPEC = NodeSpec(
    type="filter",
    label="Lọc",
    category=Category.TRANSFORM,
    order=150,
    params=(
        ("dedupe", "Bỏ trùng", "bool", True, None),
        ("contains", "Chỉ giữ dòng chứa", "text", "", None),
        ("limit", "Giới hạn số lượng (0 = không)", "int", 0, None),
    ),
    accepts=frozenset({DataKind.TEXT_LIST}),
    produces=DataKind.TEXT_LIST,
    replayable_repair=True,
    template_blank={"contains": ""},
    run=run,
)
