"""Nhãn node và bảng tham số — dựng lại từ registry node.

Trước đây file này là nơi viết tay nhãn + tham số của từng loại node. Giờ mỗi
loại node tự khai trong file của nó ở ``app/nodes/``; ở đây chỉ còn hai bảng
được dựng lại từ registry, giữ nguyên tên cũ để bảng tham số Qt và tính năng
nhập hàng loạt bằng Excel dùng chung đúng một nguồn.

THÊM NODE MỚI thì KHÔNG sửa file này — tạo ``app/nodes/<tên>.py`` là xong.
"""
from __future__ import annotations

from app import nodes
from app.nodes.edit import DEFAULT_RESOLUTION as EDIT_DEFAULT_RESOLUTION

# {BlockType: "Nhãn hiện trên sơ đồ"}
BLOCK_LABELS = nodes.labels()

# {BlockType: [(khoá, nhãn, kiểu, mặc định, lựa chọn), ...]}
SCHEMAS = nodes.schemas()

# Ghi chú hiện đầu hộp thoại cấu hình, cho node có cách dùng không nằm gọn
# trong nhãn tham số (nhãn tham số cũng là tên cột Excel nên không nhét lời
# giải thích vào đó được).
HINTS = nodes.hints()

__all__ = ["BLOCK_LABELS", "EDIT_DEFAULT_RESOLUTION", "HINTS", "SCHEMAS"]
