"""Domain models and status enums (spec §12, §2, §5)."""
from __future__ import annotations

import time
import uuid
from enum import Enum

from pydantic import BaseModel, Field, model_validator


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def now() -> float:
    return time.time()


# --- statuses --------------------------------------------------------------

class TaskStatus(str, Enum):
    PENDING = "pending"
    OPENING_PROFILE = "opening_profile"
    NAVIGATING = "navigating"
    INPUTTING = "inputting"
    WAITING = "waiting_result"
    DOWNLOADING = "downloading"
    CHECKING = "checking_file"
    SUCCESS = "success"
    RETRY = "retry"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE_TASK_STATUSES = {
    TaskStatus.OPENING_PROFILE, TaskStatus.NAVIGATING, TaskStatus.INPUTTING,
    TaskStatus.WAITING, TaskStatus.DOWNLOADING, TaskStatus.CHECKING,
}


class ItemStatus(str, Enum):
    DRAFT = "draft"
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    PARTIAL = "partial"
    COMPLETED = "completed"
    COMPLETED_WITH_ERRORS = "completed_with_errors"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ProfileState(str, Enum):
    FREE = "free"
    IN_USE = "in_use"
    ERROR = "error"


class ProfileRole(str, Enum):
    GPT = "gpt"
    GEMINI = "gemini"
    CLAUDE = "claude"
    FLOW = "flow"
    MIXED = "mixed"
    OTHER = "other"
    UNCLASSIFIED = "unclassified"


PLATFORM_PROFILE_ROLES = frozenset({
    ProfileRole.GPT, ProfileRole.GEMINI, ProfileRole.CLAUDE, ProfileRole.FLOW,
})
ASSIGNABLE_PROFILE_ROLES = frozenset({
    *PLATFORM_PROFILE_ROLES, ProfileRole.OTHER,
})


def normalize_profile_roles(values) -> set[ProfileRole]:
    """Normalize legacy single/all roles and new checkbox role collections."""
    if values is None:
        return set()
    if isinstance(values, (str, ProfileRole)):
        values = [values]
    normalized: set[ProfileRole] = set()
    for value in values:
        try:
            role = value if isinstance(value, ProfileRole) else ProfileRole(str(value))
        except ValueError:
            continue
        if role == ProfileRole.MIXED:
            normalized.update(PLATFORM_PROFILE_ROLES)
        elif role in ASSIGNABLE_PROFILE_ROLES:
            normalized.add(role)
    return normalized


def legacy_profile_role(roles) -> ProfileRole:
    """Single-column compatibility value for old databases/code."""
    normalized = normalize_profile_roles(roles)
    if not normalized:
        return ProfileRole.UNCLASSIFIED
    if len(normalized) == 1:
        return next(iter(normalized))
    return ProfileRole.MIXED


def profile_roles_text(roles) -> str:
    order = (
        ProfileRole.GPT, ProfileRole.GEMINI, ProfileRole.CLAUDE,
        ProfileRole.FLOW, ProfileRole.OTHER,
    )
    selected = normalize_profile_roles(roles)
    return ", ".join(role.value for role in order if role in selected) \
        or ProfileRole.UNCLASSIFIED.value


class BlockType(str, Enum):
    """Các loại node.

    ĐÂY KHÔNG PHẢI nơi khai báo node. Nguồn sự thật là các file trong
    ``app/nodes/``; danh sách dưới đây chỉ là bản khởi động sẵn cho những loại
    có từ đầu, để file lưu cũ đọc được ngay cả khi registry chưa nạp. Tạo một
    file node mới trong ``app/nodes/`` là ``app.nodes.registry`` tự chèn thêm
    thành viên vào enum này lúc chạy — không phải sửa gì ở đây.
    """

    PROMPT = "prompt"
    READ_FILE = "read_file"
    MUSIC_LIBRARY = "music_library"
    SFX_LIBRARY = "sfx_library"
    GPT = "gpt"
    GEMINI = "gemini"
    CLAUDE = "claude"
    FLOW = "flow"
    # Cùng công việc với FLOW nhưng đi đường API nội bộ của labs.google thay vì
    # lái công cụ Batch Media Master. Tách thành một loại node RIÊNG chứ không
    # phải một ô tick trong FLOW: hai đường có bộ tham số khác hẳn nhau (bên kia
    # có tool id, delay trong tool, reload trang; bên này có khung hình, số job
    # song song, số lần gửi lại), và nhìn sơ đồ là biết ngay node nào chạy đường
    # nào — không phải mở cài đặt ra dò.
    FLOW_FAST = "flow_fast"
    VOICE = "voice"
    EDIT = "edit"
    RENAME = "rename"
    YOUTUBE = "youtube"
    SPLIT = "split"
    FILTER = "filter"
    MERGE = "merge"
    WAIT = "wait"


# --- entities --------------------------------------------------------------

class Block(BaseModel):
    id: str = Field(default_factory=lambda: new_id("blk"))
    type: BlockType
    enabled: bool = True
    params: dict = Field(default_factory=dict)
    # Free-form canvas position (§4). 0,0 until placed by the graph editor.
    x: float = 0.0
    y: float = 0.0

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_flow_mode(cls, value):
        """Turn the former Flow ``api_mode`` checkbox into a real node type.

        Older saved workflows only knew ``type=flow`` and selected the fast API
        path with ``params.api_mode=true``.  Loading one of those workflows must
        preserve what it used to do; after the split, the execution path is
        represented exclusively by the node type and the obsolete flag is
        removed from its parameters.
        """
        if not isinstance(value, dict):
            return value
        raw_type = value.get("type")
        if raw_type not in (BlockType.FLOW, BlockType.FLOW.value,
                            BlockType.FLOW_FAST, BlockType.FLOW_FAST.value):
            return value
        params = value.get("params")
        if not isinstance(params, dict) or "api_mode" not in params:
            return value

        migrated = dict(value)
        migrated_params = dict(params)
        legacy_fast = bool(migrated_params.pop("api_mode", False))
        migrated["params"] = migrated_params
        if raw_type in (BlockType.FLOW, BlockType.FLOW.value) and legacy_fast:
            migrated["type"] = BlockType.FLOW_FAST.value
        return migrated


class Edge(BaseModel):
    """A data-flow connection between two block nodes on the graph canvas (§4).

    ``source_port`` indexes a producer's output branch (e.g. GPT's i-th
    generated .txt file); ``target_port`` indexes a consumer's input. Both
    default to 0 for the common single-port node.
    """

    id: str = Field(default_factory=lambda: new_id("edge"))
    source: str            # source Block.id (producer)
    target: str            # target Block.id (consumer)
    source_port: int = 0
    target_port: int = 0


class RetryPolicy(BaseModel):
    max_attempts: int = 3


class Item(BaseModel):
    """A workflow row ('mục', §3): a batch that may contain many subtasks."""

    id: str = Field(default_factory=lambda: new_id("item"))
    name: str = "Workflow"
    blocks: list[Block] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)    # graph connections (§4)
    output_dir: str | None = None
    status: ItemStatus = ItemStatus.DRAFT
    retry_policy: RetryPolicy = Field(default_factory=RetryPolicy)
    created_at: float = Field(default_factory=now)
    updated_at: float = Field(default_factory=now)
    started_at: float | None = None
    ended_at: float | None = None
    # Persist the latest failure so the status pill can explain it after the
    # application is closed and opened again.
    last_error: str | None = None
    last_step: str | None = None


class WorkflowTemplate(BaseModel):
    """Reusable graph layout without per-run user input/content."""

    id: str = Field(default_factory=lambda: new_id("tpl"))
    name: str = "Mẫu sơ đồ"
    blocks: list[Block] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    retry_policy: RetryPolicy = Field(default_factory=RetryPolicy)
    created_at: float = Field(default_factory=now)
    updated_at: float = Field(default_factory=now)


class Task(BaseModel):
    """A subtask / one manifest row (§2)."""

    id: str = Field(default_factory=lambda: new_id("task"))
    item_id: str
    index: int
    prompt: str = ""
    profile_id: str | None = None
    platform: str | None = None
    output_file: str | None = None
    status: TaskStatus = TaskStatus.PENDING
    attempts: int = 0
    cost: float | None = None
    started_at: float | None = None
    completed_at: float | None = None
    error: str | None = None


class ProfileRecord(BaseModel):
    """A GPM profile plus app-side classification and lock state (§5)."""

    id: str
    name: str = ""
    group_id: str | None = None
    group_name: str | None = None
    role: ProfileRole = ProfileRole.UNCLASSIFIED
    roles: set[ProfileRole] = Field(default_factory=set)
    # Người dùng đã TỰ TAY đặt vai trò cho profile này chưa? Cần thiết vì
    # ``roles`` rỗng mang hai nghĩa trái ngược nhau — "chưa từng phân loại" và
    # "đã bỏ hết vai trò" — mà chỉ nghĩa thứ hai mới được phép sống sót qua
    # ``ProfileManager.sync``. Xem ghi chú ở đó.
    roles_pinned: bool = False
    state: ProfileState = ProfileState.FREE
    tasks_done: int = 0

    @model_validator(mode="after")
    def normalize_roles(self):
        selected = normalize_profile_roles(self.roles)
        if not selected:
            selected = normalize_profile_roles(self.role)
        self.roles = selected
        # Keep the old field readable for extensions/tests created before
        # checkbox roles. New scheduling code uses ``supports``/``roles``.
        self.role = legacy_profile_role(selected)
        return self

    def supports(self, role: ProfileRole | str) -> bool:
        try:
            requested = role if isinstance(role, ProfileRole) else ProfileRole(role)
        except ValueError:
            return False
        return requested in self.roles


# --- registry hook ---------------------------------------------------------

def rebuild_models() -> None:
    """Dựng lại schema sau khi registry chèn thêm thành viên ``BlockType``.

    pydantic chốt danh sách giá trị hợp lệ của một enum ngay lúc dựng lớp, nên
    node mới (file mới trong ``app/nodes/``) sẽ bị chê "Input should be ..."
    khi đọc lại từ file lưu nếu không dựng lại. ``app.nodes.registry.load()``
    gọi hàm này đúng một lần, và chỉ khi thật sự có loại node mới.
    """
    for model in (Block, Edge, Item, WorkflowTemplate, Task):
        model.model_rebuild(force=True)
