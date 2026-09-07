"""Application configuration (spec §6) with JSON load/save.

All settings live under one AppConfig, grouped like the Settings window:
GPM connection, platform URLs, folders, execution, UI, and profile roles.
"""
from __future__ import annotations

import os
import pathlib
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "settings.json"


class GpmConfig(BaseModel):
    """GPM Login Local API connection + policy (§6.1).

    Verified live: GPMLoginGlobal v5.0.5 serves REST on 127.0.0.1:9495 /api/v1.
    """

    host: str = "127.0.0.1"
    port: int = 9495
    api_version: str = "v1"
    timeout: float = 30.0
    retries: int = 2
    retry_backoff: float = 1.0
    auto_sync_profiles: bool = True
    auto_close_after_done: bool = True
    # Xếp cửa sổ trình duyệt lên MỌI màn hình đang cắm, mỗi màn một lưới tính
    # theo diện tích của nó. Tắt đi thì mọi cửa sổ dồn vào màn chính — chọn thế
    # nếu muốn giữ màn phụ trống để làm việc khác.
    tile_across_all_screens: bool = True
    hide_workflow_profiles: bool = True

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}/api/{self.api_version}/"


class NativeChromeConfig(BaseModel):
    """Attach to the Chrome profile that is already active on this computer.

    Chrome 136+ refuses the old ``--remote-debugging-port`` trick for its
    default user-data directory.  Chrome 144+ instead exposes an opt-in bridge
    from ``chrome://inspect/#remote-debugging``.  The bridge writes
    ``DevToolsActivePort`` into the existing user-data directory; the app only
    reads that endpoint and never copies cookies or owns the Chrome process.
    """

    enabled: bool = True
    # Empty means Chrome Stable's normal Windows user-data directory.
    user_data_dir: str = ""
    # Empty means auto-detect chrome.exe from the standard Windows locations.
    executable: str = ""


class PlatformUrls(BaseModel):
    gpt: str = "https://chatgpt.com/"
    gemini: str = "https://gemini.google.com/app"
    claude: str = "https://claude.ai/new"
    flow: str = "https://labs.google/fx/vi/tools/flow"


class FoldersConfig(BaseModel):
    """Output folders (§6.3). Names are subdirs of `base` unless absolute."""

    base: str = str(PROJECT_ROOT / "output")
    gpt: str = "gpt"
    gemini: str = "gemini"
    claude: str = "claude"
    flow: str = "flow"
    temp: str = "temp"
    logs: str = "logs"
    error_shots: str = "errors"
    workflows: str = "workflows"
    # User-chosen save root (main window "Thư mục lưu"). When set, every item's
    # outputs go to <output_root>/<item name> instead of the per-platform default.
    output_root: str = ""
    def path(self, kind: str) -> pathlib.Path:
        sub = getattr(self, kind)
        p = pathlib.Path(sub)
        return p if p.is_absolute() else pathlib.Path(self.base) / sub

    def ensure(self, kind: str) -> pathlib.Path:
        p = self.path(kind)
        p.mkdir(parents=True, exist_ok=True)
        return p


class ExecutionConfig(BaseModel):
    """Runtime execution policy (§6.5)."""

    concurrent_profiles: int = 5
    inter_prompt_delay: float = 1.0
    result_timeout: float = 900.0   # 15 phút: đủ cho câu trả lời cực lớn (vd 500 prompt)
    continue_on_task_failure: bool = True
    # Chạy lại một mục đang dở thì đọc thư mục lưu và chỉ làm phần còn thiếu.
    # Tắt đi là mỗi lần bấm Chạy đều làm lại toàn bộ từ node đầu tiên.
    resume_unfinished: bool = True


class ConcurrencyConfig(BaseModel):
    """Số luồng chạy song song. 0 = KHÔNG GIỚI HẠN ở mọi ô trong lớp này.

    Sơ đồ của một mục vốn đã chạy song song: node nào đủ đầu vào là chạy ngay.
    Hai con số dưới đây mở rộng chuyện đó ra toàn app:

    * ``max_items`` — bao nhiêu MỤC được chạy cùng lúc. Mục 1 và mục 2 đều có
      node GPT thì cả hai chạy luôn, không ai phải đợi ai.
    * ``node_limits`` — trần riêng theo LOẠI node, cộng dồn qua mọi mục. Đây là
      cái giữ cho phần trên không thành thảm hoạ: GPT để trống (không giới
      hạn), Claude 5, còn Voice/Ghép video/Flow để 1 vì chúng ăn hết GPU,
      encoder hoặc toàn bộ profile.

    Bỏ trống một khoá trong ``node_limits`` là dùng số mặc định do chính file
    node khai (``NodeSpec.max_parallel``) — nên thêm node mới không phải sửa
    cấu hình, và cấu hình cũ vẫn đọc được.
    """

    max_items: int = 3
    node_limits: dict[str, int] = Field(default_factory=dict)


class FlowConfig(BaseModel):
    """Google Flow / Batch Media Master defaults used by the Flow node.

    Per-node parameters can override these values. ``tool_ids`` is a persistent
    cache discovered automatically for each GPM profile.
    """

    model: str = "Veo 3.1 - Lite"
    concurrency: int = 5                 # jobs inside Batch Media Master / profile
    page_delay_seconds: float = 2.0      # technical settle delay after Flow actions
    random_step_delay_min_seconds: float = 1.0   # randomized before every Flow UI step
    random_step_delay_max_seconds: float = 2.0   # millisecond granularity
    check_interval_seconds: float = 3.0
    download_grace_seconds: float = 15.0
    navigation_timeout_seconds: float = 60.0
    window_scale: float = 1.0
    window_size: str = "1280,720"
    skip_proxy_check: bool = True
    create_new_project: bool = True
    reuse_tool_id: bool = True
    require_all_outputs: bool = True
    close_profile_after_done: bool = True
    prompt_mode: Literal["lines", "packets"] = "lines"
    # Stagger initial GPM profile starts so several Chrome instances do not all
    # compete for GPM/CPU at exactly the same moment.
    profile_start_stagger_seconds: float = 3.0
    # A CDP port that refuses this many consecutive connections is treated as
    # stale: close the GPM profile and start it again instead of retrying forever.
    cdp_recycle_failures: int = 6
    profile_reopen_delay_seconds: float = 2.0
    # Preparing Flow (navigate -> project -> Batch Media Master -> Start) must
    # not hang forever on a profile whose Chrome/proxy is dead. Passing this
    # deadline closes the whole profile and starts it again.
    setup_timeout_seconds: float = 300.0
    # How many times a failing profile is fully closed and reopened before its
    # prompts are handed to another profile.
    max_profile_restarts: int = 5
    # Give a dead profile's still-missing prompts to the profiles that survived
    # instead of failing the whole Flow node. Also enables live work stealing:
    # a profile that finished helps the ones that failed or fell behind.
    redistribute_missing: bool = True
    # Trần số vòng một prompt được chuyền từ profile này sang profile khác. Có
    # những lý do hỏng mà đổi profile bao nhiêu lần cũng vô ích (bộ lọc nội dung
    # của Google đọc chính chữ trong prompt); không có trần thì một prompt như
    # thế quay vòng vô tận và node Flow không bao giờ kết thúc.
    max_handoff_rounds: int = 7
    # Flow Fast chạy hết lô chính, gom số thiếu và cho đúng MỘT lượt thử lại
    # bằng API. Lỗi bộ lọc nội dung được gom TXT, sửa an toàn bằng GPT rồi gửi
    # lại Flow Fast đúng một vòng; lỗi hạ tầng dừng với chẩn đoán riêng.
    api_tail_retry_once: bool = True
    # Vòng "bền bỉ" ở cuối node Flow. Mọi lỗi của lô chính được gom lại một chỗ:
    # lỗi do CHỮ trong prompt (bộ lọc/404) thì nhờ GPT viết lại, lỗi hạ tầng thì
    # để nguyên prompt. Xong xuôi mới đóng HẲN mọi profile Flow, chờ
    # ``recovery_close_wait_seconds``, mở lại và nạp toàn bộ phần thiếu chạy
    # tiếp. Node chỉ dừng khi đủ output hoặc người dùng bấm Dừng.
    # 0 = lặp không giới hạn (đúng ý "phải làm xong hết"); đặt số > 0 nếu muốn
    # node chịu thua sau chừng ấy vòng.
    max_recovery_rounds: int = 0
    # Tắt hẳn vòng bền bỉ: node Flow quay lại kiểu cũ — chạy xong lô chính là
    # báo mục lỗi ngay, không viết lại prompt, không đóng/mở lại profile.
    persistent_recovery: bool = True
    # Chờ bao lâu giữa lúc đóng hết profile và lúc mở lại. GPM cần chút thời
    # gian để nhả Chrome/proxy; mở lại quá sớm là dính lại đúng phiên hỏng cũ.
    recovery_close_wait_seconds: float = 20.0
    # Sau lượt chạy lại "bình thường" của mỗi vòng, phần vẫn thiếu được chạy
    # thêm chừng này lượt nữa với chế độ ép đổi IP ngay khi có job hỏng.
    recovery_ip_rotations: int = 2
    # A profile that downloads nothing new for this long WHILE another profile
    # is already idle hands its remaining prompts over instead of blocking the
    # node. 0 disables the hand-off (the profile then keeps its work forever).
    handoff_stall_seconds: float = 900.0
    # Mỗi lượt một profile nhận bao nhiêu prompt. Chia hết ngay từ đầu thì
    # profile chậm giữ nguyên phần của nó tới cuối trong khi các profile khác
    # ngồi không; chia theo lô thì ai nhanh làm nhiều, tổng thời gian bằng
    # throughput thật chứ không bằng profile chậm nhất.
    # 0 = tự tính (chia đôi phần còn lại cho số profile, tối thiểu bằng
    # concurrency để tool luôn đầy job). Đặt số cụ thể để cố định cỡ lô.
    chunk_prompts: int = 0
    # Giữ tab Flow ấm giữa hai lô: lô sau nạp thẳng vào dự án đang mở thay vì
    # mở lại profile từ đầu. Đây là thứ làm cho việc chia lô nhỏ trở nên rẻ.
    keep_tool_warm: bool = True
    # Profile hết việc chờ chừng này giây xem có việc mới không rồi mới đóng
    # trình duyệt, tránh đóng-mở liên tục lúc các profile đang chuyền việc.
    idle_close_grace_seconds: float = 45.0
    # Watchdog stall dựa trên "bao lâu không có media mới tải về". Khi Batch
    # Media Master vẫn báo Active > 0 thì batch đang chạy thật, chỉ là clip chưa
    # xong — nhân ngưỡng chờ lên chừng này trước khi xoay IP + reload, vì một
    # lần recovery oan vứt luôn mọi clip đang render dở. 1.0 = tắt phần nới.
    stall_busy_multiplier: float = 3.0
    # Bậc 1 của thang phục hồi: chỉ xoay IP, KHÔNG đụng vào trang đang chạy.
    # Batch trong tool vẫn render tiếp; nếu IP mới làm nó chảy trở lại thì khỏi
    # phải reload lần nào. Tắt đi là quay lại kiểu cũ: xoay IP xong reload luôn.
    stall_rotate_before_reload: bool = True
    # Bao nhiêu job LỖI LIÊN TIẾP trong tool thì đổi IP ngay, không đợi hết
    # đồng hồ im lặng. Flow chặn IP là Failed nhảy hàng loạt lập tức, nên đây
    # là tín hiệu nhanh hơn hẳn. Một job chạy xong xen vào là chuỗi đứt, đếm
    # lại từ 0. 0 = tắt, chỉ dựa vào đồng hồ im lặng như cũ.
    fail_streak_rotate: int = 7
    # Reload trang Flow khi đổi IP không ăn thua. Mặc định TẮT: reload vứt mọi
    # clip đang render, mà đóng hẳn profile mở lại vừa mạnh hơn vừa không đập
    # nhầm một batch đang chạy tốt.
    stall_reload_page: bool = False
    # Bậc dành cho ca TREO: tool khai video đang chạy nhưng job không bao giờ
    # xong và cũng không báo lỗi, nên đổi IP chẳng gỡ được gì. Nạp lại danh sách
    # vào đúng tool đang mở (không reload trang, không mở lại profile) sẽ thay
    # hàng đợi cũ, bỏ job treo và chạy lại phần còn thiếu.
    stall_requeue_in_place: bool = True
    # Đổi IP cũng treo được. Quá hạn này thì bỏ qua bậc đổi IP và sang bậc kế,
    # thay vì để một extension đơ làm đóng băng cả profile.
    stall_vpn_timeout_seconds: float = 180.0
    # Trần số lần CAN THIỆP liên tiếp mà vẫn không tải được file nào — tính cả
    # đổi IP lẫn reload (nếu bật). Chạm trần thì profile được trả về cho executor
    # đóng hẳn và mở lại, rồi mới tới lượt nhường việc cho profile khác. Bất kỳ
    # file nào tải về cũng cấp lại ngân sách từ đầu. 0 = không giới hạn.
    max_stall_recoveries: int = 2
    # Video tải về nhỏ hơn ngưỡng này là hàng lỗi (khung đen, video đứt): file
    # bị xoá và số thứ tự của nó được coi như chưa từng tải, để chạy lại.
    # 0 = tắt kiểm tra. Ảnh có ngưỡng riêng vì JPEG Flow nén tốt có thể chỉ 61 KB.
    min_media_kb: int = 100
    min_image_kb: int = 10
    # Xoá watermark Gemini khỏi ẢNH ngay trước khi ghi thành 1, 2, 3… Chỉ có
    # tác dụng ở lô ảnh (Nano Banana); clip Veo không mang dấu này.
    remove_watermark: bool = True
    # Chu kỳ soi lại thư mục lưu ngay trong lúc đang chạy, để bắt media hỏng
    # sớm thay vì đợi cả node xong mới biết. 0 = chỉ kiểm lúc tải và lúc kết.
    media_sweep_seconds: float = 30.0
    tool_ids: dict[str, str] = Field(default_factory=dict)

    # ── Mặc định cho node "Flow Fast" (gọi thẳng API labs.google) ───────
    # Đường chạy KHÔNG còn là một ô tick ở đây: nó do loại node quyết định
    # (BlockType.FLOW = công cụ, BlockType.FLOW_FAST = API). Những khoá dưới đây
    # chỉ là giá trị mặc định cho node Flow Fast, node có thể đè từng cái.
    # Khung hình gửi kèm mỗi lời gọi API. Đường DOM lấy tỉ lệ từ cài đặt trong
    # công cụ, còn API thì phải nói rõ.
    aspect_ratio: Literal["16:9", "9:16", "1:1"] = "16:9"
    # Số job chạy song song trong MỘT profile ở chế độ API. Tách hẳn khỏi
    # ``concurrency`` phía trên: con số 5 đó là trần cứng của công cụ Batch Media
    # Master, còn gọi thẳng API thì không có trần nào ngoài quota và rate-limit
    # của tài khoản. Đẩy cao thì xong lô nhanh hơn, nhưng Google bắt đầu trả
    # 429/403 thì thang phục hồi (fail_streak_rotate) sẽ phải đổi IP liên tục —
    # gặp thế thì hạ số này xuống trước khi nghĩ tới chuyện khác.
    api_concurrency: int = 30
    # Một prompt được gửi lại tối đa mấy lần (lỗi mạng, job Failed) trước khi bỏ.
    api_max_attempts: int = 2
    # Flow báo job xong nhưng URL media chưa sẵn sàng là chuyện thường. Thử tải
    # lại chừng này lượt rồi mới kết luận clip hỏng và chạy lại prompt.
    api_download_attempts: int = 5
    # Trần thời gian sống của MỘT job. Flow thỉnh thoảng nuốt hẳn một media —
    # checkStatus không còn nhắc tới nó nữa. Không có trần này thì một job như
    # thế giữ cả lô không bao giờ kết thúc, dù mọi prompt khác đã xong.
    api_job_timeout_seconds: float = 900.0
    # ``videoModelKey`` thật của từng model, ĐÈ LÊN bảng mặc định trong
    # flow_api.py. Trống = dùng bảng mặc định. Danh mục khoá thật của Google nằm
    # ở ``flow.projectInitialData -> modelConfig`` (mở một dự án Flow rồi đọc lưu
    # lượng — không tốn quota), hoặc lấy bằng tools/sniff_flow_model_keys.py.
    model_keys: dict[str, str] = Field(default_factory=dict)
    # ``imageModelName`` cho các model ảnh (Nano Banana). Lưu ý "Omni Flash" là
    # model VIDEO nên nó thuộc ``model_keys``, không phải bảng này.
    image_model_keys: dict[str, str] = Field(default_factory=dict)


# Thứ tự xoay IP được đảo ưu tiên: các nước "nổi tiếng trung bình" (Colombia,
# Argentina, Ecuador, Peru...) đứng trước vì exit-node của chúng ít bị Flow/Google
# chấm điểm rủi ro hơn, còn US/UK/Germany/Japan chỉ dùng khi đã đi hết pool.
# Chế độ sequential đi đúng theo thứ tự này, nên nhóm A gần như luôn được thử trước.

# Nhóm A — độ nổi tiếng trung bình, ưu tiên cao nhất.
VPN_COUNTRIES_PRIORITY = [
    "Colombia",
    "Argentina",
    "Ecuador",
    "Peru",
    "Chile",
    "Mexico",
    "Brazil",
    "Romania",
    "Poland",
    "Portugal",
    "Greece",
    "Hungary",
    "South Africa",
]

# Nhóm B — nước nhỏ/ít ồn ào, dùng khi nhóm A đã xoay hết.
VPN_COUNTRIES_SECONDARY = [
    "Ireland",
    "Austria",
    "Belgium",
    "Denmark",
    "Finland",
    "Norway",
    "New Zealand",
    "Korea",
]

# Nhóm C — nước nổi tiếng, chỉ còn là phương án cuối.
VPN_COUNTRIES_FALLBACK = [
    "Spain",
    "Italy",
    "Netherlands",
    "France",
    "Canada",
    "Australia",
    "Japan",
    "Germany",
    "United Kingdom (UK)",
    "United States (USA)",
]

DEFAULT_VPN_COUNTRIES = [
    *VPN_COUNTRIES_PRIORITY,
    *VPN_COUNTRIES_SECONDARY,
    *VPN_COUNTRIES_FALLBACK,
]


class UrbanVpnRotationConfig(BaseModel):
    """Urban VPN recovery used when a Flow profile stops producing new media."""

    enabled: bool = True
    # Recovery is triggered only while the current profile still has missing
    # outputs and no newly downloaded numbered media has arrived for this many
    # seconds (2 minutes).  There is no periodic/background VPN timer.
    stall_timeout_seconds: int = 120
    mode: Literal["sequential", "random"] = "sequential"
    verify_ip: bool = True
    max_retries: int = 3
    failure_behavior: Literal["continue_flow", "skip_profile"] = "continue_flow"
    countries: list[str] = Field(default_factory=lambda: list(DEFAULT_VPN_COUNTRIES))
    # Xong một mục thì tắt VPN trên mọi profile mục đó đã dùng. Lượt đăng
    # YouTube không tính: nó chạy ở hàng đợi riêng và tự tắt VPN trước khi upload.
    off_after_item: bool = True


class VoiceConfig(BaseModel):
    """OmniVoice (``external/voice``) bridge for the Voice node.

    The Voice node shells out to ``voice_cli.py`` in that project using its own
    GPU venv, so PHUT CHOT stays free of the heavy TTS dependencies.

    Dự án VOICE trước đây nằm ở ``D:\\WORK\\VOICE``, tách khỏi kho này nên copy
    máy khác là thiếu nửa luồng chạy. Giờ nó nằm trong ``external/voice``, mặc
    định tính từ gốc kho — đổi ổ đĩa hay clone chỗ khác vẫn chạy, không phải
    sửa lại Cài đặt. Riêng ``.venv`` (torch/CUDA) bị .gitignore bỏ qua vì nặng
    và gắn với từng máy; xem ``external/voice/README.md``.
    """

    project_dir: str = str(PROJECT_ROOT / "external" / "voice")
    python: str = ""                      # empty -> <project_dir>/.venv/Scripts/python.exe
    script: str = "voice_cli.py"
    model: str = "k2-fsa/OmniVoice"
    device: str = "cuda:0"
    dtype: str = "float16"
    dry_run: bool = False                 # write placeholder mp3/srt (no GPU) — testing
    # SRT (Groq) defaults; the Groq keys themselves are read from VOICE settings.
    srt_enabled: bool = True
    srt_model: str = "whisper-large-v3-turbo"
    words_per_cue: int = 1
    srt_workers: int = 4

    def python_exe(self) -> str:
        if self.python.strip():
            return self.python
        return str(pathlib.Path(self.project_dir) / ".venv" / "Scripts" / "python.exe")

    def script_path(self) -> str:
        return str(pathlib.Path(self.project_dir) / self.script)


class EditConfig(BaseModel):
    """EDIT.py (``external/edit``) bridge for the Edit node.

    The node shells out to ``edit_cli.py``, which imports EDIT.py's ffmpeg-based
    editing algorithm verbatim, so PHUT CHOT stays free of PyQt6/ffmpeg deps.

    Hai file này trước nằm lẫn trong một thư mục tool khác (``D:\\WORK\\YOUTUBE
    \\TOOL\\CODE\\code``) cùng cả tá script không liên quan. Đã tách hẳn về
    ``external/edit`` để cả khâu dựng video nằm trong kho này.
    """

    project_dir: str = str(PROJECT_ROOT / "external" / "edit")
    python: str = ""                      # empty -> system 'python' (needs PyQt6)
    script: str = "edit_cli.py"
    dry_run: bool = False                 # placeholder mp4 (no full encode) — testing
    # Default render knobs; auto-format derives WxH/FPS from the first clip.
    zoom_percent: float = 100.0
    # Bật = mix/cross-dissolve theo fade_seconds; tắt = hard cut đúng timestamp.
    # Mặc định True để project/node cũ giữ nguyên hình ảnh khi nâng cấp.
    transition_enabled: bool = True
    fade_seconds: float = 0.0
    encoder_mode: str = "auto"            # auto | nvenc | x264
    quality: int = 20
    audio_mode: str = "auto"              # auto | aac
    # BGM/SFX assets are addressed by ID (the filename stem) from allocation
    # TXT branches connected to the Edit node.
    music_library: str = ""
    sfx_library: str = ""
    music_volume: float = 1.0
    sfx_volume: float = 1.0
    # Ảnh tĩnh trong timeline được zoom/pan nhẹ (Ken Burns) thay vì đứng chết
    # một chỗ: một tấm ảnh bất động 8 giây nằm giữa các clip Veo đọc ra ngay là
    # "chỗ này hết video". Kiểu chuyển động bốc theo tên ảnh + số cảnh nên lượt
    # render lại luôn ra đúng video cũ. Video KHÔNG bị đụng tới.
    image_motion: bool = True
    # Biên độ: 0.12 = ảnh được phóng lên 112% khung hình rồi trôi/thu trong
    # phần dôi đó. Cao hơn thì chuyển động rõ hơn nhưng cắt mất nhiều rìa ảnh.
    image_motion_amount: float = 0.12
    # Giữ lại bản render CHƯA có nhạc/SFX/logo (``render_base.mp4``) cạnh kết
    # quả. Nhờ nó, chỉnh vị trí logo hay đổi nhạc rồi chạy lại chỉ tốn một lượt
    # hậu kỳ thay vì dựng lại cả video. Đổi lại: tốn thêm một bản video trên
    # đĩa. Tắt đi nếu ổ chật hơn là thời gian.
    keep_render_base: bool = True

    def python_exe(self) -> str:
        return self.python if self.python.strip() else "python"

    def script_path(self) -> str:
        return str(pathlib.Path(self.project_dir) / self.script)


class GroqConfig(BaseModel):
    """Groq Cloud (OpenAI-compatible) — dùng cho phần Nuôi kênh.

    Key mặc định LẤY LẠI TỪ DỰ ÁN VOICE (``settings.ini``, mục ``[batch_tts]``,
    mã hoá DPAPI) thay vì bắt nhập lần nữa: cùng một key nằm ở hai nơi thì sớm
    muộn cũng lệch, và đổi key bên VOICE xong lại không hiểu vì sao bên này vẫn
    429. ``api_keys`` ở đây là phần THÊM VÀO, dùng khi muốn tách quota riêng.

    ``models`` là DANH SÁCH để mỗi lượt gọi bốc ngẫu nhiên một model — đúng yêu
    cầu "chọn 1 model bất kỳ", và cũng khiến văn phong comment không rập khuôn.
    """

    base_url: str = "https://api.groq.com/openai/v1"
    use_voice_keys: bool = True           # mượn key Groq của dự án VOICE
    voice_settings_path: str = ""         # trống = <voice.project_dir>/settings.ini
    api_keys: list[str] = Field(default_factory=list)   # key thêm, nhập tay
    # Kiểm chứng bằng chính /models của tài khoản này ngày 2026-08-15. Đừng gõ
    # tay tên model: sai một ký tự thì lượt gọi trả 404 và phần nuôi lặng lẽ bỏ
    # comment mà không báo gì. Dùng nút "⟳ Lấy danh sách model từ Groq".
    # Cố ý KHÔNG có sẵn: allam-2-7b (chỉ tiếng Ả Rập) và groq/compound* (agent
    # có tool, chậm và tốn hơn nhiều so với việc viết một câu comment).
    models: list[str] = Field(default_factory=lambda: [
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "qwen/qwen3.6-27b",
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
    ])
    temperature: float = 0.9
    max_tokens: int = 512
    timeout: float = 60.0
    retries: int = 3

    @field_validator("models", "api_keys", mode="before")
    @classmethod
    def _split_runs(cls, value):
        """Tách lại những mục bị dính thành một dòng.

        Ô nhập trong Cài đặt từng nạp nội dung bằng ``QTextEdit(text)``, mà
        hàm dựng đó hiểu chuỗi là HTML: mỗi xuống dòng biến thành dấu cách,
        nên cả danh sách model quay lại thành MỘT chuỗi
        ``"openai/gpt-oss-120b openai/gpt-oss-20b …"``. Groq trả 404 cho cái
        tên đó và phần nuôi kênh lặng lẽ bỏ comment.

        Hộp thoại đã sửa, nhưng file cấu hình đã hỏng thì vẫn còn trên đĩa —
        nên gỡ ngay lúc đọc. Model và khoá API không bao giờ chứa khoảng
        trắng, nên tách theo khoảng trắng là an toàn tuyệt đối.
        """
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            return value
        out: list[str] = []
        for item in value:
            out += [part for part in re.split(r"[\s,;]+", str(item)) if part]
        return out

    def manual_keys(self) -> list[str]:
        return [k.strip() for k in self.api_keys if str(k).strip()]


class NurtureConfig(BaseModel):
    """Nuôi kênh YouTube — chạy SONG SONG, tách hẳn khỏi mọi workflow/node.

    Mọi con số ở đây đều là KHOẢNG (min, max) chứ không phải một hằng số: một
    tài khoản xem video nào cũng đúng 7 phút, cuộn đúng 5 lần, comment đúng mỗi
    10 video là chân dung của máy, không phải của người.
    """

    enabled: bool = False                # bật/tắt toàn bộ vòng nuôi
    poll_seconds: float = 60.0           # chu kỳ quét xem kênh nào tới lượt
    max_parallel_channels: int = 5       # số profile nuôi CÙNG LÚC (pool luôn đầy)

    # Một phiên nuôi = mở profile -> xem video liên tục trong khoảng thời gian
    # bốc ngẫu nhiên dưới đây -> đóng hẳn profile -> kênh kế tiếp lên thay chỗ.
    session_minutes: tuple[float, float] = (20.0, 30.0)
    videos_per_session: tuple[int, int] = (2, 5)   # chỉ còn dùng để ước lượng từ khoá
    rest_minutes: tuple[float, float] = (45.0, 180.0)

    # Mở profile lỗi/trắng thì đóng hẳn rồi mở lại, tối đa ngần này lượt.
    open_retries: int = 5

    # Thời lượng xem MỖI video: 50–70% độ dài thật rồi đổi video khác. Gặp
    # quảng cáo thì bấm Bỏ qua, và quãng quảng cáo không tính vào thời lượng xem.
    # ``watch_seconds`` khác 0 thì cắt cứng theo số giây đó thay cho phần trăm.
    watch_percent: tuple[float, float] = (0.50, 0.70)
    watch_seconds: tuple[float, float] = (0.0, 0.0)
    watch_seconds_cap: tuple[float, float] = (45.0, 900.0)   # chặn trên/dưới

    # Nhịp người: nghỉ ngẫu nhiên trước mỗi thao tác, cuộn vu vơ, chần chừ.
    step_delay: tuple[float, float] = (0.7, 2.6)
    scroll_rounds: tuple[int, int] = (2, 7)      # số lần vuốt ở trang kết quả
    idle_scroll_chance: float = 0.35             # xác suất vuốt vu vơ khi đang xem

    comment_chance: float = 0.15                 # 15% số video sẽ được comment
    like_chance: float = 0.12                    # thỉnh thoảng bấm like
    subscribe_chance: float = 0.03               # rất hiếm khi đăng ký

    keywords_per_batch: int = 12                 # số từ khoá Groq sinh mỗi lượt
    piggyback_when_busy: bool = True             # profile đang bận -> mở thêm tab
    headful_debug: bool = False                  # log chi tiết từng bước
    # Tắt Urban VPN trước mỗi phiên. Flow xoay IP lúc chờ render và để nguyên
    # cái IP nước ngoài đó; nuôi một tài khoản được gán nước A mà mỗi phiên lại
    # vào từ một nước khác thì đang phá đúng thứ mình định gây dựng.
    vpn_off: bool = True
    # Kiểm tra profile còn đăng nhập trước khi tốn nửa tiếng. Đăng xuất rồi thì
    # cả phiên chỉ là xem với tư cách khách: không dính vào tài khoản nào cả.
    require_login: bool = True
    # Phát hiện đăng xuất thì TẮT kênh đó đi, thay vì lượt sau lại đốt tiếp.
    disable_when_signed_out: bool = True


class YoutubeConfig(BaseModel):
    """Trần đăng mỗi ngày cho MỖI KÊNH (mỗi profile GPM là một kênh).

    Đăng dồn là cách nhanh nhất để một kênh mới bị coi là kênh rác, nên hàng
    đợi nhận bao nhiêu video cũng được nhưng mỗi ngày chỉ thả đúng chừng này.
    0 = không giới hạn (nếp cũ: cả lô đăng trong cùng khung giờ hôm nay).
    """

    max_long_per_day: int = 1
    max_short_per_day: int = 1
    # Trần số ngày được đẩy tới khi tìm chỗ trống — chặn vòng lặp nếu ai đó
    # đặt trần 0 lượt/ngày ở một chỗ khác.
    max_spread_days: int = 365


class UiConfig(BaseModel):
    """Appearance (§6.4)."""

    theme: Literal["light", "dark"] = "dark"
    accent: str = "#3b82f6"
    background: str = ""      # empty = theme default
    foreground: str = ""
    font_size: int = 13


class GitConfig(BaseModel):
    """Nút "Đẩy lên Git" trên thanh công cụ — nhập một lần, nhớ mãi.

    Không có mục này thì mỗi lần sao lưu là một lần gõ lại địa chỉ kho và dán
    lại token, nên rốt cuộc không ai sao lưu. Toàn bộ nằm trong
    ``config/settings.json`` — file đó đã bị .gitignore bỏ qua, và ``token``
    còn được mã hoá thêm bằng Windows DPAPI (:mod:`app.core.dpapi`) nên chép
    file sang máy khác cũng không đọc ra.

    **Không có nhịp tự đẩy.** Chip trên thanh công cụ tự đọc lại trạng thái kho
    để nói cho biết còn bao nhiêu thứ chưa sao lưu, nhưng lượt đẩy chỉ xảy ra
    khi người dùng bấm nút.
    """

    remote_url: str = ""
    branch: str = "main"
    # Git từ chối commit nếu chưa biết tác giả. Điền ở đây thì bảng tự chạy
    # ``git config`` cho kho này, khỏi phải mở terminal một lần rồi quên.
    user_name: str = ""
    user_email: str = ""
    # Personal Access Token của GitHub/GitLab, dạng ``dpapi:…``. Để trống thì
    # phần đăng nhập do Git Credential Manager của Windows lo như thường.
    token: str = ""
    # ``{ngay}``, ``{gio}``, ``{so_file}`` được thay lúc commit.
    commit_template: str = "Sao lưu {ngay} {gio} ({so_file} file)"
    # Nhịp chip trên thanh công cụ đọc lại trạng thái kho. Chỉ ĐỌC — không có
    # nhịp tự đẩy nào cả: đẩy lên mạng chỉ xảy ra khi người dùng bấm nút.
    status_seconds: float = 20.0

    def token_plain(self) -> str:
        """Token đã giải mã. Giải mã hỏng thì coi như chưa có token, chứ không
        làm hỏng cả lượt đẩy — Credential Manager vẫn còn là đường dự phòng."""
        from app.core import dpapi

        try:
            return dpapi.unprotect(self.token)
        except Exception:  # noqa: BLE001
            return ""


class RoleMapping(BaseModel):
    """Map GPM groups/profiles to one or more platform roles (§6.2).

    Multiple roles use commas, for example ``gpt,claude,flow``. Legacy
    ``mixed`` still loads as all four platform roles.
    """

    by_group: dict[str, str] = Field(default_factory=dict)     # group_id/name -> roles
    by_profile: dict[str, str] = Field(default_factory=dict)   # profile id/name -> roles
    default_role: str = "unclassified"

    def assign(self, profile_id: str, roles_text: str, *names: str) -> bool:
        """Ghi ánh xạ theo ID và DỌN mọi khoá cũ ghi theo TÊN của chính nó.

        Khoá theo tên là một cái bẫy im lặng. Tên profile Chrome máy tự thêm/bỏ
        đuôi " — đang dùng" tuỳ Chrome đang mở profile nào, còn tên profile GPM
        thì người dùng đổi lúc nào cũng được. Một khoá tên cũ nằm lại là một
        ánh xạ KHÔNG TẮT ĐƯỢC từ giao diện: tắt xong nó ghi vào khoá tên MỚI,
        rồi lượt đồng bộ sau tra trúng khoá tên CŨ và bật lại y như cũ. Đo được
        trên máy người dùng 2026-09-01: hai khoá cùng một profile Chrome máy,
        một cái "gpt, gemini, claude", một cái "unclassified".

        Trả về True khi có thay đổi thật, để bên gọi biết có phải ghi file không.
        """
        changed = self.by_profile.get(profile_id) != roles_text
        self.by_profile[profile_id] = roles_text
        for name in names:
            if name and name != profile_id and self.by_profile.pop(name, None) is not None:
                changed = True
        return changed


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    gpm: GpmConfig = Field(default_factory=GpmConfig)
    native_chrome: NativeChromeConfig = Field(default_factory=NativeChromeConfig)
    urls: PlatformUrls = Field(default_factory=PlatformUrls)
    folders: FoldersConfig = Field(default_factory=FoldersConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    concurrency: ConcurrencyConfig = Field(default_factory=ConcurrencyConfig)
    flow: FlowConfig = Field(default_factory=FlowConfig)
    urban_vpn_rotation: UrbanVpnRotationConfig = Field(default_factory=UrbanVpnRotationConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)
    edit: EditConfig = Field(default_factory=EditConfig)
    groq: GroqConfig = Field(default_factory=GroqConfig)
    nurture: NurtureConfig = Field(default_factory=NurtureConfig)
    youtube: YoutubeConfig = Field(default_factory=YoutubeConfig)
    git: GitConfig = Field(default_factory=GitConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    roles: RoleMapping = Field(default_factory=RoleMapping)

    @property
    def db_path(self) -> pathlib.Path:
        return PROJECT_ROOT / "data" / "phutchot.db"


# Đổi file cấu hình bằng biến môi trường. Bộ test đặt biến này (xem
# ``tests/conftest.py``) để KHÔNG bao giờ ghi đè cấu hình thật của máy: mọi nơi
# trong app đều ``from ... import save_config`` nên chặn ở đúng một chỗ là
# đường dẫn, chứ không phải ở từng chỗ gọi.
CONFIG_ENV_VAR = "PHUTCHOT_CONFIG"


def config_path() -> pathlib.Path:
    """File cấu hình đang dùng — đọc lại biến môi trường ở mỗi lần gọi."""
    override = os.environ.get(CONFIG_ENV_VAR, "").strip()
    return pathlib.Path(override) if override else DEFAULT_CONFIG_PATH


def load_config(path: pathlib.Path | None = None) -> AppConfig:
    path = pathlib.Path(path) if path is not None else config_path()
    if path.exists():
        return AppConfig.model_validate_json(path.read_text(encoding="utf-8"))
    return AppConfig()


def save_config(cfg: AppConfig, path: pathlib.Path | None = None) -> None:
    import tempfile

    path = pathlib.Path(path) if path is not None else config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write beside the destination so replacement stays on the same volume.
    # A crash or failed write must not truncate the last working config.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp",
                                         delete=False) as handle:
            temporary = pathlib.Path(handle.name)
            handle.write(cfg.model_dump_json(indent=2))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
