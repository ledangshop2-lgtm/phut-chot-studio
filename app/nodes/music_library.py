"""Node Kho nhạc nền — trỏ tới một FOLDER âm thanh, không phải một file.

Đường dẫn đã chọn được lưu luôn làm mặc định của app (``cfg.edit.music_library``),
nên node kho tạo sau tự điền sẵn.
"""
from __future__ import annotations

from app.nodes import _library
from app.nodes.spec import Category, DataKind, NodeSpec

SPEC = NodeSpec(
    type="music_library",
    label="Kho nhạc nền",
    category=Category.SOURCE,
    order=30,
    params=(
        ("path", "Folder chứa nhạc nền (lưu làm mặc định)", "folder", "", None),
    ),
    inputs=(),
    outputs=("Folder nhạc nền",),
    port_ids=("music_folder",),
    accepts=frozenset({DataKind.NONE}),
    produces=DataKind.FOLDER,
    graph_only=True,
    required_content_keys=("path",),
    config_default_attr="music_library",
    run=_library.run,
)
