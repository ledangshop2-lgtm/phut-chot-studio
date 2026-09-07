"""Node Chờ — dừng một khoảng rồi truyền nguyên dữ liệu vào sang cổng ra."""
from __future__ import annotations

import asyncio

from app.engine.stage import StageOutput
from app.nodes.spec import DataKind, NodeSpec


async def run(ctx) -> list[list[StageOutput]]:
    await asyncio.sleep(float(ctx.params.get("seconds") or 0))
    return [list(ctx.inputs)]


SPEC = NodeSpec(
    type="wait",
    label="Chờ",
    order=170,
    params=(("seconds", "Số giây chờ", "int", 5, None),),
    accepts=frozenset({DataKind.ANY}),
    produces=DataKind.ANY,
    replayable_repair=True,
    run=run,
)
