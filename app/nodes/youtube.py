"""Node Đăng YouTube — xếp lịch đăng, việc đăng thật chạy ở hàng đợi nền.

Bốn cổng vào, executor đọc theo CHỈ SỐ: 0=Video, 1=Thumbnail, 2=Mô tả, 3=Từ khoá.
Đầu ra là một dòng mô tả lượt đăng đã xếp lịch (văn bản).
"""
from __future__ import annotations

import pathlib

from app.engine.stage import StageOutput
from app.nodes import _dirs
from app.nodes.spec import DataKind, NodeSpec


def result_dirs(item, block, cfg) -> list[pathlib.Path]:
    return [_dirs.named_dir(item, block, cfg, "youtube_branches", "youtube")]


def detail_rows(item, block, db, cfg) -> list[dict] | None:
    """Lượt đăng nằm bền trong SQLite chứ không phải trong thư mục node."""
    try:
        jobs = [job for job in db.list_youtube_jobs()
                if str(job.get("node_id") or "") == block.id]
    except Exception:  # noqa: BLE001 - bảng chi tiết không được làm chết app
        jobs = []
    return [{
        "index": index,
        "status": str(job.get("status") or "pending"),
        "prompt": str(job.get("video_path") or ""),
        "profile": "",
        "result": str(job.get("video_url") or job.get("run_at") or ""),
        "paths": [str(job.get("video_path"))] if job.get("video_path") else [],
        "preview": "",
        "error": str(job.get("error") or ""),
    } for index, job in enumerate(jobs, 1)]


async def run(ctx) -> list[list[StageOutput]]:
    videos, thumbs, descriptions, tags = ctx.ports(0, 1, 2, 3)
    return [ctx.executor._queue_youtube_uploads(
        ctx.item, ctx.block, videos, thumbs, descriptions, tags)]


SPEC = NodeSpec(
    type="youtube",
    label="Đăng YouTube",
    order=130,
    params=(
        # Tiêu đề KHÔNG có ở đây: YouTube tự lấy tên file làm tiêu đề.
        ("publish_at", "Giờ đăng mỗi ngày ('18h30'; '18h-20h' = bốc giờ ngẫu nhiên)",
         "text", "18h-20h", None),
        ("profile", "Kênh đăng — chọn profile GPM (gõ để tìm theo tên/nhóm)",
         "profile", "", None),
        # YouTube không có luồng đăng Short riêng: video DỌC dài không quá 3
        # phút thì chính Studio tự xếp vào Shorts. Ô này để app ĐO TRƯỚC bằng
        # ffprobe và chặn lại khi file không đúng loại, thay vì phát hiện sau
        # khi video đã lên kênh nhầm chỗ. "tự nhận" = để YouTube quyết.
        ("video_kind", "Loại video (short = video dọc ≤ 3 phút)", "choice",
         "tự nhận", ["tự nhận", "video thường", "short"]),
        ("short_hashtag", "Short: thêm #Shorts vào cuối mô tả", "bool", True, None),
        ("visibility", "Chế độ hiển thị", "choice", "public",
         ["public", "unlisted", "private"]),
        ("ai_use", "Khai báo AI use", "choice", "no", ["no", "yes", "để trống"]),
        ("playlist_first", "Thêm vào playlist đầu tiên", "bool", True, None),
        # Short không có End screen; chỗ đó là dòng "Video liên quan", cùng
        # mục đích nên dùng chung một ô chọn.
        ("end_screen", "Cài End screen (nhập từ video đăng gần nhất; kênh "
                       "chưa có video thì lấy mẫu đầu). Short: nối "
                       "\"Video liên quan\" tới video gần nhất",
         "bool", True, None),
        ("vpn_off", "Tắt Urban VPN trước khi đăng", "bool", True, None),
        ("description", "Mô tả mặc định (khi không nối cổng Mô tả)",
         "multiline", "", None),
        ("tags", "Từ khoá mặc định, cách nhau bằng dấu phẩy", "text", "", None),
        ("human_like", "Thao tác như người thật (delay ngẫu nhiên, dán, cuộn)",
         "bool", True, None),
        ("step_delay_min", "Random delay mỗi thao tác - MIN (giây)", "float", 0.8, None),
        ("step_delay_max", "Random delay mỗi thao tác - MAX (giây)", "float", 2.5, None),
        ("checks_timeout", "Chờ YouTube kiểm tra tối đa (giây)", "int", 3600, None),
        ("upload_timeout", "Chờ tải video lên tối đa (giây)", "int", 1800, None),
    ),
    inputs=("Video", "Thumbnail", "Mô tả", "Từ khoá"),
    outputs=("Lịch đăng",),
    # Cổng ra chỉ mang một dòng mô tả, không sinh file, nên tên nội bộ để trống.
    port_ids=("",),
    accepts=frozenset({DataKind.MEDIA, DataKind.FILE, DataKind.TEXT,
                       DataKind.TEXT_LIST}),
    produces=DataKind.TEXT,
    graph_only=True,
    is_publisher=True,
    # Kênh đăng là thứ ĐỔI THEO TỪNG MỤC nhất trong cả sơ đồ: cùng một mẫu
    # nhưng mỗi lô video đi một kênh khác. Không có ô này thì nhập hàng loạt
    # xong vẫn phải mở từng mục ra chọn profile bằng tay.
    required_content_keys=("profile",),
    # Ba ô đủ dùng cho một lô: kênh nào, giờ nào, có gán nhãn AI không. Phần
    # còn lại (end screen, playlist, timeout…) là cài đặt của mẫu.
    excel_keys=("profile", "publish_at", "ai_use"),
    run=run,
    result_dirs=result_dirs,
    detail_rows=detail_rows,
)
