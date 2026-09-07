"""Node GPT — chạy chat.openai.com bằng profile GPM, mỗi nhánh ra một file."""
from __future__ import annotations

from app.nodes import _ai_text
from app.nodes.spec import Category, DataKind, NodeSpec


def driver_factory(page, store):
    from app.automation.platforms.gpt import GptDriver
    return GptDriver(page, store)


SPEC = NodeSpec(
    type="gpt",
    label="GPT",
    category=Category.PLATFORM,
    order=50,
    params=_ai_text.COMMON_PARAMS + _ai_text.IMAGE_PARAM + _ai_text.ATTACHMENT_PARAM,
    accepts=_ai_text.ACCEPTS,
    produces=DataKind.TEXT,
    branchable=True,
    # Không giới hạn: mỗi node GPT chỉ tốn một TAB trong profile đã mở, nên
    # mục 1 và mục 2 hỏi GPT cùng lúc là chuyện bình thường. Muốn siết lại thì
    # vào Cài đặt → Số luồng, không phải sửa file này.
    max_parallel=0,
    image_capable=True,
    accepts_attachments=True,
    swap_group="ai_text",
    is_platform=True,
    durable_producer=True,
    template_blank={"attachments": []},
    # Bảng nhập Excel: node AI chỉ cần ĐÚNG một ô — nhánh này ra ảnh hay ra
    # .txt. Prompt đã có cột riêng ở node Prompt, số nhánh là cấu trúc của
    # mẫu, tệp đính kèm thì gắn sẵn trong mẫu.
    excel_keys=("output_kind",),
    run=_ai_text.run,
    result_dirs=_ai_text.result_dirs,
    driver_factory=driver_factory,
)
