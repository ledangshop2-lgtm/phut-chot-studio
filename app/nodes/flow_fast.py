"""Node Flow Fast — gọi thẳng API nội bộ của labs.google, không mở công cụ.

Cùng đầu vào/đầu ra với Flow công cụ, nhưng danh sách tham số ngắn hẳn. Những ô
CỐ TÌNH không có mặt vì đường API không có gì tương ứng: concurrency trong tool,
delay trong tool, tool id, chờ download muộn, reload trang, nạp lại danh sách
vào tool, window scale/size. Để chúng ở đây chỉ tạo cảm giác vặn được mà thật
ra vô nghĩa.
"""
from __future__ import annotations

from app.nodes import _flow_common
from app.nodes.spec import Category, DataKind, NodeSpec

SPEC = NodeSpec(
    type="flow_fast",
    label="Flow Fast",
    category=Category.PLATFORM,
    order=90,
    family="flow",
    hint=(
        "Flow Fast gọi thẳng API của labs.google: không mở công cụ Batch Media "
        "Master, không click gì trong trang. Vẫn cần profile GPM đã đăng nhập "
        "Google. Nhớ đặt đúng «Khung hình» — đường công cụ lấy tỉ lệ từ trong "
        "tool, còn API bắt buộc phải nói rõ.\n"
        "Nhân vật: gán sẵn ảnh ở đây, HOẶC kéo ảnh vào cổng «Nhân vật 1» / "
        "«Nhân vật 2». Tên nhân vật chính là tên ảnh: A.png → nhân vật A.\n"
        "Mặc định mỗi prompt chỉ nhận ảnh của những nhân vật mà chính prompt "
        "đó gọi tên; prompt không nhắc tên ai thì gửi trần (t2v). Bỏ tích «Chỉ "
        "gửi ảnh nhân vật khi prompt có gọi tên» để quay lại cách cũ: prompt nào "
        "cũng kèm toàn bộ ảnh."
    ),
    params=_flow_common.MODEL_PARAM + (
        # Đường công cụ lấy tỉ lệ từ cài đặt bên trong tool; API bắt buộc phải
        # nói rõ trong payload, để sai thì ra video sai khổ mà không báo gì.
        ("aspect_ratio", "Khung hình", "choice", "16:9", ["16:9", "9:16", "1:1"]),
        ("api_concurrency", "Số job song song / profile", "int", 30, None),
        ("prompt_mode", "Cách đọc prompt", "choice", "lines", ["lines", "packets"]),
        ("api_max_attempts", "Số lần thử một prompt trên mỗi profile", "int", 2, None),
        ("api_job_timeout_seconds", "Bỏ một job im lặng sau (giây)", "float", 900.0, None),
        ("api_download_attempts", "Số lượt tải lại khi media chưa sẵn sàng",
         "int", 5, None),
        ("check_interval_seconds", "Chu kỳ kiểm tra (giây)", "float", 3.0, None),
        ("random_step_delay_min_seconds",
         "Random delay mỗi lần gửi prompt - MIN (giây)", "float", 1.0, None),
        ("random_step_delay_max_seconds",
         "Random delay mỗi lần gửi prompt - MAX (giây)", "float", 2.0, None),
        ("navigation_timeout_seconds", "Timeout điều hướng (giây)", "float", 60.0, None),
        ("skip_proxy_check", "Bỏ kiểm tra proxy khi mở GPM", "bool", True, None),
        ("create_new_project", "Tạo dự án Flow mới mỗi lần", "bool", True, None),
        ("require_all_outputs", "Thiếu file thì báo lỗi", "bool", True, None),
        ("fail_streak_rotate",
         "Bao nhiêu job lỗi liên tiếp thì đổi IP (0 = tắt)", "int", 7, None),
        ("stall_busy_multiplier",
         "Hoãn đổi IP gấp mấy lần khi còn job đang chạy (1 = tắt)", "float", 3.0, None),
        ("max_stall_recoveries",
         "Trần số lần đổi IP liên tiếp (0 = không giới hạn)", "int", 2, None),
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
        ("close_profile_after_done", "Đóng profile khi xong", "bool", True, None),
        ("flow_url", "URL Flow (trống = dùng cài đặt chung)", "text", "", None),
        ("character_1_name", "Tên nhân vật 1", "text", "", None),
        ("character_1_image", "Ảnh nhân vật 1", "file", "", None),
        ("character_2_name", "Tên nhân vật 2", "text", "", None),
        ("character_2_image", "Ảnh nhân vật 2", "file", "", None),
        # Đường API nhận được 3 nhân vật (nhánh r2v khai maxCharacters: 3), khác
        # công cụ Batch Media Master vốn chỉ có hai ô.
        ("character_3_name", "Tên nhân vật 3", "text", "", None),
        ("character_3_image", "Ảnh nhân vật 3", "file", "", None),
        # Ảnh nhân vật gắn cho CẢ NODE, còn prompt thì mỗi câu một cảnh. Kèm
        # cả ba ảnh vào một prompt chỉ nói về A là đưa cho Flow hai khuôn mặt
        # nó không được yêu cầu vẽ — và nó vẫn nhét vào khung hình.
        # Khoá cố tình KHÔNG bắt đầu bằng ``character_``: mọi ô ``character_*``
        # đều bị xoá trắng khi lưu mẫu (chúng là nội dung từng mục), còn ô này
        # là CÀI ĐẶT của node và phải đi theo mẫu.
        ("match_character_names",
         "Chỉ gửi ảnh nhân vật khi prompt có gọi tên", "bool", True, None),
        # Một ảnh có hai cách dùng hoàn toàn khác nhau và Google tách hẳn thành
        # hai nhánh model: reference = nhân vật xuất hiện trong clip; start image
        # = chính khung hình đầu tiên của clip.
        ("image_role", "Ảnh dùng làm gì", "choice", "reference",
         ["reference", "start_image"]),
    ),
    # Ba cổng nhân vật: nhánh ``r2v`` của API khai ``inputSpec.maxCharacters: 3``
    # (kiểm chứng 24/08/2026 từ ``flow.projectInitialData``).
    inputs=("Prompt", "Nhân vật 1", "Nhân vật 2", "Nhân vật 3"),
    outputs=("Media",),
    port_ids=("media",),
    accepts=_flow_common.ACCEPTS,
    produces=DataKind.MEDIA,
    # Cùng lý do như Flow công cụ: node này cũng lấy TOÀN BỘ profile Flow.
    # Trần đi theo họ "flow" nên hai node khai cùng một số.
    max_parallel=1,
    is_platform=True,
    graph_only=True,
    durable_producer=True,
    template_blank={
        "character_1_name": "", "character_1_image": "",
        "character_2_name": "", "character_2_image": "",
        "character_3_name": "", "character_3_image": "",
    },
    # Nhân vật là NỘI DUNG của từng mục (mỗi video một nhân vật khác),
    # không phải cài đặt của mẫu — nên đây là những ô duy nhất của Flow
    # còn giữ cột ở bảng nhập Excel.
    excel_keys=("character_1_name", "character_1_image",
                "character_2_name", "character_2_image",
                "character_3_name", "character_3_image"),
    # Phần chạy Flow đọc cờ này để chọn đường API thay vì đường công cụ.
    extra={"api_mode": True},
    manifest_format="flow",
    run=_flow_common.run,
    result_dirs=_flow_common.result_dirs,
)
