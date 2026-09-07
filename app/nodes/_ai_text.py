"""Phần chạy dùng chung của ba node AI văn bản (GPT / Gemini / Claude).

Ba node này có CÙNG hợp đồng vào/ra và cùng cách phân nhánh, chỉ khác trình lái
trình duyệt và vài ô tham số. Đổi qua lại được ngay trên sơ đồ nhờ cùng
``swap_group``.
"""
from __future__ import annotations

import pathlib

from app.engine.stage import GeneratedInputError, StageOutput
from app.nodes import _dirs
from app.nodes.spec import DataKind


# Ô tham số dùng chung, để ba file node khỏi chép lại.
COMMON_PARAMS = (
    ("result_timeout", "Chờ tối đa (giây)", "int", 900, None),
)
ATTACHMENT_PARAM = (
    ("attachments", "Tệp đính kèm (gửi kèm mỗi prompt)", "files", [], None),
)
IMAGE_PARAM = (
    # Mỗi nhánh ra là 1 đầu ra: hoặc 1 file .txt, hoặc 1 ảnh AI vẽ và tải về
    # (nối thẳng được vào Đổi tên/Ghép video).
    ("output_kind", "Đầu ra mỗi nhánh", "choice", "txt", ["txt", "image"]),
)

# Hợp đồng vào/ra chung: nhận văn bản hoặc file thật, xuất văn bản.
ACCEPTS = frozenset({DataKind.TEXT, DataKind.TEXT_LIST, DataKind.FILE})


def result_dirs(item, block, cfg) -> list[pathlib.Path]:
    """Nhánh .txt và nhánh ảnh nằm ở hai thư mục khác nhau."""
    from app.nodes import registry
    kind = "img_branches" if registry.produces_images(block) else "txt_branches"
    return [_dirs.branch_dir(item, block, cfg, kind)]


def _split_inputs(ctx) -> tuple[list[str], list[str]]:
    """Tách dữ liệu vào thành (prompt văn bản, file đính kèm thật).

    Nối bất kỳ hỗn hợp node nào vào GPT cũng được: đầu ra Prompt/văn bản thành
    prompt, còn Truyền tệp/Voice/media thành file đính kèm thật.
    """
    from app.nodes import registry
    spec = registry.spec_of(ctx.block)
    if spec is not None and spec.accepts_attachments:
        plain_prompts = [
            str(packet.value) for packet in ctx.inputs
            if not packet.file and str(packet.value).strip()
        ]
        if plain_prompts:
            return plain_prompts, [
                str(packet.file) for packet in ctx.inputs
                if packet.file and pathlib.Path(str(packet.file)).exists()
            ]
        return (
            [str(packet.value) for packet in ctx.inputs
             if not ctx.is_file_packet(packet) and str(packet.value).strip()],
            [str(packet.file) for packet in ctx.inputs
             if ctx.is_file_packet(packet) and packet.file],
        )
    return (
        [str(packet.value) for packet in ctx.inputs
         if not ctx.is_file_packet(packet) and str(packet.value).strip()],
        [],
    )


async def run(ctx) -> list[list[StageOutput]]:
    prompt_vals, file_atts = _split_inputs(ctx)
    if not prompt_vals:
        raise GeneratedInputError(
            f"Node {ctx.block.type.value.upper()} chưa có prompt văn bản đầu vào "
            "(nối một nguồn văn bản như Prompt/GPT vào).",
            target_ports=(0,))
    # Prompt gốc là danh tính của việc cần làm; câu hướng dẫn sửa chỉ là chi
    # tiết của một lần thử, nên checkpoint hash prompt gốc.
    resume_keys = list(prompt_vals)
    if ctx.repair_instruction:
        prompt_vals = [f"{prompt.rstrip()}\n\n{ctx.repair_instruction}"
                       for prompt in prompt_vals]
    return await ctx.executor._run_text_stage_multi(
        ctx.item, ctx.block, prompt_vals, graph_attachments=file_atts,
        resume_keys=resume_keys,
        # Đang tự sửa một đầu ra hỏng: phải gọi AI thật, tuyệt đối không được
        # trả lại đúng file vừa bị node sau từ chối.
        allow_resume=not ctx.repair_instruction)
