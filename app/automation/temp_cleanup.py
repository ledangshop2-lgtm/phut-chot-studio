"""Dọn rác trong %TEMP% do những lần chạy trước bỏ lại.

Playwright tạo một thư mục ``playwright-artifacts-*`` cho mỗi phiên driver và
chỉ xoá nó khi driver tắt SẠCH. App này thường bị đóng cứng hoặc chết giữa
chừng, nên mỗi lần như vậy để lại vài trăm MB. Đo thực tế trên máy người dùng:
270 thư mục = 17.3 GB.

Vì thế mỗi lần khởi động, app tự quét và xoá những thư mục đủ cũ để chắc chắn
không thuộc về phiên nào đang chạy.
"""
from __future__ import annotations

import pathlib
import shutil
import tempfile
import time

from app.core.logging_setup import get_logger

log = get_logger("temp-cleanup")

# Thư mục con của %TEMP% do app hoặc thư viện của nó sinh ra.
ARTIFACT_PREFIXES = ("playwright-artifacts",)
GPT_IMAGE_DIR = "phutchot_gpt_images"
GEMINI_IMAGE_DIR = "phutchot_gemini_images"
GENERATED_IMAGE_DIRS = (GPT_IMAGE_DIR, GEMINI_IMAGE_DIR)


def _newest_mtime(path: pathlib.Path) -> float:
    """Lần ghi gần nhất trong cả cây thư mục.

    Phải nhìn cả cây: thư mục cha của một phiên đang tải video có thể mang mốc
    thời gian rất cũ trong khi bên trong vẫn đang ghi liên tục.
    """
    try:
        newest = path.stat().st_mtime
    except OSError:
        return 0.0
    if path.is_dir():
        for child in path.rglob("*"):
            try:
                newest = max(newest, child.stat().st_mtime)
            except OSError:
                continue
    return newest


def _remove(path: pathlib.Path) -> int:
    """Xoá và trả về số byte thu hồi (0 nếu đang bị khoá)."""
    try:
        size = (sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
                if path.is_dir() else path.stat().st_size)
    except OSError:
        size = 0
    try:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
        return size
    except Exception:  # noqa: BLE001  (đang được tiến trình khác giữ -> để yên)
        return 0


def _sweep_image_dir(folder_name: str, cutoff: float) -> tuple[int, int]:
    """Xoá ảnh tạm cũ hơn ``cutoff`` trong một thư mục do app quản lý."""
    folder = pathlib.Path(tempfile.gettempdir()) / folder_name
    if not folder.is_dir():
        return 0, 0
    removed = freed = 0
    for image in folder.glob("*"):
        if _newest_mtime(image) >= cutoff:
            continue
        size = _remove(image)
        if size or not image.exists():
            removed += 1
            freed += size
    return removed, freed


def _sweep_gpt_images(cutoff: float) -> tuple[int, int]:
    """Compatibility helper retained for callers/tests from older builds."""
    return _sweep_image_dir(GPT_IMAGE_DIR, cutoff)


def _sweep_generated_images(cutoff: float) -> tuple[int, int]:
    removed = freed = 0
    for folder_name in GENERATED_IMAGE_DIRS:
        count, size = _sweep_image_dir(folder_name, cutoff)
        removed += count
        freed += size
    return removed, freed


def sweep_after_run(min_age_minutes: float = 5.0) -> tuple[int, int]:
    """Dọn ngay sau khi một mục chạy xong.

    Ảnh GPT/Gemini chỉ nằm ở TEMP vài giây trước khi được CHUYỂN vào thư mục lưu của
    bạn, nên mục đã chạy xong mà còn sót lại thì đó là rác của lần hỏng trước —
    xoá luôn, không đợi tới lần khởi động sau.

    Rác của Playwright thì KHÔNG đụng ở đây: driver vẫn đang sống và dùng thư
    mục của nó cho những mục tiếp theo. Nó được dọn lúc thoát app và lúc khởi
    động.
    """
    removed, freed = _sweep_generated_images(
        time.time() - max(1.0, min_age_minutes) * 60)
    if removed:
        log.info("dọn %d ảnh tạm còn sót sau khi chạy (%.1f MB)",
                 removed, freed / 1024 / 1024)
    return removed, freed


def sweep_temp(min_age_hours: float = 6.0) -> tuple[int, int]:
    """Xoá rác cũ hơn ``min_age_hours``. Trả về (số mục, số byte).

    Ngưỡng tuổi là thứ giữ an toàn: một phiên đang chạy luôn ghi vào thư mục
    của nó, nên thư mục im lìm nhiều giờ chắc chắn là của lần chạy đã chết.
    """
    root = pathlib.Path(tempfile.gettempdir())
    cutoff = time.time() - max(0.5, float(min_age_hours)) * 3600
    removed = freed = 0
    try:
        entries = list(root.iterdir())
    except OSError as exc:
        log.debug("không đọc được %s: %s", root, exc)
        return 0, 0

    for entry in entries:
        name = entry.name
        is_artifact = name.startswith(ARTIFACT_PREFIXES)
        if not is_artifact and name not in GENERATED_IMAGE_DIRS:
            continue
        if name in GENERATED_IMAGE_DIRS:
            # Ảnh trong này lẽ ra đã được chuyển vào thư mục lưu ngay sau khi
            # tải; cái còn sót là của lần chạy bị ngắt giữa chừng.
            count, size = _sweep_image_dir(name, cutoff)
            removed += count
            freed += size
            continue
        if _newest_mtime(entry) < cutoff:
            size = _remove(entry)
            if size or not entry.exists():
                removed += 1
                freed += size

    if removed:
        log.info("dọn %d mục rác trong TEMP, thu hồi %.2f GB",
                 removed, freed / 1024 / 1024 / 1024)
    return removed, freed
