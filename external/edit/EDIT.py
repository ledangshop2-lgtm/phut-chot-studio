#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ghép batch video/ảnh đánh số theo các timeline TXT và audio master tương ứng.

Quy ước cấp batch:
    timelines/1.txt + audio/1.mp3 + media/1/ -> output/1.mp4

Định dạng mỗi dòng timeline:
    001 | 00:00:00,040 --> 00:00:03,840 | 3.80s

Cột cuối được bỏ qua hoàn toàn. Mốc đầu/cuối là vị trí của cảnh trên
timeline đầu ra; video nguồn tương ứng luôn được đọc từ giây 0.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable, Optional

from PyQt6.QtCore import QSettings, QThread, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


APP_TITLE = "Ghép batch video/ảnh theo timeline TXT"
SCRIPT_DIR = Path(__file__).resolve().parent
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".wmv",
    ".flv", ".mts", ".m2ts", ".mpg", ".mpeg", ".ts",
}
IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff",
    ".avif", ".heic", ".heif",
}
VISUAL_EXTENSIONS = VIDEO_EXTENSIONS | IMAGE_EXTENSIONS

# Ken Burns cho ảnh tĩnh. Một tấm ảnh đứng yên 8 giây giữa các clip có chuyển
# động đọc ra ngay là "chỗ này hết video rồi"; cho nó trôi/phóng nhẹ thì mắt
# người xem không vấp. "still" nằm trong danh mục một cách cố ý: ảnh nào cũng
# động thì lại thành một khuôn khác, cũng dễ nhận ra.
IMAGE_MOTION_STYLES = ("zoom_in", "zoom_out", "pan_left", "pan_right", "still")
AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus",
    ".wma", ".ac3", ".eac3", ".mp4", ".mkv", ".mov",
}
MP4_AUDIO_COPY_CODECS = {"aac", "mp3", "ac3", "eac3", "alac"}

TIMESTAMP_RE = re.compile(
    r"^(?P<h>\d+):(?P<m>\d{2}):(?P<s>\d{2})[,.](?P<ms>\d{1,3})$"
)
LINE_RE = re.compile(
    r"^\s*(?P<index>\d+)\s*\|\s*"
    r"(?P<start>\d+:\d{2}:\d{2}[,.]\d{1,3})\s*"
    r"-->\s*"
    r"(?P<end>\d+:\d{2}:\d{2}[,.]\d{1,3})\s*"
    r"(?:\|.*)?$"
)


class TimelineError(ValueError):
    """Dữ liệu timeline hoặc media không hợp lệ."""


class RenderCancelled(RuntimeError):
    """Người dùng chủ động hủy render."""


@dataclass(frozen=True)
class Cue:
    index: int
    start_ms: int
    end_ms: int
    line_number: int = 0

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


@dataclass(frozen=True)
class MediaInfo:
    path: Path
    duration_ms: int
    has_video: bool
    has_audio: bool
    width: int = 0
    height: int = 0
    fps: Fraction = Fraction(0, 1)
    rotation: int = 0
    video_codec: str = ""
    audio_codec: str = ""
    video_duration_ms: int = 0
    audio_duration_ms: int = 0
    video_frame_count: int = 0
    sample_aspect_ratio: Fraction = Fraction(1, 1)
    pix_fmt: str = ""
    color_transfer: str = ""
    color_primaries: str = ""
    color_space: str = ""

    @property
    def display_width(self) -> int:
        sar = self.sample_aspect_ratio if self.sample_aspect_ratio > 0 else Fraction(1, 1)
        if abs(self.rotation) % 180 == 90:
            return self.height
        return max(1, _round_fraction(Fraction(self.width, 1) * sar))

    @property
    def display_height(self) -> int:
        sar = self.sample_aspect_ratio if self.sample_aspect_ratio > 0 else Fraction(1, 1)
        if abs(self.rotation) % 180 == 90:
            return max(1, _round_fraction(Fraction(self.width, 1) * sar))
        return self.height

    @property
    def is_hdr(self) -> bool:
        transfer = self.color_transfer.lower()
        return transfer in {"smpte2084", "arib-std-b67"}


@dataclass
class AnalysisResult:
    cues: list[Cue]
    video_paths: dict[int, Path]
    video_info: dict[int, MediaInfo]
    audio_info: MediaInfo
    ffmpeg_path: str
    ffprobe_path: str
    nvenc_available: bool
    warnings: list[str] = field(default_factory=list)

    @property
    def last_end_ms(self) -> int:
        return self.cues[-1].end_ms


@dataclass(frozen=True)
class BatchSource:
    index: int
    timeline_path: Path
    audio_path: Path
    video_folder: Path


@dataclass
class BatchItem:
    source: BatchSource
    analysis: AnalysisResult


@dataclass
class BatchAnalysisResult:
    items: list[BatchItem]
    warnings: list[str] = field(default_factory=list)

    @property
    def total_cues(self) -> int:
        return sum(len(item.analysis.cues) for item in self.items)

    @property
    def total_duration_ms(self) -> int:
        return sum(
            max(item.analysis.last_end_ms, item.analysis.audio_info.duration_ms)
            for item in self.items
        )


@dataclass(frozen=True)
class RenderSettings:
    output_path: Path
    width: int
    height: int
    fps: Fraction
    zoom_percent: Decimal
    fade_ms: int
    encoder_mode: str
    quality: int
    lossless_video: bool
    audio_mode: str
    # Ảnh tĩnh có được zoom/pan nhẹ hay không, và biên độ (0.12 = 12%). Video
    # KHÔNG bao giờ bị đụng tới: chúng đã có chuyển động thật của chính nó.
    image_motion: bool = True
    image_motion_amount: float = 0.12


@dataclass(frozen=True)
class BatchRenderJob:
    index: int
    result: AnalysisResult
    settings: RenderSettings
    target_ms: int


@dataclass(frozen=True)
class RenderPlan:
    graph: str
    target_ms: int
    total_frames: int
    output_duration: Fraction
    audio_copy: bool
    audio_codec: str
    effective_encoder: str
    # Seconds actually needed from each input clip, in input order. The filter
    # graph trims every clip anyway, so decoding the untouched tail is pure
    # waste: this lets each input stop at its own -t.
    input_durations: tuple[Fraction, ...] = ()


def _creationflags() -> int:
    return CREATE_NO_WINDOW


def format_timestamp(milliseconds: int) -> str:
    milliseconds = max(0, int(milliseconds))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1_000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def format_duration(milliseconds: int) -> str:
    if milliseconds < 60_000:
        return f"{milliseconds / 1000:.3f}s"
    return format_timestamp(milliseconds).replace(",", ".")


def timestamp_to_ms(value: str) -> int:
    match = TIMESTAMP_RE.fullmatch(value.strip())
    if not match:
        raise TimelineError(f"Timestamp không hợp lệ: {value!r}")
    hours = int(match.group("h"))
    minutes = int(match.group("m"))
    seconds = int(match.group("s"))
    if minutes > 59 or seconds > 59:
        raise TimelineError(f"Phút/giây phải trong khoảng 00–59: {value!r}")
    millis = int(match.group("ms").ljust(3, "0"))
    return hours * 3_600_000 + minutes * 60_000 + seconds * 1_000 + millis


def parse_timeline_text(text: str) -> list[Cue]:
    text = text.lstrip("\ufeff")
    cues: list[Cue] = []
    errors: list[str] = []
    seen_indices: set[int] = set()

    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        match = LINE_RE.fullmatch(line)
        if not match:
            errors.append(
                f"Dòng {line_number}: sai định dạng; cần dạng "
                "001 | 00:00:00,040 --> 00:00:03,840 | ..."
            )
            continue
        try:
            index = int(match.group("index"))
            start_ms = timestamp_to_ms(match.group("start"))
            end_ms = timestamp_to_ms(match.group("end"))
            if index <= 0:
                raise TimelineError("STT phải lớn hơn 0")
            if index in seen_indices:
                raise TimelineError(f"STT {index} bị lặp")
            if end_ms <= start_ms:
                raise TimelineError("mốc kết thúc phải lớn hơn mốc bắt đầu")
        except TimelineError as exc:
            errors.append(f"Dòng {line_number}: {exc}")
            continue

        seen_indices.add(index)
        cues.append(Cue(index, start_ms, end_ms, line_number))

    if not cues and not errors:
        errors.append("File TXT không có dòng timeline nào.")

    for previous, current in zip(cues, cues[1:]):
        if current.index <= previous.index:
            errors.append(
                f"Dòng {current.line_number}: STT {current.index} phải tăng sau "
                f"STT {previous.index}."
            )
        if current.start_ms < previous.start_ms:
            errors.append(
                f"Dòng {current.line_number}: thời gian bắt đầu không tăng dần."
            )
        elif current.start_ms < previous.end_ms:
            errors.append(
                f"Dòng {current.line_number}: cảnh {current.index} chồng lên cảnh "
                f"{previous.index}; chế độ chuẩn timestamp không cho phép overlap."
            )

    if errors:
        visible = errors[:12]
        if len(errors) > len(visible):
            visible.append(f"… và {len(errors) - len(visible)} lỗi khác.")
        raise TimelineError("\n".join(visible))
    return cues


def _decode_text_file(path: Path) -> str:
    data = path.read_bytes()
    encodings: list[str]
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ["utf-16", "utf-8-sig", "cp1258", "cp1252"]
    elif b"\x00" in data[:512]:
        # UTF-16 không BOM thường có byte NUL xen kẽ trong phần ASCII.
        sample = data[:512]
        even_nuls = sample[0::2].count(0)
        odd_nuls = sample[1::2].count(0)
        endian_order = (
            ["utf-16-be", "utf-16-le"]
            if even_nuls > odd_nuls
            else ["utf-16-le", "utf-16-be"]
        )
        encodings = endian_order + ["utf-8-sig", "cp1258"]
    else:
        # Không thử UTF-16 sớm: nhiều file ANSI có số byte chẵn vẫn "decode"
        # được thành ký tự rác và khiến parser báo sai nguyên nhân.
        encodings = ["utf-8-sig", "cp1258", "cp1252", "utf-16"]
    last_error: Optional[Exception] = None
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, UnicodeError) as exc:
            last_error = exc
    raise TimelineError(f"Không đọc được mã hóa của file TXT: {last_error}")


def parse_timeline_file(path: Path) -> list[Cue]:
    if not path.is_file():
        raise TimelineError(f"Không tìm thấy file TXT: {path}")
    return parse_timeline_text(_decode_text_file(path))


def index_numbered_videos(folder: Path) -> tuple[dict[int, Path], list[str]]:
    if not folder.is_dir():
        raise TimelineError(f"Không tìm thấy folder video/ảnh: {folder}")
    mapping: dict[int, Path] = {}
    duplicates: dict[int, list[Path]] = {}
    ignored_numeric: list[str] = []

    try:
        entries = list(folder.iterdir())
    except OSError as exc:
        raise TimelineError(f"Không đọc được folder video/ảnh: {exc}") from exc

    for path in entries:
        if not path.is_file() or re.fullmatch(r"[0-9]+", path.stem) is None:
            continue
        index = int(path.stem)
        if index <= 0:
            continue
        if path.suffix.lower() not in VISUAL_EXTENSIONS:
            ignored_numeric.append(path.name)
            continue
        if index in mapping:
            duplicates.setdefault(index, [mapping[index]]).append(path)
        else:
            mapping[index] = path

    if duplicates:
        lines = ["Có nhiều file video/ảnh cùng một STT:"]
        for index, paths in sorted(duplicates.items()):
            lines.append(f"  {index}: " + ", ".join(p.name for p in paths))
        raise TimelineError("\n".join(lines))
    return mapping, ignored_numeric


def _index_numeric_batch_entries(
    folder: Path,
    kind: str,
    accept: Callable[[Path], bool],
) -> tuple[dict[int, Path], list[str]]:
    if not folder.is_dir():
        raise TimelineError(f"Không tìm thấy {kind}: {folder}")
    mapping: dict[int, Path] = {}
    duplicates: dict[int, list[Path]] = {}
    ignored_numeric: list[str] = []
    try:
        entries = sorted(folder.iterdir(), key=lambda path: path.name.lower())
    except OSError as exc:
        raise TimelineError(f"Không đọc được {kind}: {exc}") from exc

    for path in entries:
        if re.fullmatch(r"[0-9]+", path.stem if path.is_file() else path.name) is None:
            continue
        numeric_name = path.stem if path.is_file() else path.name
        index = int(numeric_name)
        if index <= 0:
            raise TimelineError(
                f"Số thứ tự trong {kind} phải lớn hơn 0: {path.name}"
            )
        if not accept(path):
            ignored_numeric.append(path.name)
            continue
        if index in mapping:
            duplicates.setdefault(index, [mapping[index]]).append(path)
        else:
            mapping[index] = path

    if duplicates:
        lines = [f"Có nhiều mục cùng một số trong {kind}:"]
        for index, paths in sorted(duplicates.items()):
            lines.append(f"  {index}: " + ", ".join(path.name for path in paths))
        raise TimelineError("\n".join(lines))
    return mapping, ignored_numeric


def index_batch_sources(
    timeline_folder: Path,
    audio_folder: Path,
    video_root: Path,
) -> tuple[list[BatchSource], list[str]]:
    timeline_folder = timeline_folder.expanduser().resolve(strict=False)
    audio_folder = audio_folder.expanduser().resolve(strict=False)
    video_root = video_root.expanduser().resolve(strict=False)

    timelines, ignored_timelines = _index_numeric_batch_entries(
        timeline_folder,
        "folder timeline",
        lambda path: path.is_file() and path.suffix.lower() == ".txt",
    )
    audios, ignored_audios = _index_numeric_batch_entries(
        audio_folder,
        "folder audio",
        lambda path: path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS,
    )
    video_folders, ignored_video_entries = _index_numeric_batch_entries(
        video_root,
        "folder video/ảnh gốc",
        lambda path: path.is_dir(),
    )
    if not timelines:
        raise TimelineError(
            f"Folder timeline không có file đánh số 1.txt, 2.txt, …: {timeline_folder}"
        )

    required = set(timelines)
    missing_audio = sorted(required - set(audios))
    missing_video = sorted(required - set(video_folders))
    errors: list[str] = []
    if missing_audio:
        errors.append(
            "Thiếu audio cho các bộ: "
            + ", ".join(str(index) for index in missing_audio[:50])
            + ("…" if len(missing_audio) > 50 else "")
        )
    if missing_video:
        errors.append(
            "Thiếu folder video/ảnh cho các bộ: "
            + ", ".join(str(index) for index in missing_video[:50])
            + ("…" if len(missing_video) > 50 else "")
        )
    if errors:
        raise TimelineError("\n".join(errors))

    warnings: list[str] = []
    extra_audio = sorted(set(audios) - required)
    extra_video = sorted(set(video_folders) - required)
    if extra_audio:
        warnings.append(
            "Audio dư không dùng: " + ", ".join(str(index) for index in extra_audio[:50])
        )
    if extra_video:
        warnings.append(
            "Folder video/ảnh dư không dùng: "
            + ", ".join(str(index) for index in extra_video[:50])
        )
    for label, ignored in (
        ("timeline", ignored_timelines),
        ("audio", ignored_audios),
        ("video/ảnh", ignored_video_entries),
    ):
        if ignored:
            warnings.append(
                f"Bỏ qua mục đánh số sai loại trong folder {label}: "
                + ", ".join(ignored[:20])
            )

    sorted_indices = sorted(required)
    missing_sequence: list[int] = []
    expected = 1
    missing_count = 0
    for index in sorted_indices:
        if index > expected:
            missing_count += index - expected
            slots = max(0, 30 - len(missing_sequence))
            missing_sequence.extend(range(expected, min(index, expected + slots)))
        expected = index + 1
    if missing_count:
        warnings.append(
            "Số bộ không liên tục, thiếu: "
            + ", ".join(str(index) for index in missing_sequence)
            + ("…" if missing_count > len(missing_sequence) else "")
        )

    sources = [
        BatchSource(index, timelines[index], audios[index], video_folders[index])
        for index in sorted_indices
    ]
    return sources, warnings


def _find_binary(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    executable = f"{name}.exe" if sys.platform == "win32" else name
    candidates = [
        SCRIPT_DIR / executable,
        SCRIPT_DIR / "ffmpeg" / "bin" / executable,
        SCRIPT_DIR.parent / "ffmpeg" / "bin" / executable,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise TimelineError(
        f"Không tìm thấy {name}. Hãy cài FFmpeg và thêm thư mục bin vào PATH."
    )


def _run_capture_cancelable(
    command: list[str],
    timeout_seconds: int,
    cancel_event: Optional[threading.Event] = None,
) -> subprocess.CompletedProcess[str]:
    """Chạy tiến trình nhỏ, có thể hủy cả khi đang chờ communicate()."""
    if cancel_event is not None and cancel_event.is_set():
        raise RenderCancelled()
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_creationflags(),
    )
    started = time.monotonic()
    while True:
        try:
            stdout, stderr = process.communicate(timeout=0.2)
            if cancel_event is not None and cancel_event.is_set():
                raise RenderCancelled()
            return subprocess.CompletedProcess(
                command, process.returncode, stdout, stderr
            )
        except subprocess.TimeoutExpired:
            if cancel_event is not None and cancel_event.is_set():
                try:
                    process.terminate()
                    process.communicate(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        process.kill()
                    except OSError:
                        pass
                    process.communicate()
                raise RenderCancelled()
            if time.monotonic() - started >= timeout_seconds:
                try:
                    process.kill()
                except OSError:
                    pass
                process.communicate()
                raise subprocess.TimeoutExpired(command, timeout_seconds)


def _parse_fraction(value: object) -> Fraction:
    text = str(value or "0/0").replace(":", "/")
    try:
        fraction = Fraction(text)
    except (ValueError, ZeroDivisionError):
        return Fraction(0, 1)
    return fraction if fraction > 0 else Fraction(0, 1)


def _duration_ms_from_probe(payload: dict, streams: Iterable[dict]) -> int:
    candidates: list[Decimal] = []
    format_duration_value = payload.get("format", {}).get("duration")
    values = [format_duration_value]
    for stream in streams:
        values.append(stream.get("duration"))
        tags = stream.get("tags", {}) or {}
        values.append(tags.get("DURATION", tags.get("duration")))
    for value in values:
        if value in (None, "", "N/A"):
            continue
        try:
            text = str(value).strip()
            if ":" in text:
                parts = text.split(":")
                if len(parts) != 3:
                    continue
                parsed = (
                    Decimal(parts[0]) * 3600
                    + Decimal(parts[1]) * 60
                    + Decimal(parts[2])
                )
            else:
                parsed = Decimal(text)
        except (InvalidOperation, ValueError):
            continue
        if parsed.is_finite() and parsed > 0:
            candidates.append(parsed)
    if not candidates:
        return 0
    return int((max(candidates) * 1000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def probe_media(
    path: Path,
    ffprobe_path: str,
    preferred_stream: Optional[str] = None,
    timeout_seconds: int = 60,
    cancel_event: Optional[threading.Event] = None,
) -> MediaInfo:
    command = [
        ffprobe_path,
        "-v", "error",
        "-show_streams",
        "-show_format",
        "-of", "json",
        str(path),
    ]
    try:
        completed = _run_capture_cancelable(
            command, timeout_seconds, cancel_event
        )
    except RenderCancelled:
        raise
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TimelineError(f"Không thể phân tích {path.name}: {exc}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.strip() or "ffprobe trả về lỗi không xác định"
        raise TimelineError(f"File media lỗi {path.name}: {detail[-600:]}")
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise TimelineError(f"ffprobe trả JSON lỗi cho {path.name}") from exc

    streams = payload.get("streams", [])
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    format_duration_ms = _duration_ms_from_probe(payload, [])
    video_duration_ms = (
        _duration_ms_from_probe({"format": {}}, [video_stream])
        if video_stream is not None
        else 0
    )
    audio_duration_ms = (
        _duration_ms_from_probe({"format": {}}, [audio_stream])
        if audio_stream is not None
        else 0
    )
    if video_stream is not None and video_duration_ms <= 0:
        video_duration_ms = format_duration_ms
    if audio_stream is not None and audio_duration_ms <= 0:
        audio_duration_ms = format_duration_ms
    duration_ms = max(format_duration_ms, video_duration_ms, audio_duration_ms)
    if preferred_stream in {"video", "audio"}:
        preferred_ms = (
            video_duration_ms if preferred_stream == "video" else audio_duration_ms
        )
        if preferred_ms > 0:
            duration_ms = preferred_ms

    rotation = 0
    if video_stream:
        try:
            rotation = int(float(video_stream.get("tags", {}).get("rotate", 0)))
        except (TypeError, ValueError):
            rotation = 0
        for side_data in video_stream.get("side_data_list", []) or []:
            if "rotation" in side_data:
                try:
                    rotation = int(round(float(side_data["rotation"])))
                except (TypeError, ValueError):
                    pass

    fps = Fraction(0, 1)
    sample_aspect_ratio = Fraction(1, 1)
    video_frame_count = 0
    if video_stream:
        fps = _parse_fraction(video_stream.get("avg_frame_rate"))
        if fps <= 0:
            fps = _parse_fraction(video_stream.get("r_frame_rate"))
        parsed_sar = _parse_fraction(video_stream.get("sample_aspect_ratio"))
        if parsed_sar > 0:
            sample_aspect_ratio = parsed_sar
        try:
            video_frame_count = int(video_stream.get("nb_frames", 0) or 0)
        except (TypeError, ValueError):
            video_frame_count = 0

    # Ảnh tĩnh thường không có duration/FPS trong ffprobe. FFmpeg vẫn có thể
    # đọc ảnh như một input video một frame; các filter tpad phía dưới sẽ giữ
    # frame đó đủ thời lượng cảnh.
    if video_stream is not None and path.suffix.lower() in IMAGE_EXTENSIONS:
        if fps <= 0:
            fps = Fraction(25, 1)
        if duration_ms <= 0:
            duration_ms = 1000
        if video_duration_ms <= 0:
            video_duration_ms = duration_ms

    return MediaInfo(
        path=path,
        duration_ms=duration_ms,
        has_video=video_stream is not None,
        has_audio=audio_stream is not None,
        width=int(video_stream.get("width", 0) or 0) if video_stream else 0,
        height=int(video_stream.get("height", 0) or 0) if video_stream else 0,
        fps=fps,
        rotation=rotation,
        video_codec=str(video_stream.get("codec_name", "") or "") if video_stream else "",
        audio_codec=str(audio_stream.get("codec_name", "") or "") if audio_stream else "",
        video_duration_ms=video_duration_ms,
        audio_duration_ms=audio_duration_ms,
        video_frame_count=video_frame_count,
        sample_aspect_ratio=sample_aspect_ratio,
        pix_fmt=str(video_stream.get("pix_fmt", "") or "") if video_stream else "",
        color_transfer=str(video_stream.get("color_transfer", "") or "") if video_stream else "",
        color_primaries=str(video_stream.get("color_primaries", "") or "") if video_stream else "",
        color_space=str(video_stream.get("color_space", "") or "") if video_stream else "",
    )


@lru_cache(maxsize=4)
def probe_cuda_decode(ffmpeg_path: str) -> bool:
    """True when this FFmpeg can decode H.264 on the GPU (NVDEC).

    Decoding a dozen or more clips for one timeline is the heaviest CPU cost in
    a render, while the GPU decoder sits idle next to NVENC. H.264 decoding is
    deterministic, so moving it to NVDEC changes speed only, never pixels.
    """
    try:
        with tempfile.TemporaryDirectory(prefix="edit_hwprobe_") as folder:
            sample = Path(folder) / "probe.mp4"
            make = [
                ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=black:s=320x240:r=24:d=0.5",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", str(sample),
            ]
            if _run_capture_cancelable(make, 25, None).returncode != 0:
                return False
            decode = [
                ffmpeg_path, "-hide_banner", "-loglevel", "error",
                "-hwaccel", "cuda", "-i", str(sample),
                "-frames:v", "2", "-f", "null", "-",
            ]
            return _run_capture_cancelable(decode, 25, None).returncode == 0
    except RenderCancelled:
        raise
    except (OSError, subprocess.TimeoutExpired):
        return False


def probe_nvenc(
    ffmpeg_path: str, cancel_event: Optional[threading.Event] = None
) -> bool:
    command = [
        ffmpeg_path, "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=640x360:r=30:d=0.12",
        "-frames:v", "2", "-c:v", "h264_nvenc", "-f", "null", "-",
    ]
    try:
        completed = _run_capture_cancelable(command, 20, cancel_event)
        return completed.returncode == 0
    except RenderCancelled:
        raise
    except (OSError, subprocess.TimeoutExpired):
        return False


def analyze_inputs(
    txt_path: Path,
    video_folder: Path,
    audio_path: Path,
    log: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    nvenc_available_override: Optional[bool] = None,
) -> AnalysisResult:
    emit = log or (lambda _message: None)
    if cancel_event is not None and cancel_event.is_set():
        raise RenderCancelled()
    txt_path = txt_path.expanduser().resolve(strict=False)
    video_folder = video_folder.expanduser().resolve(strict=False)
    audio_path = audio_path.expanduser().resolve(strict=False)
    ffmpeg_path = _find_binary("ffmpeg")
    ffprobe_path = _find_binary("ffprobe")
    emit("Đã tìm thấy FFmpeg và FFprobe.")

    if not audio_path.is_file():
        raise TimelineError(f"Không tìm thấy file âm thanh: {audio_path}")
    cues = parse_timeline_file(txt_path)
    emit(f"TXT hợp lệ: {len(cues)} cảnh.")

    mapping, ignored_numeric = index_numbered_videos(video_folder)
    missing = [cue.index for cue in cues if cue.index not in mapping]
    if missing:
        preview = ", ".join(str(index) for index in missing[:30])
        suffix = "…" if len(missing) > 30 else ""
        raise TimelineError(f"Thiếu video/ảnh cho các STT: {preview}{suffix}")

    selected_paths = {cue.index: mapping[cue.index] for cue in cues}
    warnings: list[str] = []
    if ignored_numeric:
        warnings.append(
            "Bỏ qua file đánh số nhưng không thuộc định dạng video/ảnh hỗ trợ: "
            + ", ".join(ignored_numeric[:10])
        )
    extras = sorted(set(mapping) - {cue.index for cue in cues})
    if extras:
        warnings.append(
            "Folder có video/ảnh dư (không dùng): "
            + ", ".join(str(index) for index in extras[:30])
            + ("…" if len(extras) > 30 else "")
        )

    emit("Đang ffprobe song song các video/ảnh và audio…")
    probe_jobs: dict[object, tuple[str, int | None]] = {}
    video_info: dict[int, MediaInfo] = {}
    max_workers = min(8, max(1, len(cues) + 1), os.cpu_count() or 4)
    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="ffprobe") as pool:
        for cue in cues:
            future = pool.submit(
                probe_media,
                selected_paths[cue.index],
                ffprobe_path,
                "video",
                60,
                cancel_event,
            )
            probe_jobs[future] = ("video", cue.index)
        audio_future = pool.submit(
            probe_media, audio_path, ffprobe_path, "audio", 60, cancel_event
        )
        probe_jobs[audio_future] = ("audio", None)

        audio_info: Optional[MediaInfo] = None
        probe_errors: list[str] = []
        for future in as_completed(probe_jobs):
            kind, index = probe_jobs[future]
            try:
                info = future.result()
            except RenderCancelled:
                for pending in probe_jobs:
                    pending.cancel()
                raise
            except Exception as exc:  # gộp lỗi để người dùng sửa một lượt
                probe_errors.append(str(exc))
                continue
            if kind == "audio":
                audio_info = info
            else:
                assert index is not None
                video_info[index] = info
        if probe_errors:
            raise TimelineError("\n".join(probe_errors[:12]))

    assert audio_info is not None
    if not audio_info.has_audio:
        raise TimelineError(f"File được chọn không có stream âm thanh: {audio_path.name}")
    if audio_info.duration_ms <= 0:
        raise TimelineError(f"Không xác định được thời lượng audio: {audio_path.name}")

    for cue in cues:
        info = video_info[cue.index]
        if not info.has_video or info.width <= 0 or info.height <= 0:
            raise TimelineError(f"{info.path.name} không có stream video hợp lệ.")
        if info.fps <= 0:
            raise TimelineError(f"Không xác định được FPS của {info.path.name}.")
        if info.path.suffix.lower() in IMAGE_EXTENSIONS:
            info = replace(
                info,
                duration_ms=max(info.duration_ms, cue.duration_ms),
                video_duration_ms=max(info.video_duration_ms, cue.duration_ms),
            )
            video_info[cue.index] = info
            warnings.append(
                f"{info.path.name} là ảnh tĩnh; sẽ giữ nguyên khung hình đủ "
                f"{format_duration(cue.duration_ms)} rồi chuyển mix."
            )
        if info.duration_ms <= 0:
            raise TimelineError(f"Không xác định được thời lượng {info.path.name}.")
        if info.duration_ms + 50 < cue.duration_ms:
            shortage = cue.duration_ms - info.duration_ms
            warnings.append(
                f"{info.path.name} ngắn hơn cảnh {format_duration(shortage)}; "
                "sẽ giữ khung hình cuối để đủ mốc."
            )
        if info.is_hdr:
            warnings.append(
                f"{info.path.name} là HDR; đầu ra H.264 8-bit có thể không giữ trọn HDR."
            )

    absent_indices: list[int] = []
    missing_index_count = 0
    expected_index = 1
    for cue in cues:
        if cue.index > expected_index:
            missing_index_count += cue.index - expected_index
            remaining_slots = max(0, 30 - len(absent_indices))
            absent_indices.extend(range(expected_index, min(cue.index, expected_index + remaining_slots)))
        expected_index = cue.index + 1
    if missing_index_count:
        warnings.append(
            "STT trong TXT không liên tục, thiếu: "
            + ", ".join(str(index) for index in absent_indices)
            + ("…" if missing_index_count > len(absent_indices) else "")
        )

    initial_gap = cues[0].start_ms
    gap_count = 0
    gap_total = 0
    if cues[0].start_ms > 0:
        warnings.append(
            f"Trước cảnh đầu có {format_duration(initial_gap)}; sẽ giữ frame đầu của "
            "cảnh 1 từ đầu timeline để không xuất hiện màn hình đen."
        )
    for previous, current in zip(cues, cues[1:]):
        gap = current.start_ms - previous.end_ms
        if gap > 0:
            gap_count += 1
            gap_total += gap
    if gap_count:
        warnings.append(
            f"Có {gap_count} khoảng hở ({format_duration(gap_total)}); "
            "sẽ phát tiếp cảnh trước rồi mix sang cảnh kế tiếp; chỉ giữ khung cuối "
            "nếu media đã hết, không chèn đen."
        )

    if audio_info.duration_ms < cues[-1].end_ms:
        warnings.append(
            f"Audio ngắn hơn timeline {format_duration(cues[-1].end_ms - audio_info.duration_ms)}; "
            "phần thiếu sẽ là im lặng."
        )
    elif audio_info.duration_ms > cues[-1].end_ms + 50:
        warnings.append(
            f"Audio dài hơn cảnh cuối {format_duration(audio_info.duration_ms - cues[-1].end_ms)}; "
            "cảnh cuối sẽ phát tiếp đến hết audio; nếu media hết thì giữ khung cuối."
        )

    if nvenc_available_override is None:
        emit("Đang kiểm tra encoder NVIDIA thực tế…")
        if cancel_event is not None and cancel_event.is_set():
            raise RenderCancelled()
        nvenc_available = probe_nvenc(ffmpeg_path, cancel_event)
        emit("NVENC khả dụng." if nvenc_available else "NVENC không khả dụng; sẽ dùng CPU.")
    else:
        nvenc_available = nvenc_available_override
    return AnalysisResult(
        cues=cues,
        video_paths=selected_paths,
        video_info=video_info,
        audio_info=audio_info,
        ffmpeg_path=ffmpeg_path,
        ffprobe_path=ffprobe_path,
        nvenc_available=nvenc_available,
        warnings=warnings,
    )


def analyze_batch_inputs(
    timeline_folder: Path,
    audio_folder: Path,
    video_root: Path,
    log: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    progress: Optional[Callable[[int], None]] = None,
) -> BatchAnalysisResult:
    """Phân tích toàn bộ bộ số theo thứ tự; mỗi bộ vẫn ffprobe media song song."""
    emit = log or (lambda _message: None)
    update_progress = progress or (lambda _value: None)
    sources, warnings = index_batch_sources(timeline_folder, audio_folder, video_root)
    emit(f"Tìm thấy {len(sources)} bộ; sẽ xử lý theo thứ tự số.")

    items: list[BatchItem] = []
    cached_nvenc: Optional[bool] = None
    for position, source in enumerate(sources, start=1):
        if cancel_event is not None and cancel_event.is_set():
            raise RenderCancelled()
        emit(
            f"— Phân tích bộ {source.index} ({position}/{len(sources)}): "
            f"{source.timeline_path.name} + {source.audio_path.name} + "
            f"{source.video_folder.name}\\ —"
        )
        try:
            analysis = analyze_inputs(
                source.timeline_path,
                source.video_folder,
                source.audio_path,
                emit,
                cancel_event,
                cached_nvenc,
            )
        except RenderCancelled:
            raise
        except Exception as exc:
            raise TimelineError(f"Bộ {source.index}: {exc}") from exc
        cached_nvenc = analysis.nvenc_available
        items.append(BatchItem(source, analysis))
        update_progress(int(position * 100 / len(sources)))

    return BatchAnalysisResult(items=items, warnings=warnings)


def _round_fraction(value: Fraction) -> int:
    if value < 0:
        return -_round_fraction(-value)
    return (2 * value.numerator + value.denominator) // (2 * value.denominator)


def _ceil_fraction(value: Fraction) -> int:
    return -(-value.numerator // value.denominator)


def _ms_to_nearest_frame(milliseconds: int, fps: Fraction) -> int:
    return _round_fraction(Fraction(milliseconds, 1000) * fps)


def _ms_to_ceil_frame(milliseconds: int, fps: Fraction) -> int:
    return _ceil_fraction(Fraction(milliseconds, 1000) * fps)


def _fraction_seconds_text(seconds: Fraction) -> str:
    value = Decimal(seconds.numerator) / Decimal(seconds.denominator)
    return format(value, ".12f").rstrip("0").rstrip(".") or "0"


def _fps_text(fps: Fraction) -> str:
    return f"{fps.numerator}/{fps.denominator}"


def _even_ceil(value: Fraction) -> int:
    result = _ceil_fraction(value)
    return result if result % 2 == 0 else result + 1


def choose_effective_encoder(
    encoder_mode: str, lossless_video: bool, nvenc_available: bool
) -> str:
    if lossless_video:
        return "x264_lossless"
    if encoder_mode == "nvenc":
        if not nvenc_available:
            raise TimelineError(
                "Đã chọn NVIDIA NVENC nhưng encoder không chạy được. "
                "Hãy chọn Tự động hoặc CPU libx264."
            )
        return "nvenc"
    if encoder_mode == "x264":
        return "x264"
    return "nvenc" if nvenc_available else "x264"


def pick_image_motion(path: Path, cue_index: int,
                      previous_style: str = "") -> str:
    """Chọn kiểu chuyển động cho một ảnh — ngẫu nhiên nhưng LẶP LẠI ĐƯỢC.

    Không dùng ``random``: render theo checkpoint dựng lại kế hoạch cho từng
    chunk, và một lượt render lại phải ra đúng video cũ. Bốc theo hash của
    (tên ảnh, số cảnh) thì cùng một timeline luôn cho cùng một kết quả, kể cả
    khi chỉ render lại một khúc giữa.

    Hai cảnh liền nhau trùng kiểu thì đẩy sang kiểu kế tiếp: hai lần zoom-in
    liên tiếp trông như một cú zoom bị giật giữa chừng chứ không như hai cảnh.
    """
    digest = hashlib.md5(
        f"{path.name}|{int(cue_index)}".encode("utf-8")).hexdigest()
    styles = list(IMAGE_MOTION_STYLES)
    choice = styles[int(digest[:8], 16) % len(styles)]
    if previous_style and choice == previous_style:
        choice = styles[(styles.index(choice) + 1) % len(styles)]
    return choice


def image_motion_filter(style: str, *, width: int, height: int,
                        fps_string: str, amount: float,
                        offset_frames: int, total_frames: int) -> str:
    """Chuỗi ``zoompan`` cho một cảnh ảnh, hoặc chuỗi rỗng nếu đứng im.

    ``offset_frames``/``total_frames`` là vị trí của cảnh trong TIMELINE ĐẦY
    ĐỦ, không phải trong chunk đang render. Nếu tính theo chunk thì mỗi mối nối
    checkpoint sẽ có một cú nhảy: cảnh bị cắt làm đôi và nửa sau lại bắt đầu
    chuyển động từ đầu.

    Ảnh được phóng lên ``1 + amount`` lần khung hình đích TRƯỚC khi vào đây, nên
    ở mức zoom lớn nhất cửa sổ đúng bằng kích thước đích — phóng to không lấy
    thêm pixel từ hư không, và pan luôn còn chỗ để trôi.
    """
    if style not in IMAGE_MOTION_STYLES or style == "still":
        return ""
    span = max(1, int(total_frames) - 1)
    offset = max(0, int(offset_frames))
    # Kẹp ở 1: phần cảnh chạy tiếp qua crossfade nằm ngoài span, để nó vượt 1
    # thì khung hình lao ra ngoài ảnh đúng lúc đang chuyển cảnh.
    progress = f"min(1,(on+{offset})/{span})"
    peak = 1.0 + max(0.0, float(amount))
    if style == "zoom_in":
        zoom = f"1+{amount:.4f}*({progress})"
        x, y = "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
    elif style == "zoom_out":
        zoom = f"1+{amount:.4f}*(1-({progress}))"
        x, y = "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
    elif style == "pan_left":
        zoom = f"{peak:.4f}"
        x, y = f"(iw-iw/zoom)*(1-({progress}))", "(ih-ih/zoom)/2"
    else:  # pan_right
        zoom = f"{peak:.4f}"
        x, y = f"(iw-iw/zoom)*({progress})", "(ih-ih/zoom)/2"
    return (f"zoompan=z='{zoom}':x='{x}':y='{y}':"
            f"d=1:s={width}x{height}:fps={fps_string}")


def build_render_plan(
    result: AnalysisResult,
    settings: RenderSettings,
    *,
    video_only: bool = False,
    source_start_frames: Optional[tuple[int, ...]] = None,
    motion_frames: Optional[tuple[int, ...]] = None,
) -> RenderPlan:
    if settings.width <= 0 or settings.height <= 0:
        raise TimelineError("Độ phân giải đầu ra không hợp lệ.")
    if settings.width % 2 or settings.height % 2:
        raise TimelineError("Chiều rộng và chiều cao đầu ra phải là số chẵn.")
    if not (Fraction(1, 1) <= settings.fps <= Fraction(240, 1)):
        raise TimelineError("FPS đầu ra phải từ 1 đến 240.")
    if settings.zoom_percent < Decimal("100"):
        raise TimelineError("Zoom không được nhỏ hơn 100%.")

    fps = settings.fps
    fps_string = _fps_text(fps)
    zoom = Fraction(settings.zoom_percent) / 100
    zoom_width = _even_ceil(Fraction(settings.width) * zoom)
    zoom_height = _even_ceil(Fraction(settings.height) * zoom)

    if source_start_frames is None:
        source_start_frames = (0,) * len(result.cues)
    if (len(source_start_frames) != len(result.cues)
            or any(frame < 0 for frame in source_start_frames)):
        raise TimelineError("Offset nguồn của các cảnh không hợp lệ.")
    if motion_frames is not None and len(motion_frames) != len(result.cues):
        raise TimelineError("Số frame chuyển động của các cảnh không hợp lệ.")
    motion_amount = max(0.0, float(getattr(settings, "image_motion_amount", 0.0)))
    motion_enabled = (bool(getattr(settings, "image_motion", False))
                      and motion_amount > 0)
    # Ảnh được phóng lên trước rồi mới cho zoompan cắt cửa sổ: ở mức zoom lớn
    # nhất cửa sổ đúng bằng khung hình đích, nên phần "phóng to" không phải là
    # kéo dãn pixel của bản đã vừa khít.
    motion_width = _even_ceil(Fraction(zoom_width) * Fraction(str(1.0 + motion_amount)))
    motion_height = _even_ceil(Fraction(zoom_height) * Fraction(str(1.0 + motion_amount)))
    previous_motion = ""

    last_end_frame = _ms_to_nearest_frame(result.last_end_ms, fps)
    audio_end_frame = (0 if video_only else
                       _ms_to_ceil_frame(result.audio_info.duration_ms, fps))
    total_frames = max(last_end_frame, audio_end_frame, 1)
    output_duration = Fraction(total_frames, 1) / fps
    target_ms = _round_fraction(output_duration * 1000)

    graph_parts: list[str] = []
    frame_timebase = f"{fps.denominator}/{fps.numerator}"
    frame_cues: list[tuple[int, int, int]] = []
    cursor_frame = 0

    for cue in result.cues:
        start_frame = _ms_to_nearest_frame(cue.start_ms, fps)
        end_frame = _ms_to_nearest_frame(cue.end_ms, fps)
        if end_frame <= start_frame:
            raise TimelineError(
                f"Cảnh {cue.index} ngắn hơn một frame ở {_fps_text(fps)} FPS."
            )
        if start_frame < cursor_frame:
            raise TimelineError(
                f"Cảnh {cue.index} bị overlap sau khi quy đổi sang lưới frame."
            )
        frame_cues.append((start_frame, end_frame, end_frame - start_frame))
        cursor_frame = end_frame

    # Mỗi transition bắt đầu đúng tại start của cảnh mới. Cho cảnh trước tiếp tục
    # phát qua khoảng hở và phần xfade; chỉ clone frame cuối nếu media thật sự hết.
    requested_mix_frames = max(0, _ms_to_nearest_frame(settings.fade_ms, fps))
    transition_frames = [0] * len(frame_cues)
    hard_switch = [False] * len(frame_cues)
    for scene_number in range(1, len(frame_cues)):
        scene_frames = frame_cues[scene_number][2]
        if requested_mix_frames < 2 or scene_frames < 3:
            # Xfade một frame với expr=B tạo hard switch chính xác cho cảnh cực
            # ngắn hoặc khi người dùng đặt mix gần 0; không tạo frame đen.
            transition_frames[scene_number] = 1
            hard_switch[scene_number] = True
        else:
            transition_frames[scene_number] = min(
                requested_mix_frames, scene_frames - 1
            )

    scene_labels: list[str] = []
    input_durations: list[Fraction] = []
    for input_number, cue in enumerate(result.cues):
        start_frame, _end_frame, scene_frames = frame_cues[input_number]
        source_start_frame = source_start_frames[input_number]
        source_path = result.video_info[cue.index].path
        is_image = source_path.suffix.lower() in IMAGE_EXTENSIONS
        # Ảnh chỉ có MỘT frame nguồn, nên "bỏ qua N frame đầu của nguồn" là vô
        # nghĩa với nó: ``trim=start_frame=N`` cắt sạch và cảnh ra 0 frame. Khúc
        # thứ hai của một ảnh bị chia đôi ở ranh giới checkpoint vì thế từng cho
        # ra một chunk rỗng. Frame nguồn luôn là frame đó; chỗ cần biết "đã chạy
        # tới đâu" là chuyển động, và nó đọc ``source_start_frame`` riêng.
        trim_offset = 0 if is_image else source_start_frame
        if input_number + 1 < len(frame_cues):
            next_start_frame = frame_cues[input_number + 1][0]
            prepared_frames = (
                next_start_frame
                - start_frame
                + transition_frames[input_number + 1]
            )
        else:
            prepared_frames = total_frames - start_frame
        prepared_frames = max(scene_frames, prepared_frames, 1)
        # Everything past prepared_frames is dropped by the trim below, so the
        # demuxer may stop there. A small margin keeps the fps filter's rounding
        # and any missing tail frame on the safe side; tpad still clones if the
        # clip really is shorter than the scene.
        input_durations.append(
            Fraction(trim_offset + prepared_frames, 1) / fps
            + Fraction(1, 4)
        )
        start_pad_frames = start_frame if input_number == 0 else 0
        output_scene_frames = prepared_frames + start_pad_frames
        scene_label = f"scene{input_number}"

        # Ảnh tĩnh: bốc một kiểu chuyển động và đi đường scale/crop RỘNG hơn
        # khung đích để zoompan còn chỗ trôi. Video giữ nguyên đường cũ từng
        # ký tự — chúng đã có chuyển động thật, thêm nữa là làm hỏng.
        motion_style = ""
        if motion_enabled and is_image:
            motion_style = pick_image_motion(
                source_path, cue.index, previous_motion)
            previous_motion = motion_style
        motion_total = (motion_frames[input_number] if motion_frames is not None
                        else scene_frames)
        motion_chain = (
            image_motion_filter(
                motion_style, width=settings.width, height=settings.height,
                fps_string=fps_string, amount=motion_amount,
                offset_frames=source_start_frame,
                total_frames=max(1, int(motion_total)))
            if motion_style else "")
        canvas_width = motion_width if motion_chain else zoom_width
        canvas_height = motion_height if motion_chain else zoom_height
        crop_width = motion_width if motion_chain else settings.width
        crop_height = motion_height if motion_chain else settings.height

        filters = [
            f"[{input_number}:v:0]fps={fps_string}:round=near",
            # Giữ phần chuyển động còn lại của clip cho tới hết transition.
            # Trước đây trim tại scene_frames khiến tpad clone frame cuối trong
            # toàn bộ crossfade, tạo cảm giác khựng ngay trước khi đổi cảnh.
            (
                f"trim=start_frame={trim_offset}:"
                f"end_frame={trim_offset + prepared_frames}"
                if trim_offset
                else f"trim=end_frame={prepared_frames}"
            ),
            "setpts=PTS-STARTPTS",
            (
                f"scale=w={canvas_width}:h={canvas_height}:"
                "force_original_aspect_ratio=increase:force_divisible_by=2:"
                # Bicubic is the practical 4K export path used here: the input
                # clips are commonly 720p/1080p, and Lanczos made the large CPU
                # filter graph substantially slower while NVENC sat waiting.
                # Bicubic keeps a clean upscale and lets the GPU encoder stay fed.
                "reset_sar=1:flags=bicubic"
            ),
            (
                f"crop=w={crop_width}:h={crop_height}:"
                f"x=(iw-{crop_width})/2:y=(ih-{crop_height})/2"
            ),
            # Không ép yuv420p ở đây: chuỗi filter tự thương lượng một format
            # duy nhất và chỉ hạ chroma một lần ở [vout]. Ép sớm khiến mỗi
            # scene + mỗi mối xfade phải chuyển đổi lại toàn khung hình —
            # đo trên timeline 40 cảnh 1080p30: 104,7s -> 10,1s.
            (
                f"tpad=start_mode=clone:start={start_pad_frames}:"
                f"stop_mode=clone:stop={output_scene_frames}"
                if start_pad_frames > 0
                else f"tpad=stop_mode=clone:stop={output_scene_frames}"
            ),
            f"trim=end_frame={output_scene_frames}",
        ]
        if motion_chain:
            filters.append(motion_chain)
        filters.extend([
            f"settb=expr={frame_timebase}",
            "setpts=N",
        ])
        graph_parts.append(",".join(filters) + f"[{scene_label}]")
        scene_labels.append(scene_label)

    current_label = scene_labels[0]

    for scene_number in range(1, len(scene_labels)):
        mix_frames = transition_frames[scene_number]
        mix_duration = _fraction_seconds_text(Fraction(mix_frames, 1) / fps)
        mix_offset = _fraction_seconds_text(
            Fraction(frame_cues[scene_number][0], 1) / fps
        )
        if hard_switch[scene_number]:
            transition_filter = (
                "xfade=transition=custom:"
                f"duration={mix_duration}:offset={mix_offset}:expr=B"
            )
        else:
            transition_filter = (
                "xfade=transition=fade:"
                f"duration={mix_duration}:offset={mix_offset}"
            )
        mix_label = f"mix{scene_number}"
        graph_parts.append(
            f"[{current_label}][{scene_labels[scene_number]}]{transition_filter},"
            f"settb=expr={frame_timebase},setpts=N[{mix_label}]"
        )
        current_label = mix_label

    graph_parts.append(
        f"[{current_label}]settb=expr={frame_timebase},setpts=N,"
        "format=yuv420p[vout]"
    )

    needs_audio_padding = result.audio_info.duration_ms + 2 < result.last_end_ms
    audio_copy = (
        not video_only
        and settings.audio_mode == "auto"
        and not needs_audio_padding
        and result.audio_info.audio_codec.lower() in MP4_AUDIO_COPY_CODECS
    )
    # Auto ưu tiên không tạo thêm thế hệ nén mất dữ liệu: copy bitstream khi
    # hợp lệ, còn nếu phải pad/chuyển codec thì dùng ALAC lossless. AAC chỉ dùng
    # khi người dùng chủ động chọn chế độ tương thích cao.
    audio_codec = ("" if video_only else
                   "copy" if audio_copy else
                   "aac" if settings.audio_mode == "aac" else "alac")
    if not video_only and not audio_copy:
        audio_input = len(result.cues)
        graph_parts.append(
            f"[{audio_input}:a:0]asetpts=PTS-STARTPTS,apad,"
            f"atrim=duration={_fraction_seconds_text(output_duration)},"
            "asetpts=PTS-STARTPTS[aout]"
        )

    effective_encoder = choose_effective_encoder(
        settings.encoder_mode, settings.lossless_video, result.nvenc_available
    )
    return RenderPlan(
        graph=";\n".join(graph_parts) + "\n",
        target_ms=target_ms,
        total_frames=total_frames,
        output_duration=output_duration,
        audio_copy=audio_copy,
        audio_codec=audio_codec,
        effective_encoder=effective_encoder,
        input_durations=tuple(input_durations),
    )


def _video_encoder_args(
    effective_encoder: str, quality: int, fps: Fraction
) -> list[str]:
    keyint = max(1, _round_fraction(fps * 2))
    if effective_encoder == "nvenc":
        return [
            "-c:v", "h264_nvenc",
            # P6 + qres is a slow two-pass path. P4 single-pass is NVIDIA's
            # balanced default and is much closer to CapCut's export behaviour.
            "-preset", "p4",
            "-tune", "hq",
            "-rc", "vbr",
            "-cq", str(quality),
            "-b:v", "0",
            "-multipass", "disabled",
            "-spatial_aq", "1",
            "-temporal_aq", "0",
            "-aq-strength", "8",
            "-profile:v", "high",
            "-g", str(keyint),
        ]
    if effective_encoder == "x264_fallback":
        # Emergency fallback must finish the job promptly; medium is needlessly
        # punishing for a 4K timeline after an NVENC attempt already spent time.
        return [
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", str(quality),
            "-profile:v", "high",
            "-g", str(keyint),
        ]
    if effective_encoder == "x264_lossless":
        return [
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "0",
            "-g", str(keyint),
        ]
    return [
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", str(quality),
        "-profile:v", "high",
        "-g", str(keyint),
    ]


def build_ffmpeg_command(
    result: AnalysisResult,
    settings: RenderSettings,
    plan: RenderPlan,
    graph_path: Path,
    partial_output: Path,
    encoder_override: Optional[str] = None,
    use_short_video_paths: bool = False,
    video_only: bool = False,
) -> list[str]:
    effective_encoder = encoder_override or plan.effective_encoder
    command = [
        result.ffmpeg_path,
        "-hide_banner",
        "-y",
        "-loglevel", "warning",
        "-fflags", "+genpts",
        "-filter_complex_threads", str(min(16, max(1, os.cpu_count() or 4))),
    ]
    video_parents = {
        result.video_paths[cue.index].parent.resolve(strict=False)
        for cue in result.cues
    }
    can_use_short_paths = use_short_video_paths and len(video_parents) == 1
    # GPU decode is opt-in (EDIT_HWACCEL=1). Measured on a 60-clip timeline it
    # produced frame-identical output but no wall-clock gain — the filter chain,
    # not the decoder, is what this render waits on — while a timeline with 123
    # inputs would open that many NVDEC sessions. Not worth it by default.
    hwaccel_args = (["-hwaccel", "cuda"]
                    if os.environ.get("EDIT_HWACCEL") == "1"
                    and probe_cuda_decode(result.ffmpeg_path)
                    else [])
    limit_inputs = (len(plan.input_durations) == len(result.cues)
                    and os.environ.get("EDIT_NO_INPUT_LIMIT") != "1")
    for input_number, cue in enumerate(result.cues):
        video_path = result.video_paths[cue.index]
        command.extend(hwaccel_args)
        if limit_inputs:
            command.extend(["-t", _fraction_seconds_text(plan.input_durations[input_number])])
        command.extend(["-i", video_path.name if can_use_short_paths else str(video_path)])
    if not video_only:
        command.extend(["-i", str(result.audio_info.path)])
    command.extend(
        [
            "-filter_complex_script", str(graph_path),
            "-map", "[vout]",
        ]
    )
    if video_only:
        command.append("-an")
    elif plan.audio_copy:
        command.extend(["-map", f"{len(result.cues)}:a:0"])
    else:
        command.extend(["-map", "[aout]"])

    command.extend(_video_encoder_args(effective_encoder, settings.quality, settings.fps))
    command.extend(
        [
            "-pix_fmt", "yuv420p",
            "-fps_mode", "cfr",
            "-r", _fps_text(settings.fps),
        ]
    )
    if video_only:
        pass
    elif plan.audio_codec == "copy":
        command.extend(["-c:a", "copy"])
    elif plan.audio_codec == "alac":
        command.extend(["-c:a", "alac"])
    else:
        command.extend(["-c:a", "aac", "-b:a", "320k"])

    command.extend(
        [
            "-t", _fraction_seconds_text(plan.output_duration),
            "-map_metadata", "-1",
            "-map_chapters", "-1",
            "-sn",
            "-dn",
            "-max_muxing_queue_size", "4096",
            "-movflags", "+faststart",
            "-progress", "pipe:1",
            "-stats_period", "0.25",
            "-nostats",
            str(partial_output),
        ]
    )
    return command


class AnalysisWorker(QThread):
    result_ready = pyqtSignal(object)
    error = pyqtSignal(str)
    cancelled = pyqtSignal()
    log_message = pyqtSignal(str)

    def __init__(self, txt_path: Path, video_folder: Path, audio_path: Path) -> None:
        super().__init__()
        self.txt_path = txt_path
        self.video_folder = video_folder
        self.audio_path = audio_path
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        try:
            result = analyze_inputs(
                self.txt_path,
                self.video_folder,
                self.audio_path,
                self.log_message.emit,
                self._cancel_event,
            )
        except RenderCancelled:
            self.cancelled.emit()
            return
        except Exception as exc:
            self.error.emit(str(exc))
            return
        if self._cancel_event.is_set():
            self.cancelled.emit()
            return
        self.result_ready.emit(result)


class BatchAnalysisWorker(QThread):
    result_ready = pyqtSignal(object)
    progress_changed = pyqtSignal(int)
    error = pyqtSignal(str)
    cancelled = pyqtSignal()
    log_message = pyqtSignal(str)

    def __init__(
        self, timeline_folder: Path, video_root: Path, audio_folder: Path
    ) -> None:
        super().__init__()
        self.timeline_folder = timeline_folder
        self.video_root = video_root
        self.audio_folder = audio_folder
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        try:
            result = analyze_batch_inputs(
                self.timeline_folder,
                self.audio_folder,
                self.video_root,
                self.log_message.emit,
                self._cancel_event,
                self.progress_changed.emit,
            )
        except RenderCancelled:
            self.cancelled.emit()
            return
        except Exception as exc:
            self.error.emit(str(exc))
            return
        if self._cancel_event.is_set():
            self.cancelled.emit()
            return
        self.result_ready.emit(result)


class RenderWorker(QThread):
    progress_changed = pyqtSignal(int)
    log_message = pyqtSignal(str)
    succeeded = pyqtSignal(str)
    error = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, result: AnalysisResult, settings: RenderSettings) -> None:
        super().__init__()
        self.result = result
        self.settings = settings
        self._cancel_event = threading.Event()
        self._process_lock = threading.Lock()
        self._process: Optional[subprocess.Popen[str]] = None
        self.outcome_status: Optional[str] = None
        self.outcome_message = ""

    def request_cancel(self) -> None:
        with self._process_lock:
            self._cancel_event.set()
            process = self._process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    def _run_process(
        self,
        command: list[str],
        target_ms: int,
        working_directory: Optional[Path] = None,
    ) -> tuple[int, list[str]]:
        if self._cancel_event.is_set():
            raise RenderCancelled()
        stderr_lines: list[str] = []
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=str(working_directory) if working_directory is not None else None,
                creationflags=_creationflags(),
            )
        except OSError as exc:
            raise TimelineError(f"Không khởi chạy được FFmpeg: {exc}") from exc

        with self._process_lock:
            self._process = process
        # Đóng khe race nếu người dùng bấm Dừng giữa Popen và lúc gán process.
        if self._cancel_event.is_set() and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

        def drain_stderr() -> None:
            assert process.stderr is not None
            for raw_line in iter(process.stderr.readline, ""):
                line = raw_line.strip()
                if not line:
                    continue
                stderr_lines.append(line)
                if len(stderr_lines) > 300:
                    del stderr_lines[:100]
                lowered = line.lower()
                if "deprecated" not in lowered and "last message repeated" not in lowered:
                    self.log_message.emit(f"FFmpeg: {line}")

        stderr_thread = threading.Thread(
            target=drain_stderr, name="ffmpeg-stderr", daemon=True
        )
        stderr_thread.start()

        last_progress = 0
        assert process.stdout is not None
        try:
            for raw_line in iter(process.stdout.readline, ""):
                if self._cancel_event.is_set():
                    try:
                        process.terminate()
                    except OSError:
                        pass
                line = raw_line.strip()
                if not line or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                if key in {"out_time_us", "out_time_ms"}:
                    try:
                        elapsed_us = max(0, int(value))
                    except ValueError:
                        continue
                    denominator = max(1, target_ms * 1000)
                    percent = min(99, int(elapsed_us * 100 / denominator))
                    if percent >= last_progress:
                        last_progress = percent
                        self.progress_changed.emit(percent)
        finally:
            return_code = process.wait()
            stderr_thread.join(timeout=3)
            with self._process_lock:
                self._process = None

        if self._cancel_event.is_set():
            raise RenderCancelled()
        return return_code, stderr_lines

    @staticmethod
    def _error_detail(lines: list[str]) -> str:
        if not lines:
            return "FFmpeg dừng mà không cung cấp chi tiết."
        useful = lines[-14:]
        return "\n".join(useful)

    def run(self) -> None:
        temp_dir: Optional[Path] = None
        partial_output: Optional[Path] = None
        self.outcome_status = None
        self.outcome_message = ""
        try:
            plan = build_render_plan(self.result, self.settings)
            output_path = self.settings.output_path
            output_path.parent.mkdir(parents=True, exist_ok=True)
            temp_dir = Path(
                tempfile.mkdtemp(prefix=".edit_render_", dir=str(output_path.parent))
            )
            graph_path = temp_dir / "filter_graph.txt"
            graph_path.write_text(plan.graph, encoding="utf-8", newline="\n")
            partial_output = temp_dir / f"{output_path.stem}.part.{uuid.uuid4().hex}.mp4"

            encoder_name = {
                "nvenc": "NVIDIA NVENC (H.264)",
                "x264": "CPU libx264",
                "x264_lossless": "CPU libx264 lossless",
            }[plan.effective_encoder]
            audio_name = {
                "copy": "stream copy (không mã hóa lại)",
                "aac": "AAC 320 kbps",
                "alac": "ALAC lossless",
            }[plan.audio_codec]
            self.log_message.emit(f"Encoder video: {encoder_name}.")
            self.log_message.emit(f"Audio: {audio_name}; chỉ dùng file audio đã chọn.")
            self.log_message.emit(
                f"Render một lần, {self.settings.width}×{self.settings.height}, "
                f"{float(self.settings.fps):.3f} FPS, zoom {self.settings.zoom_percent}%."
            )
            self.log_message.emit(
                f"Chuyển cảnh: mix/cross-dissolve {self.settings.fade_ms / 1000:.2f}s; "
                "ưu tiên phát tiếp clip cũ trong lúc mix; chỉ giữ frame khi media hết."
            )

            command = build_ffmpeg_command(
                self.result,
                self.settings,
                plan,
                graph_path,
                partial_output,
                use_short_video_paths=True,
            )
            video_working_directory = self.result.video_paths[
                self.result.cues[0].index
            ].parent
            return_code, stderr_lines = self._run_process(
                command, plan.target_ms, video_working_directory
            )

            if (
                return_code != 0
                and plan.effective_encoder == "nvenc"
                and self.settings.encoder_mode == "auto"
                and not self._cancel_event.is_set()
            ):
                self.log_message.emit(
                    "NVENC render lỗi; tự động thử lại bằng CPU libx264 để không mất công việc."
                )
                try:
                    partial_output.unlink(missing_ok=True)
                except OSError:
                    pass
                self.progress_changed.emit(0)
                command = build_ffmpeg_command(
                    self.result,
                    self.settings,
                    plan,
                    graph_path,
                    partial_output,
                    encoder_override="x264",
                    use_short_video_paths=True,
                )
                return_code, stderr_lines = self._run_process(
                    command, plan.target_ms, video_working_directory
                )

            if return_code != 0:
                raise TimelineError(
                    "FFmpeg render thất bại:\n" + self._error_detail(stderr_lines)
                )
            if not partial_output.is_file() or partial_output.stat().st_size == 0:
                raise TimelineError("FFmpeg báo thành công nhưng file đầu ra bị rỗng.")

            self.log_message.emit("Đang kiểm tra file đầu ra…")
            verified = probe_media(
                partial_output,
                self.result.ffprobe_path,
                timeout_seconds=20,
                cancel_event=self._cancel_event,
            )
            if not verified.has_video or not verified.has_audio:
                raise TimelineError("File đầu ra thiếu stream video hoặc audio.")
            if (
                verified.display_width != self.settings.width
                or verified.display_height != self.settings.height
            ):
                raise TimelineError(
                    "Độ phân giải đầu ra sai: "
                    f"{verified.display_width}×{verified.display_height}, "
                    f"cần {self.settings.width}×{self.settings.height}."
                )
            if verified.fps <= 0 or abs(
                float(verified.fps) - float(self.settings.fps)
            ) > 0.01:
                raise TimelineError(
                    f"FPS đầu ra sai: {float(verified.fps):.3f}, "
                    f"cần {float(self.settings.fps):.3f}."
                )
            frame_tolerance_ms = max(
                35, _ceil_fraction(Fraction(1000, 1) / self.settings.fps) + 5
            )
            verified_video_ms = verified.video_duration_ms or verified.duration_ms
            verified_audio_ms = verified.audio_duration_ms or verified.duration_ms
            if verified_video_ms + frame_tolerance_ms < plan.target_ms:
                raise TimelineError(
                    "Stream video đầu ra ngắn bất thường: "
                    f"{format_duration(verified_video_ms)} / "
                    f"{format_duration(plan.target_ms)}."
                )
            if (
                verified.video_frame_count > 0
                and verified.video_frame_count != plan.total_frames
            ):
                raise TimelineError(
                    "Số frame đầu ra sai: "
                    f"{verified.video_frame_count} / {plan.total_frames}."
                )
            expected_audio_ms = (
                self.result.audio_info.duration_ms
                if plan.audio_copy
                else plan.target_ms
            )
            if verified_audio_ms + 100 < expected_audio_ms:
                raise TimelineError(
                    "Stream audio đầu ra ngắn bất thường: "
                    f"{format_duration(verified_audio_ms)} / "
                    f"{format_duration(expected_audio_ms)}."
                )

            # Đồng bộ với request_cancel: hoặc hủy thắng trước commit, hoặc
            # replace hoàn tất nguyên tử rồi mới nhận yêu cầu hủy muộn.
            with self._process_lock:
                if self._cancel_event.is_set():
                    raise RenderCancelled()
                os.replace(partial_output, output_path)
            partial_output = None
            self.progress_changed.emit(100)
            self.outcome_status = "succeeded"
            self.outcome_message = str(output_path)
            self.succeeded.emit(str(output_path))
        except RenderCancelled:
            self.outcome_status = "cancelled"
            self.cancelled.emit()
        except Exception as exc:
            if self._cancel_event.is_set():
                self.outcome_status = "cancelled"
                self.cancelled.emit()
            else:
                self.outcome_status = "error"
                self.outcome_message = str(exc)
                self.error.emit(str(exc))
        finally:
            with self._process_lock:
                process = self._process
            if process is not None and process.poll() is None:
                try:
                    process.kill()
                    process.wait(timeout=3)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if partial_output is not None:
                try:
                    partial_output.unlink(missing_ok=True)
                except OSError:
                    pass
            if temp_dir is not None:
                shutil.rmtree(temp_dir, ignore_errors=True)


class BatchRenderWorker(QThread):
    progress_changed = pyqtSignal(int)
    item_progress = pyqtSignal(int, int)
    item_status = pyqtSignal(int, str)
    log_message = pyqtSignal(str)
    succeeded = pyqtSignal(str)
    error = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, jobs: list[BatchRenderJob], output_folder: Path) -> None:
        super().__init__()
        self.jobs = sorted(jobs, key=lambda job: job.index)
        self.output_folder = output_folder
        self._cancel_event = threading.Event()
        self._active_lock = threading.Lock()
        self._active_worker: Optional[RenderWorker] = None

    def request_cancel(self) -> None:
        self._cancel_event.set()
        with self._active_lock:
            active = self._active_worker
        if active is not None:
            active.request_cancel()

    def run(self) -> None:
        if not self.jobs:
            self.error.emit("Hàng đợi render đang trống.")
            return
        total_weight = max(1, sum(max(1, job.target_ms) for job in self.jobs))
        completed_weight = 0

        for position, job in enumerate(self.jobs, start=1):
            if self._cancel_event.is_set():
                self.cancelled.emit()
                return
            prefix = f"Bộ {job.index} ({position}/{len(self.jobs)})"
            self.item_status.emit(job.index, "Đang render 0%")
            self.log_message.emit(f"— {prefix}: bắt đầu —")
            child = RenderWorker(job.result, job.settings)

            def relay_progress(
                value: int,
                *,
                current_job: BatchRenderJob = job,
                base_weight: int = completed_weight,
            ) -> None:
                local = max(0, min(100, value))
                self.item_progress.emit(current_job.index, local)
                weighted = base_weight + max(1, current_job.target_ms) * local / 100
                self.progress_changed.emit(min(99, int(weighted * 100 / total_weight)))

            child.progress_changed.connect(relay_progress)
            child.log_message.connect(
                lambda message, batch_index=job.index: self.log_message.emit(
                    f"[Bộ {batch_index}] {message}"
                )
            )
            with self._active_lock:
                self._active_worker = child
            if self._cancel_event.is_set():
                child.request_cancel()
            child.run()
            with self._active_lock:
                self._active_worker = None

            if child.outcome_status == "cancelled":
                self.item_status.emit(job.index, "Đã hủy")
                self.cancelled.emit()
                return
            if child.outcome_status != "succeeded":
                if self._cancel_event.is_set():
                    self.item_status.emit(job.index, "Đã hủy")
                    self.cancelled.emit()
                    return
                message = child.outcome_message or "Render dừng không rõ nguyên nhân."
                self.item_status.emit(job.index, "Lỗi")
                self.error.emit(f"Bộ {job.index} thất bại:\n{message}")
                return

            completed_weight += max(1, job.target_ms)
            self.item_progress.emit(job.index, 100)
            self.item_status.emit(job.index, "Hoàn tất")
            self.progress_changed.emit(min(100, int(completed_weight * 100 / total_weight)))
            self.log_message.emit(f"— {prefix}: hoàn tất {job.settings.output_path.name} —")
            if self._cancel_event.is_set() and position < len(self.jobs):
                self.cancelled.emit()
                return

        self.progress_changed.emit(100)
        self.succeeded.emit(str(self.output_folder))


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(1220, 880)
        self.setMinimumSize(980, 720)

        self.settings_store = QSettings("DangTokute", "TimelineVideoEditor")
        self.analysis_result: Optional[BatchAnalysisResult] = None
        self.analysis_worker: Optional[BatchAnalysisWorker] = None
        self.render_worker: Optional[BatchRenderWorker] = None
        self.last_output_path: Optional[Path] = None
        self.auto_fps_fraction = Fraction(30, 1)
        self.batch_row_by_index: dict[int, int] = {}

        self._build_ui()
        self._apply_style()
        self._connect_signals()
        self._restore_settings()
        self._refresh_buttons()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        header = QFrame()
        header.setObjectName("header")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(20, 14, 20, 14)
        title = QLabel("GHÉP VIDEO/ẢNH THEO TIMELINE")
        title.setObjectName("title")
        subtitle = QLabel(
            "Batch 1.txt + 1.mp3 + media\\1 · tuần tự theo số · zoom tâm 106% · "
            "mix/crossfade trực tiếp, không qua màn hình đen"
        )
        subtitle.setObjectName("subtitle")
        header_layout.addWidget(title)
        header_layout.addWidget(subtitle)
        root.addWidget(header)

        input_group = QGroupBox("1. Dữ liệu đầu vào")
        input_grid = QGridLayout(input_group)
        input_grid.setColumnStretch(1, 1)
        input_grid.setHorizontalSpacing(10)
        input_grid.setVerticalSpacing(9)

        self.txt_edit = QLineEdit()
        self.txt_edit.setPlaceholderText("Folder chứa 1.txt, 2.txt, 3.txt, …")
        self.txt_button = QPushButton("Chọn folder…")
        input_grid.addWidget(QLabel("Folder timeline:"), 0, 0)
        input_grid.addWidget(self.txt_edit, 0, 1)
        input_grid.addWidget(self.txt_button, 0, 2)

        self.video_folder_edit = QLineEdit()
        self.video_folder_edit.setPlaceholderText(
            "Folder gốc: mỗi folder 1, 2, 3, … chứa video hoặc ảnh đánh số"
        )
        self.video_folder_button = QPushButton("Chọn folder…")
        input_grid.addWidget(QLabel("Folder video/ảnh gốc:"), 1, 0)
        input_grid.addWidget(self.video_folder_edit, 1, 1)
        input_grid.addWidget(self.video_folder_button, 1, 2)

        self.audio_edit = QLineEdit()
        self.audio_edit.setPlaceholderText("Folder chứa 1.mp3, 2.mp3, 3.mp3, …")
        self.audio_button = QPushButton("Chọn folder…")
        input_grid.addWidget(QLabel("Folder audio:"), 2, 0)
        input_grid.addWidget(self.audio_edit, 2, 1)
        input_grid.addWidget(self.audio_button, 2, 2)

        self.output_edit = QLineEdit()
        self.output_edit.setPlaceholderText("Folder nhận 1.mp4, 2.mp4, 3.mp4, …")
        self.output_button = QPushButton("Chọn folder…")
        input_grid.addWidget(QLabel("Folder đầu ra:"), 3, 0)
        input_grid.addWidget(self.output_edit, 3, 1)
        input_grid.addWidget(self.output_button, 3, 2)

        note = QLabel(
            "Ghép theo số: timeline\\1.txt + audio\\1.mp3 + media\\1\\ → output\\1.mp4, "
            "sau đó mới đến bộ 2. Trong mỗi TXT, cột cuối bị bỏ qua; timestamp là vị trí "
            "trên đầu ra. Media trong mỗi folder có thể là video hoặc ảnh; clip cũ tiếp "
            "tục phát qua khoảng hở và lúc mix, chỉ giữ frame nếu media đã hết."
        )
        note.setObjectName("note")
        note.setWordWrap(True)
        input_grid.addWidget(note, 4, 0, 1, 3)
        root.addWidget(input_group)

        options_group = QGroupBox("2. Chất lượng và hiệu năng")
        options_grid = QGridLayout(options_group)
        options_grid.setHorizontalSpacing(12)
        options_grid.setVerticalSpacing(8)

        self.auto_format_check = QCheckBox("Theo độ phân giải/FPS media đầu tiên")
        self.auto_format_check.setChecked(True)
        options_grid.addWidget(self.auto_format_check, 0, 0, 1, 2)

        self.width_spin = QSpinBox()
        self.width_spin.setRange(160, 7680)
        self.width_spin.setSingleStep(2)
        self.width_spin.setValue(1920)
        self.width_spin.setSuffix(" px")
        self.height_spin = QSpinBox()
        self.height_spin.setRange(144, 4320)
        self.height_spin.setSingleStep(2)
        self.height_spin.setValue(1080)
        self.height_spin.setSuffix(" px")
        self.fps_spin = QDoubleSpinBox()
        self.fps_spin.setRange(1.0, 240.0)
        self.fps_spin.setDecimals(3)
        self.fps_spin.setValue(30.0)
        self.fps_spin.setSuffix(" FPS")
        options_grid.addWidget(QLabel("Rộng:"), 1, 0)
        options_grid.addWidget(self.width_spin, 1, 1)
        options_grid.addWidget(QLabel("Cao:"), 1, 2)
        options_grid.addWidget(self.height_spin, 1, 3)
        options_grid.addWidget(QLabel("FPS:"), 1, 4)
        options_grid.addWidget(self.fps_spin, 1, 5)

        self.zoom_spin = QDoubleSpinBox()
        self.zoom_spin.setRange(100.0, 150.0)
        self.zoom_spin.setDecimals(1)
        self.zoom_spin.setSingleStep(0.5)
        self.zoom_spin.setValue(106.0)
        self.zoom_spin.setSuffix(" %")
        self.zoom_spin.setToolTip("Scale cover rồi crop chính giữa; mặc định đúng 106%.")

        self.fade_spin = QDoubleSpinBox()
        self.fade_spin.setRange(0.03, 3.0)
        self.fade_spin.setDecimals(2)
        self.fade_spin.setSingleStep(0.05)
        self.fade_spin.setValue(0.35)
        self.fade_spin.setSuffix(" giây")
        self.fade_spin.setToolTip(
            "Cross-dissolve trực tiếp: cảnh trước hòa vào cảnh mới, không chuyển qua đen. "
            "Transition bắt đầu đúng tại timestamp của cảnh mới."
        )
        options_grid.addWidget(QLabel("Zoom tâm:"), 2, 0)
        options_grid.addWidget(self.zoom_spin, 2, 1)
        options_grid.addWidget(QLabel("Mix cảnh:"), 2, 2)
        options_grid.addWidget(self.fade_spin, 2, 3)

        self.encoder_combo = QComboBox()
        self.encoder_combo.addItem("Tự động — ưu tiên NVIDIA NVENC", "auto")
        self.encoder_combo.addItem("NVIDIA NVENC — nhanh", "nvenc")
        self.encoder_combo.addItem("CPU libx264 — tương thích", "x264")
        self.encoder_combo.setToolTip(
            "NVENC dùng GPU RTX để tăng tốc. CPU libx264 là phương án dự phòng."
        )
        options_grid.addWidget(QLabel("Encoder:"), 2, 4)
        options_grid.addWidget(self.encoder_combo, 2, 5)

        self.quality_spin = QSpinBox()
        self.quality_spin.setRange(1, 30)
        self.quality_spin.setValue(16)
        self.quality_spin.setToolTip(
            "CQ/CRF: số càng thấp càng đẹp và file càng lớn. 16 là chất lượng thị giác rất cao."
        )
        self.lossless_check = QCheckBox("Video H.264 lossless 8-bit (file rất lớn, dùng CPU)")
        options_grid.addWidget(QLabel("CQ / CRF:"), 3, 0)
        options_grid.addWidget(self.quality_spin, 3, 1)
        options_grid.addWidget(self.lossless_check, 3, 2, 1, 2)

        self.audio_mode_combo = QComboBox()
        self.audio_mode_combo.addItem("Tự động — copy, nếu cần dùng ALAC lossless", "auto")
        self.audio_mode_combo.addItem("AAC 320 kbps — tương thích cao", "aac")
        self.audio_mode_combo.addItem("ALAC lossless — file lớn", "alac")
        self.audio_mode_combo.setToolTip(
            "Tự động giữ nguyên bitstream AAC/MP3/AC3/EAC3/ALAC; "
            "nếu cần pad/chuyển codec thì dùng ALAC để không mất thêm chất lượng."
        )
        options_grid.addWidget(QLabel("Chất lượng audio:"), 3, 4)
        options_grid.addWidget(self.audio_mode_combo, 3, 5)
        options_grid.setColumnStretch(5, 1)
        root.addWidget(options_group)

        controls = QHBoxLayout()
        self.analyze_button = QPushButton("PHÂN TÍCH / KIỂM TRA")
        self.analyze_button.setObjectName("analyzeButton")
        self.render_button = QPushButton("BẮT ĐẦU GHÉP")
        self.render_button.setObjectName("renderButton")
        self.cancel_button = QPushButton("DỪNG")
        self.cancel_button.setObjectName("cancelButton")
        self.open_output_button = QPushButton("MỞ FOLDER ĐẦU RA")
        controls.addWidget(self.analyze_button)
        controls.addWidget(self.render_button)
        controls.addWidget(self.cancel_button)
        controls.addWidget(self.open_output_button)
        controls.addStretch(1)
        root.addLayout(controls)

        self.summary_label = QLabel("Chưa phân tích dữ liệu.")
        self.summary_label.setObjectName("summary")
        self.summary_label.setWordWrap(True)
        root.addWidget(self.summary_label)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["Bộ", "Timeline", "Audio", "Folder media", "Số cảnh", "Thời lượng", "Trạng thái"]
        )
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        splitter.addWidget(self.table)

        self.log_edit = QTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setPlaceholderText("Nhật ký phân tích và render…")
        self.log_edit.document().setMaximumBlockCount(1000)
        splitter.addWidget(self.log_edit)
        splitter.setSizes([310, 150])
        root.addWidget(splitter, 1)

        status_row = QHBoxLayout()
        self.status_label = QLabel("Sẵn sàng.")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        status_row.addWidget(self.status_label)
        status_row.addWidget(self.progress_bar, 1)
        root.addLayout(status_row)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget { background: #f4f7fb; color: #243047; font-family: "Segoe UI"; font-size: 10pt; }
            #header { background: #172554; border-radius: 12px; }
            #title { color: white; font-size: 20pt; font-weight: 700; background: transparent; }
            #subtitle { color: #c7d2fe; font-size: 10pt; background: transparent; }
            QGroupBox { background: white; border: 1px solid #dbe3ef; border-radius: 10px; margin-top: 10px; padding: 12px 10px 8px 10px; font-weight: 600; }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; color: #1d4ed8; }
            QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTextEdit, QTableWidget { background: white; border: 1px solid #cbd5e1; border-radius: 6px; padding: 5px; selection-background-color: #bfdbfe; }
            QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 1px solid #2563eb; }
            QPushButton { background: #e2e8f0; border: none; border-radius: 7px; padding: 8px 13px; font-weight: 600; }
            QPushButton:hover { background: #cbd5e1; }
            QPushButton:disabled { color: #94a3b8; background: #edf2f7; }
            #analyzeButton { background: #2563eb; color: white; }
            #analyzeButton:hover { background: #1d4ed8; }
            #renderButton { background: #059669; color: white; }
            #renderButton:hover { background: #047857; }
            #cancelButton { background: #dc2626; color: white; }
            #cancelButton:hover { background: #b91c1c; }
            #note { color: #64748b; font-style: italic; background: transparent; }
            #summary { background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 7px; padding: 8px; color: #1e3a8a; }
            QHeaderView::section { background: #e8eef8; color: #334155; padding: 6px; border: none; border-right: 1px solid #d5deeb; font-weight: 600; }
            QProgressBar { border: 1px solid #cbd5e1; border-radius: 7px; text-align: center; background: white; min-height: 18px; }
            QProgressBar::chunk { background: #10b981; border-radius: 6px; }
            """
        )

    def _connect_signals(self) -> None:
        self.txt_button.clicked.connect(self._pick_txt)
        self.video_folder_button.clicked.connect(self._pick_video_folder)
        self.audio_button.clicked.connect(self._pick_audio)
        self.output_button.clicked.connect(self._pick_output)
        self.analyze_button.clicked.connect(self._start_analysis)
        self.render_button.clicked.connect(self._start_render)
        self.cancel_button.clicked.connect(self._cancel_current_work)
        self.open_output_button.clicked.connect(self._open_output)
        self.auto_format_check.toggled.connect(self._toggle_auto_format)
        self.lossless_check.toggled.connect(self._toggle_lossless)
        for edit in (self.txt_edit, self.video_folder_edit, self.audio_edit):
            edit.textChanged.connect(self._invalidate_analysis)

    def _restore_settings(self) -> None:
        self.txt_edit.setText(str(self.settings_store.value("batch_timeline_folder", "")))
        self.video_folder_edit.setText(str(self.settings_store.value("batch_video_root", "")))
        self.audio_edit.setText(str(self.settings_store.value("batch_audio_folder", "")))
        self.output_edit.setText(str(self.settings_store.value("batch_output_folder", "")))
        self.zoom_spin.setValue(float(self.settings_store.value("zoom", 106.0)))
        self.fade_spin.setValue(float(self.settings_store.value("fade", 0.35)))
        self.quality_spin.setValue(int(self.settings_store.value("quality", 16)))
        lossless_value = str(self.settings_store.value("lossless", "false")).lower()
        self.lossless_check.setChecked(lossless_value in {"true", "1"})
        auto_format_value = str(self.settings_store.value("auto_format", "true")).lower()
        self.auto_format_check.setChecked(auto_format_value not in {"false", "0"})
        self.width_spin.setValue(int(self.settings_store.value("width", 1920)))
        self.height_spin.setValue(int(self.settings_store.value("height", 1080)))
        self.fps_spin.setValue(float(self.settings_store.value("fps", 30.0)))
        self._set_combo_by_data(
            self.encoder_combo, str(self.settings_store.value("encoder", "auto"))
        )
        self._set_combo_by_data(
            self.audio_mode_combo, str(self.settings_store.value("audio_mode", "auto"))
        )
        self._toggle_auto_format(self.auto_format_check.isChecked())

    @staticmethod
    def _set_combo_by_data(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _save_settings(self) -> None:
        self.settings_store.setValue("batch_timeline_folder", self.txt_edit.text().strip())
        self.settings_store.setValue("batch_video_root", self.video_folder_edit.text().strip())
        self.settings_store.setValue("batch_audio_folder", self.audio_edit.text().strip())
        self.settings_store.setValue("batch_output_folder", self.output_edit.text().strip())
        self.settings_store.setValue("zoom", self.zoom_spin.value())
        self.settings_store.setValue("fade", self.fade_spin.value())
        self.settings_store.setValue("quality", self.quality_spin.value())
        self.settings_store.setValue("lossless", self.lossless_check.isChecked())
        self.settings_store.setValue("auto_format", self.auto_format_check.isChecked())
        self.settings_store.setValue("width", self.width_spin.value())
        self.settings_store.setValue("height", self.height_spin.value())
        self.settings_store.setValue("fps", self.fps_spin.value())
        self.settings_store.setValue("encoder", self.encoder_combo.currentData())
        self.settings_store.setValue("audio_mode", self.audio_mode_combo.currentData())
        self.settings_store.sync()

    def _pick_txt(self) -> None:
        start = self.txt_edit.text().strip() or str(SCRIPT_DIR)
        path = QFileDialog.getExistingDirectory(
            self, "Chọn folder chứa 1.txt, 2.txt, …", start
        )
        if path:
            self.txt_edit.setText(path)
            if not self.output_edit.text().strip():
                source = Path(path)
                self.output_edit.setText(str(source.parent / "OUTPUT_EDIT"))

    def _pick_video_folder(self) -> None:
        start = self.video_folder_edit.text().strip() or str(SCRIPT_DIR)
        path = QFileDialog.getExistingDirectory(
            self, "Chọn folder gốc chứa video/ảnh của các bộ 1, 2, …", start
        )
        if path:
            self.video_folder_edit.setText(path)

    def _pick_audio(self) -> None:
        start = self.audio_edit.text().strip() or str(SCRIPT_DIR)
        path = QFileDialog.getExistingDirectory(
            self, "Chọn folder chứa 1.mp3, 2.mp3, …", start
        )
        if path:
            self.audio_edit.setText(path)

    def _pick_output(self) -> None:
        start = self.output_edit.text().strip() or str(SCRIPT_DIR)
        path = QFileDialog.getExistingDirectory(
            self, "Chọn folder nhận 1.mp4, 2.mp4, …", start
        )
        if path:
            self.output_edit.setText(path)

    def _invalidate_analysis(self, _value: str = "") -> None:
        if self._is_busy():
            return
        self.analysis_result = None
        self.table.setRowCount(0)
        self.summary_label.setText("Dữ liệu đầu vào đã thay đổi — cần phân tích lại.")
        self._refresh_buttons()

    def _toggle_auto_format(self, checked: bool) -> None:
        self.width_spin.setEnabled(not checked)
        self.height_spin.setEnabled(not checked)
        self.fps_spin.setEnabled(not checked)
        if checked and self.analysis_result is not None:
            self._apply_first_video_format(self.analysis_result)

    def _toggle_lossless(self, checked: bool) -> None:
        self.encoder_combo.setEnabled(not checked and not self._is_busy())
        self.quality_spin.setEnabled(not checked and not self._is_busy())

    def _append_log(self, message: str) -> None:
        self.log_edit.append(message.replace("\n", "<br>"))
        bar = self.log_edit.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _is_busy(self) -> bool:
        return bool(
            (self.analysis_worker and self.analysis_worker.isRunning())
            or (self.render_worker and self.render_worker.isRunning())
        )

    def _refresh_buttons(self) -> None:
        analyzing = bool(self.analysis_worker and self.analysis_worker.isRunning())
        rendering = bool(self.render_worker and self.render_worker.isRunning())
        busy = analyzing or rendering
        self.analyze_button.setEnabled(not busy)
        self.render_button.setEnabled(self.analysis_result is not None and not busy)
        self.cancel_button.setEnabled(analyzing or rendering)
        self.open_output_button.setEnabled(
            self.last_output_path is not None and self.last_output_path.is_dir()
        )
        for widget in (
            self.txt_edit,
            self.video_folder_edit,
            self.audio_edit,
            self.output_edit,
            self.txt_button,
            self.video_folder_button,
            self.audio_button,
            self.output_button,
            self.auto_format_check,
            self.zoom_spin,
            self.fade_spin,
            self.lossless_check,
            self.audio_mode_combo,
        ):
            widget.setEnabled(not busy)
        self.width_spin.setEnabled(not busy and not self.auto_format_check.isChecked())
        self.height_spin.setEnabled(not busy and not self.auto_format_check.isChecked())
        self.fps_spin.setEnabled(not busy and not self.auto_format_check.isChecked())
        self.encoder_combo.setEnabled(not busy and not self.lossless_check.isChecked())
        self.quality_spin.setEnabled(not busy and not self.lossless_check.isChecked())

    def _start_analysis(self) -> None:
        txt_text = self.txt_edit.text().strip()
        folder_text = self.video_folder_edit.text().strip()
        audio_text = self.audio_edit.text().strip()
        if not txt_text or not folder_text or not audio_text:
            QMessageBox.warning(
                self,
                "Thiếu dữ liệu",
                "Hãy chọn đủ folder timeline, folder video/ảnh gốc và folder audio.",
            )
            return

        self.analysis_result = None
        self.table.setRowCount(0)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label.setText("Đang phân tích…")
        self._append_log("— Bắt đầu kiểm tra toàn bộ batch —")
        self.analysis_worker = BatchAnalysisWorker(
            Path(txt_text), Path(folder_text), Path(audio_text)
        )
        self.analysis_worker.progress_changed.connect(self.progress_bar.setValue)
        self.analysis_worker.log_message.connect(self._append_log)
        self.analysis_worker.result_ready.connect(self._analysis_succeeded)
        self.analysis_worker.error.connect(self._analysis_failed)
        self.analysis_worker.cancelled.connect(self._analysis_cancelled)
        self.analysis_worker.finished.connect(self._analysis_finished)
        self.analysis_worker.start()
        self._refresh_buttons()

    def _analysis_succeeded(self, result: BatchAnalysisResult) -> None:
        self.analysis_result = result
        self._apply_first_video_format(result)
        self._populate_table(result)
        first_analysis = result.items[0].analysis
        first_batch_index = result.items[0].source.index
        first_info = first_analysis.video_info[first_analysis.cues[0].index]
        nvenc_text = "có" if first_analysis.nvenc_available else "không"
        self.summary_label.setText(
            f"Hợp lệ: {len(result.items)} bộ · {result.total_cues} cảnh · tổng thời lượng "
            f"dự kiến {format_duration(result.total_duration_ms)} · media đầu bộ "
            f"{first_batch_index}: "
            f"{first_info.display_width}×{first_info.display_height} @ "
            f"{float(first_info.fps):.3f} FPS · NVENC: {nvenc_text}."
        )
        all_warning_count = len(result.warnings) + sum(
            len(item.analysis.warnings) for item in result.items
        )
        if all_warning_count:
            self._append_log("Cảnh báo:")
            for warning in result.warnings:
                self._append_log(f"• {warning}")
            for item in result.items:
                for warning in item.analysis.warnings:
                    self._append_log(f"• [Bộ {item.source.index}] {warning}")
        else:
            self._append_log("Không phát hiện cảnh báo.")
        self._append_log("Đã kiểm tra toàn bộ batch; có thể bắt đầu ghép tuần tự.")
        self.status_label.setText(f"{len(result.items)} bộ dữ liệu hợp lệ.")

    def _analysis_failed(self, message: str) -> None:
        self.analysis_result = None
        self.summary_label.setText("Phân tích thất bại. Xem chi tiết trong nhật ký.")
        self._append_log("LỖI PHÂN TÍCH:<br>" + message)
        self.status_label.setText("Dữ liệu chưa hợp lệ.")
        QMessageBox.critical(self, "Không thể phân tích", message)

    def _analysis_cancelled(self) -> None:
        self.analysis_result = None
        self.summary_label.setText("Đã hủy phân tích.")
        self.status_label.setText("Đã hủy.")
        self._append_log("Đã hủy phân tích media.")

    def _analysis_finished(self) -> None:
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100 if self.analysis_result is not None else 0)
        worker = self.analysis_worker
        self.analysis_worker = None
        if worker is not None:
            worker.deleteLater()
        self._refresh_buttons()

    def _apply_first_video_format(self, result: BatchAnalysisResult) -> None:
        analysis = result.items[0].analysis
        first = analysis.video_info[analysis.cues[0].index]
        width = first.display_width + (first.display_width % 2)
        height = first.display_height + (first.display_height % 2)
        fps = first.fps if first.fps > 0 else Fraction(30, 1)
        self.auto_fps_fraction = fps
        if self.auto_format_check.isChecked():
            self.width_spin.setValue(width)
            self.height_spin.setValue(height)
            self.fps_spin.setValue(float(fps))

    def _populate_table(self, result: BatchAnalysisResult) -> None:
        self.batch_row_by_index.clear()
        self.table.setRowCount(len(result.items))
        for row, batch_item in enumerate(result.items):
            source = batch_item.source
            analysis = batch_item.analysis
            self.batch_row_by_index[source.index] = row
            warning_count = len(analysis.warnings)
            status, warning_tooltip = self._format_warning_status(analysis.warnings)
            values = [
                str(source.index),
                source.timeline_path.name,
                source.audio_path.name,
                source.video_folder.name,
                str(len(analysis.cues)),
                format_duration(max(analysis.last_end_ms, analysis.audio_info.duration_ms)),
                status,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column in {0, 4, 5}:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if column == 6:
                    item.setForeground(QColor("#b45309" if warning_count else "#047857"))
                    if warning_tooltip:
                        item.setToolTip(warning_tooltip)
                self.table.setItem(row, column, item)
        self.table.resizeRowsToContents()

    @staticmethod
    def _format_warning_status(warnings: list[str]) -> tuple[str, str]:
        if not warnings:
            return "Sẵn sàng", ""

        first_warning = " ".join(warnings[0].split())
        if len(first_warning) > 150:
            first_warning = first_warning[:147].rstrip() + "…"
        extra_count = len(warnings) - 1
        suffix = f" (+{extra_count} nữa)" if extra_count else ""
        status = f"Sẵn sàng · Cảnh báo: {first_warning}{suffix}"
        tooltip = "\n".join(f"• {warning}" for warning in warnings)
        return status, tooltip

    def _set_batch_status(self, index: int, status: str) -> None:
        row = self.batch_row_by_index.get(index)
        if row is None:
            return
        item = self.table.item(row, 6)
        if item is None:
            item = QTableWidgetItem()
            self.table.setItem(row, 6, item)
        item.setText(status)
        color = "#047857" if status == "Hoàn tất" else "#b45309"
        if status == "Lỗi":
            color = "#b91c1c"
        item.setForeground(QColor(color))

    def _set_batch_progress(self, index: int, percent: int) -> None:
        if percent < 100:
            self._set_batch_status(index, f"Đang render {percent}%")

    @staticmethod
    def _path_is_within(path: Path, parent: Path) -> bool:
        try:
            path.relative_to(parent)
            return True
        except ValueError:
            return False

    def _collect_batch_render_jobs(self) -> tuple[list[BatchRenderJob], Path]:
        if self.analysis_result is None:
            raise TimelineError("Chưa phân tích dữ liệu batch.")
        output_text = self.output_edit.text().strip()
        if not output_text:
            raise TimelineError("Chưa chọn folder đầu ra.")
        output_folder = Path(output_text).expanduser().resolve(strict=False)
        if output_folder.exists() and not output_folder.is_dir():
            raise TimelineError(f"Đường dẫn đầu ra không phải folder: {output_folder}")
        self.output_edit.setText(str(output_folder))

        input_roots = [
            Path(self.txt_edit.text().strip()).expanduser().resolve(strict=False),
            Path(self.audio_edit.text().strip()).expanduser().resolve(strict=False),
            Path(self.video_folder_edit.text().strip()).expanduser().resolve(strict=False),
        ]
        if any(self._path_is_within(output_folder, root) for root in input_roots):
            raise TimelineError(
                "Folder đầu ra phải nằm ngoài ba folder đầu vào để không trộn file nguồn "
                "với file đã xuất."
            )

        custom_width = self.width_spin.value()
        custom_height = self.height_spin.value()
        if custom_width % 2 or custom_height % 2:
            raise TimelineError("Độ phân giải phải có chiều rộng và chiều cao là số chẵn.")
        custom_fps = Fraction(str(self.fps_spin.value())).limit_denominator(1001)

        jobs: list[BatchRenderJob] = []
        output_paths: set[Path] = set()
        input_files = {
            path.resolve(strict=False)
            for item in self.analysis_result.items
            for path in (
                item.source.timeline_path,
                item.source.audio_path,
                *item.analysis.video_paths.values(),
            )
        }
        for item in self.analysis_result.items:
            analysis = item.analysis
            first = analysis.video_info[analysis.cues[0].index]
            if self.auto_format_check.isChecked():
                width = first.display_width + (first.display_width % 2)
                height = first.display_height + (first.display_height % 2)
                fps = first.fps if first.fps > 0 else Fraction(30, 1)
            else:
                width = custom_width
                height = custom_height
                fps = custom_fps

            output_path = (output_folder / f"{item.source.index}.mp4").resolve(
                strict=False
            )
            if output_path in output_paths or output_path in input_files:
                raise TimelineError(
                    f"Đầu ra bộ {item.source.index} bị trùng file nguồn: {output_path}"
                )
            output_paths.add(output_path)
            settings = RenderSettings(
                output_path=output_path,
                width=width,
                height=height,
                fps=fps,
                zoom_percent=Decimal(str(self.zoom_spin.value())),
                fade_ms=int(round(self.fade_spin.value() * 1000)),
                encoder_mode=str(self.encoder_combo.currentData()),
                quality=self.quality_spin.value(),
                lossless_video=self.lossless_check.isChecked(),
                audio_mode=str(self.audio_mode_combo.currentData()),
            )
            try:
                plan = build_render_plan(analysis, settings)
            except Exception as exc:
                raise TimelineError(f"Cấu hình bộ {item.source.index}: {exc}") from exc
            jobs.append(
                BatchRenderJob(item.source.index, analysis, settings, plan.target_ms)
            )

        return jobs, output_folder

    def _start_render(self) -> None:
        if self.analysis_result is None:
            QMessageBox.warning(self, "Chưa phân tích", "Hãy phân tích dữ liệu trước.")
            return
        try:
            jobs, output_folder = self._collect_batch_render_jobs()
        except Exception as exc:
            QMessageBox.critical(self, "Cấu hình chưa hợp lệ", str(exc))
            return

        existing_outputs = [job.settings.output_path for job in jobs if job.settings.output_path.exists()]
        if existing_outputs:
            preview = "\n".join(path.name for path in existing_outputs[:12])
            if len(existing_outputs) > 12:
                preview += f"\n… và {len(existing_outputs) - 12} file khác"
            answer = QMessageBox.question(
                self,
                "Ghi đè các file?",
                f"Có {len(existing_outputs)} file sẽ được ghi đè:\n{preview}\n\n"
                "Mỗi file cũ chỉ được thay sau khi bản mới render và kiểm tra thành công. Tiếp tục?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        self._save_settings()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label.setText(f"Đang render tuần tự {len(jobs)} bộ…")
        self._append_log(
            f"— Bắt đầu batch {len(jobs)} bộ theo thứ tự: "
            + ", ".join(str(job.index) for job in jobs)
            + " —"
        )
        for job in jobs:
            self._set_batch_status(job.index, "Đang chờ")
        self.last_output_path = None
        self.render_worker = BatchRenderWorker(jobs, output_folder)
        self.render_worker.progress_changed.connect(self.progress_bar.setValue)
        self.render_worker.item_progress.connect(self._set_batch_progress)
        self.render_worker.item_status.connect(self._set_batch_status)
        self.render_worker.log_message.connect(self._append_log)
        self.render_worker.succeeded.connect(self._render_succeeded)
        self.render_worker.error.connect(self._render_failed)
        self.render_worker.cancelled.connect(self._render_cancelled)
        self.render_worker.finished.connect(self._render_finished)
        self.render_worker.start()
        self._refresh_buttons()

    def _cancel_current_work(self) -> None:
        if self.analysis_worker and self.analysis_worker.isRunning():
            self.status_label.setText("Đang dừng phân tích…")
            self.cancel_button.setEnabled(False)
            self._append_log("Đã yêu cầu dừng các tiến trình FFprobe…")
            self.analysis_worker.request_cancel()
            return
        if self.render_worker and self.render_worker.isRunning():
            self.status_label.setText("Đang dừng FFmpeg…")
            self.cancel_button.setEnabled(False)
            self._append_log("Đã yêu cầu dừng; đang đóng tiến trình FFmpeg an toàn…")
            self.render_worker.request_cancel()

    def _render_succeeded(self, path: str) -> None:
        self.last_output_path = Path(path)
        self.status_label.setText("Hoàn tất.")
        count = len(self.analysis_result.items) if self.analysis_result is not None else 0
        self._append_log(f"HOÀN TẤT {count} BỘ: {path}")
        QMessageBox.information(
            self,
            "Ghép batch hoàn tất",
            f"Đã render và kiểm tra {count} file trong folder:\n{path}",
        )

    def _render_failed(self, message: str) -> None:
        output_folder = Path(self.output_edit.text().strip()).expanduser()
        if output_folder.is_dir():
            self.last_output_path = output_folder
        self.status_label.setText("Render lỗi.")
        self._append_log("LỖI RENDER:<br>" + message)
        QMessageBox.critical(self, "Render thất bại", message)

    def _render_cancelled(self) -> None:
        output_folder = Path(self.output_edit.text().strip()).expanduser()
        if output_folder.is_dir():
            self.last_output_path = output_folder
        self.status_label.setText("Đã hủy.")
        self._append_log(
            "Đã hủy batch; các bộ đã hoàn tất được giữ lại, file cũ của bộ đang chạy "
            "(nếu có) vẫn nguyên vẹn."
        )

    def _render_finished(self) -> None:
        worker = self.render_worker
        self.render_worker = None
        if worker is not None:
            worker.deleteLater()
        self._refresh_buttons()

    def _open_output(self) -> None:
        if self.last_output_path and self.last_output_path.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.last_output_path)))

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self.analysis_worker and self.analysis_worker.isRunning():
            answer = QMessageBox.question(
                self,
                "Đang phân tích",
                "Dừng phân tích và đóng ứng dụng?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.analysis_worker.request_cancel()
            if not self.analysis_worker.wait(8000):
                QMessageBox.warning(
                    self,
                    "Đang dừng",
                    "FFprobe vẫn đang đóng. Hãy chờ vài giây rồi đóng lại.",
                )
                event.ignore()
                return
        if self.render_worker and self.render_worker.isRunning():
            answer = QMessageBox.question(
                self,
                "Đang render",
                "Dừng render và đóng ứng dụng?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.render_worker.request_cancel()
            if not self.render_worker.wait(8000):
                QMessageBox.warning(
                    self,
                    "Đang dừng",
                    "FFmpeg vẫn đang đóng. Hãy chờ vài giây rồi đóng lại để tránh tiến trình mồ côi.",
                )
                event.ignore()
                return
        self._save_settings()
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_TITLE)
    app.setOrganizationName("DangTokute")
    app.setStyle("Fusion")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
