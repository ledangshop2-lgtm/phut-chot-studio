"""Node Ghép video (Edit) — ghép timeline + media + thoại thành một bản render.

Bảy cổng vào, executor đọc theo CHỈ SỐ:
0=Timeline, 1=Video/Ảnh, 2=Audio thoại, 3=TXT nhạc nền, 4=TXT SFX,
5=Folder nhạc nền, 6=Folder SFX.
"""
from __future__ import annotations

import pathlib

from app.engine.stage import StageOutput
from app.nodes import _dirs
from app.nodes.spec import DataKind, NodeSpec

# Mặc định của ô "Độ phân giải xuất". Executor đọc lại hằng này cho node chưa
# từng mở bảng tham số (params rỗng) nên hai nơi không lệch nhau.
DEFAULT_RESOLUTION = "4K (2160p)"

# Mười bốn ô của lớp đè không hiện thành mười bốn dòng trong hộp thoại: chúng
# nằm sau một nút, và việc căn chỉnh được làm bằng chuột trên khung mẫu. Các
# khoá vẫn ở nguyên trong bảng tham số để cột Excel nhập hàng loạt không mất.
OVERLAY_KEYS = (
    "overlay_path", "overlay_position", "overlay_width_percent",
    "overlay_margin_percent", "overlay_x_percent", "overlay_y_percent",
    "overlay_opacity", "overlay_chroma", "overlay_chroma_color",
    "overlay_similarity", "overlay_blend", "overlay_loop",
    "overlay_start_seconds", "overlay_end_seconds",
)


def result_dirs(item, block, cfg) -> list[pathlib.Path]:
    return [_dirs.named_dir(item, block, cfg, "edit_branches", "edit")]


def legacy_outputs(item, cfg, anchor) -> list[pathlib.Path]:
    """Bằng chứng dè dặt cho thư mục tạo trước khi có marker hoàn tất."""
    from app.engine import item_completion
    from app.engine.resume import is_usable, resolve_renamed_path
    for directory in item_completion.node_result_dirs(item, anchor, cfg):
        if not item_completion.checkpoint_done(directory, anchor):
            continue
        output = resolve_renamed_path(directory / "output.mp4")
        if is_usable(output):
            return [output]
    return []


async def run(ctx) -> list[list[StageOutput]]:
    ports = ctx.ports(0, 1, 2, 3, 4, 5, 6)
    return [await ctx.executor._run_edit_stage_packets(ctx.item, ctx.block, *ports)]


SPEC = NodeSpec(
    type="edit",
    label="Ghép video (Edit)",
    order=110,
    params=(
        ("image_motion",
         "Ảnh tĩnh: tự zoom/di chuyển nhẹ cho đỡ chết cảnh", "bool", True, None),
        ("image_motion_amount",
         "Biên độ zoom/di chuyển ảnh (0.12 = 12%)", "float", 0.12, None),
        ("audio_path", "Audio mp3 (trống nếu đã nối cổng Audio)", "file", "", None),
        ("video_folder", "Folder video/ảnh (trống nếu đã nối cổng Video/Ảnh)",
         "folder", "", None),
        ("timeline_path", "Timeline .txt (trống nếu đã nối cổng Timeline)",
         "file", "", None),
        ("music_schedule_path", "Phân bổ nhạc nền .txt (trống nếu đã nối cổng)",
         "file", "", None),
        ("sfx_schedule_path", "Phân bổ SFX .txt (trống nếu đã nối cổng)",
         "file", "", None),
        ("music_volume", "Master nhạc nền (1.0 = giữ đúng dB trong TXT)", "float", 1.0, None),
        ("sfx_volume", "Âm lượng SFX (1.0 = 100%)", "float", 1.0, None),
        # Mặc định 4K kể cả khi video Veo chỉ 720p: YouTube cấp bitrate cao hơn
        # hẳn và mã hoá VP9/AV1 cho bản 4K, nên bản 1080p người xem nhận được
        # lại nét hơn so với upload đúng 720p. Phóng to bằng bicubic trong
        # EDIT.py, KHÔNG phải AI — không có chi tiết nào được tạo thêm.
        # Preset ghim CẠNH NGẮN và giữ nguyên tỉ lệ: 16:9 -> 3840×2160,
        # 9:16 -> 2160×3840. Chọn "Theo video gốc" để tắt hẳn việc phóng to.
        ("resolution", "Độ phân giải xuất", "choice", DEFAULT_RESOLUTION,
         ["4K (2160p)", "2K (1440p)", "1080p", "Theo video gốc", "Tuỳ chỉnh"]),
        ("zoom_percent", "Zoom (%)", "float", 100.0, None),
        ("transition_enabled", "Bật chuyển cảnh mờ (mix/crossfade)",
         "bool", True, None),
        ("fade_seconds", "Chuyển cảnh mix (giây)", "float", 0.0, None),
        ("encoder_mode", "Encoder", "choice", "auto", ["auto", "nvenc", "x264"]),
        ("audio_mode", "Audio", "choice", "auto", ["auto", "aac"]),
        ("width", "Rộng px (khi chọn Tuỳ chỉnh)", "int", 1920, None),
        ("height", "Cao px (khi chọn Tuỳ chỉnh)", "int", 1080, None),
        ("fps", "FPS (auto = lấy theo video đầu)", "text", "auto", None),
        # --- Lớp đè: logo hoặc video nhỏ dán lên bản render ---------------
        # Để trống đường dẫn là tắt hẳn, không tốn lượt mã hoá nào.
        ("overlay_path", "Logo/video chèn (trống = không chèn)", "file", "", None),
        ("overlay_position", "Vị trí chèn", "choice", "Dưới phải",
         ["Trên trái", "Trên giữa", "Trên phải", "Giữa",
          "Dưới trái", "Dưới giữa", "Dưới phải", "Tuỳ chỉnh (%)"]),
        ("overlay_width_percent", "Bề rộng logo (% bề rộng video)", "float", 12.0, None),
        ("overlay_margin_percent", "Lề khi đặt ở góc (% bề rộng video)",
         "float", 3.0, None),
        ("overlay_x_percent", "X (% — khi chọn Tuỳ chỉnh)", "float", 0.0, None),
        ("overlay_y_percent", "Y (% — khi chọn Tuỳ chỉnh)", "float", 0.0, None),
        ("overlay_opacity", "Độ mờ (1 = đục hẳn)", "float", 1.0, None),
        ("overlay_chroma", "Xoá phông xanh của logo/video chèn", "bool", False, None),
        ("overlay_chroma_color", "Màu phông cần xoá (green, blue, #00FF00)",
         "text", "green", None),
        ("overlay_similarity", "Độ nhạy xoá phông (0.01–1)", "float", 0.30, None),
        ("overlay_blend", "Độ mềm viền sau khi xoá phông (0–1)", "float", 0.10, None),
        ("overlay_loop", "Lặp lại video chèn cho tới hết phim", "bool", True, None),
        ("overlay_start_seconds", "Bắt đầu hiện ở giây", "float", 0.0, None),
        ("overlay_end_seconds", "Ẩn ở giây (0 = tới hết video)", "float", 0.0, None),
    ),
    inputs=(
        "Timeline", "Video/Ảnh", "Audio thoại", "TXT Nhạc nền", "TXT SFX",
        "Folder nhạc nền", "Folder SFX",
    ),
    accepts=frozenset({DataKind.TEXT, DataKind.MEDIA, DataKind.FILE,
                       DataKind.FOLDER}),
    produces=DataKind.MEDIA,
    # Một lượt render đã dùng hết encoder (NVENC) và gần hết I/O của ổ đĩa.
    # Chạy hai lượt song song không nhanh hơn, chỉ làm cả hai cùng chậm và dễ
    # đầy ổ vì hai bộ file tạm cùng tồn tại.
    max_parallel=1,
    durable_producer=True,
    completion_anchor=True,
    checkpoint_marks_done=True,
    template_blank={
        "audio_path": "", "video_folder": "", "timeline_path": "",
        "music_schedule_path": "", "sfx_schedule_path": "",
    },
    run=run,
    result_dirs=result_dirs,
    legacy_outputs=legacy_outputs,
)
