"""Node Claude — chạy y hệt GPT, TRỪ tạo ảnh.

Mỗi nhánh ra luôn là một file văn bản (artifact) Claude tạo ra, nên node này
cố tình KHÔNG có ô "Đầu ra mỗi nhánh".
"""
from __future__ import annotations

from app.nodes import _ai_text
from app.nodes.spec import Category, DataKind, NodeSpec


def driver_factory(page, store):
    from app.automation.platforms.claude import ClaudeDriver
    return ClaudeDriver(page, store)


SPEC = NodeSpec(
    type="claude",
    label="Claude",
    category=Category.PLATFORM,
    order=70,
    params=_ai_text.COMMON_PARAMS + _ai_text.ATTACHMENT_PARAM,
    accepts=_ai_text.ACCEPTS,
    produces=DataKind.TEXT,
    branchable=True,
    # Claude siết rate-limit theo tài khoản mạnh tay hơn hẳn GPT/Gemini: mở
    # chục tab hỏi một lúc là ăn "you are out of messages" cho cả loạt. Năm
    # node Claude cùng lúc trên toàn app là mức chạy được bền. Đổi ở
    # Cài đặt → Số luồng.
    max_parallel=5,
    accepts_attachments=True,
    swap_group="ai_text",
    is_platform=True,
    durable_producer=True,
    template_blank={"attachments": []},
    # Claude không xuất ảnh nên không còn gì đổi theo từng mục: không cột nào.
    excel_keys=(),
    run=_ai_text.run,
    result_dirs=_ai_text.result_dirs,
    driver_factory=driver_factory,
)
