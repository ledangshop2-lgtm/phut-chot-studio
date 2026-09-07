"""Phần dùng chung của họ node Flow (Flow công cụ và Flow Fast).

Hai node dùng chung TOÀN BỘ phần điều phối — chia prompt theo profile, đánh số
toàn cục, giữ tab ấm, nhường việc, đổi IP khi kẹt — nên chúng cùng một
``family="flow"``: chung thư mục kết quả, chung tên checkpoint. Khác nhau chỉ ở
bảng tham số, số cổng nhân vật, và ô ``extra["api_mode"]``.
"""
from __future__ import annotations

import pathlib
from collections import defaultdict

from app.engine.stage import StageOutput
from app.nodes import _dirs
from app.nodes.spec import DataKind

ACCEPTS = frozenset({DataKind.TEXT, DataKind.TEXT_LIST, DataKind.FILE,
                     DataKind.MEDIA})

# Ô tham số hai node đều có. Cái nào chỉ một bên có thì khai trong file bên đó.
MODEL_PARAM = (
    ("model", "Model", "choice", "Veo 3.1 - Lite",
     ["Veo 3.1 - Lite", "Veo 3.1 - Fast", "Veo 3.1 - Quality",
      "Nano Banana 2", "Nano Banana Pro", "Omni Flash"]),
)


def character_ports(block) -> tuple[int, ...]:
    """Số hiệu các cổng "Ảnh nhân vật" — cổng 0 là Prompt, còn lại là nhân vật.

    Thêm/bớt một nhân vật = sửa đúng danh sách ``inputs`` trong file node.
    """
    from app.nodes import registry
    spec = registry.spec_of(block)
    count = len(spec.inputs) if spec is not None else 1
    return tuple(range(1, count))


def result_dirs(item, block, cfg) -> list[pathlib.Path]:
    return [_dirs.flow_dir(item, block, cfg)]


async def run(ctx) -> list[list[StageOutput]]:
    """Cổng 0 = prompt, các cổng sau = ảnh nhân vật kéo vào từ node khác.

    Prompt giữ nguyên thứ tự cạnh (thứ tự đó là thứ tự đánh số), còn nhân vật
    xếp theo SỐ CỔNG để nối dây trước/sau không đổi vai.
    """
    resume_flow = ctx.resume_flow
    if resume_flow is not None:
        # Checkpoint mới giữ nguyên danh sách prompt đã cấp cho Flow. Dựng lại
        # đúng hình dạng đầu vào mà ``_flow_prompt_list`` mong đợi, không cần
        # chạy lại GPT chỉ để tái tạo file TXT đã dùng.
        mode = str(ctx.executor._flow_options(ctx.block).get("prompt_mode")
                   or "lines")
        if mode == "packets":
            prompt_packets = [StageOutput(prompt) for prompt in resume_flow.prompts]
        else:
            prompt_packets = [StageOutput("\n".join(resume_flow.prompts))]
        character_packets: list[StageOutput] = []
        resume_characters = resume_flow.character_images
    else:
        prompt_packets = []
        ports = character_ports(ctx.block)
        by_character_port: dict[int, list[StageOutput]] = defaultdict(list)
        for edge in ctx.incoming_edges:
            if edge.target_port in ports:
                by_character_port[edge.target_port].extend(ctx.edge_packets(edge))
            else:
                prompt_packets.extend(ctx.edge_packets(edge))
        character_packets = [packet for port in ports
                             for packet in by_character_port.get(port, [])]
        resume_characters = None

    if resume_characters is None:
        # Không truyền ``resume_characters=None`` cho lượt chạy bình thường:
        # tham số này chỉ có nghĩa khi đang chạy tiếp từ checkpoint.
        media = await ctx.executor._run_flow_stage_packets(
            ctx.item, ctx.block, prompt_packets, character_packets)
    else:
        media = await ctx.executor._run_flow_stage_packets(
            ctx.item, ctx.block, prompt_packets, character_packets,
            resume_characters=resume_characters)
    return [media]
