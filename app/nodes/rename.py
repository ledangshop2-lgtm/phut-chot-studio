"""Node Đổi tên — đổi tên file media TẠI CHỖ theo danh sách tên đưa vào.

Cổng vào 0 = Tên (văn bản), cổng vào 1 = Video/Ảnh (file thật).
Cổng ra 0 = ảnh sau đổi tên, cổng ra 1 = video sau đổi tên.
"""
from __future__ import annotations

import pathlib

from app.engine.stage import StageOutput
from app.nodes.spec import Category, DataKind, NodeSpec


def legacy_outputs(item, cfg, anchor) -> list[pathlib.Path]:
    """Bằng chứng dè dặt cho thư mục tạo trước khi có marker hoàn tất.

    Node này đổi tên tại chỗ nên không có thư mục kết quả riêng: bằng chứng là
    checkpoint của node TẠO RA media cộng với file alias ghi lại tên mới.
    """
    from app.engine import item_completion
    media_sources = [
        edge.source for edge in item.edges
        if edge.target == anchor.id and edge.target_port == 1
    ]
    producers = item_completion.upstream_durable_blocks(item, media_sources)
    if not producers:
        return []
    outputs: list[pathlib.Path] = []
    for producer in producers:
        proven: list[pathlib.Path] = []
        for directory in item_completion.node_result_dirs(item, producer, cfg):
            if item_completion.checkpoint_proves_done(directory, producer):
                proven.extend(item_completion.alias_outputs(directory))
        if not proven:
            return []
        outputs.extend(path for path in proven if path not in outputs)
    return outputs


async def run(ctx) -> list[list[StageOutput]]:
    names, media = ctx.ports(0, 1)
    return await ctx.executor._run_rename_stage_packets(
        ctx.item, ctx.block, names, media)


SPEC = NodeSpec(
    type="rename",
    label="Đổi tên",
    category=Category.TRANSFORM,
    order=120,
    inputs=("Tên", "Video/Ảnh"),
    outputs=("Ảnh sau đổi tên", "Video sau đổi tên"),
    port_ids=("image", "video"),
    accepts=frozenset({DataKind.TEXT, DataKind.TEXT_LIST, DataKind.MEDIA,
                       DataKind.FILE}),
    produces=DataKind.MEDIA,
    graph_only=True,
    completion_anchor=True,
    run=run,
    legacy_outputs=legacy_outputs,
)
