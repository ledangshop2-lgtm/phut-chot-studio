"""Settings window (spec §6): GPM, Execution, Folders, UI, Profile roles.

Tab **Khoá API** gom những thứ phải nhập tay vào một chỗ: khoá Groq (phụ đề SRT
+ nuôi kênh) và thông tin Git. Node Voice nhận diện ngôn ngữ bằng node GPT chạy
trên profile đã đăng nhập nên không cần Gemini API key nữa.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QScrollArea, QSpinBox, QTabWidget, QTextEdit, QVBoxLayout,
    QWidget,
)

from app.core import dpapi, voice_store
from app.core.config import AppConfig, DEFAULT_VPN_COUNTRIES, save_config
from app.nurture import voice_keys

from .voice_panel import VoiceTab


def _lines(text: str) -> list[str]:
    return [line.strip() for line in str(text or "").splitlines() if line.strip()]


def _get(obj, path):
    for part in path.split("."):
        obj = getattr(obj, part)
    return obj


def _set(obj, path, value):
    parts = path.split(".")
    for part in parts[:-1]:
        obj = getattr(obj, part)
    setattr(obj, parts[-1], value)


class SettingsDialog(QDialog):
    # (path, label, kind, options)
    GPM = [
        ("gpm.host", "Địa chỉ API", "text", None),
        ("gpm.port", "Cổng", "int", None),
        ("gpm.api_version", "Phiên bản API", "text", None),
        ("gpm.timeout", "Timeout (giây)", "float", None),
        ("gpm.retries", "Số lần thử lại", "int", None),
        ("gpm.retry_backoff", "Giãn cách giữa hai lần thử (giây)", "float", None),
        ("gpm.auto_sync_profiles", "Tự đồng bộ profile", "bool", None),
        ("gpm.auto_close_after_done", "Tự đóng profile sau khi xong", "bool", None),
        ("gpm.hide_workflow_profiles",
         "Ẩn profile AI của GPM (Windows); đăng YouTube vẫn hiện. Áp dụng lượt mở mới.",
         "bool", None),
        ("gpm.tile_across_all_screens",
         "Xếp cửa sổ ra mọi màn hình đang cắm (tắt = dồn vào màn chính)",
         "bool", None),
        ("native_chrome.enabled",
         "Cho phép bám vào Chrome thật đang mở trên máy", "bool", None),
        ("native_chrome.user_data_dir",
         "Thư mục user-data của Chrome (trống = mặc định của Windows)",
         "text", None),
        ("native_chrome.executable",
         "Đường dẫn chrome.exe (trống = tự dò)", "text", None),
        ("urls.gpt", "URL GPT", "text", None),
        ("urls.gemini", "URL Gemini", "text", None),
        ("urls.claude", "URL Claude", "text", None),
        ("urls.flow", "URL Flow", "text", None),
    ]
    EXEC = [
        ("execution.concurrent_profiles", "Số profile chạy đồng thời", "int", None),
        ("execution.inter_prompt_delay", "Nghỉ giữa prompt (giây)", "float", None),
        ("execution.result_timeout", "Chờ kết quả (giây)", "float", None),
        ("execution.continue_on_task_failure", "Tiếp tục khi 1 tác vụ lỗi", "bool", None),
        ("execution.resume_unfinished",
         "Chạy tiếp mục đang dở (bỏ qua phần đã xong)", "bool", None),
    ]
    FOLDERS = [
        ("folders.base", "Thư mục gốc", "text", None),
        ("folders.output_root",
         "Thư mục lưu kết quả (trống = theo từng nền tảng bên dưới)",
         "text", None),
        ("folders.gpt", "Thư mục GPT", "text", None),
        ("folders.gemini", "Thư mục Gemini", "text", None),
        ("folders.claude", "Thư mục Claude", "text", None),
        ("folders.flow", "Thư mục Flow", "text", None),
        ("folders.workflows", "Mẫu workflow", "text", None),
        ("folders.temp", "Thư mục tạm", "text", None),
        ("folders.logs", "Nhật ký", "text", None),
        ("folders.error_shots", "Ảnh lỗi", "text", None),
    ]
    UI = [
        ("ui.theme", "Chế độ", "choice", ["dark", "light"]),
        ("ui.accent", "Màu nhấn", "text", None),
        ("ui.background", "Màu nền (trống = theo chế độ)", "text", None),
        ("ui.foreground", "Màu chữ (trống = theo chế độ)", "text", None),
        ("ui.font_size", "Cỡ chữ", "int", None),
    ]
    FLOW = [
        ("flow.model", "Model mặc định", "choice",
         ["Veo 3.1 - Lite", "Veo 3.1 - Fast", "Veo 3.1 - Quality",
          "Nano Banana 2", "Nano Banana Pro", "Omni Flash"]),
        ("flow.aspect_ratio", "Khung hình (node Flow Fast)", "choice",
         ["16:9", "9:16", "1:1"]),
        ("flow.api_concurrency", "Số job song song / profile (node Flow Fast)", "int", None),
        ("flow.api_max_attempts", "Số lần gửi lại một prompt (node Flow Fast)", "int", None),
        ("flow.api_download_attempts",
         "Số lượt tải lại khi media chưa sẵn sàng (node Flow Fast)", "int", None),
        ("flow.api_job_timeout_seconds",
         "Bỏ một job Flow im lặng sau (giây, node Flow Fast)", "float", None),
        ("flow.concurrency", "Concurrency trong tool/profile", "int", None),
        ("flow.page_delay_seconds", "Delay kỹ thuật sau thao tác (giây)", "float", None),
        ("flow.random_step_delay_min_seconds", "Random delay mỗi bước - MIN (giây)", "float", None),
        ("flow.random_step_delay_max_seconds", "Random delay mỗi bước - MAX (giây)", "float", None),
        ("flow.check_interval_seconds", "Chu kỳ kiểm tra (giây)", "float", None),
        ("flow.download_grace_seconds", "Chờ download muộn (giây)", "float", None),
        ("flow.navigation_timeout_seconds", "Timeout điều hướng (giây)", "float", None),
        ("flow.window_scale", "Window scale", "float", None),
        ("flow.window_size", "Window size", "text", None),
        ("flow.skip_proxy_check", "Bỏ kiểm tra proxy GPM", "bool", None),
        ("flow.create_new_project", "Tạo project mới", "bool", None),
        ("flow.reuse_tool_id", "Dùng tool ID đã nhớ", "bool", None),
        ("flow.require_all_outputs", "Bắt buộc đủ file", "bool", None),
        ("flow.close_profile_after_done", "Đóng profile sau khi xong", "bool", None),
        ("flow.setup_timeout_seconds",
         "Timeout chuẩn bị Flow trước khi mở lại profile (giây)", "float", None),
        ("flow.max_profile_restarts",
         "Số lần đóng hẳn + mở lại profile khi lỗi", "int", None),
        ("flow.redistribute_missing",
         "Chia phần thiếu cho profile còn sống", "bool", None),
        ("flow.handoff_stall_seconds",
         "Chuyển việc cho profile rảnh khi kẹt quá (giây, 0 = tắt)", "float", None),
        ("flow.stall_busy_multiplier",
         "Hoãn recovery gấp mấy lần khi tool còn job đang chạy (1 = tắt)",
         "float", None),
        ("flow.stall_rotate_before_reload",
         "Kẹt thì đổi IP trước, không reload trang đang chạy", "bool", None),
        ("flow.fail_streak_rotate",
         "Bao nhiêu job lỗi liên tiếp thì đổi IP (0 = tắt)", "int", None),
        ("flow.stall_reload_page",
         "Cho phép reload trang Flow khi đổi IP không ăn thua", "bool", None),
        ("flow.stall_requeue_in_place",
         "Job treo thì nạp lại danh sách vào tool đang mở", "bool", None),
        ("flow.stall_vpn_timeout_seconds",
         "Bỏ qua bậc đổi IP nếu quá (giây)", "float", None),
        ("flow.max_stall_recoveries",
         "Trần số lần can thiệp liên tiếp: đổi IP/reload (0 = không giới hạn)",
         "int", None),
        ("flow.min_media_kb",
         "Video nhỏ hơn (KB) = hỏng: xoá và chạy lại (0 = tắt)", "int", None),
        ("flow.min_image_kb",
         "Ảnh nhỏ hơn (KB) = hỏng: xoá và chạy lại (0 = tắt)", "int", None),
        ("flow.remove_watermark",
         "Xoá watermark Gemini khỏi ảnh trước khi lưu (chỉ model ảnh)",
         "bool", None),
        ("flow.media_sweep_seconds",
         "Chu kỳ soi thư mục tìm media hỏng (giây, 0 = tắt)", "float", None),
        ("flow.prompt_mode", "Cách đọc prompt", "choice", ["lines", "packets"]),
        ("flow.chunk_prompts",
         "Mỗi lượt giao cho profile bao nhiêu prompt (0 = tự chia)", "int", None),
        ("flow.keep_tool_warm",
         "Giữ tab Flow ấm giữa hai lô (lô sau nạp thẳng vào dự án đang mở)",
         "bool", None),
        ("flow.idle_close_grace_seconds",
         "Profile hết việc chờ thêm (giây) rồi mới đóng", "float", None),
        ("flow.profile_start_stagger_seconds",
         "Giãn cách mở từng profile lúc khởi động (giây)", "float", None),
        ("flow.profile_reopen_delay_seconds",
         "Chờ trước khi mở lại một profile (giây)", "float", None),
        ("flow.cdp_recycle_failures",
         "Bao nhiêu lần nối CDP hỏng liên tiếp thì coi cổng là chết", "int", None),
        ("flow.max_handoff_rounds",
         "Trần số vòng một prompt được chuyền sang profile khác", "int", None),
        ("flow.persistent_recovery",
         "Bật vòng bền bỉ ở cuối node Flow (viết lại prompt + mở lại profile)",
         "bool", None),
        ("flow.max_recovery_rounds",
         "Trần số vòng bền bỉ (0 = lặp tới khi đủ output)", "int", None),
        ("flow.recovery_close_wait_seconds",
         "Chờ giữa lúc đóng hết profile và lúc mở lại (giây)", "float", None),
        ("flow.recovery_ip_rotations",
         "Số lượt chạy lại có ép đổi IP trong mỗi vòng bền bỉ", "int", None),
        ("flow.api_tail_retry_once",
         "Flow Fast: gom phần thiếu và thử lại đúng một lượt bằng API",
         "bool", None),
    ]

    EDIT = [
        ("edit.project_dir", "Thư mục chứa EDIT.py + edit_cli.py", "text", None),
        ("edit.python", "Python chạy edit_cli (trống = 'python' theo PATH; cần PyQt6)",
         "text", None),
        ("edit.script", "Script CLI", "text", None),
        ("edit.music_library", "Kho nhạc nền mặc định toàn ứng dụng (ID = tên file)",
         "text", None),
        ("edit.sfx_library", "Kho SFX mặc định toàn ứng dụng (ID = tên file)",
         "text", None),
        ("edit.dry_run", "Chạy thử: tạo mp4 giả (không render đầy đủ)", "bool", None),
        ("edit.transition_enabled", "Bật chuyển cảnh mờ mặc định", "bool", None),
        ("edit.fade_seconds", "Độ dài chuyển cảnh (giây)", "float", None),
        ("edit.encoder_mode", "Encoder mặc định", "choice", ["auto", "nvenc", "x264"]),
        ("edit.quality", "Chất lượng (CRF/CQ — số nhỏ = nét hơn, file nặng hơn)",
         "int", None),
        ("edit.audio_mode", "Audio mặc định", "choice", ["auto", "aac"]),
        ("edit.zoom_percent", "Zoom khung hình (%)", "float", None),
        ("edit.music_volume", "Âm lượng nhạc nền (1.0 = giữ nguyên)", "float", None),
        ("edit.sfx_volume", "Âm lượng SFX (1.0 = giữ nguyên)", "float", None),
        ("edit.image_motion", "Ảnh tĩnh có zoom/pan nhẹ (Ken Burns)", "bool", None),
        ("edit.image_motion_amount",
         "Biên độ chuyển động ảnh (0.12 = phóng lên 112%)", "float", None),
        ("edit.keep_render_base",
         "Giữ bản render chưa có nhạc/SFX/logo để hậu kỳ lại cho nhanh",
         "bool", None),
    ]

    # Hàng đợi đăng dùng các số này theo TỪNG kênh (profile), không phải cho
    # toàn bộ app. 1 + 1 là nếp an toàn: mỗi ngày một video dài và một Short.
    # Để 0 chỉ khi chủ kênh thật sự muốn tắt trần của loại video đó.
    YOUTUBE = [
        ("youtube.max_long_per_day", "Video dài tối đa / kênh / ngày (0 = không giới hạn)",
         "int", None),
        ("youtube.max_short_per_day", "Short tối đa / kênh / ngày (0 = không giới hạn)",
         "int", None),
        ("youtube.max_spread_days", "Tối đa số ngày tự trải lịch", "int", None),
    ]

    # Nuôi kênh: chỉ những con số ĐƠN. Các cặp (min, max) có tab riêng bên dưới
    # vì một ô SpinBox không diễn tả nổi một khoảng.
    NURTURE = [
        ("nurture.enabled", "Bật vòng nuôi kênh", "bool", None),
        ("nurture.poll_seconds", "Chu kỳ quét kênh tới lượt (giây)", "float", None),
        ("nurture.max_parallel_channels", "Số profile nuôi cùng lúc", "int", None),
        ("nurture.open_retries", "Mở lại profile lỗi tối đa mấy lượt", "int", None),
        ("nurture.keywords_per_batch", "Số từ khoá Groq sinh mỗi mẻ", "int", None),
        ("nurture.piggyback_when_busy",
         "Profile đang chạy workflow thì nuôi trên tab riêng", "bool", None),
        ("nurture.require_login",
         "Kiểm tra profile còn đăng nhập trước khi tốn cả phiên", "bool", None),
        ("nurture.disable_when_signed_out",
         "Phát hiện đăng xuất thì tắt kênh đó đi", "bool", None),
        ("nurture.vpn_off", "Tắt Urban VPN trước mỗi phiên nuôi", "bool", None),
        ("nurture.headful_debug", "Ghi log chi tiết từng bước", "bool", None),
    ]

    def __init__(self, cfg: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.setWindowTitle("Cài đặt")
        self.setMinimumSize(720, 560)
        self.resize(960, 760)
        self._refs: dict[str, tuple] = {}

        root = QVBoxLayout(self)
        tabs = QTabWidget()
        tabs.setUsesScrollButtons(True)
        # Tab khoá đứng ngay sau GPM: đó là thứ người dùng phải nhập trước khi
        # bất cứ node nào chạy được, không phải thứ đi tìm ở cuối danh sách.
        tabs.addTab(self._form_tab(self.GPM), "GPM")
        tabs.addTab(self._keys_tab(), "🔑 Khoá API")
        tabs.addTab(self._form_tab(self.EXEC), "Thực thi")
        tabs.addTab(self._threads_tab(), "Số luồng")
        tabs.addTab(self._form_tab(self.FOLDERS), "Thư mục")
        tabs.addTab(self._form_tab(self.UI), "Giao diện")
        tabs.addTab(self._flow_tab(), "Flow")
        tabs.addTab(self._vpn_tab(), "Urban VPN")
        self.voice_tab = VoiceTab(cfg, self)
        tabs.addTab(self.voice_tab, "Voice")
        tabs.addTab(self._form_tab(self.EDIT), "Edit")
        tabs.addTab(self._form_tab(self.YOUTUBE), "YouTube")
        tabs.addTab(self._groq_tab(), "Groq (model)")
        tabs.addTab(self._nurture_tab(), "Nuôi kênh")
        tabs.addTab(self._roles_tab(), "Vai trò profile")
        root.addWidget(tabs)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _form_tab(self, fields, *, scroll: bool = True) -> QWidget:
        """Một tab = một QFormLayout dựng từ bảng khai báo ở đầu lớp.

        Luôn bọc trong QScrollArea: tab Flow đã hơn năm chục dòng, không bọc
        thì những ô cuối bị đẩy ra ngoài màn hình và coi như không tồn tại.
        """
        w = QWidget()
        form = QFormLayout(w)
        # Nhãn dài thì tự rơi xuống dòng riêng thay vì đẩy cả cột ô nhập ra
        # ngoài viewport — vài nhãn ở tab Flow dài hơn cả nửa cửa sổ.
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        for path, label, kind, options in fields:
            val = _get(self.cfg, path)
            widget = self._make(kind, val, options)
            self._refs[path] = (widget, kind)
            form.addRow(label, widget)
        if not scroll:
            return w
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(w)
        return area


    def _flow_tab(self) -> QWidget:
        """Bảng khai báo thường + hai bảng tra ``videoModelKey`` của Google.

        Google đổi khoá thật của một model là mọi lượt gọi API trả 404, và
        cách sửa duy nhất trước đây là mở ``config/settings.json` ra gõ tay.
        """
        w = QWidget()
        root = QVBoxLayout(w)
        root.addWidget(self._form_tab(self.FLOW, scroll=False))

        box = QGroupBox("Khoá model thật của Google — đè lên bảng mặc định")
        box.setToolTip(
            "Mỗi dòng một cặp 'Tên hiện trong app: khoá thật'. Để trống là "
            "dùng bảng mặc định trong app/automation/platforms/flow_api.py.\n"
            "Lấy khoá thật ở flow.projectInitialData -> modelConfig (mở một dự "
            "án Flow rồi đọc lưu lượng, không tốn quota), hoặc bằng "
            "tools/sniff_flow_model_keys.py.")
        form = QFormLayout(box)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self._flow_model_keys = QTextEdit()
        self._flow_model_keys.setPlainText(
            "\n".join(f"{k}: {v}" for k, v in self.cfg.flow.model_keys.items()))
        self._flow_model_keys.setPlaceholderText("Veo 3.1 - Lite: veo_3_1_lite")
        self._flow_model_keys.setMaximumHeight(90)
        form.addRow("Model video (videoModelKey)", self._flow_model_keys)
        self._flow_image_keys = QTextEdit()
        self._flow_image_keys.setPlainText(
            "\n".join(f"{k}: {v}" for k, v in self.cfg.flow.image_model_keys.items()))
        self._flow_image_keys.setPlaceholderText("Nano Banana Pro: imagen_...")
        self._flow_image_keys.setMaximumHeight(90)
        form.addRow("Model ảnh (imageModelName)", self._flow_image_keys)
        root.addWidget(box)
        root.addStretch(1)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(w)
        return area

    # ── tab "Khoá API" ───────────────────────────────────────────────────
    # Mọi thứ phải NHẬP TAY nằm ở đây. Khoá Groq thật sự sống trong settings.ini
    # của dự án VOICE (mã hoá DPAPI) vì đó là file ``voice_cli.py`` đọc lúc chạy.
    def _keys_tab(self) -> QWidget:
        groq = self.cfg.groq
        w = QWidget()
        root = QVBoxLayout(w)

        intro = QLabel(
            "Hai nhóm khoá dưới đây là toàn bộ thứ phải nhập tay. GPT / Gemini "
            "/ Claude / Flow chạy bằng trình duyệt trong profile GPM nên "
            "<b>không cần khoá</b> — chỉ cần profile đó đã đăng nhập sẵn.")
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.RichText)
        intro.setObjectName("Dim")
        root.addWidget(intro)

        self._voice_ini_note = QLabel()
        self._voice_ini_note.setWordWrap(True)
        self._voice_ini_note.setObjectName("Dim")

        # -- GPT: node Voice dùng để nhận diện ngôn ngữ ---------------------
        gpt_box = QGroupBox("GPT — node Voice chọn giọng theo ngôn ngữ")
        gpt_form = QFormLayout(gpt_box)
        gpt_hint = QLabel(
            "Node Voice để <b>Chế độ giọng = auto</b> sẽ dùng trực tiếp node "
            "GPT qua profile GPM đã đăng nhập để nhận diện ngôn ngữ rồi chọn "
            "giọng yêu thích phù hợp. Không gọi Gemini API và không cần API key.")
        gpt_hint.setWordWrap(True)
        gpt_hint.setTextFormat(Qt.RichText)
        gpt_form.addRow(gpt_hint)
        root.addWidget(gpt_box)

        # -- Groq: phụ đề SRT + nuôi kênh -----------------------------------
        groq_box = QGroupBox("Groq — phụ đề SRT + Nuôi kênh")
        groq_form = QFormLayout(groq_box)
        groq_form.setRowWrapPolicy(QFormLayout.WrapLongRows)

        # QTextEdit(text) hiểu chuỗi truyền vào là HTML: mỗi xuống dòng biến
        # thành một dấu cách, nên một danh sách nhiều khoá quay lại thành MỘT
        # khoá vô nghĩa ngay khi bấm Lưu. Mọi ô nhiều dòng ở đây phải nạp bằng
        # setPlainText().
        self._voice_groq_keys = QTextEdit()
        self._voice_groq_keys.setPlainText("\n".join(voice_store.split_keys(
            voice_store.read_secret(self.cfg, voice_store.GROQ_KEYS))))
        self._voice_groq_keys.setPlaceholderText("gsk_… (mỗi dòng một khoá)")
        self._voice_groq_keys.setMaximumHeight(80)
        self._voice_groq_keys.setToolTip(
            "Khoá lưu trong settings.ini của VOICE — đúng chỗ node Voice/SRT "
            "lấy khoá. Sửa ở đây là sửa luôn cho app VOICE, không có bản sao "
            "thứ hai để lệch.")
        groq_form.addRow("Khoá Groq (chung với VOICE)", self._voice_groq_keys)

        self._groq_use_voice = QCheckBox("Nuôi kênh dùng lại khoá Groq ở trên")
        self._groq_use_voice.setChecked(bool(groq.use_voice_keys))
        self._groq_use_voice.setToolTip(
            "Tắt đi thì phần nuôi kênh CHỈ dùng khoá nhập thêm bên dưới — chọn "
            "thế nếu muốn tách hẳn quota nuôi kênh khỏi quota làm phụ đề.")
        self._groq_use_voice.stateChanged.connect(lambda _s: self._refresh_key_status())
        groq_form.addRow("", self._groq_use_voice)

        self._groq_keys = QTextEdit()
        self._groq_keys.setPlainText("\n".join(groq.api_keys))
        self._groq_keys.setPlaceholderText("gsk_… (mỗi dòng một khoá)")
        self._groq_keys.setMaximumHeight(80)
        self._groq_keys.setToolTip(
            "Khoá THÊM cho phần nuôi kênh, cộng vào khoá của VOICE. Nhiều khoá "
            "thì mỗi lượt gọi xoay sang khoá khác, gặp 429 là nhảy khoá ngay "
            "thay vì ngồi chờ.")
        groq_form.addRow("Khoá thêm — Nuôi kênh", self._groq_keys)

        self._voice_srt_model = QLineEdit(
            voice_store.read_plain(self.cfg, voice_store.GROQ_MODEL)
            or self.cfg.voice.srt_model)
        self._voice_srt_model.setToolTip(
            "Model Whisper dùng để dựng phụ đề. Ô này ghi vào settings.ini của "
            "VOICE; ô cùng tên trong tab Voice là mặc định phía PHÚT CHÓT.")
        groq_form.addRow("Model Whisper", self._voice_srt_model)

        self._groq_voice_path = QLineEdit(groq.voice_settings_path)
        self._groq_voice_path.setPlaceholderText(
            str(voice_keys.settings_path(self.cfg)))
        self._groq_voice_path.setToolTip(
            "Trống = <Cài đặt → Voice → thư mục dự án>/settings.ini")
        self._groq_voice_path.editingFinished.connect(self._refresh_key_status)
        groq_form.addRow("settings.ini của VOICE", self._groq_voice_path)

        self._groq_key_status = QLabel()
        self._groq_key_status.setWordWrap(True)
        groq_form.addRow("Trạng thái", self._groq_key_status)
        groq_form.addRow("", self._voice_ini_note)

        groq_hint = QLabel(
            'Lấy ở <a href="https://console.groq.com/keys">console.groq.com/keys</a>.')
        groq_hint.setTextFormat(Qt.RichText)
        groq_hint.setOpenExternalLinks(True)
        groq_hint.setObjectName("Dim")
        groq_form.addRow("", groq_hint)
        root.addWidget(groq_box)

        # -- Git: cùng một chỗ lưu với bảng "Đẩy lên Git" -------------------
        git_box = QGroupBox("Git — sao lưu cả dự án")
        git_box.setToolTip(
            "Cùng dữ liệu với bảng 'Đẩy lên Git' trên thanh công cụ (mục 'git' "
            "trong settings.json), chỉ là chỗ nhập thứ hai cho tiện. Việc đẩy "
            "vẫn phải bấm nút ở bảng đó.")
        git_form = QFormLayout(git_box)
        self._git_remote = QLineEdit(self.cfg.git.remote_url)
        self._git_remote.setPlaceholderText(
            "https://github.com/<tài-khoản>/<tên-kho>.git")
        git_form.addRow("Địa chỉ kho", self._git_remote)
        self._git_branch = QLineEdit(self.cfg.git.branch)
        git_form.addRow("Nhánh", self._git_branch)
        self._git_name = QLineEdit(self.cfg.git.user_name)
        git_form.addRow("Tên tác giả", self._git_name)
        self._git_email = QLineEdit(self.cfg.git.user_email)
        git_form.addRow("Email tác giả", self._git_email)
        self._git_token = QLineEdit(self.cfg.git.token_plain())
        self._git_token.setEchoMode(QLineEdit.Password)
        self._git_token.setPlaceholderText("ghp_… (để trống = Credential Manager)")
        self._git_token.setToolTip(
            "Personal Access Token quyền 'repo'. Mã hoá bằng DPAPI trước khi "
            "ghi; lúc đẩy đi qua biến môi trường, không nằm trong .git/config.")
        show_token = QCheckBox("Hiện token")
        show_token.stateChanged.connect(
            lambda state: self._git_token.setEchoMode(
                QLineEdit.Normal if state else QLineEdit.Password))
        git_form.addRow("Token", self._git_token)
        git_form.addRow("", show_token)
        root.addWidget(git_box)
        root.addStretch(1)

        self._refresh_key_status()
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(w)
        return area

    def _groq_tab(self) -> QWidget:
        groq = self.cfg.groq
        w = QWidget()
        root = QVBoxLayout(w)

        intro = QLabel(
            "Khoá Groq nằm ở tab 🔑 Khoá API. Đây chỉ là phần chọn model và "
            "tinh chỉnh lượt gọi cho phần Nuôi kênh.")
        intro.setWordWrap(True)
        intro.setObjectName("Dim")
        root.addWidget(intro)

        # -- model ----------------------------------------------------------
        models_box = QGroupBox("Model — mỗi lượt gọi bốc ngẫu nhiên một cái")
        models_layout = QVBoxLayout(models_box)
        self._groq_models = QTextEdit()
        self._groq_models.setPlainText("\n".join(groq.models))
        self._groq_models.setPlaceholderText("openai/gpt-oss-120b")
        self._groq_models.setToolTip(
            "Bốc NGẪU NHIÊN một model trong danh sách này mỗi lượt — vừa đúng "
            "yêu cầu 'model bất kỳ', vừa làm văn phong comment đỡ rập khuôn.")
        models_layout.addWidget(self._groq_models)

        fetch_row = QHBoxLayout()
        fetch_btn = QPushButton("⟳ Lấy danh sách model từ Groq")
        fetch_btn.setToolTip(
            "Hỏi thẳng tài khoản Groq xem đang dùng được model nào. Gõ tay sai "
            "một ký tự thì lượt gọi trả 404 và phần nuôi lặng lẽ bỏ comment.")
        fetch_btn.clicked.connect(self._fetch_groq_models)
        fetch_row.addWidget(fetch_btn)
        self._groq_model_status = QLabel()
        self._groq_model_status.setWordWrap(True)
        fetch_row.addWidget(self._groq_model_status, 1)
        models_layout.addLayout(fetch_row)
        root.addWidget(models_box)

        other = QFormLayout()
        self._groq_base = QLineEdit(groq.base_url)
        other.addRow("Base URL", self._groq_base)
        self._groq_temp = QDoubleSpinBox()
        self._groq_temp.setRange(0.0, 2.0)
        self._groq_temp.setSingleStep(0.05)
        self._groq_temp.setValue(float(groq.temperature))
        other.addRow("Temperature", self._groq_temp)
        self._groq_max_tokens = QSpinBox()
        self._groq_max_tokens.setRange(16, 32_000)
        self._groq_max_tokens.setValue(int(groq.max_tokens))
        other.addRow("Max tokens mỗi lượt gọi", self._groq_max_tokens)
        self._groq_timeout = QDoubleSpinBox()
        self._groq_timeout.setRange(1.0, 600.0)
        self._groq_timeout.setDecimals(1)
        self._groq_timeout.setSuffix(" giây")
        self._groq_timeout.setValue(float(groq.timeout))
        other.addRow("Timeout", self._groq_timeout)
        self._groq_retries = QSpinBox()
        self._groq_retries.setRange(0, 20)
        self._groq_retries.setValue(int(groq.retries))
        other.addRow("Số lần thử lại", self._groq_retries)
        root.addLayout(other)
        root.addStretch(1)
        return w

    def _probe_config(self) -> AppConfig:
        """Bản sao cấu hình mang giá trị ĐANG GÕ trên form.

        Nút "lấy model" và dòng trạng thái phải phản ánh thứ người dùng vừa
        sửa, chứ không phải thứ đã lưu lần trước — nếu không thì bấm thử một
        đường dẫn mới luôn cho ra kết quả cũ.
        """
        probe = self.cfg.model_copy(deep=True)
        probe.groq.use_voice_keys = self._groq_use_voice.isChecked()
        probe.groq.voice_settings_path = self._groq_voice_path.text().strip()
        probe.groq.api_keys = _lines(self._groq_keys.toPlainText())
        # Tab Groq dựng SAU tab Khoá API, nên lúc dòng trạng thái chạy lần đầu
        # ô Base URL còn chưa tồn tại.
        base = getattr(self, "_groq_base", None)
        if base is not None:
            probe.groq.base_url = base.text().strip() or probe.groq.base_url
        voice_dir = getattr(getattr(self, "voice_tab", None), "_project_dir", None)
        if voice_dir is not None:
            probe.voice.project_dir = (voice_dir.text().strip()
                                       or probe.voice.project_dir)
        return probe

    def _refresh_key_status(self) -> None:
        probe = self._probe_config()
        self._groq_voice_path.setPlaceholderText(str(voice_keys.settings_path(probe)))
        try:
            text = voice_keys.describe(probe)
        except Exception as exc:  # noqa: BLE001
            text = f"Không kiểm tra được: {exc}"
        self._groq_key_status.setText(text)
        self._groq_key_status.setStyleSheet(
            "color:#22c55e" if text.startswith("Đã lấy") else "color:#f59e0b")
        # Nói thẳng khoá được cất ở file nào: người dùng sửa khoá ở đây rồi mở
        # app VOICE thấy khoá đổi theo thì mới hiểu vì sao — và ngược lại.
        # Đường dẫn đầy đủ nằm ở ô "settings.ini của VOICE" ngay trên: nhét nó
        # vào đây nữa thì cả tab phải rộng bằng đường dẫn (một chuỗi không có
        # chỗ nào để xuống dòng), và mọi ô khác bị đẩy ra ngoài màn hình.
        self._voice_ini_note.setText(
            "Khoá Groq được mã hoá bằng DPAPI rồi ghi vào chính "
            "settings.ini của VOICE (ô ngay trên) — dùng chung với app VOICE. "
            "Đang mở app VOICE thì đóng nó trước khi lưu, không thì bên nào "
            "lưu sau đè bên kia.")
        self._voice_ini_note.setToolTip(str(voice_store.settings_path(probe)))

    def _fetch_groq_models(self) -> None:
        from app.nurture.groq_client import GroqClient, GroqError
        try:
            models = GroqClient(self._probe_config()).list_models()
        except GroqError as exc:
            self._groq_model_status.setText(str(exc))
            self._groq_model_status.setStyleSheet("color:#ef4444")
            return
        except Exception as exc:  # noqa: BLE001
            self._groq_model_status.setText(f"Lỗi: {exc}")
            self._groq_model_status.setStyleSheet("color:#ef4444")
            return
        if not models:
            self._groq_model_status.setText(
                "Groq không trả về model chat nào cho tài khoản này.")
            self._groq_model_status.setStyleSheet("color:#f59e0b")
            return
        # Giữ lại những model đang dùng nếu Groq vẫn còn phục vụ chúng, rồi
        # bổ sung phần mới — người dùng đã chọn lọc thì đừng xoá trắng hộ họ.
        current = _lines(self._groq_models.toPlainText())
        merged = [m for m in current if m in models]
        merged += [m for m in models if m not in merged]
        self._groq_models.setPlainText("\n".join(merged))
        self._groq_model_status.setText(
            f"Đã lấy {len(models)} model chat (bỏ qua guard/whisper/tts).")
        self._groq_model_status.setStyleSheet("color:#22c55e")

    # (nhãn, đường dẫn cấu hình, bước nhảy, số chữ số thập phân)
    NURTURE_RANGES = [
        ("Nuôi mỗi tài khoản bao lâu (phút)", "nurture.session_minutes", 5.0, 0),
        ("Xem mỗi video bao nhiêu giây (0 = theo %)", "nurture.watch_seconds", 5.0, 0),
        ("Số video mỗi phiên", "nurture.videos_per_session", 1.0, 0),
        ("Nghỉ giữa hai phiên (phút)", "nurture.rest_minutes", 5.0, 0),
        ("Xem bao nhiêu % độ dài video", "nurture.watch_percent", 0.05, 2),
        ("Chặn thời lượng xem (giây)", "nurture.watch_seconds_cap", 15.0, 0),
        ("Nghỉ ngẫu nhiên mỗi thao tác (giây)", "nurture.step_delay", 0.1, 2),
        ("Số lần vuốt ở trang kết quả", "nurture.scroll_rounds", 1.0, 0),
    ]
    NURTURE_CHANCES = [
        ("Tỷ lệ đi comment", "nurture.comment_chance"),
        ("Tỷ lệ bấm like", "nurture.like_chance"),
        ("Tỷ lệ đăng ký kênh", "nurture.subscribe_chance"),
        ("Tỷ lệ vuốt vu vơ khi đang xem", "nurture.idle_scroll_chance"),
    ]

    def _nurture_tab(self) -> QWidget:
        w = QWidget()
        root = QVBoxLayout(w)
        root.addWidget(self._form_tab(self.NURTURE, scroll=False))

        # Mọi thứ ở đây là KHOẢNG chứ không phải hằng số: xem video nào cũng
        # đúng 7 phút, vuốt đúng 5 lần là chân dung của máy.
        ranges = QGroupBox("Nhịp người — mỗi lượt bốc ngẫu nhiên trong khoảng")
        form = QFormLayout(ranges)
        self._nurture_ranges: dict[str, tuple] = {}
        for label, path, step, decimals in self.NURTURE_RANGES:
            low, high = _get(self.cfg, path)
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            widgets = []
            for value in (low, high):
                spin = QDoubleSpinBox()
                spin.setRange(0.0, 100_000.0)
                spin.setDecimals(int(decimals))
                spin.setSingleStep(float(step))
                spin.setValue(float(value))
                widgets.append(spin)
                line.addWidget(spin)
            line.insertWidget(1, QLabel("→"))
            self._nurture_ranges[path] = tuple(widgets)
            form.addRow(label, row)
        root.addWidget(ranges)

        chances = QGroupBox("Xác suất (0 = không bao giờ, 1 = luôn luôn)")
        chance_form = QFormLayout(chances)
        self._nurture_chances: dict[str, QDoubleSpinBox] = {}
        for label, path in self.NURTURE_CHANCES:
            spin = QDoubleSpinBox()
            spin.setRange(0.0, 1.0)
            spin.setDecimals(2)
            spin.setSingleStep(0.01)
            spin.setValue(float(_get(self.cfg, path)))
            self._nurture_chances[path] = spin
            chance_form.addRow(label, spin)
        root.addWidget(chances)
        root.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(w)
        return scroll

    def _threads_tab(self) -> QWidget:
        """Trần song song: bao nhiêu MỤC, và bao nhiêu node mỗi loại.

        Bảng loại node dựng thẳng từ registry ``app/nodes/``, nên thả thêm một
        file node vào đó là nó tự có một dòng ở đây — không phải sửa hộp thoại.
        """
        from app.engine.concurrency import default_limits
        from app.nodes import registry

        w = QWidget()
        root = QVBoxLayout(w)

        intro = QLabel(
            "Sơ đồ trong MỘT mục vốn đã chạy song song: node nào đủ đầu vào là "
            "chạy ngay. Hai ô dưới đây mở rộng ra toàn app.\n"
            "0 = KHÔNG GIỚI HẠN ở mọi ô.")
        intro.setWordWrap(True)
        intro.setObjectName("Dim")
        root.addWidget(intro)

        items_box = QGroupBox("Mục")
        items_form = QFormLayout(items_box)
        self._threads_items = QSpinBox()
        self._threads_items.setRange(0, 999)
        self._threads_items.setSpecialValueText("∞ (chạy hết một lượt)")
        self._threads_items.setValue(int(self.cfg.concurrency.max_items or 0))
        self._threads_items.setToolTip(
            "Bấm 'Chạy tất cả' (hoặc 'Chạy mục chọn') thì chừng này mục chạy "
            "cùng lúc; mục nào xong là mục kế tiếp trong hàng đợi vào thay chỗ "
            "ngay.\nĐặt 1 = chạy lần lượt như bản cũ.")
        items_form.addRow("Số mục chạy cùng lúc", self._threads_items)
        root.addWidget(items_box)

        defaults = default_limits()
        saved = dict(self.cfg.concurrency.node_limits or {})

        # Gom theo khoá trần: Flow công cụ + Flow Fast là MỘT dòng, vì chúng
        # dùng chung một suất (cùng ``family="flow"``).
        labels_by_key: dict[str, list[str]] = {}
        heavy_keys: set[str] = set()
        for spec in registry.all_specs():
            key = spec.concurrency_key or spec.family or spec.type
            labels_by_key.setdefault(key, []).append(spec.label)
            if spec.is_platform or spec.max_parallel:
                heavy_keys.add(key)

        self._threads_limits: dict[str, QSpinBox] = {}

        def add_rows(form: QFormLayout, keys: list[str]) -> None:
            form.setRowWrapPolicy(QFormLayout.WrapLongRows)
            for key in sorted(keys, key=lambda k: labels_by_key[k][0].lower()):
                default = int(defaults.get(key, 0))
                spin = QSpinBox()
                spin.setRange(0, 999)
                spin.setSpecialValueText("∞ (không giới hạn)")
                spin.setValue(int(saved.get(key, default) or 0))
                spin.setToolTip(
                    "Mặc định của loại node này: "
                    f"{default or '∞ (không giới hạn)'}")
                self._threads_limits[key] = spin
                form.addRow(" + ".join(dict.fromkeys(labels_by_key[key])), spin)

        heavy_box = QGroupBox(
            "Node nền tảng & việc nặng — trần tính trên TOÀN APP, "
            "cộng dồn qua mọi mục đang chạy")
        heavy_box.setToolTip(
            "GPT/Gemini để ∞: mỗi node chỉ tốn một tab trong profile đã mở.\n"
            "Claude mặc định 5 vì nó siết rate-limit theo tài khoản.\n"
            "Flow / Voice / Ghép video để 1: chúng ăn hết GPU, encoder hoặc "
            "toàn bộ profile — chạy hai cái một lúc chậm hơn chạy lần lượt.")
        add_rows(QFormLayout(heavy_box), sorted(heavy_keys))
        root.addWidget(heavy_box)

        light_keys = [key for key in labels_by_key if key not in heavy_keys]
        light_box = QGroupBox("Node nhẹ — hiếm khi cần siết")
        light_box.setToolTip(
            "Đọc file, chia/gộp/lọc văn bản, đổi tên… chạy trong tích tắc và "
            "không mở trình duyệt nào. Để ∞ trừ khi có lý do rất cụ thể.")
        add_rows(QFormLayout(light_box), light_keys)
        root.addWidget(light_box)
        root.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(w)
        return scroll

    def _vpn_tab(self) -> QWidget:
        settings = self.cfg.urban_vpn_rotation
        w = QWidget()
        root = QVBoxLayout(w)

        form_box = QGroupBox("VPN recovery khi Flow bị đứng")
        form = QFormLayout(form_box)

        self._vpn_enabled = QCheckBox()
        self._vpn_enabled.setChecked(bool(settings.enabled))
        form.addRow("Bật xoay IP khi profile bị đứng", self._vpn_enabled)

        self._vpn_stall_timeout = QSpinBox()
        self._vpn_stall_timeout.setRange(30, 86_400)
        self._vpn_stall_timeout.setSuffix(" giây")
        self._vpn_stall_timeout.setValue(max(30, int(settings.stall_timeout_seconds)))
        form.addRow("Không có video mới thì recovery", self._vpn_stall_timeout)

        self._vpn_mode = QComboBox()
        self._vpn_mode.addItems(["sequential", "random"])
        self._vpn_mode.setCurrentText(str(settings.mode))
        form.addRow("Mode", self._vpn_mode)

        self._vpn_verify = QCheckBox()
        self._vpn_verify.setChecked(bool(settings.verify_ip))
        form.addRow("Verify IP", self._vpn_verify)

        self._vpn_retries = QSpinBox()
        self._vpn_retries.setRange(1, 20)
        self._vpn_retries.setValue(max(1, int(settings.max_retries)))
        form.addRow("Max retries", self._vpn_retries)

        self._vpn_failure = QComboBox()
        self._vpn_failure.addItems(["continue_flow", "skip_profile"])
        self._vpn_failure.setCurrentText(str(settings.failure_behavior))
        form.addRow("VPN failure behavior", self._vpn_failure)

        self._vpn_off_after_item = QCheckBox()
        self._vpn_off_after_item.setChecked(bool(settings.off_after_item))
        self._vpn_off_after_item.setToolTip(
            "Chạy xong một mục là tắt VPN trên mọi profile mục đó đã dùng, nên "
            "lần chạy sau (và lúc bạn tự mở profile) đi bằng IP thật. "
            "Lượt đăng YouTube không tính: nó tự tắt VPN ngay trước khi upload.")
        form.addRow("Xong mục thì tắt VPN", self._vpn_off_after_item)
        root.addWidget(form_box)

        countries_box = QGroupBox(
            f"Countries ({len(DEFAULT_VPN_COUNTRIES)} quốc gia — xếp theo thứ tự ưu tiên xoay)")
        countries_box.setToolTip(
            "Chế độ sequential đi lần lượt từ trên xuống: nhóm nổi tiếng trung bình\n"
            "(Colombia, Argentina, Ecuador…) trước, US/UK/Germany/Japan ở cuối.")
        countries_layout = QGridLayout(countries_box)
        enabled_countries = set(settings.countries)
        self._vpn_country_checks = {}
        for index, country in enumerate(DEFAULT_VPN_COUNTRIES):
            check = QCheckBox(country)
            check.setChecked(country in enabled_countries)
            self._vpn_country_checks[country] = check
            countries_layout.addWidget(check, index // 2, index % 2)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(countries_box)
        root.addWidget(scroll, 1)
        return w

    def _make(self, kind, val, options):
        if kind == "int":
            w = QSpinBox()
            w.setRange(0, 1_000_000)
            w.setValue(int(val or 0))
            return w
        if kind == "float":
            w = QDoubleSpinBox()
            w.setRange(0, 100000)
            w.setDecimals(2)
            w.setValue(float(val or 0))
            return w
        if kind == "bool":
            w = QCheckBox()
            w.setChecked(bool(val))
            return w
        if kind == "choice":
            w = QComboBox()
            w.addItems(options or [])
            if val in (options or []):
                w.setCurrentText(str(val))
            return w
        return QLineEdit(str(val or ""))

    def _roles_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self._group_roles = QTextEdit()
        self._group_roles.setPlainText(
            "\n".join(f"{k}: {v}" for k, v in self.cfg.roles.by_group.items()))
        self._profile_roles = QTextEdit()
        self._profile_roles.setPlainText(
            "\n".join(f"{k}: {v}" for k, v in self.cfg.roles.by_profile.items()))
        self._default_role = QLineEdit(self.cfg.roles.default_role)
        form.addRow("Theo nhóm (nhóm: vai trò)", self._group_roles)
        form.addRow("Theo profile (tên/ID: các vai trò, cách nhau bằng dấu phẩy)",
                    self._profile_roles)
        form.addRow("Vai trò mặc định", self._default_role)
        return w

    @staticmethod
    def _parse_map(text: str) -> dict[str, str]:
        out = {}
        for line in text.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                if k.strip():
                    out[k.strip()] = v.strip()
        return out

    def _save_voice_keys(self) -> None:
        """Ghi khoá Groq vào settings.ini của VOICE, mã hoá bằng DPAPI.

        Chỉ ghi khi giá trị THỰC SỰ đổi: mỗi lần ghi là một lần mã hoá lại, và
        một lượt bấm Lưu vô hại không có lý do gì đụng vào file của app khác.
        """
        groq_keys = voice_store.split_keys(self._voice_groq_keys.toPlainText())
        # (khoá ini, giá trị mới, có mã hoá không, hàm so sánh với giá trị cũ)
        # Khoá Groq so sánh theo DANH SÁCH đã tách, không theo chuỗi thô: VOICE
        # có thể đã cất chúng cách nhau bằng dấu cách, còn ô nhập thì mỗi dòng
        # một khoá — so chuỗi thì lần bấm Lưu nào cũng ghi lại y hệt.
        plan = [
            (voice_store.GROQ_KEYS, "\n".join(groq_keys), True,
             lambda old, new: voice_store.split_keys(old) == groq_keys),
            (voice_store.GROQ_MODEL, self._voice_srt_model.text().strip(), False,
             lambda old, new: old == new),
        ]
        for name, value, secret, same in plan:
            try:
                current = (voice_store.read_secret(self.cfg, name) if secret
                           else voice_store.read_plain(self.cfg, name))
                if same(current, value):
                    continue
                if secret:
                    voice_store.write_secret(self.cfg, name, value)
                else:
                    voice_store.write_plain(self.cfg, name, value)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(
                    self, "Không lưu được khoá",
                    f"{name}: {exc}\n\nĐường dẫn: "
                    f"{voice_store.settings_path(self.cfg)}")

    def _save_git(self) -> None:
        """Token đi qua DPAPI y như bảng 'Đẩy lên Git' — cùng một chỗ lưu."""
        git = self.cfg.git
        git.remote_url = self._git_remote.text().strip()
        git.branch = self._git_branch.text().strip() or "main"
        git.user_name = self._git_name.text().strip()
        git.user_email = self._git_email.text().strip()
        token = self._git_token.text().strip()
        try:
            git.token = dpapi.protect(token) if token else ""
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Không mã hoá được token", str(exc))

    def accept(self) -> None:
        for path, (widget, kind) in self._refs.items():
            if kind == "int":
                _set(self.cfg, path, widget.value())
            elif kind == "float":
                _set(self.cfg, path, widget.value())
            elif kind == "bool":
                _set(self.cfg, path, widget.isChecked())
            elif kind == "choice":
                _set(self.cfg, path, widget.currentText())
            else:
                _set(self.cfg, path, widget.text())
        self.cfg.flow.model_keys = self._parse_map(
            self._flow_model_keys.toPlainText())
        self.cfg.flow.image_model_keys = self._parse_map(
            self._flow_image_keys.toPlainText())
        self.cfg.roles.by_group = self._parse_map(self._group_roles.toPlainText())
        self.cfg.roles.by_profile = self._parse_map(self._profile_roles.toPlainText())
        self.cfg.roles.default_role = self._default_role.text().strip() or "unclassified"

        groq = self.cfg.groq
        groq.use_voice_keys = self._groq_use_voice.isChecked()
        groq.voice_settings_path = self._groq_voice_path.text().strip()
        groq.api_keys = _lines(self._groq_keys.toPlainText())
        groq.models = _lines(self._groq_models.toPlainText()) or groq.models
        groq.base_url = self._groq_base.text().strip() or groq.base_url
        groq.temperature = self._groq_temp.value()
        groq.max_tokens = self._groq_max_tokens.value()
        groq.timeout = self._groq_timeout.value()
        groq.retries = self._groq_retries.value()

        # Tab Voice trước, vì khoá ghi vào <voice.project_dir>/settings.ini —
        # đổi thư mục dự án xong mà ghi khoá theo đường cũ là ghi nhầm chỗ.
        self.voice_tab.apply_to(self.cfg)
        self._save_voice_keys()
        self._save_git()

        for path, (low_widget, high_widget) in self._nurture_ranges.items():
            low, high = low_widget.value(), high_widget.value()
            # QDoubleSpinBox luôn trả số thực, kể cả ở ô "số video mỗi phiên"
            # vốn khai là tuple[int, int]. Ép lại theo đúng kiểu đang lưu, nếu
            # không pydantic kêu mỗi lần lưu và file cấu hình đầy "2.0".
            current = _get(self.cfg, path)
            cast = int if all(isinstance(v, int) for v in current) else float
            # Nhập ngược (max < min) vẫn nhận, tự đảo lại — chặn ở đây rẻ hơn
            # nhiều so với một khoảng rỗng làm mọi delay bằng 0 lúc đang chạy.
            _set(self.cfg, path, (cast(min(low, high)), cast(max(low, high))))
        for path, widget in self._nurture_chances.items():
            _set(self.cfg, path, widget.value())

        self.cfg.concurrency.max_items = self._threads_items.value()
        self.cfg.concurrency.node_limits = {
            key: spin.value() for key, spin in self._threads_limits.items()}

        vpn = self.cfg.urban_vpn_rotation
        vpn.enabled = self._vpn_enabled.isChecked()
        vpn.stall_timeout_seconds = self._vpn_stall_timeout.value()
        vpn.mode = self._vpn_mode.currentText()
        vpn.verify_ip = self._vpn_verify.isChecked()
        vpn.max_retries = self._vpn_retries.value()
        vpn.failure_behavior = self._vpn_failure.currentText()
        vpn.off_after_item = self._vpn_off_after_item.isChecked()
        vpn.countries = [
            country for country in DEFAULT_VPN_COUNTRIES
            if self._vpn_country_checks[country].isChecked()
        ]
        save_config(self.cfg)
        super().accept()
