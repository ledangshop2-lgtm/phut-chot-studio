"""Node Gemini — cùng ba khả năng với GPT: văn bản, ảnh, và file đính kèm."""
from __future__ import annotations

from app.nodes import _ai_text
from app.nodes.spec import Category, DataKind, NodeSpec


def driver_factory(page, store):
    from app.automation.platforms.gemini import GeminiDriver
    return GeminiDriver(page, store)


SPEC = NodeSpec(
    type="gemini",
    label="Gemini",
    category=Category.PLATFORM,
    order=60,
    params=_ai_text.COMMON_PARAMS + _ai_text.IMAGE_PARAM + _ai_text.ATTACHMENT_PARAM,
    accepts=_ai_text.ACCEPTS,
    produces=DataKind.TEXT,
    branchable=True,
    image_capable=True,
    accepts_attachments=True,
    swap_group="ai_text",
    is_platform=True,
    durable_producer=True,
    # Tệp đính kèm là của LẦN CHẠY, không phải cài đặt tái dùng — GPT và Claude
    # vẫn xoá trắng khi lưu mẫu, riêng Gemini bị bỏ sót.
    template_blank={"attachments": []},
    # Xem GPT: bảng nhập chỉ giữ ô "ảnh hay .txt".
    excel_keys=("output_kind",),
    run=_ai_text.run,
    result_dirs=_ai_text.result_dirs,
    driver_factory=driver_factory,
)
