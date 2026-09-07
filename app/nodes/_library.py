"""Phần dùng chung của hai node kho âm thanh (nhạc nền / SFX).

Cả hai chỉ khác nhau ở nhãn và ở khoá cài đặt chung dùng làm giá trị mặc định,
nên phần chạy nằm ở đây, còn hai file node kia chỉ khai phần khác nhau.
"""
from __future__ import annotations

import pathlib

from app.engine.stage import StageOutput


async def run(ctx) -> list[list[StageOutput]]:
    raw_path = str(ctx.params.get("path") or "").strip()
    if not raw_path:
        raise RuntimeError(
            f"Node {ctx.block.type.value} chưa chọn folder kho âm thanh.")
    path = pathlib.Path(raw_path)
    if not path.is_dir():
        raise RuntimeError(
            f"Node {ctx.block.type.value}: folder không tồn tại: {path}")
    resolved = str(path.resolve())
    return [[StageOutput(resolved, resolved)]]
