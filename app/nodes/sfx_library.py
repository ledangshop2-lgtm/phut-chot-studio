"""Node Kho SFX — trỏ tới một FOLDER âm thanh, không phải một file.

Đường dẫn đã chọn được lưu luôn làm mặc định của app (``cfg.edit.sfx_library``),
nên node kho tạo sau tự điền sẵn.
"""
from __future__ import annotations

from app.nodes import _library
from app.nodes.spec import Category, DataKind, NodeSpec

SPEC = NodeSpec(
    type="sfx_library",
    label="Kho SFX",
    category=Category.SOURCE,
    order=40,
    params=(
        ("path", "Folder chứa SFX (lưu làm mặc định)", "folder", "", None),
    ),
    inputs=(),
    outputs=("Folder SFX",),
    port_ids=("sfx_folder",),
    accepts=frozenset({DataKind.NONE}),
    produces=DataKind.FOLDER,
    graph_only=True,
    required_content_keys=("path",),
    config_default_attr="sfx_library",
    run=_library.run,
)
