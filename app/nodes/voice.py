"""Node Voice — đọc văn bản thành giọng nói (OmniVoice TTS).

Hai cổng ra: cổng 0 là MP3, cổng 1 là phụ đề SRT.
"""
from __future__ import annotations

import pathlib

from app.engine.stage import GeneratedInputError, StageOutput
from app.nodes import _dirs
from app.nodes.spec import Category, DataKind, NodeSpec


def result_dirs(item, block, cfg) -> list[pathlib.Path]:
    return [_dirs.named_dir(item, block, cfg, "voice_branches", "voice")]


async def run(ctx) -> list[list[StageOutput]]:
    values = ctx.values()
    if not values:
        raise GeneratedInputError(
            "Node VOICE không có dữ liệu đầu vào.", target_ports=(0,))
    return await ctx.executor._run_voice_stage_packets(ctx.item, values, ctx.block)


SPEC = NodeSpec(
    type="voice",
    label="Voice",
    category=Category.PLATFORM,
    order=100,
    params=(
        ("voice_mode", "Chế độ giọng", "choice", "auto", ["auto", "fixed"]),
        ("voice_id", "Giọng cố định (gõ tìm tên/nước/locale)", "voice", "", None),
        ("num_step", "Số bước khuếch tán (chất lượng)", "int", 32, None),
        ("guidance_scale", "CFG — bám giọng mẫu", "float", 2.0, None),
        ("speed", "Tốc độ nói (1.0 = chuẩn)", "float", 1.0, None),
        ("output_gain", "Âm lượng đầu ra (0.1–1.0)", "float", 0.5, None),
        ("normalize_text", "Chuẩn hóa văn bản", "bool", False, None),
        ("srt_enabled", "Tạo phụ đề SRT (Groq)", "bool", True, None),
        ("words_per_cue", "Số từ mỗi cue SRT", "int", 1, None),
    ),
    outputs=("MP3", "SRT"),
    port_ids=("mp3", "srt"),
    accepts=frozenset({DataKind.TEXT, DataKind.TEXT_LIST}),
    produces=DataKind.MEDIA,
    # TTS chiếm trọn một GPU. Hai node Voice cùng lúc là hai tiến trình tranh
    # nhau VRAM: hoặc chậm hơn hẳn chạy lần lượt, hoặc CUDA out of memory.
    max_parallel=1,
    graph_only=True,
    durable_producer=True,
    run=run,
    result_dirs=result_dirs,
)
