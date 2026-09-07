"""Sổ đăng ký node — mỗi loại node là MỘT file trong thư mục này.

Thêm một loại node mới:

1. Tạo ``app/nodes/<ten_node>.py``.
2. Trong đó khai một ``SPEC = NodeSpec(...)`` (xem ``app/nodes/spec.py`` để biết
   các trường) và một hàm ``async def run(ctx)`` nếu node có việc phải chạy.
3. Xong. Không phải sửa file nào khác: nhãn, màu, thứ tự trong bảng chọn, bảng
   tham số, cổng vào/ra, hợp đồng dữ liệu, nhánh chạy trong executor, cột Excel
   và phần lưu mẫu đều lấy từ SPEC.

Đọc thêm luật import dành cho file node ở đầu ``app/nodes/spec.py``.
"""
from __future__ import annotations

from .spec import Category, DataKind, NodeSpec, ParamRow, register
from .registry import (
    all_specs, attr, checkpoint_type, family_types, hints, input_labels,
    io_map, label_of, labels, load, output_labels, output_port_ids,
    produces_images, result_dirs, schemas, spec_for, spec_of, swap_choices,
    template_blanks, types, types_where,
)
from ._context import NodeRunContext

# Quét thư mục ngay khi ai đó import ``app.nodes``: từ điểm này trở đi mọi bảng
# tra cứu (và cả ``BlockType``) đã đầy đủ.
load()

__all__ = [
    "Category", "DataKind", "NodeRunContext", "NodeSpec", "ParamRow",
    "all_specs", "attr", "checkpoint_type", "family_types", "hints",
    "input_labels", "io_map", "label_of", "labels", "load", "output_labels",
    "output_port_ids", "produces_images", "register", "result_dirs", "schemas",
    "spec_for", "spec_of", "swap_choices", "template_blanks", "types",
    "types_where",
]
