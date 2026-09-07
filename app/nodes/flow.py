"""Node Flow công cụ — lái công cụ Batch Media Master trên labs.google.

Cùng công việc với Flow Fast nhưng đi đường giao diện: có tool id, delay trong
tool, reload trang. Là một loại node RIÊNG chứ không phải ô tick trong Flow
Fast, vì nhìn sơ đồ là biết ngay node nào chạy đường nào — không phải mở cài
đặt ra dò.
"""
from __future__ import annotations

from app.nodes import _flow_common
from app.nodes.spec import Category, DataKind, NodeSpec

SPEC = NodeSpec(
    type="flow",
    label="Flow công cụ",
    category=Category.PLATFORM,
    order=80,
    family="flow",
    hint=(
        "Nhân vật: gán sẵn ảnh ở đây, HOẶC kéo ảnh vào cổng «Nhân vật 1» / "
        "«Nhân vật 2» của node trên sơ đồ (ảnh GPT vẽ, Truyền tệp, Đổi tên…). "
        "Nối cổng thì ảnh ở cổng được dùng trước. Tên nhân vật chính là tên ảnh: "
        "A.png → nhân vật A."
    ),
    params=_flow_common.MODEL_PARAM + (
        ("prompt_mode", "Cách đọc prompt", "choice", "lines", ["lines", "packets"]),
        ("concurrency", "Concurrency trong tool / profile", "int", 5, None),
        ("page_delay_seconds", "Delay kỹ thuật sau thao tác (giây)", "float", 2.0, None),
        ("random_step_delay_min_seconds", "Random delay mỗi bước - MIN (giây)", "float", 1.0, None),
        ("random_step_delay_max_seconds", "Random delay mỗi bước - MAX (giây)", "float", 2.0, None),
        ("check_interval_seconds", "Chu kỳ kiểm tra (giây)", "float", 3.0, None),
        ("download_grace_seconds", "Chờ download muộn (giây)", "float", 15.0, None),
        ("navigation_timeout_seconds", "Timeout điều hướng (giây)", "float", 60.0, None),
        ("window_scale", "Window scale", "float", 1.0, None),
        ("window_size", "Window size", "text", "1280,720", None),
        ("skip_proxy_check", "Bỏ kiểm tra proxy khi mở GPM", "bool", True, None),
        ("create_new_project", "Tạo dự án Flow mới mỗi lần", "bool", True, None),
        ("reuse_tool_id", "Dùng lại tool ID đã ghi nhớ", "bool", True, None),
        ("require_all_outputs", "Thiếu file thì báo lỗi", "bool", True, None),
        ("stall_busy_multiplier",
         "Hoãn recovery gấp mấy lần khi tool còn job chạy (1 = tắt)",
         "float", 3.0, None),
        ("stall_rotate_before_reload",
         "Kẹt thì đổi IP trước, không reload trang đang chạy", "bool", True, None),
        ("fail_streak_rotate",
         "Bao nhiêu job lỗi liên tiếp thì đổi IP (0 = tắt)", "int", 7, None),
        ("stall_reload_page",
         "Cho phép reload trang Flow khi đổi IP không ăn thua", "bool", False, None),
        ("stall_requeue_in_place",
         "Job treo thì nạp lại danh sách vào tool đang mở", "bool", True, None),
        ("max_stall_recoveries",
         "Trần số lần can thiệp liên tiếp: đổi IP/reload (0 = không giới hạn)",
         "int", 2, None),
        ("min_media_kb", "Video nhỏ hơn (KB) = hỏng, xoá và chạy lại",
          "int", 100, None),
        ("min_image_kb", "Ảnh nhỏ hơn (KB) = hỏng, xoá và chạy lại",
         "int", 10, None),
        ("remove_watermark",
         "Xoá watermark Gemini khỏi ảnh trước khi lưu (chỉ model ảnh)",
         "bool", True, None),
        ("media_sweep_seconds", "Chu kỳ soi thư mục tìm media hỏng (giây)",
         "float", 30.0, None),
        ("persistent_recovery",
         "Chạy tới khi đủ: đóng hết profile, mở lại, viết lại prompt lỗi",
         "bool", True, None),
        ("max_recovery_rounds",
         "Trần số vòng chạy lại cuối node (0 = tới khi xong)", "int", 0, None),
        ("recovery_close_wait_seconds",
         "Chờ bao lâu sau khi đóng hết profile (giây)", "float", 20.0, None),
        ("recovery_ip_rotations",
         "Số lượt đổi IP thêm trong mỗi vòng chạy lại", "int", 2, None),
        ("close_profile_after_done", "Đóng profile khi Flow xong", "bool", True, None),
        ("flow_url", "URL Flow (trống = dùng cài đặt chung)", "text", "", None),
        # Nhân vật có 2 đường vào: chọn sẵn ở đây, HOẶC kéo ảnh vào cổng
        # "Ảnh nhân vật" của node. Cổng thắng cài đặt, và tên nhân vật chính là
        # tên ảnh (A.png -> nhân vật "A").
        # Nhãn giữ nguyên chữ: nó là tên cột trong Excel nhập hàng loạt, đổi chữ
        # là mọi file Excel đã tải xuống phải tải lại.
        ("character_1_name", "Tên nhân vật 1", "text", "", None),
        ("character_1_image", "Ảnh nhân vật 1", "file", "", None),
        ("character_2_name", "Tên nhân vật 2", "text", "", None),
        ("character_2_image", "Ảnh nhân vật 2", "file", "", None),
    ),
    # Cổng 0 = prompt; mỗi nhân vật một cổng, nên nhìn sơ đồ là biết ai là nhân
    # vật mấy thay vì phụ thuộc thứ tự nối dây. Công cụ Batch Media Master ép
    # đúng hai ô nhân vật.
    inputs=("Prompt", "Nhân vật 1", "Nhân vật 2"),
    outputs=("Media",),
    port_ids=("media",),
    accepts=_flow_common.ACCEPTS,
    produces=DataKind.MEDIA,
    # Một node Flow chiếm SẠCH mọi profile có vai trò Flow của máy (xem
    # ``_resolve_flow_pool``), nên hai node Flow chạy cùng lúc không chia được
    # gì cho nhau: cái thứ hai chỉ ngồi chờ khoá profile rồi chết. Trần này
    # dùng chung cho cả họ "flow", tức Flow công cụ + Flow Fast.
    max_parallel=1,
    is_platform=True,
    graph_only=True,
    durable_producer=True,
    template_blank={
        "character_1_name": "", "character_1_image": "",
        "character_2_name": "", "character_2_image": "",
    },
    # Nhân vật là NỘI DUNG của từng mục (mỗi video một nhân vật khác),
    # không phải cài đặt của mẫu — nên đây là những ô duy nhất của Flow
    # còn giữ cột ở bảng nhập Excel.
    excel_keys=("character_1_name", "character_1_image",
                "character_2_name", "character_2_image"),
    manifest_format="flow",
    run=_flow_common.run,
    result_dirs=_flow_common.result_dirs,
)
