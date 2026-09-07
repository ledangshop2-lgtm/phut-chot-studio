"""Node Gộp — dồn nhiều nhánh vào một, giữ nguyên thứ tự cạnh nối."""
from __future__ import annotations

from app.engine.stage import StageOutput
from app.nodes.spec import Category, DataKind, NodeSpec


async def run(ctx) -> list[list[StageOutput]]:
    # Thứ tự cạnh nối là thứ tự xác định, nên gộp chỉ là truyền thẳng qua.
    return [list(ctx.inputs)]


SPEC = NodeSpec(
    type="merge",
    label="Gộp",
    category=Category.TRANSFORM,
    order=160,
    accepts=frozenset({DataKind.TEXT_LIST}),
    produces=DataKind.TEXT_LIST,
    replayable_repair=True,
    run=run,
)
