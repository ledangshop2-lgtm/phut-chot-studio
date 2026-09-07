"""Bản khai của MỘT loại node — tất cả những gì phần còn lại của app cần biết.

Trước đây mỗi loại node bị xé ra nằm rải rác ở chục chỗ: enum trong
``core/models``, nhãn + tham số trong ``core/block_schema``, màu + thứ tự +
tên cổng trong ``ui/graph_editor``, hợp đồng vào/ra trong ``blocks/base``, một
nhánh ``elif`` trong ``engine/executor``, một dòng trong ``core/templates``…
Thêm một node là phải sửa đủ chừng đó file và rất dễ sót.

Giờ mỗi loại node là MỘT file trong ``app/nodes/``. File đó khai một
``NodeSpec`` tên là ``SPEC``; registry tự quét thư mục, tự thêm thành viên
``BlockType``, và mọi bảng cũ (BLOCK_LABELS, SCHEMAS, BLOCK_IO, NODE_ORDER,
FIXED_PORTS…) được dựng lại từ registry. Thả thêm một file vào thư mục này là
node mới hiện ngay trong bảng chọn, có tham số, có cổng, chạy được — không phải
sờ vào file nào khác.

LUẬT IMPORT cho file node (để không tạo vòng import lúc registry đang quét):
    ĐƯỢC     : thư viện chuẩn, ``app.nodes.spec``, ``app.nodes._*``,
               ``app.core.models``, ``app.engine.stage``, ``app.core.media_guard``
    KHÔNG     : ``app.engine.executor``, ``app.blocks.*``, ``app.core.block_schema``,
               ``app.core.templates``, ``app.ui.*``
Cần mấy thứ trong nhóm "không" thì import BÊN TRONG hàm (lúc đó registry đã nạp
xong, không còn vòng nào).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping


class DataKind(str, Enum):
    """Kiểu dữ liệu chạy trên một sợi dây nối, để cảnh báo nối sai TRƯỚC khi chạy."""

    NONE = "none"
    TEXT = "text"
    TEXT_LIST = "text_list"
    FILE = "file"
    MEDIA = "media"
    FOLDER = "folder"
    ANY = "any"


class Category(str, Enum):
    """Nhóm node — quyết định màu node trên sơ đồ."""

    SOURCE = "source"        # xanh ngọc: nguồn dữ liệu, không có cổng vào
    PLATFORM = "platform"    # xanh dương: chạy trình duyệt/API, tốn profile
    TRANSFORM = "transform"  # cam: biến đổi dữ liệu tại chỗ
    OTHER = "other"          # tím: còn lại (Ghép video, Đăng YouTube, Chờ…)


# Một dòng tham số: (khoá, nhãn, kiểu, mặc định, danh sách lựa chọn)
# Kiểu: text | multiline | int | float | bool | choice | file | files | folder
#       | profile | voice
ParamRow = tuple[str, str, str, Any, Any]


@dataclass(frozen=True)
class NodeSpec:
    """Toàn bộ khai báo của một loại node."""

    # --- danh tính -------------------------------------------------------
    type: str                       # giá trị lưu xuống file/DB, vd "flow_fast"
    label: str                      # tên hiện trên sơ đồ, vd "Flow Fast"
    category: Category = Category.OTHER
    order: int = 1000               # thứ tự trong bảng chọn "thêm node"
    # Nhóm node dùng chung thư mục kết quả + chung tên checkpoint. Để trống là
    # tự đứng một mình. Vd "flow" gom Flow công cụ và Flow Fast lại.
    family: str = ""

    # --- tham số ---------------------------------------------------------
    params: tuple[ParamRow, ...] = ()
    hint: str = ""                  # ghi chú hiện đầu hộp thoại cấu hình

    # --- cổng ------------------------------------------------------------
    # () = không có cổng nào; ("",) = đúng một cổng không tên.
    inputs: tuple[str, ...] = ("",)
    outputs: tuple[str, ...] = ("",)
    # Tên nội bộ của từng cổng ra, dùng đặt tên file/manifest (không hiện ra UI).
    port_ids: tuple[str, ...] = ("",)

    # --- hợp đồng dữ liệu ------------------------------------------------
    accepts: frozenset[DataKind] = frozenset({DataKind.ANY})
    produces: DataKind = DataKind.ANY

    # --- trần luồng ------------------------------------------------------
    # Bao nhiêu node loại này được chạy CÙNG LÚC trên toàn app, cộng dồn qua
    # mọi mục đang chạy. 0 = không giới hạn (mặc định: cứ đủ đầu vào là chạy).
    # Đặt 1 cho thứ ăn hết máy — GPU, ffmpeg, hoặc thứ chiếm sạch profile.
    # Người dùng đè được ở Cài đặt → Số luồng.
    max_parallel: int = 0
    # Các loại node chia nhau MỘT trần. Trống = dùng ``family``, nên Flow công
    # cụ và Flow Fast tự động chung suất mà không phải khai gì thêm.
    concurrency_key: str = ""

    # --- hành vi ---------------------------------------------------------
    # Số cổng ra do người dùng tự đặt (params["outputs"]), mỗi cổng một file.
    branchable: bool = False
    # Node có thể đặt "Đầu ra mỗi nhánh = ảnh" (params["output_kind"]).
    image_capable: bool = False
    # Nền tảng nhận được FILE THẬT gửi kèm mỗi prompt.
    accepts_attachments: bool = False
    # Các node cùng nhóm đổi qua lại được ngay trên sơ đồ mà giữ nguyên dây nối.
    swap_group: str = ""
    # Có mặt node này là bắt buộc chạy bằng engine sơ đồ, không dùng đường
    # tuyến tính cũ.
    graph_only: bool = False
    # Node không có tác dụng phụ ra ngoài, nên chạy lại được để làm mới dữ liệu
    # sau khi node AI phía trên được sửa.
    replayable_repair: bool = False
    # Node "nền tảng": quyết định thư mục lưu mặc định của cả mục.
    is_platform: bool = False
    # Node đẩy kết quả ra ngoài (đăng bài). Không tính là đích vật liệu.
    is_publisher: bool = False
    # Node tạo ra file bền trên đĩa, dùng làm bằng chứng đã chạy xong.
    durable_producer: bool = False
    # Node là "đích" của một nhánh vật liệu: xong node này là mục coi như xong.
    completion_anchor: bool = False
    # Checkpoint của node này ghi ``done=true`` khi xong hẳn. GPT/Gemini/Claude
    # cố tình để ``done=false`` vì chúng chạy tiếp được từng prompt một, nên với
    # chúng "có checkpoint khớp" mới là bằng chứng, không phải cờ done.
    checkpoint_marks_done: bool = False

    # --- mẫu (template) --------------------------------------------------
    # Tham số nào là NỘI DUNG của lần chạy (không phải cài đặt tái dùng) và
    # được xoá trắng khi lưu thành mẫu: {khoá: giá trị trắng}.
    template_blank: Mapping[str, Any] = field(default_factory=dict)
    # Khoá bắt buộc phải có giá trị thì node mới làm được việc — cột Excel nhập
    # hàng loạt đánh dấu [BẮT BUỘC].
    required_content_keys: tuple[str, ...] = ()
    # Khoá được đặt tên cột Excel ngắn gọn ("Prompt A") thay vì "<node> | <nhãn>".
    excel_short_header: str = ""
    # Khoá nào được lên cột ở Excel nhập hàng loạt. ``None`` = chỉ lấy
    # ``required_content_keys``, tức bảng nhập TỐI GIẢN: Prompt nhập prompt,
    # Truyền tệp nhập đường dẫn, còn lại chạy bằng thông số đã cài trong mẫu
    # (xem ở dòng 2 sheet NHAP_DU_LIEU và bảng đầy đủ trong HUONG_DAN).
    # Khai ``()`` để node chắc chắn không có cột nào; khai tên khoá để thêm ô
    # thật sự đổi theo từng mục (GPT: "output_kind"; Đăng YouTube: "profile",
    # "publish_at", "ai_use"; Flow: các ô nhân vật). Thêm khoá vào đây là làm
    # bảng rộng thêm một cột cho MỌI node loại đó — cân nhắc trước khi thêm.
    excel_keys: tuple[str, ...] | None = None
    # Tên thuộc tính trong ``cfg.edit`` dùng làm giá trị mặc định cho khoá
    # "path" của node kho (nhạc nền / SFX).
    config_default_attr: str = ""
    # Khai báo riêng của một HỌ node, phần còn lại của app không cần hiểu.
    # Vd: Flow Fast khai {"api_mode": True} để phần chạy Flow biết đi đường API.
    extra: Mapping[str, Any] = field(default_factory=dict)

    # --- móc nối (hook) --------------------------------------------------
    # async run(ctx: NodeRunContext) -> list[list[StageOutput]]
    run: Callable[..., Any] | None = None
    # result_dirs(item, block, cfg) -> list[pathlib.Path]
    result_dirs: Callable[..., Any] | None = None
    # legacy_outputs(item, cfg, anchor) -> list[pathlib.Path]
    legacy_outputs: Callable[..., Any] | None = None
    # configured_rows(block) -> list[dict]  (bảng chi tiết khi node chưa chạy)
    configured_rows: Callable[..., Any] | None = None
    # detail_rows(item, block, db, cfg) -> list[dict] | None
    #   Bảng chi tiết lấy từ nơi khác ngoài thư mục node (vd SQLite).
    detail_rows: Callable[..., Any] | None = None
    # Kiểu manifest mà bảng chi tiết dùng để đọc thư mục kết quả:
    #   "branch" (mặc định) | "flow"
    manifest_format: str = "branch"
    # source_values(block) -> str | list[str]  (đường tuyến tính cũ đọc node nguồn)
    source_values: Callable[..., Any] | None = None
    # driver_factory(page, store) -> driver  (trình lái trình duyệt của nền tảng)
    driver_factory: Callable[..., Any] | None = None

    def __post_init__(self) -> None:
        if not self.type:
            raise ValueError("NodeSpec.type không được để trống")
        if self.port_ids == ("",) and self.outputs != ("",):
            # Không khai riêng thì tên nội bộ của cổng lấy luôn theo số cổng.
            object.__setattr__(self, "port_ids", tuple(
                f"port_{index}" for index in range(len(self.outputs))))
        if not self.family:
            object.__setattr__(self, "family", self.type)
        if not self.concurrency_key:
            # Cả họ chia nhau một trần: hai node Flow khác loại vẫn không chạy
            # chồng lên nhau vì chúng cùng ``family="flow"``.
            object.__setattr__(self, "concurrency_key", self.family)

    @property
    def const_name(self) -> str:
        """Tên hằng trong ``BlockType`` — "flow_fast" -> "FLOW_FAST"."""
        return self.type.upper()

    def param_keys(self) -> set[str]:
        return {row[0] for row in self.params}

    def param_defaults(self) -> dict[str, Any]:
        return {row[0]: row[3] for row in self.params}


# --------------------------------------------------------------------------- #
# Sổ đăng ký thô. ``app.nodes.registry`` mới là nơi quét thư mục và dựng bảng.
_REGISTERED: dict[str, NodeSpec] = {}


def register(spec: NodeSpec) -> NodeSpec:
    """Ghi *spec* vào sổ. File node gọi hàm này, hoặc chỉ cần đặt tên ``SPEC``."""
    existing = _REGISTERED.get(spec.type)
    if existing is not None and existing is not spec:
        raise ValueError(
            f"Đã có node kiểu {spec.type!r} ({existing.label}); "
            f"không thể đăng ký thêm {spec.label!r}.")
    _REGISTERED[spec.type] = spec
    return spec


def registered() -> dict[str, NodeSpec]:
    return dict(_REGISTERED)
