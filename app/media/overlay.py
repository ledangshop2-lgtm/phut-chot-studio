"""Chèn logo/video đè lên bản render của node Ghép video.

Một lớp đè "cháy" vào hình thì không có đường nào tránh được việc mã hoá lại
luồng video — copy stream là copy nguyên khung hình cũ. Vì vậy tất cả những gì
làm được cho tốc độ đều nằm ở chỗ khác, và module này làm đủ cả:

* **không có logo thì không có lượt chạy nào** — người không dùng trả giá 0;
* **luồng tiếng được copy nguyên** (``-c:a copy``), không đụng lại AAC;
* **logo ảnh được nướng sẵn MỘT lần** thành PNG đúng cỡ, đã xoá phông, đã pha
  độ mờ — lượt chính chỉ còn việc dán, không phải scale/khoá màu từng khung;
* **xoá phông xanh chỉ chạy trên lớp đè** (vài trăm px) chứ không phải trên
  khung 4K bên dưới;
* **ưu tiên encoder phần cứng** (NVENC) khi máy có, y như bản render gốc.

Phần đắt còn lại — chính lượt mã hoá — được bên gọi né bằng cách giữ bản render
gốc: đổi vị trí logo rồi chạy lại thì không phải dựng lại video từ đầu.
"""
from __future__ import annotations

import functools
import pathlib
import re
import subprocess
from dataclasses import dataclass, replace

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}

# Nhãn vị trí hiển thị trong bảng tham số -> biểu thức x/y của bộ lọc overlay.
# ``W``/``H`` là khung nền, ``w``/``h`` là lớp đè; để FFmpeg tự tính nghĩa là
# không cần biết trước lớp đè cao bao nhiêu sau khi scale.
POSITIONS = {
    "Trên trái": ("{m}", "{m}"),
    "Trên giữa": ("(W-w)/2", "{m}"),
    "Trên phải": ("W-w-{m}", "{m}"),
    "Giữa": ("(W-w)/2", "(H-h)/2"),
    "Dưới trái": ("{m}", "H-h-{m}"),
    "Dưới giữa": ("(W-w)/2", "H-h-{m}"),
    "Dưới phải": ("W-w-{m}", "H-h-{m}"),
    "Tuỳ chỉnh (%)": (None, None),
}
DEFAULT_POSITION = "Dưới phải"
CUSTOM_POSITION = "Tuỳ chỉnh (%)"

# Tên màu FFmpeg hiểu sẵn; ngoài ra chấp nhận mã hex kiểu #00FF00.
HEX_COLOR = re.compile(r"^#?([0-9a-fA-F]{6})$")


class OverlayError(RuntimeError):
    """Cấu hình lớp đè sai — hỏng trước khi tốn một giây mã hoá nào."""


@dataclass(frozen=True)
class OverlaySpec:
    """Toàn bộ lựa chọn của người dùng cho một lớp đè."""

    path: pathlib.Path
    width_percent: float = 12.0
    position: str = DEFAULT_POSITION
    x_percent: float = 0.0
    y_percent: float = 0.0
    margin_percent: float = 3.0
    opacity: float = 1.0
    chroma: bool = False
    chroma_color: str = "green"
    similarity: float = 0.30
    blend: float = 0.10
    loop: bool = True
    start_seconds: float = 0.0
    end_seconds: float = 0.0        # 0 = hiện tới hết video

    # -- đọc từ tham số node ------------------------------------------------
    @classmethod
    def from_params(cls, params: dict) -> "OverlaySpec | None":
        """Đọc tham số node; trả ``None`` khi người dùng không chèn gì cả."""
        raw = str((params or {}).get("overlay_path") or "").strip()
        if not raw:
            return None
        spec = cls(
            path=pathlib.Path(raw),
            width_percent=_number(params, "overlay_width_percent", 12.0),
            position=str(params.get("overlay_position") or DEFAULT_POSITION).strip(),
            x_percent=_number(params, "overlay_x_percent", 0.0),
            y_percent=_number(params, "overlay_y_percent", 0.0),
            margin_percent=_number(params, "overlay_margin_percent", 3.0),
            opacity=_number(params, "overlay_opacity", 1.0),
            chroma=bool(params.get("overlay_chroma", False)),
            chroma_color=str(params.get("overlay_chroma_color") or "green").strip(),
            similarity=_number(params, "overlay_similarity", 0.30),
            blend=_number(params, "overlay_blend", 0.10),
            loop=bool(params.get("overlay_loop", True)),
            start_seconds=_number(params, "overlay_start_seconds", 0.0),
            end_seconds=_number(params, "overlay_end_seconds", 0.0),
        )
        return spec.validated()

    def validated(self) -> "OverlaySpec":
        """Bắt lỗi cấu hình NGAY, đừng để render xong 25 phút mới báo."""
        if not self.path.is_file():
            raise OverlayError(f"Không thấy tệp logo/video chèn: {self.path}")
        if self.position not in POSITIONS:
            raise OverlayError(
                f"Vị trí chèn không hợp lệ: {self.position!r}. "
                f"Chọn một trong: {', '.join(POSITIONS)}")
        if not 0 < self.width_percent <= 100:
            raise OverlayError(
                "Bề rộng logo phải nằm trong khoảng 0–100% bề rộng video "
                f"(đang là {self.width_percent:g}).")
        if not 0 <= self.opacity <= 1:
            raise OverlayError("Độ mờ phải nằm trong khoảng 0–1 "
                               f"(đang là {self.opacity:g}).")
        if not 0 <= self.margin_percent <= 45:
            raise OverlayError("Lề phải nằm trong khoảng 0–45%.")
        if self.chroma:
            if not 0 < self.similarity <= 1:
                raise OverlayError("Độ nhạy xoá phông phải trong khoảng 0–1.")
            if not 0 <= self.blend <= 1:
                raise OverlayError("Độ mềm viền phải trong khoảng 0–1.")
            _ffmpeg_color(self.chroma_color)        # ném lỗi nếu màu không hiểu được
        if self.end_seconds and self.end_seconds <= self.start_seconds:
            raise OverlayError(
                "Giây kết thúc phải lớn hơn giây bắt đầu "
                f"({self.end_seconds:g} <= {self.start_seconds:g}).")
        return self

    # -- phụ trợ ------------------------------------------------------------
    @property
    def is_image(self) -> bool:
        return self.path.suffix.lower() in IMAGE_SUFFIXES

    def as_dict(self) -> dict:
        """Dạng JSON để ghi vào spec kiểm toán và vào chữ ký chạy tiếp."""
        data = {key: value for key, value in self.__dict__.items()}
        data["path"] = str(self.path)
        return data

    def with_path(self, path) -> "OverlaySpec":
        return replace(self, path=pathlib.Path(path))


def _number(params: dict, key: str, fallback: float) -> float:
    try:
        value = params.get(key, fallback)
        return float(fallback if value in (None, "") else value)
    except (TypeError, ValueError):
        return float(fallback)


def _ffmpeg_color(color: str) -> str:
    """Đổi màu người dùng nhập thành dạng FFmpeg nhận."""
    text = str(color or "").strip()
    if not text:
        raise OverlayError("Chưa chọn màu phông cần xoá.")
    match = HEX_COLOR.match(text)
    if match:
        return "0x" + match.group(1).upper()
    if not re.fullmatch(r"[A-Za-z]+", text):
        raise OverlayError(
            f"Màu phông không hiểu được: {color!r}. Dùng tên màu (green, blue) "
            "hoặc mã hex kiểu #00FF00.")
    return text.lower()


def _escape(text: str) -> str:
    """Che các ký tự mà cú pháp bộ lọc FFmpeg coi là dấu ngắt."""
    return str(text).replace("\\", "\\\\").replace(":", r"\:").replace(",", r"\,")


# -- dò kích thước / encoder ----------------------------------------------
def ffprobe_beside(ffmpeg: str) -> str:
    """Đường dẫn ffprobe nằm cạnh ffmpeg đang dùng."""
    path = pathlib.Path(ffmpeg)
    probe = path.with_name(path.name.replace("ffmpeg", "ffprobe", 1))
    return str(probe) if probe.is_file() else "ffprobe"


def probe_video_size(ffprobe: str, video) -> tuple[int, int]:
    """Khổ thật của bản render, để tính ra logo rộng bao nhiêu điểm ảnh."""
    command = [ffprobe, "-v", "error", "-select_streams", "v:0",
               "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x",
               str(video)]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OverlayError(f"Không chạy được ffprobe để đo khổ video: {exc}") from exc
    parts = (done.stdout or "").strip().splitlines()
    if done.returncode or not parts:
        raise OverlayError(
            "ffprobe không đọc được khổ của bản render "
            f"({(done.stderr or '').strip()[:160] or 'không rõ lý do'}).")
    try:
        width, height = (int(value) for value in parts[0].split("x")[:2])
    except ValueError as exc:
        raise OverlayError(f"ffprobe trả về khổ lạ: {parts[0]!r}") from exc
    if width <= 0 or height <= 0:
        raise OverlayError(f"Khổ video không hợp lệ: {width}x{height}")
    return width, height


def probe_duration_ms(ffprobe: str, video) -> int:
    """Thời lượng bản render, tính bằng mili giây.

    Cần khi bỏ qua edit_cli (bản render gốc dùng lại được): lúc đó không có kết
    quả nào trả về thời lượng, mà cả trộn nhạc lẫn thanh tiến độ đều phải biết.
    """
    command = [ffprobe, "-v", "error", "-show_entries", "format=duration",
               "-of", "csv=p=0", str(video)]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OverlayError(f"Không chạy được ffprobe để đo thời lượng: {exc}") from exc
    raw = (done.stdout or "").strip().splitlines()
    try:
        seconds = float(raw[0]) if raw else 0.0
    except ValueError:
        seconds = 0.0
    if done.returncode or seconds <= 0:
        raise OverlayError(
            "ffprobe không đọc được thời lượng bản render "
            f"({(done.stderr or '').strip()[:160] or 'không rõ lý do'}).")
    return int(round(seconds * 1000))


@functools.lru_cache(maxsize=8)
def available_encoders(ffmpeg: str) -> frozenset[str]:
    """Danh sách encoder của bản FFmpeg này. Hỏi một lần rồi nhớ luôn."""
    try:
        done = subprocess.run([ffmpeg, "-hide_banner", "-encoders"],
                              capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    found = set()
    for line in (done.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0][:1] in {"V", "A", "S"}:
            found.add(parts[1])
    return frozenset(found)


def pick_encoder(ffmpeg: str, mode: str) -> str:
    """Encoder cho lượt dán logo — cùng luật với bản render gốc.

    ``auto`` chọn NVENC khi máy có, vì lượt này mã hoá lại nguyên video: chênh
    lệch giữa card đồ hoạ và CPU ở đây tính bằng lần chứ không phải phần trăm.
    """
    wanted = str(mode or "auto").strip().lower()
    if wanted == "x264":
        return "libx264"
    encoders = available_encoders(ffmpeg)
    if wanted == "nvenc":
        if "h264_nvenc" not in encoders and encoders:
            raise OverlayError(
                "Cài đặt bắt dùng NVENC nhưng bản FFmpeg này không có "
                "h264_nvenc. Chọn Encoder = auto hoặc x264.")
        return "h264_nvenc"
    return "h264_nvenc" if "h264_nvenc" in encoders else "libx264"


def encoder_args(encoder: str, quality: int) -> list[str]:
    """Tham số mã hoá: nhanh trước, nhưng không để lộ vết nén ở lượt thứ hai."""
    clamped = max(1, min(51, int(quality)))
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq",
                "-rc", "vbr", "-cq", str(clamped), "-b:v", "0",
                "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(clamped),
            "-pix_fmt", "yuv420p"]


# -- dựng lớp đè -----------------------------------------------------------
def overlay_filters(spec: OverlaySpec, *, target_width: int,
                    scale_here: bool) -> list[str]:
    """Chuỗi bộ lọc chạy TRÊN LỚP ĐÈ (không đụng gì tới khung nền).

    ``scale_here=False`` dùng cho logo ảnh đã được nướng sẵn đúng cỡ: lúc đó
    lượt chính không còn phải scale hay khoá màu từng khung nữa.
    """
    filters: list[str] = []
    if spec.chroma:
        filters.append(
            f"chromakey=color={_escape(_ffmpeg_color(spec.chroma_color))}"
            f":similarity={spec.similarity:.4f}:blend={spec.blend:.4f}")
    if scale_here:
        # -2 giữ đúng tỉ lệ và ép chiều cao thành số chẵn (yuv420p bắt buộc).
        filters.append(f"scale={int(target_width)}:-2:flags=bicubic")
    if spec.opacity < 1.0:
        filters.append("format=rgba")
        filters.append(f"colorchannelmixer=aa={spec.opacity:.4f}")
    elif spec.chroma:
        filters.append("format=rgba")
    if not filters:
        filters.append("null")
    return filters


def bake_image_command(ffmpeg: str, spec: OverlaySpec, *, target_width: int,
                       baked_path) -> list[str]:
    """Lệnh nướng logo ảnh thành PNG đúng cỡ, đã xoá phông, đã pha độ mờ.

    Chạy đúng một lần trên một tấm ảnh, tính bằng mili giây — đổi lại lượt mã
    hoá chính không còn bộ lọc nào ngoài phép dán.
    """
    chain = ",".join(overlay_filters(spec, target_width=target_width,
                                     scale_here=True) + ["format=rgba"])
    return [ffmpeg, "-hide_banner", "-y", "-loglevel", "error",
            "-i", str(spec.path), "-vf", chain, "-frames:v", "1",
            str(baked_path)]


def position_expressions(spec: OverlaySpec, width: int, height: int) -> tuple[str, str]:
    """Biểu thức x/y cho bộ lọc overlay, tính theo khổ thật của bản render."""
    margin = max(0, round(width * spec.margin_percent / 100.0))
    if spec.position == CUSTOM_POSITION:
        # Kẹp lại trong khung: gõ 98% thì logo vẫn nằm sát mép phải chứ không
        # rơi ra ngoài rồi biến mất mà chẳng có lỗi nào.
        x = f"min({max(0, round(width * spec.x_percent / 100.0))},W-w)"
        y = f"min({max(0, round(height * spec.y_percent / 100.0))},H-h)"
        return x, y
    x_template, y_template = POSITIONS[spec.position]
    return x_template.format(m=margin), y_template.format(m=margin)


def build_overlay_graph(spec: OverlaySpec, *, width: int, height: int,
                        target_width: int, baked: bool) -> str:
    """Đồ thị bộ lọc: xử lý lớp đè rồi dán lên khung nền."""
    chain = ",".join(overlay_filters(
        spec, target_width=target_width, scale_here=not baked))
    x, y = position_expressions(spec, width, height)
    overlay_args = [f"x={x}", f"y={y}", "format=auto", "eof_action=repeat"]
    if spec.start_seconds > 0 or spec.end_seconds > 0:
        end = spec.end_seconds if spec.end_seconds > 0 else 10 ** 9
        overlay_args.append(
            f"enable='between(t,{spec.start_seconds:.3f},{end:.3f})'")
    return (f"[1:v]{chain}[ov];\n"
            f"[0:v][ov]overlay={':'.join(overlay_args)}[vout]\n")


def build_overlay_command(ffmpeg: str, base_video, overlay_input, output_video,
                          *, graph_path, spec: OverlaySpec, duration_ms: int,
                          encoder: str, quality: int) -> list[str]:
    """Lệnh FFmpeg dán lớp đè lên bản render.

    Tiếng được copy nguyên vẹn: lớp đè không liên quan gì tới âm thanh, và mã
    hoá lại AAC chỉ tổ mất thêm thời gian lẫn chất lượng.
    """
    command = [ffmpeg, "-hide_banner", "-y", "-loglevel", "warning",
               "-i", str(base_video)]
    if spec.loop and not spec.is_image:
        # Video đè ngắn hơn phim thì lặp lại cho tới hết; ảnh tĩnh không cần
        # (overlay tự giữ khung cuối nhờ eof_action=repeat).
        command.extend(["-stream_loop", "-1"])
    command.extend(["-i", str(overlay_input)])
    command.extend([
        "-filter_complex_script", str(graph_path),
        "-map", "[vout]", "-map", "0:a?",
        *encoder_args(encoder, quality),
        "-c:a", "copy",
        "-map_metadata", "0", "-map_chapters", "0", "-sn", "-dn",
        "-movflags", "+faststart",
    ])
    if duration_ms > 0:
        command.extend(["-t", f"{duration_ms / 1000.0:.3f}"])
    command.extend(["-progress", "pipe:1", "-stats_period", "0.25", "-nostats",
                    str(output_video)])
    return command
