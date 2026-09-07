"""Nơi mỗi loại node cất kết quả bền của nó trên đĩa.

Trước đây công thức thư mục bị chép ba nơi (executor, bảng chi tiết node, bộ
kiểm tra "mục đã xong chưa"), lệch nhau là mất kết quả. Giờ công thức nằm trong
chính file node, gọi mấy hàm dùng chung ở đây.

``item_output_dir`` được import BÊN TRONG hàm: ``app.blocks.base`` đọc registry,
mà registry lại đang import file node — import ở đầu file sẽ thành vòng.
"""
from __future__ import annotations

import pathlib
from typing import Any


def graph_root(item: Any, cfg: Any) -> pathlib.Path:
    """Thư mục gốc của cả mục khi chạy bằng sơ đồ."""
    from app.blocks.base import item_output_dir
    return item_output_dir(item, cfg, platform="graph")


def branch_dir(item: Any, block: Any, cfg: Any, kind: str) -> pathlib.Path:
    """``<gốc>/<kind>/<loại>_<6 ký tự cuối id>`` — mỗi node một thư mục riêng."""
    return graph_root(item, cfg) / kind / f"{block.type.value}_{block.id[-6:]}"


def named_dir(item: Any, block: Any, cfg: Any, kind: str, prefix: str,
              tail: int = 6) -> pathlib.Path:
    """``<gốc>/<kind>/<prefix>_<n ký tự cuối id>``."""
    return graph_root(item, cfg) / kind / f"{prefix}_{block.id[-tail:]}"


def flow_dir(item: Any, block: Any, cfg: Any) -> pathlib.Path:
    """Thư mục media của một node Flow.

    Có thư mục lưu chung ở cửa sổ chính thì ``item_output_dir`` trả về
    ``<gốc>/<tên mục>``; media Flow vẫn nằm gọn trong thư mục con ``flow``.
    Không có thư mục chung thì bản thân base đã là ``cfg.folders.flow``.
    Mỗi node một thư mục con vì các node Flow chạy song song dùng chung cách
    đánh số toàn cục (1.mp4, 2.mp4...) và chung tên manifest.
    """
    from app.blocks.base import item_output_dir
    base = item_output_dir(item, cfg, platform="flow")
    if (getattr(cfg.folders, "output_root", "") or "").strip():
        base = base / "flow"
    return base / f"flow_{block.id[-8:]}"
