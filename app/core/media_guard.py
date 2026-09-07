"""Ngưỡng "media thật": ảnh/video nhỏ hơn ngưỡng coi như CHƯA TỪNG TỒN TẠI.

Flow và GPT thỉnh thoảng trả về một file trông như thành công nhưng thực chất là
khung đen, ảnh lỗi hay video đứt: vài chục KB, mở lên không xem được. Vì file
vẫn nằm trên đĩa nên mọi bước "đã có file thì bỏ qua" — checkpoint chạy tiếp,
nhặt lại file sau khi profile lỗi, hàng chờ chia việc giữa các profile — đều
nhận nhầm là xong, và số thứ tự đó không bao giờ được chạy lại.

Quy ước duy nhất của app: media dưới ngưỡng thì XOÁ khỏi đĩa và quên nó đi.
Không sửa, không đổi tên, không giữ lại — để đúng một đường phục hồi duy nhất
là chạy lại prompt đó.
"""
from __future__ import annotations

import pathlib
import re
import time
from collections.abc import Callable, Iterable

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif",
              ".tiff", ".heic", ".heif", ".avif"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mpeg",
              ".mpg", ".wmv", ".flv", ".mts", ".m2ts", ".3gp"}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS

# Ngưỡng mặc định. Một khung hình Veo/Nano Banana thật luôn lớn hơn nhiều lần
# con số này; dưới nó thì chắc chắn là hàng lỗi.
DEFAULT_MIN_MEDIA_KB = 100

# Một file vừa xuất hiện có thể vẫn đang được ghi dở (Playwright ``save_as``
# chép dần từ thư mục tạm của Chrome). Vòng quét định kỳ chỉ đụng vào file đã
# "đứng yên" lâu hơn khoảng này, nên không bao giờ xoá nhầm file đang tải.
SETTLE_SECONDS = 20.0

# Tên file do Batch Media Master đặt: ``<số toàn cục>.<đuôi>``.
NUMBERED_NAME = re.compile(r"^(\d+)$")

LogFn = Callable[[str], None]


def min_media_bytes(min_kb: float | int | str | None = None) -> int:
    """Đổi cài đặt KB (có thể trống/hỏng) thành số byte; <=0 nghĩa là tắt."""
    try:
        value = DEFAULT_MIN_MEDIA_KB if min_kb is None else float(min_kb)
    except (TypeError, ValueError):
        value = DEFAULT_MIN_MEDIA_KB
    if value <= 0:
        return 0
    return int(value * 1024)


def is_media(path) -> bool:
    return pathlib.Path(str(path)).suffix.lower() in MEDIA_EXTS


def size_of(path) -> int:
    """Cỡ file theo byte, hoặc -1 nếu không có/không đọc được."""
    try:
        target = pathlib.Path(str(path))
        return target.stat().st_size if target.is_file() else -1
    except OSError:
        return -1


def is_undersized(path, min_bytes: int) -> bool:
    """File media có thật nhưng nhỏ hơn ngưỡng -> hàng lỗi, phải xoá."""
    if min_bytes <= 0 or not is_media(path):
        return False
    size = size_of(path)
    return 0 <= size < min_bytes


def is_usable_media(path, min_bytes: int) -> bool:
    """Còn dùng được không: có thật, khác rỗng, và không dưới ngưỡng."""
    size = size_of(path)
    if size <= 0:
        return False
    return not (min_bytes > 0 and is_media(path) and size < min_bytes)


def describe(path, min_bytes: int) -> str:
    size = size_of(path)
    return (f"{pathlib.Path(str(path)).name} chỉ {size / 1024:.1f} KB "
            f"(< {min_bytes / 1024:.0f} KB)")


def drop_undersized(paths: Iterable, *, min_bytes: int, log: LogFn | None = None,
                    settle_seconds: float = 0.0) -> list[str]:
    """Xoá mọi media dưới ngưỡng trong ``paths``; trả về danh sách đã xoá.

    ``settle_seconds`` > 0 thì bỏ qua file vừa được ghi trong khoảng đó: nó có
    thể đang tải dở, lượt quét sau sẽ xử lý nếu đúng là hàng lỗi.
    """
    if min_bytes <= 0:
        return []
    removed: list[str] = []
    now = time.time()
    for raw in list(paths):
        path = pathlib.Path(str(raw))
        if not is_undersized(path, min_bytes):
            continue
        if settle_seconds > 0:
            try:
                if now - path.stat().st_mtime < settle_seconds:
                    continue
            except OSError:
                continue
        note = describe(path, min_bytes)
        try:
            path.unlink()
        except OSError as exc:
            if log:
                log(f"Không xoá được media hỏng {path}: {exc}")
            continue
        removed.append(str(path))
        if log:
            log(f"Xoá media hỏng: {note} -> coi như chưa tải, sẽ chạy lại")
    return removed


def numbered_media_index(folder) -> dict[int, list[pathlib.Path]]:
    """Quét thư mục ĐÚNG MỘT LƯỢT: ``{số thứ tự: [file media của số đó]}``.

    Batch Media Master (và đường API) đặt tên ``<số>.<đuôi>``, nên trước đây mỗi
    chỗ cần biết "số 7 có file chưa" đều gọi ``folder.glob("7.*")``. Với 500
    prompt trong một thư mục 500 file thì đó là 500 lượt quét toàn thư mục —
    O(N×M) lệnh stat, đủ để một lần "chạy tiếp" đứng hình vài chục giây.

    Danh sách của mỗi số được sắp xếp sẵn, đúng thứ tự mà ``sorted(glob(...))``
    trả về, nên bên gọi vẫn lấy "file đầu tiên" như cũ.
    """
    index: dict[int, list[pathlib.Path]] = {}
    base = pathlib.Path(str(folder))
    try:
        entries = list(base.iterdir())
    except OSError:
        return index
    for entry in entries:
        if not NUMBERED_NAME.match(entry.stem):
            continue
        if entry.suffix.lower() not in MEDIA_EXTS:
            continue
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        index.setdefault(int(entry.stem), []).append(entry)
    for paths in index.values():
        paths.sort()
    return index


def sweep_numbered_media(folder, numbers: Iterable[int] | None = None, *,
                         min_bytes: int, log: LogFn | None = None,
                         settle_seconds: float | None = None) -> dict[int, str]:
    """Quét thư mục lưu của Flow và xoá mọi ``<số>.<đuôi>`` dưới ngưỡng.

    Trả về ``{số thứ tự: đường dẫn đã xoá}`` để bên gọi trả đúng số đó về hàng
    chờ. ``numbers`` giới hạn phạm vi quét — một profile chỉ được đụng vào phần
    việc của chính nó, vì nhiều profile cùng ghi vào một thư mục.
    """
    dropped: dict[int, str] = {}
    if min_bytes <= 0:
        return dropped
    # Đọc ngưỡng chờ ổn định lúc GỌI, không phải lúc định nghĩa hàm, để test
    # (và một node muốn quét gấp) đổi được nó.
    if settle_seconds is None:
        settle_seconds = SETTLE_SECONDS
    base = pathlib.Path(str(folder))
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return dropped
    wanted = None if numbers is None else {int(value) for value in numbers}
    for entry in entries:
        match = NUMBERED_NAME.match(entry.stem)
        if not match:
            continue
        number = int(match.group(1))
        if wanted is not None and number not in wanted:
            continue
        if drop_undersized([entry], min_bytes=min_bytes, log=log,
                           settle_seconds=settle_seconds):
            dropped[number] = str(entry)
    return dropped
