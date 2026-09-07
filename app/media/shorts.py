"""Đo trước xem một file video có thành YouTube Short hay không.

YouTube KHÔNG có nút "đăng Short" riêng: cùng một hộp thoại upload, chính Studio
tự xếp video vào Shorts khi khổ hình DỌC (hoặc vuông) và dài KHÔNG QUÁ 3 phút.
Kiểm chứng 2026-08-31 trên profile GPM "Flow 002" bằng một bản nháp thật
(1080x1920, 40 giây): ngay ở bước Details, ô "Video link" đã đổi thành
``https://youtube.com/shorts/<id>`` — đó là bằng chứng chắc chắn nhất, nhưng
lúc đó video đã nằm trên máy chủ YouTube rồi, quá muộn để đổi ý.

Nên phải đo TRƯỚC, ngay lúc xếp lịch: một video ngang lỡ nối vào node đang để
"Loại video = short" sẽ bị chặn từ lúc chạy workflow, chứ không phải sau khi nó
đã lên kênh dưới dạng video thường và phải xoá tay.

Không đo được (thiếu ffprobe, file lạ) thì trả về ``None`` và bên gọi cho qua:
thà đăng như cũ còn hơn chặn cả hàng đợi vì một cái thước hỏng.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
from dataclasses import dataclass

# Trần thời lượng Shorts của YouTube: 3 phút. Video dọc dài hơn vẫn lên kênh
# bình thường, chỉ là nó thành video thường chứ không vào tab Shorts.
SHORT_MAX_SECONDS = 180.0

# Loại video người dùng chọn ở node. "auto" = để Studio tự xếp (nếp cũ).
KIND_AUTO = "auto"
KIND_LONG = "long"
KIND_SHORT = "short"

# Nhãn tiếng Việt hiện trên node -> giá trị nội bộ.
KIND_LABELS = {
    "tự nhận": KIND_AUTO,
    "video thường": KIND_LONG,
    "short": KIND_SHORT,
}


def normalize_kind(value: str) -> str:
    """Nhãn trên node -> 'auto' / 'long' / 'short'. Lạ thì coi như 'auto'."""
    text = str(value or "").strip().lower()
    if text in (KIND_AUTO, KIND_LONG, KIND_SHORT):
        return text
    return KIND_LABELS.get(text, KIND_AUTO)


@dataclass(frozen=True)
class VideoShape:
    """Khổ hình ĐÃ XOAY và thời lượng, tính bằng giây."""

    width: int
    height: int
    seconds: float

    @property
    def vertical(self) -> bool:
        """Dọc hoặc vuông. YouTube xếp cả video vuông vào Shorts."""
        return self.height >= self.width

    @property
    def is_short(self) -> bool:
        return self.vertical and 0 < self.seconds <= SHORT_MAX_SECONDS

    def describe(self) -> str:
        return f"{self.width}x{self.height}, {self.seconds:.0f} giây"


def probe_shape(video, ffprobe: str = "ffprobe") -> VideoShape | None:
    """Đo khổ + thời lượng bằng một lượt ffprobe; None = không đo được.

    Đọc luôn ``rotation`` trong Display Matrix: một file quay bằng điện thoại
    thường được ghi 1920x1080 kèm rotation 90, và trình phát nào cũng hiện nó
    DỌC. Bỏ qua chỗ này là đo ra "ngang" cho đúng những video vốn sinh ra để
    làm Short.
    """
    path = pathlib.Path(str(video))
    if not path.is_file():
        return None
    command = [
        ffprobe or "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries",
        "stream=width,height,duration:stream_side_data=rotation:format=duration",
        "-of", "json", str(path),
    ]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode:
        return None
    try:
        payload = json.loads(done.stdout or "{}")
    except ValueError:
        return None
    streams = payload.get("streams") or []
    if not streams:
        return None
    stream = streams[0]
    try:
        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    if _quarter_turn(stream):
        width, height = height, width
    seconds = _seconds(stream.get("duration")) or \
        _seconds((payload.get("format") or {}).get("duration"))
    return VideoShape(width, height, seconds)


def _quarter_turn(stream: dict) -> bool:
    """Video có bị xoay 90/270 độ khi phát không?"""
    for side in stream.get("side_data_list") or []:
        try:
            rotation = float(side.get("rotation"))
        except (TypeError, ValueError, AttributeError):
            continue
        if int(abs(rotation)) % 180 == 90:
            return True
    return False


def _seconds(value) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 0.0


def kind_mismatch(video, kind: str, ffprobe: str = "ffprobe") -> str:
    """Câu giải thích vì sao file này KHÔNG hợp với loại đã chọn; "" = ổn.

    "auto" thì không bao giờ có gì để phàn nàn — đó chính là ý nghĩa của nó.
    """
    wanted = normalize_kind(kind)
    if wanted == KIND_AUTO:
        return ""
    shape = probe_shape(video, ffprobe)
    if shape is None:                     # thước hỏng thì đừng chặn lượt đăng
        return ""
    name = pathlib.Path(str(video)).name
    if wanted == KIND_SHORT and not shape.is_short:
        why = ("khổ ngang" if not shape.vertical
               else f"dài quá {SHORT_MAX_SECONDS / 60:.0f} phút")
        return (f"{name} ({shape.describe()}) {why} nên YouTube sẽ đăng nó thành "
                "VIDEO THƯỜNG chứ không phải Short")
    if wanted == KIND_LONG and shape.is_short:
        return (f"{name} ({shape.describe()}) là video dọc dưới "
                f"{SHORT_MAX_SECONDS / 60:.0f} phút nên YouTube sẽ tự xếp nó vào "
                "SHORTS, không đăng được thành video thường")
    return ""
