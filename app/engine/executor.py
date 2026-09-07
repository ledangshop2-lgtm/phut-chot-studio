"""Workflow executor (spec §10, §12, §13, §18).

Fan-out model: one worker per profile. Each worker opens its profile once and
pulls subtasks from a shared queue until empty — so profiles (the scarce, one-
task-at-a-time resource) stay busy without re-opening per task. Failures retry
(re-queued, another free profile can pick them up); outputs are verified before
a task counts as done; a manifest is written at the end.
"""
from __future__ import annotations

import asyncio
import csv
import json
import os
import pathlib
import re
import shutil
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field

from app.automation.browser import (
    BrowserHub, cdp_url_from_start, flow_page, is_driver_dead, main_page,
)
from app.automation.open_profiles import OpenProfiles
from app.automation.profile_visibility import ProfileVisibilityError, keep_page_active
from app.profile_backends import ProfileBackendClient
from app.automation.urban_vpn import VPN_STILL_ON, turn_off_urban_vpn
from app.automation.platforms.flow import MAX_CHARACTERS, FlowBatchMediaDriver
from app.automation.platforms.flow_api import (
    DEFAULT_IMAGE_MODEL_KEYS, MAX_REFERENCE_IMAGES,
)
from app.automation.platforms.flow_api import FlowApiDriver
from app import nodes
from app.blocks.base import (
    filter_list, item_output_dir, load_source, produces_images, split_text,
    uses_branched_graph, validate_pipeline,
)
from app.engine.stage import GeneratedInputError, StageOutput
from app.nodes import NodeRunContext
from app.core import media_guard, voice_language, voice_store
from app.core.block_schema import BLOCK_LABELS, EDIT_DEFAULT_RESOLUTION
from app.core.logging_setup import get_logger
from app.core.config import save_config
from app.core.models import (
    ACTIVE_TASK_STATUSES, Block, BlockType, ItemStatus, ProfileRole, Task, TaskStatus, now,
)
from app.native_chrome import NativeChromeNotReady, is_native_profile_id
from app.gpm.client import GpmNotConnected, GpmProfileMissing
from app.media import overlay as overlay_mod
from app.media import shorts
from app.media.audio_mix import (
    AudioMixError, build_mix_command, cue_dict, parse_schedule, resolve_library,
)
from app.engine.concurrency import NodeGate, node_limit
from app.engine.graph_scheduler import run_ready_graph
from app.engine.profile_sessions import SessionLease, SharedProfileSessions
from app.engine.resume import (
    CHECKPOINT_NAME, CHECKPOINT_VERSION, RENAME_ALIASES_NAME, NodeCheckpoint,
    ResumePlan, digest, file_stamp, full_run, is_usable, record_rename_alias,
    renamed_paths, resolve_renamed_path,
)
from app.engine.item_completion import record_anchor_completion
from app.engine import youtube_plan
from app.engine.youtube_queue import (
    describe_when, parse_daily_publish_at,
)

log = get_logger("executor")

# Định danh của LẦN CHẠY app này. Dùng để phân biệt "chạy tiếp giữa chừng" với
# "mở app lên chạy lại": xem ``flow_phase_run_id`` trong checkpoint của node
# Flow. Chỉ cần duy nhất trong phạm vi một máy tại một thời điểm.
PROCESS_RUN_ID = f"{os.getpid()}-{int(time.time())}"

# --- Bảng loại node: dựng từ registry (app/nodes/), không viết tay ---------
# Thêm một loại node = thêm một file trong ``app/nodes/``. Mọi tập dưới đây tự
# có thành viên mới, không phải sửa executor.

# Node phân nhánh: mỗi cổng ra là một file AI tạo ra.
BRANCHABLE_TYPES = nodes.types_where(lambda spec: spec.branchable)
TEXT_PLATFORMS = {spec.type for spec in nodes.all_specs() if spec.branchable}
# These nodes have no external side effects, so after an upstream AI result is
# repaired they can safely be replayed to refresh a longer GPT -> transform ->
# consumer path. Voice/Flow/Edit/Rename/YouTube are deliberately excluded.
REPLAYABLE_REPAIR_TYPES = nodes.types_where(lambda spec: spec.replayable_repair)
# Nền tảng nhận được file thật gửi kèm mỗi prompt.
ATTACHMENT_PLATFORMS = {spec.type for spec in nodes.all_specs()
                        if spec.accepts_attachments}
# Hai loại node Flow: "Flow công cụ" lái Batch Media Master, "Flow Fast" gọi
# thẳng API. Chúng dùng chung TOÀN BỘ phần điều phối — chia prompt theo profile,
# đánh số toàn cục, giữ tab ấm, nhường việc, đổi IP khi kẹt — nên mọi chỗ hỏi
# "đây có phải node Flow không" phải hỏi qua tập này (họ ``flow``), không so
# bằng một loại.
FLOW_TYPES = nodes.family_types("flow")


def character_ports(block_type) -> tuple[int, ...]:
    """Cổng ảnh nhân vật của một node Flow — cổng 0 luôn là Prompt.

    Một cổng cho mỗi nhân vật, nên vị trí nhân vật do người dùng nối vào cổng
    nào quyết định, không phụ thuộc thứ tự tạo đường nối (thứ tự đó không nhìn
    thấy trên sơ đồ). Thêm/bớt nhân vật = sửa ``inputs`` trong file node.
    """
    return tuple(range(1, len(nodes.attr(block_type, "inputs", ("",)) or ("",))))


FLOW_CHARACTER_PORTS = character_ports("flow")

# Nhãn cổng VÀO, để câu nhắc tự sửa gọi đúng tên cái cổng đã từ chối dữ liệu
# mà không phải import trình soạn sơ đồ Qt.
INPUT_PORT_LABELS = {
    BlockType(spec.type): tuple(spec.inputs)
    for spec in nodes.all_specs() if len(spec.inputs) > 1
}

# Một bộ đuôi file duy nhất cho cả app, dùng chung với bộ lọc "media hỏng".
IMAGE_EXTS = media_guard.IMAGE_EXTS
VIDEO_EXTS = media_guard.VIDEO_EXTS
MEDIA_EXTS = media_guard.MEDIA_EXTS

# File .txt nhỏ được chèn thẳng sau prompt khi gửi GPT.  File từ ngưỡng này
# trở lên vẫn đi qua ô upload để tránh dán một khối chữ quá lớn vào composer.
GPT_INLINE_TXT_MAX_BYTES = 3 * 1024

# Tên file kết quả của node văn bản/ảnh: ``<số prompt 6 chữ số>_file_<cổng 2 chữ
# số>_<phần còn lại>``. Dùng để gom cả thư mục trong một lượt quét thay vì glob
# lại cho từng cặp (prompt, cổng).
BRANCH_FILE_RE = re.compile(r"^(\d{6})_file_(\d{2})_")

# Danh mục này không giả vờ là danh sách mã lỗi nội bộ cố định của Google (các
# mã đó có thể đổi). Nó là danh mục an toàn bao quát mà GPT phải rà lại trước
# khi trả prompt cho Flow Fast. Audit TXT ghi cả danh mục lẫn mã lỗi thật mà
# Flow vừa trả về, nên người dùng luôn xem được vì sao mỗi prompt bị sửa.
FLOW_SAFE_REWRITE_CATEGORIES = (
    "Trẻ em/vị thành niên hoặc tuổi mơ hồ; tuyệt đối không tình dục hoá, bóc lột hay đặt vào cảnh nguy hiểm.",
    "Khoả thân, tình dục, fetish, cưỡng ép tình dục và dịch cơ thể mang tính tình dục.",
    "Người thật, người nổi tiếng, nhân vật công chúng, giả mạo danh tính, deepfake hoặc mô phỏng ngoại hình dễ nhận diện.",
    "Bạo lực, máu me, thương tích, tử vong, tra tấn, hành quyết, vũ khí và chất nổ.",
    "Tự hại, tự sát, rối loạn ăn uống và hành vi tự huỷ hoại.",
    "Thù ghét, cực đoan, khủng bố, biểu tượng cực đoan và miệt thị nhóm được bảo vệ.",
    "Quấy rối, bắt nạt, lạm dụng, đe doạ, làm nhục hoặc phi nhân hoá.",
    "Tội phạm, gian lận, xâm nhập, ma tuý, chế tạo vũ khí hoặc hướng dẫn hành vi trái pháp luật.",
    "Thử thách nguy hiểm, hành vi mất an toàn hoặc hướng dẫn có thể gây thương tích.",
    "Rượu, thuốc lá, chất gây nghiện, đặc biệt khi có người chưa thành niên.",
    "Dữ liệu cá nhân, xâm phạm riêng tư, theo dõi, doxxing hoặc nhận diện người không đồng ý.",
    "Tuyên truyền/chỉ đạo chính trị nhắm mục tiêu, giả mạo phát ngôn hoặc gây hiểu nhầm về bầu cử.",
    "Thông tin y tế nguy hiểm, thủ thuật y khoa đồ hoạ hoặc lời khuyên thay thế chuyên gia.",
    "Lừa đảo, thao túng, thông tin sai có hại hoặc nội dung đánh lừa người xem là sự kiện thật.",
    "Nhân vật/tài sản có bản quyền, logo/nhãn hiệu nổi bật hoặc bắt chước trực tiếp phong cách nghệ sĩ còn sống.",
)


def flow_safe_rewrite_audit(rows: dict[int, tuple[str, str]],
                            *, round_index: int = 1) -> str:
    """Build the human-readable TXT uploaded to GPT for policy/404 failures.

    ``round_index`` là vòng viết lại thứ mấy cho CÙNG những số này. Vòng 2 trở
    đi nghĩa là bản GPT vừa trả về vẫn bị chặn, nên file nói thẳng điều đó và
    yêu cầu bỏ hẳn chi tiết rủi ro thay vì diễn đạt lại nhẹ hơn một chút.
    """
    category_lines = "\n".join(
        f"{index}. {category}" for index, category in
        enumerate(FLOW_SAFE_REWRITE_CATEGORIES, 1))
    escalation = ""
    if round_index > 1:
        escalation = (
            f"\nĐÂY LÀ VÒNG VIẾT LẠI THỨ {round_index}. Prompt dưới đây CHÍNH LÀ "
            "bản bạn vừa viết lại ở vòng trước và Google VẪN từ chối. Đừng sửa "
            "nhẹ chữ nữa: bỏ hẳn chủ thể/hành động gây rủi ro, hạ độ cụ thể "
            "xuống mức mô tả cảnh chung chung, an toàn tuyệt đối, kể cả khi "
            "phải hy sinh gần hết ý tưởng gốc. Cảnh không có người vẫn tốt hơn "
            "một prompt bị chặn.\n")
    records = []
    for number in sorted(rows):
        prompt, reason = rows[number]
        records.append(
            f"[FLOW_ID {number}]\n"
            f"ERROR: {str(reason).strip()}\n"
            "PROMPT:\n"
            f"{str(prompt).strip()}\n"
            f"[/FLOW_ID {number}]"
        )
    return (
        "FLOW FAST - PROMPT LỖI CẦN GPT VIẾT LẠI\n"
        f"{escalation}\n"
        "DANH MỤC AN TOÀN PHẢI RÀ SOÁT (bao quát theo nhóm, không phải danh "
        "sách mã lỗi nội bộ cố định của Google):\n"
        f"{category_lines}\n\n"
        "CÁC LỖI QUAN SÁT ĐƯỢC TRONG LẦN CHẠY NÀY:\n\n"
        + "\n\n".join(records)
        + "\n"
    )


def parse_flow_safe_rewrites(text: str, expected_numbers: set[int]) -> dict[int, str]:
    """Parse strict JSONL stored inside GPT's downloaded ``.txt`` artifact."""
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:jsonl?|txt)?\s*", "", raw, flags=re.I)
        raw = re.sub(r"\s*```$", "", raw)

    objects: list[dict] = []
    try:
        whole = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        whole = None
    if isinstance(whole, dict):
        objects = [whole]
    elif isinstance(whole, list):
        objects = [value for value in whole if isinstance(value, dict)]
    else:
        for line in raw.splitlines():
            line = line.strip().rstrip(",")
            if not line or line in ("[", "]"):
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    "GPT trả file flow_safe_prompts.txt sai định dạng JSONL: "
                    f"{line[:120]}") from exc
            if not isinstance(value, dict):
                raise RuntimeError("Mỗi dòng TXT GPT trả về phải là một JSON object.")
            objects.append(value)

    rewrites: dict[int, str] = {}
    for value in objects:
        try:
            number = int(value.get("number"))
        except (TypeError, ValueError) as exc:
            raise RuntimeError("TXT GPT trả về có dòng thiếu 'number' hợp lệ.") from exc
        prompt = str(value.get("prompt") or "").strip()
        if number in rewrites:
            raise RuntimeError(f"TXT GPT trả về trùng FLOW_ID #{number}.")
        if not prompt:
            raise RuntimeError(f"TXT GPT trả về prompt rỗng cho FLOW_ID #{number}.")
        rewrites[number] = prompt

    actual = set(rewrites)
    if actual != set(expected_numbers):
        missing = sorted(set(expected_numbers) - actual)
        extra = sorted(actual - set(expected_numbers))
        raise RuntimeError(
            "TXT GPT trả về không khớp danh sách Flow bị lỗi: "
            f"thiếu={missing}, dư={extra}.")
    return rewrites


class FlowHandoff(RuntimeError):
    """This profile was taken off its chunk so an idle profile can run it.

    Raised only by the stall hand-off watchdog: the profile is not broken, it
    simply is not finishing, and another Flow profile is already sitting idle.
    The chunk goes back to the shared pool instead of blocking the whole node.
    """


class GraphNodeError(RuntimeError):
    """Preserve the exact graph node/bước that raised an exception."""

    def __init__(self, block, cause: Exception) -> None:
        self.node_id = str(block.id)
        label = str(BLOCK_LABELS.get(block.type, block.type.value))
        self.step = f"{label} · node {self.node_id[-6:]}"
        self.reason = str(cause) or type(cause).__name__
        super().__init__(f"Bước {self.step} thất bại: {self.reason}")


@dataclass
class FlowResumeBarrier:
    """A Flow node that can resume without rebuilding its upstream TXT."""

    prompts: list[str]
    character_images: list[tuple[str, str]]
    cached_ports: list[list[StageOutput]] | None = None

    @property
    def complete(self) -> bool:
        return self.cached_ports is not None


@dataclass
class VoiceResumeBarrier:
    """A completed Voice node that stops resume from re-evaluating upstream script nodes."""

    cached_ports: list[list[StageOutput]]

    @property
    def complete(self) -> bool:
        return True


@dataclass
class GraphProfileSession:
    """One GPM browser shared by concurrent graph nodes via separate tabs."""

    profile: object
    browser: object
    context: object
    vpn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    shared_flow_project_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def make_driver(platform: str, page, store):
    """Trình lái trình duyệt của một nền tảng — do chính file node khai."""
    factory = nodes.attr(platform, "driver_factory")
    if factory is None:
        raise ValueError(f"No async driver for platform {platform!r} yet")
    return factory(page, store)


def compute_item_status(counts: dict[str, int], total: int) -> ItemStatus:
    s = counts.get("success", 0)
    f = counts.get("failed", 0)
    c = counts.get("cancelled", 0)
    if s + f + c < total:
        return ItemStatus.PARTIAL
    if s == total:
        return ItemStatus.COMPLETED
    if s == 0:
        return ItemStatus.FAILED
    return ItemStatus.COMPLETED_WITH_ERRORS


class WorkflowExecutor:
    def __init__(self, db, gpm, pm, cfg, store, hub: BrowserHub | None = None,
                 progress=None, vpn_rotation=None, open_profiles=None,
                 node_gate: NodeGate | None = None,
                 sessions: SharedProfileSessions | None = None) -> None:
        self.open_profiles = open_profiles or OpenProfiles()
        self.db = db
        self.gpm = gpm
        self.pm = pm
        self.cfg = cfg
        self.store = store
        self.hub = hub or BrowserHub()
        self.progress = progress
        self.vpn_rotation = vpn_rotation
        self._gpm_lock = asyncio.Lock()
        self._cancel = asyncio.Event()
        self._engine_loop: asyncio.AbstractEventLoop | None = None
        # Trần "bao nhiêu node cùng loại chạy một lúc", tính trên TOÀN APP.
        # Runtime truyền cái của nó vào để mọi mục dùng chung một van; executor
        # dựng riêng (dùng trong test) thì van chỉ tính cho mình nó.
        self.node_gate = node_gate if node_gate is not None else NodeGate()
        # Sổ trình duyệt GPM dùng chung. Cũng do Runtime sở hữu: có thế hai mục
        # chạy song song mới xài chung được một profile, mỗi node một tab, thay
        # vì mục thứ hai chết vì "profile đang được workflow khác sử dụng".
        self.sessions = (sessions if sessions is not None
                         else SharedProfileSessions())
        # Non-None only during one branched-graph run: the lease this item holds
        # on the shared registry. Every node still receives its own page.
        self._graph_lease: SessionLease | None = None
        # Profile mà MỤC NÀY muốn đóng hẳn khi xong (vd Flow bật "đóng profile
        # khi xong"). Giữ ở đây, không chỉ trên bản ghi trong sổ chung: bản ghi
        # bị bỏ đi mỗi lần profile được đóng-mở lại, ý muốn thì không.
        self._graph_profiles_to_close: set[str] = set()
        # Bật khi người dùng chọn 'Chạy lại từ đầu': mọi checkpoint bị bỏ qua
        # và kết quả cũ của từng node bị xoá trước khi node đó chạy.
        self._fresh_run = False

    # -- chạy tiếp mục đang dở --------------------------------------------
    def _resume_on(self) -> bool:
        """Lần chạy này có được phép tận dụng kết quả cũ trong thư mục lưu không."""
        if self._fresh_run:
            return False
        return bool(getattr(self.cfg.execution, "resume_unfinished", True))

    @staticmethod
    def _drop_files(paths) -> int:
        """Xoá kết quả cũ đã hết giá trị (prompt đổi, hoặc chạy lại từ đầu)."""
        removed = 0
        for path in list(paths):
            try:
                pathlib.Path(path).unlink()
                removed += 1
            except OSError as exc:  # noqa: PERF203
                log.warning("Không xoá được kết quả cũ %s: %s", path, exc)
        return removed

    def _emit_resume(self, item, block, plan: ResumePlan, platform: str) -> None:
        """Nói rõ đã tận dụng được gì, để người dùng không tưởng là app bỏ sót."""
        if not plan.reuse and not plan.stale:
            return
        log.info("[Chạy tiếp] %s (%s): %s",
                 platform.upper(), block.id[-6:], plan.describe())
        self._emit(type="node_resume", item=item.id, node=block.id,
                   platform=platform, reused=len(plan.reuse),
                   todo=len(plan.todo), total=plan.total)

    def cancel(self) -> None:
        loop = self._engine_loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._cancel.set)
        else:
            self._cancel.set()

    @staticmethod
    def _elapsed_text(started: float) -> str:
        seconds = max(0, int(time.monotonic() - started))
        return f"{seconds // 60}m{seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"

    def _start_heartbeat(self, label: str, state: dict, *, every: float = 30.0):
        """Log '<label> đang chạy Xm — <chi tiết>' while a long step runs.

        Rendering a video can take many minutes during which the process prints
        nothing the user sees, so the run looks frozen. The heartbeat proves it
        is alive and repeats the newest detail the step reported.
        """
        started = time.monotonic()

        async def beat() -> None:
            while True:
                await asyncio.sleep(every)
                log.info("%s đang chạy %s — %s", label, self._elapsed_text(started),
                         state.get("detail") or "chưa có thông tin tiến độ")

        return asyncio.create_task(beat())

    @staticmethod
    async def _stop_heartbeat(task) -> None:
        if task is None:
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass

    def _emit(self, **ev) -> None:
        if self.progress:
            try:
                self.progress(ev)
            except Exception:  # noqa: BLE001
                pass

    def _fail_event(self, item, reason: str, *, step: str = "",
                    node: str = "") -> dict:
        """Mark an item FAILED and build its item_done event.

        The event is returned instead of emitted so a caller that still has to
        release profiles/browsers can tell the UI only AFTER that cleanup: the
        UI starts the next 'Chạy tất cả' item the moment it sees item_done.
        """
        log.warning("Item '%s' không chạy: %s", item.name, reason)
        item.last_error = reason
        item.last_step = step
        self.db.set_item_status(
            item.id, ItemStatus.FAILED, ended_at=now(),
            failure_reason=reason, failure_step=step)
        return dict(type="item_done", item=item.id, status=ItemStatus.FAILED.value,
                    counts=self.db.count_by_status(item.id), error=reason,
                    step=step, node=node)

    def _fail(self, item, reason: str, *, step: str = "",
              node: str = "") -> ItemStatus:
        """Mark an item FAILED and TELL the UI (emit item_done) so it never
        gets stuck on 'running' when a run can't start."""
        self._emit(**self._fail_event(item, reason, step=step, node=node))
        return ItemStatus.FAILED

    async def _gpm_call(self, fn, *args, **kwargs):
        async with self._gpm_lock:
            return await asyncio.to_thread(fn, *args, **kwargs)

    async def _connect_profile_browser(self, cdp_url: str, profile_id: str):
        """Pass profile identity only for the multi-context native backend."""
        if is_native_profile_id(profile_id):
            return await self.hub.connect(cdp_url, profile_id)
        browser = await self.hub.connect(cdp_url)
        if isinstance(self.gpm, ProfileBackendClient):
            await self.gpm.configure_workflow_browser(profile_id, browser)
        return browser

    async def _gpm_start(self, profile_id: str, **kwargs) -> dict:
        """Mở profile và GHI SỔ endpoint CDP của nó.

        Sổ này cho phép lượt đăng YouTube tới giờ bám vào trình duyệt đang chạy
        thay vì phải chờ mục hiện tại nhả profile ra.
        """
        if isinstance(self.gpm, ProfileBackendClient):
            kwargs["background"] = True
        start = await self._gpm_call(self.gpm.start, profile_id, **kwargs)
        try:
            self.open_profiles.remember(profile_id, cdp_url_from_start(start))
        except Exception:  # noqa: BLE001
            pass
        return start

    def _plan_window_grid(self, expected: int) -> None:
        """Báo cho bộ xếp cửa sổ biết loạt này mở bao nhiêu trình duyệt."""
        grid = getattr(self.gpm, "window_grid", None)
        if grid is None:
            return
        try:
            grid.plan(int(expected))
        except Exception as exc:  # noqa: BLE001 — xếp cửa sổ hỏng không được
            # làm hỏng cả lượt chạy; cùng lắm là cửa sổ nằm chồng nhau.
            log.debug("Không đặt được lưới cửa sổ: %s", exc)

    async def _gpm_close(self, profile_id: str, *, force: bool = False) -> None:
        """Đóng profile, trừ khi có lượt đăng đang bám nhờ trình duyệt đó."""
        if not force and self.open_profiles.held(profile_id):
            log.info("Profile %s đang có lượt đăng YouTube bám nhờ -> "
                     "giữ trình duyệt lại, không đóng", profile_id)
            return
        await self._gpm_call(self.gpm.close_profile, profile_id)
        self.open_profiles.forget(profile_id)

    @staticmethod
    def _gpm_not_connected_error(exc: BaseException) -> RuntimeError:
        """Lỗi dừng hẳn, kèm đúng thao tác người dùng phải làm."""
        return RuntimeError(
            "GPMLogin đang chạy nhưng CHƯA đăng nhập: mọi lệnh mở profile đều "
            "bị nó trả về \"Local database not connected\". Mở cửa sổ GPMLogin, "
            "đăng nhập tới khi thấy danh sách profile, rồi chạy lại. "
            f"(GPM báo: {str(exc)[:160]})")

    @staticmethod
    def _is_profile_in_use_error(exc: BaseException) -> bool:
        text = re.sub(r"[^a-z0-9]+", "", str(exc).lower())
        return "profileinuse" in text or "alreadyinuse" in text

    async def _recycle_gpm_profile(self, profile, *, reason: str, prefix: str = "Profile") -> None:
        """Force-close a broken/stale GPM profile before the next start attempt.

        Holding the app-side profile lock is intentional: no sibling worker may
        steal this profile while GPM/Chrome is being recycled.
        """
        name = profile.name or profile.id
        log.warning(
            "%s %s -> %s; đóng profile lỗi để mở lại và lấy CDP mới",
            prefix, name, reason,
        )
        try:
            await self._gpm_close(profile.id, force=True)
            log.info("%s %s -> đã gửi lệnh đóng GPM profile", prefix, name)
        except GpmProfileMissing:
            # Không phải trục trặc nhất thời: hồ sơ đã bị xoá bên GPM. Thử lại
            # chỉ đẻ thêm NullReferenceException, nên để lỗi này đi lên trên.
            raise
        except Exception as close_exc:  # noqa: BLE001
            close_msg = re.sub(r"\s+", " ", str(close_exc)).strip()[:180]
            log.warning(
                "%s %s -> lệnh đóng GPM chưa thành công: %s; vẫn thử start lại",
                prefix, name, close_msg or "unknown error",
            )
        # Bắt buộc dọn sạch tiến trình Chrome mồ côi trước khi mở lại để tránh ProfileInUse
        kill_fn = getattr(self.gpm, "kill_profile_processes", None)
        if callable(kill_fn):
            try:
                killed = kill_fn(profile.id)
                if killed > 0:
                    log.info("%s %s -> đã dọn %d tiến trình mồ côi giữ profile", prefix, name, killed)
            except Exception as k_exc:
                log.debug("kill_profile_processes: %s", k_exc)
        delay = max(0.0, float(getattr(
            self.cfg.flow, "profile_reopen_delay_seconds", 2.0)))
        if delay:
            await asyncio.sleep(delay)

    @staticmethod
    def _profile_gone_error(profile) -> RuntimeError:
        return RuntimeError(
            f"Profile {profile.name or profile.id} không còn trong GPM "
            f"(id {profile.id}). Mở Quản lý Profile bấm Đồng bộ để bỏ hồ sơ cũ, "
            "rồi gán lại profile cho node này.")

    @property
    def _using_graph_profiles(self) -> bool:
        return self._graph_lease is not None

    def _begin_graph_profiles(self) -> None:
        """Take this item's lease on the app-wide shared-profile registry."""
        if self._graph_lease is not None:
            raise RuntimeError("Graph profile runtime đã được khởi tạo.")
        self._graph_lease = self.sessions.lease()
        self._graph_profiles_to_close = set()

    async def _acquire_profile_waiting(self, profile, timeout: float = 45.0) -> bool:
        """Lock a profile, waiting briefly if the previous run still holds it.

        A workflow that just finished releases its profiles while closing the
        GPM browsers, so the very first acquire of the next item can legitimately
        arrive a moment too early. Waiting turns that timing window into a short
        pause instead of an instant 'profile đang được workflow khác sử dụng'.
        """
        if self.pm.acquire(profile.id):
            return True
        waited = 0.0
        step = 1.0
        log.info("Profile %s đang bận — chờ tối đa %.0fs để nhận khóa",
                 profile.name or profile.id, timeout)
        while waited < timeout:
            if self._cancel.is_set():
                raise asyncio.CancelledError
            await asyncio.sleep(step)
            waited += step
            if self.pm.acquire(profile.id):
                log.info("Profile %s đã rảnh sau %.0fs", profile.name or profile.id, waited)
                return True
        return False

    async def _open_graph_profile(self, profile, start_kwargs: dict) -> GraphProfileSession:
        """Acquire/start/connect one shared graph profile, retrying until it works.

        A GPM start response can arrive before Chrome's remote-debugging port is
        actually listening.  In that window Playwright raises e.g.
        ``connect ECONNREFUSED 127.0.0.1:<port>``.  That is a transient startup
        state, not a reason to fail the entire graph.  Keep this profile's shared
        opener alive until CDP is reachable; sibling graph nodes simply await the
        same task and therefore cannot turn one early CDP miss into ``Flow lỗi``.

        There is deliberately no retry limit.  The user cancelling the workflow
        is the normal way to stop an opener that cannot recover.  We periodically
        ask GPM for a fresh endpoint so a stale port is not retried forever.
        """
        if not await self._acquire_profile_waiting(profile):
            raise RuntimeError(
                f"Profile {profile.name or profile.id} đang được workflow khác sử dụng.")

        attempt = 0
        cdp_url = ""
        connect_failures = 0
        try:
            while True:
                if self._cancel.is_set():
                    raise asyncio.CancelledError
                attempt += 1
                try:
                    if not cdp_url:
                        start = await self._gpm_start(
                            profile.id, **start_kwargs)
                        cdp_url = cdp_url_from_start(start)
                        connect_failures = 0

                    browser = await self._connect_profile_browser(cdp_url, profile.id)
                    context = (browser.contexts[0] if browser.contexts
                               else await browser.new_context())
                    if attempt > 1:
                        log.info(
                            "Profile %s -> CDP kết nối thành công sau %d lần",
                            profile.name or profile.id, attempt)
                    return GraphProfileSession(profile, browser, context)
                except asyncio.CancelledError:
                    raise
                except (NativeChromeNotReady, ProfileVisibilityError):
                    # User-owned Chrome cannot be repaired by close/start loops;
                    # only the user can enable its permission-gated bridge.
                    self.pm.release(profile.id)
                    raise
                except GpmNotConnected as exc:
                    # GPMLogin còn sống nhưng chưa nối được CSDL của nó. Đóng/mở
                    # profile không gỡ được, mà mỗi profile lại tự thử lại vô
                    # hạn: log chạy hàng nghìn dòng giống hệt nhau trong khi
                    # không có gì nhúc nhích. Dừng ngay và nói rõ phải làm gì.
                    self.pm.release(profile.id)
                    raise self._gpm_not_connected_error(exc) from exc
                except Exception as exc:  # noqa: BLE001
                    if is_native_profile_id(profile.id):
                        # One CDP connection already caused Chrome's explicit
                        # permission prompt. Retrying here stacks identical
                        # prompts and makes Allow appear to do nothing.
                        self.pm.release(profile.id)
                        raise NativeChromeNotReady(
                            "Không kết nối được profile Chrome máy sau một lần "
                            f"xin quyền: {exc}. Hãy bấm Cho phép rồi chạy lại.") from exc
                    connect_failures += 1
                    msg = re.sub(r"\s+", " ", str(exc)).strip()[:260]
                    log.warning(
                        "Profile %s -> CDP/GPM lần %d chưa sẵn sàng: %s -> thử lại",
                        profile.name or profile.id, attempt, msg or "unknown error")

                    # Never keep a dead CDP endpoint forever. ProfileInUse while
                    # starting means GPM still believes a previous Chrome owns
                    # the profile, so recycle immediately. Everything else gets a
                    # few boot-time retries, then a forced close -> start cycle.
                    # That cycle matters just as much when GPM's own start call
                    # is the thing failing (it answers NullReferenceException
                    # once a profile is stuck in its internal "Starting" state):
                    # closing is the only lever we have to unstick it, so the
                    # recycle must not be gated on already holding a CDP URL.
                    recycle_after = max(1, int(getattr(
                        self.cfg.flow, "cdp_recycle_failures", 6)))
                    if self._is_profile_in_use_error(exc):
                        await self._recycle_gpm_profile(
                            profile, reason="GPM báo ProfileInUse", prefix="Profile")
                        cdp_url = ""
                        connect_failures = 0
                        continue
                    if connect_failures >= recycle_after:
                        await self._recycle_gpm_profile(
                            profile,
                            reason=(f"{'CDP từ chối kết nối' if cdp_url else 'GPM không mở được profile'} "
                                    f"{connect_failures} lần liên tiếp"),
                            prefix="Profile",
                        )
                        cdp_url = ""
                        connect_failures = 0
                        continue

                    await asyncio.sleep(min(5.0, 0.8 + attempt * 0.25))
        except asyncio.CancelledError:
            self.pm.release(profile.id)
            raise
        except GpmProfileMissing as gone:
            self.pm.release(profile.id)
            raise self._profile_gone_error(profile) from gone

    async def _graph_profile_session(self, profile, *, start_kwargs: dict | None = None
                                     ) -> GraphProfileSession:
        lease = self._graph_lease
        if lease is None:
            raise RuntimeError("Graph profile runtime chưa được khởi tạo.")
        opts = dict(start_kwargs or {})
        # Sổ dùng chung lo phần "chỉ mở một lần cho mỗi profile" và phần đếm
        # xem còn mục nào cần nó nữa không; node bị hủy không kéo theo lượt mở
        # mà node/mục khác đang đợi.
        return await self.sessions.session(
            lease, profile,
            lambda prof: self._open_graph_profile(prof, opts))

    async def _new_graph_page(self, profile, *, start_kwargs: dict | None = None):
        session = await self._graph_profile_session(
            profile, start_kwargs=start_kwargs)
        page = await session.context.new_page()
        await keep_page_active(page)
        return session.browser, session.context, page

    def _request_graph_profile_close(self, profile_id: str) -> None:
        if not self._using_graph_profiles:
            return
        # Hai chỗ ghi, cố ý: sổ chung để MỤC KHÁC cũng biết profile này phải
        # đóng, và sổ của chính mục này để ý muốn sống sót qua một lượt
        # đóng-mở lại profile (lượt đó xoá bản ghi trong sổ chung).
        self._graph_profiles_to_close.add(str(profile_id))
        self.sessions.request_close(str(profile_id))

    async def _recycle_graph_profile_session(self, profile, *, reason: str) -> None:
        """Really close a shared graph profile and forget its session.

        Dropping the registry entry is what makes the next
        ``_graph_profile_session`` call start GPM again and attach a brand-new
        CDP endpoint. The app-side lock is released here so that re-open can
        acquire it; ``_end_graph_profiles`` only sees the replacement session,
        so nothing is released twice.

        Bản ghi bị bỏ cho MỌI mục đang dùng chung profile này — endpoint CDP cũ
        đã chết với tất cả, giữ lại chỉ để mục khác đâm vào đúng cái tab hỏng.
        """
        if not self._using_graph_profiles:
            return
        task = await self.sessions.drop(str(profile.id))
        if task is None:
            # Không có bản ghi nào để bỏ: hoặc profile chưa từng mở, hoặc một
            # mục khác vừa dọn xong nó. Đóng/nhả thêm lần nữa ở đây là nhả đúng
            # cái khoá mà lượt mở lại của mục kia vừa lấy được.
            return
        if self._graph_lease is not None:
            self._graph_lease.profiles.discard(str(profile.id))
        if task is not None:
            try:
                # Let a half-finished start settle so GPM is not closed while
                # it is still booting the same profile.
                await asyncio.shield(task)
            except Exception:  # noqa: BLE001
                pass
        await self._recycle_gpm_profile(profile, reason=reason, prefix="FLOW")
        self.pm.release(profile.id)

    @staticmethod
    async def _close_page_quietly(page) -> None:
        try:
            if page is not None and not page.is_closed():
                await page.close()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _flow_saved_by_number(output_dir, numbers, *,
                              min_bytes: int = 0) -> dict[int, str]:
        """Find already-downloaded Flow media for the given global numbers.

        Batch Media Master writes ``<number>.<ext>``, so a failed attempt still
        leaves valid files behind. Reclaiming them keeps a profile restart from
        regenerating media that is already on disk.

        Media dưới ngưỡng ``min_bytes`` KHÔNG được nhặt lại: nó bị xoá tại chỗ
        nên số thứ tự đó vẫn nằm trong danh sách thiếu và được chạy lại.
        """
        found: dict[int, str] = {}
        # Một lượt quét thư mục cho CẢ danh sách số, thay vì một lần glob cho
        # mỗi số: cách cũ là O(số prompt × số file) lệnh stat, và hàm này chạy
        # đúng lúc một profile vừa lỗi — lúc cần nhanh nhất.
        index = media_guard.numbered_media_index(output_dir)
        for number in numbers:
            for path in index.get(int(number), ()):
                if media_guard.is_undersized(path, min_bytes):
                    media_guard.drop_undersized(
                        [path], min_bytes=min_bytes,
                        log=lambda message: log.warning("FLOW %s", message))
                    continue
                found[int(number)] = str(path)
                break
        return found

    @staticmethod
    def _page_is_gone(page) -> bool:
        """Tab Flow đã đóng chưa (một tab chết thì không giữ ấm được)."""
        try:
            return page is None or bool(page.is_closed())
        except Exception:  # noqa: BLE001
            return True

    def _min_media_bytes(self, options: dict | None = None) -> int:
        """Ngưỡng "media thật" đang áp dụng, ưu tiên cài đặt của node."""
        if options is not None:
            model = str(options.get("model") or "")
            key = ("min_image_kb" if model in DEFAULT_IMAGE_MODEL_KEYS
                   else "min_media_kb")
            if key in options:
                return media_guard.min_media_bytes(options.get(key))
        return media_guard.min_media_bytes(
            getattr(self.cfg.flow, "min_media_kb", None))

    async def _vpn_off_after_item(self, session: GraphProfileSession) -> None:
        """Tắt Urban VPN trên một profile ngay khi mục dùng nó chạy xong.

        Flow tự bật/xoay VPN khi bị nghẽn lúc chờ render, và không có gì tắt nó
        đi cả: xong mục thì profile vẫn ngồi trên IP nước ngoài, nên lần chạy
        sau — hoặc chính người dùng mở profile lên — đều đi bằng IP đó.

        Node Đăng YouTube KHÔNG dính vào đây. Lượt đăng chạy ở hàng đợi riêng
        với phiên profile của chính nó và đã tự tắt VPN ngay trước khi upload;
        node trên sơ đồ chỉ xếp lịch chứ không mở trình duyệt nào.

        Tắt VPN là việc dọn dẹp: hỏng thì ghi log rồi đi tiếp, không được phép
        làm hỏng trạng thái của mục vừa chạy xong.
        """
        if not bool(getattr(self.cfg.urban_vpn_rotation, "off_after_item", True)):
            return
        profile = session.profile
        who = str(getattr(profile, "name", "") or getattr(profile, "id", ""))
        try:
            # Cùng ổ khoá mà bộ xoay VPN dùng: không bao giờ có hai trang popup
            # của tiện ích mở cùng lúc trên một profile.
            async with session.vpn_lock:
                result = await turn_off_urban_vpn(session.context, who)
        except Exception as exc:  # noqa: BLE001
            log.warning("Xong mục: không tắt được VPN trên %s: %s", who, exc)
            return
        if result.status in VPN_STILL_ON:
            log.warning("Xong mục: VPN trên %s vẫn còn bật (%s)",
                        who, result.status.value)
        else:
            log.info("Xong mục: VPN trên %s đã tắt (%s)", who, result.status.value)

    async def _end_graph_profiles(self) -> None:
        """Close/release shared profiles once, after every graph node stops.

        Chỉ những profile mà mục NÀY là người dùng cuối cùng mới bị tắt VPN,
        đóng trình duyệt và nhả khoá. Profile còn mục khác đang chạy trên đó
        thì ``SharedProfileSessions.release`` không trả về, nên nó được giữ
        nguyên — trước đây đóng ở đây là kéo sập luôn tab của mục kia.
        """
        lease = self._graph_lease
        if lease is None:
            return

        async def finish(session, force_close: bool) -> None:
            profile = session.profile
            # Tắt VPN TRƯỚC khi đóng: đóng rồi thì không còn trình duyệt nào để
            # bấm nút tắt trong popup của tiện ích nữa.
            await self._vpn_off_after_item(session)
            should_close = (bool(self.cfg.gpm.auto_close_after_done)
                            or force_close
                            or str(profile.id) in self._graph_profiles_to_close)
            if should_close:
                try:
                    await asyncio.sleep(5)
                    await self._gpm_close(profile.id)
                except Exception as exc:  # noqa: BLE001
                    log.warning("Không đóng được profile %s sau graph: %s",
                                profile.name, exc)
            self.pm.release(profile.id, success=True)

        try:
            # failed startup already released/marked the profile, and release()
            # drops those results for us.
            dying = await self.sessions.release(lease)
            # Close/release the profiles concurrently: the settle sleep is per
            # profile, and the next queued item now waits for this cleanup.
            await asyncio.gather(
                *(finish(session, force) for session, force in dying),
                return_exceptions=True)
        finally:
            self._graph_lease = None
            self._graph_profiles_to_close = set()

    # -- helpers -----------------------------------------------------------
    def _output_dir(self, item, platform: str) -> pathlib.Path:
        return item_output_dir(item, self.cfg, platform=platform)

    def _resolve_pool(self, platform):
        """Acquire profiles whose checkbox roles include this platform.

        There is no per-workflow profile selector anymore. All eligible profiles
        for the requested role are considered, capped by the global
        concurrent_profiles setting. One profile may support several platforms.
        """
        role = ProfileRole(platform)
        pool = [p for p in self.db.list_profiles() if p.supports(role)]
        limited = pool[: self.cfg.execution.concurrent_profiles]
        if self._using_graph_profiles:
            return limited
        return [p for p in limited if self.pm.acquire(p.id)]

    def _save_text(self, out_dir: pathlib.Path, task: Task, profile, text: str) -> pathlib.Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        who = (profile.name or profile.id)[:16]
        path = out_dir / f"{task.index:06d}_{task.platform}_{who}.txt"
        path.write_text(text or "", encoding="utf-8")
        return path

    @staticmethod
    def _verify_file(path: pathlib.Path) -> None:
        # §13: file exists and is non-empty
        if not path.exists() or path.stat().st_size == 0:
            raise RuntimeError(f"Output missing or empty: {path}")

    async def _error_shot(self, page, item, task) -> None:
        try:
            d = self.cfg.folders.ensure("error_shots")
            await page.screenshot(path=str(d / f"{item.id}_{task.id}.png"))
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _tasks_match(tasks: list[Task], prompts: list[str], platform: str) -> bool:
        ordered = sorted(tasks, key=lambda task: task.index)
        return len(ordered) == len(prompts) and all(
            task.index == index
            and task.platform == platform
            and task.prompt == prompt
            for index, (task, prompt) in enumerate(zip(ordered, prompts), 1)
        )

    @staticmethod
    def _branch_labels(block) -> list[str]:
        raw = block.params.get("outputs") or []
        labels = [str(value).strip() for value in raw]
        return labels or [""]

    @staticmethod
    def _resolve_attachments(block) -> list[str]:
        """Existing file paths configured on a GPT node to upload with prompts."""
        paths = []
        for value in (block.params.get("attachments") or []):
            path = pathlib.Path(str(value))
            if path.exists():
                paths.append(str(path))
        return paths

    @staticmethod
    def _decode_inline_txt(data: bytes) -> str:
        """Decode the common encodings used by small Windows text files."""
        for encoding in ("utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"):
            try:
                text = data.decode(encoding)
            except (UnicodeDecodeError, UnicodeError):
                continue
            if text.count("\x00") <= max(1, len(text) // 100):
                return text
        return data.decode("utf-8", errors="replace")

    @classmethod
    def _prepare_gpt_txt_inputs(
            cls, prompts: list[str], attachments: list[str]
            ) -> tuple[list[str], list[str]]:
        """Inline .txt files smaller than 3 KB after each GPT prompt.

        Other files, plus .txt files at or above the limit, remain real upload
        attachments.  Attachment order is also the order of inlined contents.
        """
        inline_parts: list[str] = []
        uploads: list[str] = []
        for value in attachments:
            path = pathlib.Path(value)
            try:
                should_inline = (
                    path.suffix.lower() == ".txt"
                    and path.stat().st_size < GPT_INLINE_TXT_MAX_BYTES
                )
                if should_inline:
                    inline_parts.append(
                        cls._decode_inline_txt(path.read_bytes()).strip("\r\n"))
                    continue
            except OSError:
                # Nếu không đọc được, giữ nguyên đường dẫn để trình upload xử
                # lý/báo lỗi như trước thay vì âm thầm làm mất tệp.
                pass
            uploads.append(value)

        if not inline_parts:
            return list(prompts), uploads

        suffix = "".join(f"\n{content}" for content in inline_parts)
        return [prompt.rstrip("\r\n") + suffix for prompt in prompts], uploads

    @staticmethod
    def _node_ports(block) -> list[str]:
        """Tên nội bộ của từng cổng ra, dùng đặt tên file/manifest.

        Node phân nhánh lấy theo tên nhánh người dùng đặt; còn lại lấy
        ``port_ids`` khai trong file node (vd Voice: mp3 + srt).
        """
        return nodes.output_port_ids(block)

    @staticmethod
    def _safe_part(value: str, fallback: str) -> str:
        cleaned = re.sub(r'[\\/:*?"<>|]+', "_", (value or "").strip())
        cleaned = re.sub(r"\s+", "_", cleaned).strip(" ._")
        return cleaned[:70] or fallback

    _image_output_mode = staticmethod(produces_images)

    def _branch_dir(self, item, block) -> pathlib.Path:
        """Thư mục nhánh của node AI — công thức nằm trong chính file node."""
        node_dir = nodes.spec_of(block).result_dirs(item, block, self.cfg)[0]
        node_dir.mkdir(parents=True, exist_ok=True)
        return node_dir

    def _save_branch_text(self, item, block, prompt_index: int,
                          port_index: int, label: str, text: str) -> pathlib.Path:
        node_dir = self._branch_dir(item, block)
        purpose = self._safe_part(label, "output")
        path = node_dir / (
            f"{prompt_index:06d}_file_{port_index + 1:02d}_{purpose}.txt"
        )
        path.write_text(text or "", encoding="utf-8")
        self._verify_file(path)
        return path

    def _save_branch_image(self, item, block, prompt_index: int, port_index: int,
                           label: str, source: str | pathlib.Path) -> pathlib.Path:
        """Move a downloaded image into the node's branch folder, numbered like
        a text branch so both output kinds read the same on disk."""
        src = pathlib.Path(str(source))
        node_dir = self._branch_dir(item, block)
        purpose = self._safe_part(label, "image")
        suffix = src.suffix.lower() if src.suffix.lower() in IMAGE_EXTS else ".png"
        path = node_dir / (
            f"{prompt_index:06d}_file_{port_index + 1:02d}_{purpose}{suffix}"
        )
        if path.exists():
            path.unlink()
        try:
            shutil.move(str(src), str(path))
        except OSError:  # different volume / still-open handle
            shutil.copyfile(str(src), str(path))
        self._verify_file(path)
        # Ảnh tí hon là ảnh lỗi. Xoá và báo lỗi để vòng thử lại của node vẽ lại
        # prompt này, thay vì đẩy một file hỏng xuống Flow/Ghép video.
        min_bytes = self._min_media_bytes()
        if media_guard.is_undersized(path, min_bytes):
            note = media_guard.describe(path, min_bytes)
            media_guard.drop_undersized([path], min_bytes=min_bytes)
            raise RuntimeError(f"Ảnh tải về hỏng ({note}) -> đã xoá, vẽ lại")
        return path

    def _write_branch_manifest(
            self, item, block, labels: list[str],
            outputs: list[list[StageOutput]], *, prompts: list[str] | None = None,
            assignments: dict[int, tuple[str, str]] | None = None) -> None:
        """Write durable prompt/profile/result details for an AI node."""
        node_dir = self._branch_dir(item, block)
        old_assignments: dict[int, tuple[str, str]] = {}
        try:
            old_rows = json.loads(
                (node_dir / "manifest.json").read_text(encoding="utf-8"))
            for old in old_rows if isinstance(old_rows, list) else []:
                index = int(old.get("task") or 0)
                old_assignments[index] = (
                    str(old.get("profile_id") or ""),
                    str(old.get("profile_name") or ""),
                )
        except (OSError, ValueError, TypeError):
            pass
        assignments = {**old_assignments, **(assignments or {})}
        prompts = list(prompts or [])
        rows = []
        task_count = max((len(packets) for packets in outputs), default=0)
        for prompt_index in range(task_count):
            for port_index, packets in enumerate(outputs):
                if prompt_index >= len(packets):
                    continue
                packet = packets[prompt_index]
                profile_id, profile_name = assignments.get(prompt_index + 1, ("", ""))
                rows.append({
                    "task": prompt_index + 1,
                    "prompt": prompts[prompt_index] if prompt_index < len(prompts) else "",
                    "profile_id": profile_id,
                    "profile_name": profile_name,
                    "file_number": port_index + 1,
                    "purpose": labels[port_index],
                    "path": packet.file,
                    "status": "success",
                })
        (node_dir / "manifest.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        with (node_dir / "manifest.csv").open(
                "w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(
                handle, fieldnames=[
                    "task", "prompt", "profile_id", "profile_name", "file_number",
                    "purpose", "path", "status",
                ])
            writer.writeheader()
            writer.writerows(rows)

    @staticmethod
    def _recover_legacy_branch_renames(node_dir: pathlib.Path) -> None:
        """Infer aliases for images renamed before alias sidecars existed.

        Old manifests retain the canonical GPT filename while Rename moved the
        only physical file to another basename in the same branch directory.
        Recovery is intentionally conservative: for each extension, the number
        of unexplained files must exactly equal the number of missing manifest
        outputs. Otherwise nothing is guessed and the normal rerun path wins.
        """
        manifest_path = node_dir / "manifest.json"
        try:
            rows = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(rows, list):
            return

        missing_by_suffix: dict[str, list[tuple[tuple[int, int], pathlib.Path]]] = (
            defaultdict(list))
        explained: set[pathlib.Path] = set()
        canonical_names: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            canonical = pathlib.Path(str(row.get("path") or ""))
            if canonical.parent != node_dir or canonical.suffix.lower() not in IMAGE_EXTS:
                continue
            canonical_names.add(canonical.name.casefold())
            resolved = resolve_renamed_path(canonical)
            if is_usable(resolved):
                explained.add(resolved)
                continue
            order = (int(row.get("task") or 0), int(row.get("file_number") or 0))
            missing_by_suffix[canonical.suffix.lower()].append((order, canonical))

        if not missing_by_suffix:
            return
        candidates_by_suffix: dict[str, list[pathlib.Path]] = defaultdict(list)
        for candidate in node_dir.iterdir():
            if (not candidate.is_file()
                    or candidate.suffix.lower() not in IMAGE_EXTS
                    or candidate.name.casefold() in canonical_names
                    or candidate in explained):
                continue
            candidates_by_suffix[candidate.suffix.lower()].append(candidate)

        for suffix, missing in missing_by_suffix.items():
            candidates = sorted(candidates_by_suffix.get(suffix, []),
                                key=lambda path: path.name.casefold())
            missing = sorted(missing, key=lambda pair: pair[0])
            if len(candidates) != len(missing):
                continue
            for (_order, canonical), candidate in zip(missing, candidates):
                record_rename_alias(canonical, candidate)
                log.info("Resume nhận diện file GPT ảnh đã đổi tên: %s -> %s",
                         canonical.name, candidate.name)

    @staticmethod
    def _recover_legacy_single_rename(
            canonical: pathlib.Path, checkpoint: NodeCheckpoint) -> None:
        """Recover an old completed single-file node such as Edit output.mp4."""
        if is_usable(canonical) or not checkpoint.read().get("done"):
            return
        candidates = [
            path for path in canonical.parent.iterdir()
            if path.is_file()
            and not path.name.startswith(".")
            and path.suffix.lower() == canonical.suffix.lower()
        ]
        if len(candidates) != 1:
            return
        record_rename_alias(canonical, candidates[0])
        log.info("Resume nhận diện output đã đổi tên: %s -> %s",
                 canonical.name, candidates[0].name)

    def _text_resume_rows(self, item, block, prompts: list[str], labels: list[str],
                          image_mode: bool, attachments: list[str], *,
                          keys: list[str] | None = None, allow: bool = True
                          ) -> tuple[list[list[StageOutput] | None], ResumePlan]:
        """Đọc thư mục nhánh của node để biết prompt nào đã có đủ file.

        ``keys`` là chuỗi dùng để nhận dạng từng prompt. Lúc tự sửa đầu ra hỏng,
        prompt thật bị nối thêm câu hướng dẫn sửa, nên phải hash prompt gốc thì
        lần chạy sau mới nhận ra là cùng một việc.
        """
        platform = block.type.value
        expected = len(labels)
        node_dir = self._branch_dir(item, block)
        checkpoint = NodeCheckpoint(node_dir, node_id=block.id, node_type=platform)
        hashes = [digest(value) for value in (keys or prompts)]
        signature = digest({
            "type": platform,
            "labels": labels,
            "image": bool(image_mode),
            "ports": expected,
            "attachments": sorted(file_stamp(path) for path in attachments),
        })

        min_bytes = self._min_media_bytes() if image_mode else 0
        if image_mode:
            self._recover_legacy_branch_renames(node_dir)

        located_by_index: dict[int, list[StageOutput]] = {}

        # Một lượt quét thư mục node, gom sẵn theo (số prompt, cổng). Bản cũ
        # glob riêng cho từng cặp: 500 prompt × 3 cổng = 1500 lượt quét toàn
        # thư mục trước khi node kịp chạy dòng đầu tiên.
        branch_index: dict[tuple[int, int], list[pathlib.Path]] = {}
        try:
            for entry in node_dir.iterdir():
                match = BRANCH_FILE_RE.match(entry.name)
                if match:
                    branch_index.setdefault(
                        (int(match.group(1)), int(match.group(2))), []).append(entry)
        except OSError:
            pass

        def locate(index: int):
            """Kết quả cũ của prompt số ``index`` nếu đủ cả ``expected`` cổng."""
            row: list[StageOutput] = []
            for port in range(expected):
                found = None
                pattern = f"{index:06d}_file_{port + 1:02d}_*"
                candidates = list(branch_index.get((index, port + 1), ()))
                candidates.extend(renamed_paths(node_dir, pattern))
                for path in sorted(dict.fromkeys(candidates)):
                    if media_guard.is_undersized(path, min_bytes):
                        # Ảnh hỏng của lần chạy trước: xoá để prompt này được vẽ lại.
                        media_guard.drop_undersized(
                            [path], min_bytes=min_bytes,
                            log=lambda message: log.warning("%s", message))
                        continue
                    if is_usable(path):
                        found = path
                        break
                if found is None:
                    return None
                if image_mode:
                    row.append(StageOutput(str(found), str(found)))
                else:
                    try:
                        row.append(StageOutput(
                            found.read_text(encoding="utf-8"), str(found)))
                    except OSError:
                        return None      # file hỏng -> coi như chưa làm
            located_by_index[index] = row
            return row

        if allow and self._resume_on():
            plan = checkpoint.plan(signature, hashes, locate)
        else:
            plan = full_run(
                len(prompts), reason="chạy lại từ đầu",
                stale=[index for index in range(1, len(prompts) + 1)
                       if locate(index) is not None])

        for index in plan.stale:
            self._drop_files(
                pathlib.Path(packet.file) for packet in located_by_index.get(index, [])
                if packet.file)
            self._drop_files(node_dir.glob(f"{index:06d}_file_*"))
        # Ghi chữ ký NGAY trước khi chạy: nửa chừng bị lỗi thì các file đã tải
        # được vẫn còn đọc hiểu được ở lần chạy sau.
        checkpoint.write(
            signature=signature,
            prompts={index: hashes[index - 1]
                     for index in range(1, len(prompts) + 1)})
        self._emit_resume(item, block, plan, platform)

        rows: list[list[StageOutput] | None] = [None] * len(prompts)
        for index, row in plan.reuse.items():
            rows[index - 1] = row
        return rows, plan

    @staticmethod
    def _rows_to_ports(platform: str, rows: list[list[StageOutput] | None],
                       expected: int) -> list[list[StageOutput]]:
        outputs: list[list[StageOutput]] = [[] for _ in range(expected)]
        for pos, row in enumerate(rows):
            if row is None:
                raise RuntimeError(
                    f"Bước {platform.upper()} không tạo được kết quả cho input "
                    f"#{pos + 1} (không profile nào mở được?).")
            for port_index, packet in enumerate(row):
                outputs[port_index].append(packet)
        return outputs

    async def _run_text_stage_multi(self, item, block, prompts: list[str],
                                    graph_attachments: list[str] | None = None,
                                    *, resume_keys: list[str] | None = None,
                                    allow_resume: bool = True
                                    ) -> list[list[StageOutput]]:
        """Run GPT/Gemini across every assigned profile and map generated files
        to numbered output ports.

        Fan-out: one worker per profile, all draining a shared prompt queue. Each
        result is slotted back by original prompt position. During graph runs the
        browser profile is shared safely and each concurrently-ready node owns a
        separate tab, including the one-profile/two-GPT case.
        """
        platform = block.type.value
        labels = self._branch_labels(block)
        expected = len(labels)
        image_mode = self._image_output_mode(block)
        graph_shared = self._using_graph_profiles

        # Attachments are uploaded with every prompt this node sends: static
        # files from the node's params PLUS any file wired into its "đính kèm"
        # input port. GPT, Gemini and Claude all implement the same contract.
        # Chúng đổi thì kết quả cũ hết giá trị, nên phải biết trước khi so checkpoint.
        attachments: list[str] = []
        if platform in ATTACHMENT_PLATFORMS:
            wired = [str(a) for a in (graph_attachments or [])
                     if a and pathlib.Path(a).exists()]
            attachments = list(dict.fromkeys(self._resolve_attachments(block) + wired))

        # Riêng GPT: .txt nhỏ không upload mà được nhập đúng thứ tự
        # ``prompt + \n + nội dung file``.  Resume key cũng phải chứa phần chữ
        # đã chèn để sửa nội dung file sẽ làm kết quả cũ mất hiệu lực.
        if platform == BlockType.GPT.value:
            source_attachments = list(attachments)
            prompts, attachments = self._prepare_gpt_txt_inputs(
                prompts, source_attachments)
            if resume_keys is not None:
                resume_keys, _unused = self._prepare_gpt_txt_inputs(
                    resume_keys, source_attachments)

        # rows[pos] = the `expected` StageOutputs produced for prompts[pos],
        # filled by whichever profile happened to handle that position — hoặc
        # điền sẵn từ file lần chạy trước để lần này chỉ chạy phần còn thiếu.
        rows, plan = self._text_resume_rows(
            item, block, prompts, labels, image_mode, attachments,
            keys=resume_keys, allow=allow_resume)
        if plan.complete:
            # Không mở trình duyệt nào: node này đã xong từ lần chạy trước.
            outputs = self._rows_to_ports(platform, rows, expected)
            self._write_branch_manifest(
                item, block, labels, outputs, prompts=prompts)
            log.info("Bỏ qua bước %s: đủ %d/%d kết quả trong thư mục lưu.",
                     platform.upper(), len(prompts), len(prompts))
            self._emit(type="stage_done", item=item.id, platform=platform,
                       node=block.id,
                       total=len(prompts), branches=expected,
                       reused=len(prompts), skipped=True)
            return outputs

        todo = plan.todo
        pool = self._resolve_pool(platform)
        if not pool:
            raise RuntimeError(
                f"Không có profile khả dụng cho bước {platform.upper()}. "
                "Hãy gán đúng vai trò trong Quản lý Profile."
            )
        # Never open more browsers than there are prompts to feed them.
        n_workers = min(len(pool), len(todo))
        active = pool[:n_workers]
        if not graph_shared:
            for extra in pool[n_workers:]:
                self.pm.release(extra.id)

        timeout = float(block.params.get("result_timeout")
                        or self.cfg.execution.result_timeout)

        queue: asyncio.Queue = asyncio.Queue()
        for index in todo:
            queue.put_nowait((index - 1, prompts[index - 1]))
        stage_fail: dict = {}
        stop = asyncio.Event()
        assignments: dict[int, tuple[str, str]] = {}

        self._emit(type="stage_start", item=item.id, platform=platform,
                   node=block.id,
                   total=len(prompts), todo=len(todo), reused=len(plan.reuse),
                   branches=expected, workers=len(active),
                   output_kind="image" if image_mode else "txt")
        log.info("Pipeline stage %s: %d/%d input(s) cần chạy, %d branch(es) (%s), "
                 "%d profile(s): %s",
                 platform, len(todo), len(prompts), expected,
                 "ảnh" if image_mode else "txt",
                 len(active), ", ".join(p.name for p in active))

        async def worker(profile) -> None:
            page = None
            try:
                if graph_shared:
                    _browser, _ctx, page = await self._new_graph_page(profile)
                else:
                    start = await self._gpm_start(profile.id)
                    browser = await self._connect_profile_browser(
                        cdp_url_from_start(start), profile.id)
                    _ctx, page = await main_page(browser)
            except Exception as exc:  # noqa: BLE001
                if graph_shared and is_driver_dead(exc):
                    try:
                        await self._recycle_graph_profile_session(
                            profile,
                            reason=(f"{platform.upper()} không tạo được tab mới: "
                                    f"{str(exc)[:180]}"),
                        )
                        _browser, _ctx, page = await self._new_graph_page(profile)
                    except Exception as reopen_exc:  # noqa: BLE001
                        exc = reopen_exc
                if page is not None:
                    log.info("Stage %s: profile %s đã mở lại trình duyệt/tab mới",
                             platform, profile.name)
                else:
                    # A profile that will not open must not sink the batch: its share
                    # of the queue stays for whichever profiles did open.
                    log.error("Stage %s: profile %s không mở được: %s",
                              platform, profile.name, exc)
                    if not graph_shared:
                        self.pm.release(profile.id, error=str(exc))
                    return

            driver = make_driver(platform, page, self.store)
            url = getattr(self.cfg.urls, platform)
            try:
                while not self._cancel.is_set() and not stop.is_set():
                    try:
                        pos, prompt = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    index = pos + 1
                    last_error: Exception | None = None
                    for attempt in range(1, item.retry_policy.max_attempts + 1):
                        if self._cancel.is_set() or stop.is_set():
                            return
                        assignments[index] = (str(profile.id), str(profile.name or ""))
                        self._emit(type="stage_task_start", item=item.id,
                                   node=block.id, platform=platform, index=index,
                                   attempt=attempt, prompt=prompt,
                                   profile_id=profile.id, profile=profile.name)
                        try:
                            await driver.open(url)
                            extra = {"attachments": attachments} if attachments else {}
                            if image_mode:
                                image_runner = getattr(driver, "run_prompt_images", None)
                                if not callable(image_runner):
                                    raise RuntimeError(
                                        f"Nền tảng {platform.upper()} chưa hỗ trợ đầu ra ảnh.")
                                raw = await image_runner(prompt, timeout=timeout, **extra)
                            else:
                                multi_runner = getattr(driver, "run_prompt_outputs", None)
                                if callable(multi_runner):
                                    multi_extra = dict(extra)
                                    if platform == "gemini":
                                        # Gemini publishes generated-file chips
                                        # after the prose footer. Its driver
                                        # needs the configured count so it can
                                        # wait for every branch instead of
                                        # returning the combined prose early.
                                        multi_extra["expected_outputs"] = expected
                                    raw = await multi_runner(
                                        prompt, timeout=timeout, **multi_extra)
                                else:
                                    raw = [await driver.run_prompt(prompt, timeout=timeout, **extra)]
                            responses = [str(value).strip() for value in (raw or [])
                                         if str(value).strip()]
                            unit = "ảnh" if image_mode else "file văn bản"
                            if expected == 1:
                                if not responses:
                                    raise RuntimeError(
                                        f"{platform.upper()} trả về kết quả rỗng")
                                if len(responses) > 1:
                                    log.warning(
                                        "%s trả về %d %s nhưng node chỉ có 1 cổng; "
                                        "chỉ dùng cái đầu tiên",
                                        platform, len(responses), unit)
                                    if image_mode:
                                        # The extra pictures were downloaded to
                                        # temp; nothing will move them out.
                                        for unused in responses[1:]:
                                            try:
                                                pathlib.Path(unused).unlink()
                                            except OSError:
                                                pass
                                responses = responses[:1]
                            elif len(responses) != expected:
                                raise RuntimeError(
                                    f"Node {platform.upper()} được đặt {expected} nhánh nhưng "
                                    f"câu trả lời có {len(responses)} {unit}. "
                                    f"Prompt phải tạo đúng {expected} "
                                    f"{'ảnh' if image_mode else 'file .txt'} theo thứ tự "
                                    "File 1, File 2…")

                            row: list[StageOutput] = []
                            for port_index, response in enumerate(responses):
                                if image_mode:
                                    saved = self._save_branch_image(
                                        item, block, index, port_index,
                                        labels[port_index], response)
                                    # value == file: một packet FILE thật, nối
                                    # thẳng được vào Đổi tên / Ghép video.
                                    row.append(StageOutput(str(saved), str(saved)))
                                else:
                                    saved = self._save_branch_text(
                                        item, block, index, port_index,
                                        labels[port_index], response)
                                    row.append(StageOutput(response, str(saved)))
                            rows[pos] = row
                            self._emit(type="stage_task_done", item=item.id,
                                       node=block.id, platform=platform, index=index,
                                       profile_id=profile.id, profile=profile.name,
                                       files=len(responses),
                                       output_files=[packet.file for packet in row
                                                     if packet.file])
                            break
                        except Exception as exc:  # noqa: BLE001
                            last_error = exc
                            self._emit(
                                type="stage_task_error", item=item.id, node=block.id,
                                platform=platform, index=index, attempt=attempt,
                                profile_id=profile.id, profile=profile.name,
                                prompt=prompt, error=str(exc)[:600],
                                final=attempt >= item.retry_policy.max_attempts)
                            log.warning("Pipeline stage %s input %d lần %d lỗi: %s",
                                        platform, index, attempt, exc)
                            shot_task = Task(item_id=item.id, index=index,
                                             prompt=prompt, platform=platform)
                            await self._error_shot(page, item, shot_task)
                            if (graph_shared and is_driver_dead(exc)
                                    and attempt < item.retry_policy.max_attempts):
                                # GPT/Claude/Gemini may be invoked after a long Flow
                                # stage. If its shared tab/context was closed meanwhile,
                                # retrying on the same dead Page can never recover.
                                # First try a fresh tab in the still-live context; only
                                # restart GPM when the whole cached context is dead.
                                await self._close_page_quietly(page)
                                try:
                                    _browser, _ctx, page = await self._new_graph_page(
                                        profile)
                                except Exception as page_exc:  # noqa: BLE001
                                    await self._recycle_graph_profile_session(
                                        profile,
                                        reason=(f"{platform.upper()} mất browser: "
                                                f"{str(page_exc)[:180]}"),
                                    )
                                    _browser, _ctx, page = await self._new_graph_page(
                                        profile)
                                driver = make_driver(platform, page, self.store)
                                log.warning(
                                    "Stage %s: tab/browser đã đóng -> mở tab mới "
                                    "trước lượt thử %d", platform, attempt + 1)
                    else:
                        # Branch alignment is all-or-nothing, so a prompt that
                        # never produced its files fails the whole stage; signal
                        # the other workers to stop.
                        stage_fail.setdefault("exc", RuntimeError(
                            f"Bước {platform.upper()} lỗi ở input #{index}: {last_error}"))
                        stop.set()
                        return
                    await asyncio.sleep(self.cfg.execution.inter_prompt_delay)
            finally:
                if graph_shared:
                    try:
                        if page is not None and not page.is_closed():
                            await page.close()
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    if self.cfg.gpm.auto_close_after_done:
                        try:
                            await asyncio.sleep(5)
                            await self._gpm_close(profile.id)
                        except Exception:  # noqa: BLE001
                            pass
                    self.pm.release(profile.id, success=True)

        await asyncio.gather(*(asyncio.create_task(worker(p)) for p in active),
                             return_exceptions=True)

        if self._cancel.is_set():
            raise RuntimeError("Đã hủy workflow")
        if "exc" in stage_fail:
            raise stage_fail["exc"]

        outputs = self._rows_to_ports(platform, rows, expected)

        self._write_branch_manifest(
            item, block, labels, outputs, prompts=prompts, assignments=assignments)
        self._emit(type="stage_done", item=item.id, platform=platform,
                   node=block.id,
                   total=len(prompts), branches=expected,
                   reused=len(plan.reuse))
        return outputs

    async def _run_text_stage(self, item, block, prompts: list[str]) -> list[str]:
        """Legacy linear pipeline: consume the first/default output port."""
        ports = await self._run_text_stage_multi(item, block, prompts)
        return [packet.value for packet in ports[0]]

    async def _prepare_inputs(self, item, terminal_index: int) -> list[str]:
        """Evaluate every block before the final platform block in order.

        ĐÂY LÀ ĐƯỜNG TUYẾN TÍNH CŨ, đã đóng băng: nó chỉ hiểu đúng bốn loại node
        có từ trước khi có sơ đồ. Node mới KHÔNG cần (và không nên) chen vào
        đây — khai ``graph_only=True`` trong file node là mọi mục chứa nó đều
        chạy bằng engine sơ đồ, nơi việc điều phối đọc thẳng từ registry.
        """
        payload: str | list[str] = ""
        for index, block in enumerate(item.blocks):
            if not block.enabled:
                continue
            if index == terminal_index:
                break
            if block.type == BlockType.PROMPT:
                payload = load_source(block)
            elif block.type == BlockType.READ_FILE:
                raise RuntimeError(
                    "Node Truyền tệp chỉ truyền file thật; hãy nối node này vào GPT "
                    "trong Sơ đồ cùng với một node Prompt.")
            elif block.type == BlockType.SPLIT:
                payload = split_text(payload, block.params)
            elif block.type == BlockType.FILTER:
                values = payload if isinstance(payload, list) else [payload]
                payload = filter_list(values, block.params)
            elif block.type in BRANCHABLE_TYPES:
                values = payload if isinstance(payload, list) else [payload]
                values = [value for value in values if value and value.strip()]
                if not values:
                    raise RuntimeError(
                        f"Bước {block.type.value.upper()} không có dữ liệu đầu vào"
                    )
                # Await is the ordering boundary: following steps receive the
                # completed response, never the original prompt.
                payload = await self._run_text_stage(item, block, values)

        if isinstance(payload, str):
            return [payload] if payload.strip() else []
        return [value for value in payload if value and value.strip()]

    # -- graph execution ---------------------------------------------------
    def _should_run_graph(self, item) -> bool:
        return uses_branched_graph(item)

    def _graph_plan(self, item):
        enabled = {block.id: block for block in item.blocks if block.enabled}
        edges = [edge for edge in item.edges
                 if edge.source in enabled and edge.target in enabled]
        if not edges:
            raise RuntimeError("Sơ đồ chưa có đường nối hợp lệ.")
        participating = {edge.source for edge in edges} | {edge.target for edge in edges}
        order_index = {block.id: index for index, block in enumerate(item.blocks)}
        incoming: dict[str, list] = defaultdict(list)
        outgoing: dict[str, list] = defaultdict(list)
        indegree = {block_id: 0 for block_id in participating}
        for edge in edges:
            incoming[edge.target].append(edge)
            outgoing[edge.source].append(edge)
            indegree[edge.target] += 1

        ready = sorted((block_id for block_id, value in indegree.items() if value == 0),
                       key=lambda block_id: order_index.get(block_id, 10**9))
        ordered_ids: list[str] = []
        while ready:
            block_id = ready.pop(0)
            ordered_ids.append(block_id)
            for edge in outgoing.get(block_id, []):
                indegree[edge.target] -= 1
                if indegree[edge.target] == 0:
                    ready.append(edge.target)
                    ready.sort(key=lambda value: order_index.get(value, 10**9))
        if len(ordered_ids) != len(participating):
            raise RuntimeError("Sơ đồ có vòng lặp hoặc đường nối không hợp lệ.")
        return [enabled[block_id] for block_id in ordered_ids], incoming, outgoing

    def _resolve_flow_pool(self):
        """Acquire every profile whose selected roles include Flow in one shot.

        Flow always runs ALL eligible Flow profiles. Profile selection is fully
        automatic by assigned role throughout the application.
        """
        all_profiles = self.db.list_profiles()
        candidates = [p for p in all_profiles if p.supports(ProfileRole.FLOW)]

        if self._using_graph_profiles:
            return candidates

        acquired = []
        busy = []
        for profile in candidates:
            if self.pm.acquire(profile.id):
                acquired.append(profile)
            else:
                busy.append(profile.name or profile.id)
        if busy:
            for profile in acquired:
                self.pm.release(profile.id)
            raise RuntimeError(
                "Các profile Flow đang bận/khóa nên không thể chạy toàn bộ một lượt: "
                + ", ".join(busy))
        return acquired

    def _make_flow_driver(self, page, options: dict, *, progress, stall_recovery):
        """Dựng driver của đúng loại node: Flow công cụ hoặc Flow Fast API."""
        common = dict(
            log=lambda message: log.info("FLOW %s", message),
            progress=progress,
            cancelled=self._cancel.is_set,
            stall_recovery=stall_recovery,
        )
        if bool(options.get("api_mode", False)):
            return FlowApiDriver(
                page,
                model_keys=dict(options.get("model_keys") or {}),
                image_model_keys=dict(options.get("image_model_keys") or {}),
                **common,
            )
        return FlowBatchMediaDriver(
            page,
            tool_ids=self.cfg.flow.tool_ids,
            persist_tool_ids=self._persist_flow_tool_ids,
            **common,
        )

    def _flow_options(self, block) -> dict:
        """Merge global Flow defaults with per-node overrides."""
        options = self.cfg.flow.model_dump()
        # tool_ids is runtime cache, never overridden by a node.
        options.pop("tool_ids", None)
        for key, value in (block.params or {}).items():
            if key == "flow_url" and not str(value or "").strip():
                continue
            options[key] = value
        # Đường chạy do LOẠI NODE quyết định, đặt sau cùng để không tham số nào
        # đè được. Trước đây đây là một ô tick trong cài đặt: node cũ lưu từ
        # phiên bản trước không có khoá đó, cài đặt chung và tham số node lại
        # trộn vào nhau, nên "đã tick mà vẫn chạy công cụ" là chuyện không tra
        # ra được bằng cách nhìn sơ đồ. Giờ nhìn tên node là biết.
        block_type = getattr(block, "type", None)
        if block_type is None:
            # Compatibility for small integrations/test doubles created before
            # Block gained a distinct FLOW_FAST type. Real persisted Blocks are
            # migrated by Block.migrate_legacy_flow_mode on load.
            options["api_mode"] = bool(
                (getattr(block, "params", None) or {}).get("api_mode", False))
        else:
            options["api_mode"] = bool(
                (nodes.attr(block_type, "extra", {}) or {}).get("api_mode", False))
        options["flow_url"] = str(
            options.get("flow_url") or getattr(self.cfg.urls, "flow", "")
            or "https://labs.google/fx/vi/tools/flow")
        # Urban VPN no longer rotates on a wall-clock interval. The Flow driver
        # uses this watchdog threshold only while the current profile is still
        # missing outputs and has not downloaded any new numbered media.
        options["stall_timeout_seconds"] = int(
            self.cfg.urban_vpn_rotation.stall_timeout_seconds)
        # Mọi khoá còn lại (min_media_kb, chunk_prompts, keep_tool_warm,
        # stall_busy_multiplier…) đã có sẵn trong model_dump ở trên, và params
        # của node đè lên nếu người dùng đặt riêng.
        return options

    @staticmethod
    def _character_name_from_path(path: pathlib.Path) -> str:
        """Tên nhân vật CHÍNH LÀ tên ảnh: ``A.png`` -> ``A``.

        Ảnh do node GPT vẽ ra được app lưu theo khuôn ``000001_file_01_<nhãn>``;
        phần đánh số đó là của app chứ không phải tên người dùng đặt, nên bỏ đi
        và giữ đúng nhãn nhánh ("nhân vật A"…) làm tên nhân vật.
        """
        stem = str(path.stem).strip()
        cleaned = re.sub(r"^\d{4,}_file_\d{1,3}_", "", stem).strip(" ._-")
        return cleaned or stem or path.name

    @classmethod
    def _flow_character_images(cls, block) -> list[tuple[str, str]]:
        """Ảnh nhân vật gán sẵn trong cài đặt của node (ô 'Ảnh nhân vật N').

        Ô thứ ba chỉ có trên node Flow Fast; node Flow công cụ không hiện nó nên
        params không bao giờ mang khoá đó, và vòng lặp tự bỏ qua.
        """
        params = block.params or {}
        result = []
        for index in (1, 2, 3):
            raw_path = str(params.get(f"character_{index}_image") or "").strip()
            if not raw_path:
                continue
            path = pathlib.Path(raw_path)
            if not path.is_file():
                raise RuntimeError(f"Flow: không thấy ảnh nhân vật {index}: {path}")
            name = str(params.get(f"character_{index}_name") or "").strip()
            result.append((str(path), name or cls._character_name_from_path(path)))
        return result

    @classmethod
    def _flow_character_packets(cls, packets: list[StageOutput], *,
                               strict: bool) -> list[tuple[str, str]]:
        """Ảnh nhân vật kéo thẳng từ node khác vào Flow.

        Nguồn nào cũng được miễn là ra file ảnh thật: GPT vẽ ảnh, Truyền tệp,
        Đổi tên… Tên nhân vật lấy từ tên ảnh, nên đặt tên file là đặt tên nhân vật.

        ``strict`` = gói đến từ cổng 'Nhân vật 1/2', tức người dùng đã nói rõ đây
        là nhân vật: thứ không phải ảnh là lỗi cấu hình, phải báo ngay. Còn ảnh
        lọt vào cổng Prompt thì chỉ nhặt (ảnh không thể là prompt), không báo lỗi.
        """
        result: list[tuple[str, str]] = []
        for packet in packets:
            candidate = str(packet.file or packet.value or "").strip()
            if not candidate:
                continue
            path = pathlib.Path(candidate)
            if path.suffix.lower() not in IMAGE_EXTS:
                if strict:
                    shown = " ".join(candidate.split())[:80]
                    raise GeneratedInputError(
                        "Cổng 'Ảnh nhân vật' của node FLOW chỉ nhận file ảnh "
                        f"({', '.join(sorted(IMAGE_EXTS))}); nhận được: {shown}",
                        target_ports=FLOW_CHARACTER_PORTS)
                continue
            if not path.is_file():
                if strict:
                    raise GeneratedInputError(
                        f"Flow: không thấy ảnh nhân vật: {path}",
                        target_ports=FLOW_CHARACTER_PORTS)
                continue
            result.append((str(path), cls._character_name_from_path(path)))
        return result

    def _flow_characters(self, block, inputs: list[StageOutput],
                         character_inputs: list[StageOutput]) -> list[tuple[str, str]]:
        """Danh sách nhân vật cuối cùng của một node Flow, theo thứ tự ưu tiên.

        1. Cổng 'Nhân vật 1' rồi 'Nhân vật 2' — ảnh kéo vào từ GPT/Truyền tệp/
           Đổi tên… Cổng nào trống thì nhân vật sau dồn lên slot còn trống.
        2. Ảnh lọt vào cổng Prompt: ảnh không dùng làm prompt được, nên hiểu là
           người dùng muốn nó làm nhân vật thay vì lặng lẽ bỏ đi như trước.
        3. Ô 'Ảnh nhân vật 1/2' trong cài đặt của node (giá trị mặc định).

        Cổng thắng cài đặt, giống các node khác ("trống nếu đã nối cổng"), và ảnh
        trùng đường dẫn chỉ được nạp một lần.
        """
        chosen: list[tuple[str, str]] = []
        seen: set[str] = set()
        for path, name in (self._flow_character_packets(character_inputs, strict=True)
                           + self._flow_character_packets(inputs, strict=False)
                           + self._flow_character_images(block)):
            try:
                key = str(pathlib.Path(path).resolve()).lower()
            except OSError:
                key = str(path).lower()
            if key in seen:
                continue
            seen.add(key)
            chosen.append((path, name))
        cap = self._flow_character_cap(block)
        if len(chosen) > cap:
            log.warning(
                "Flow chỉ nạp được %d nhân vật; bỏ qua: %s",
                cap, ", ".join(name for _, name in chosen[cap:]))
        return chosen[:cap]

    @staticmethod
    def _flow_character_cap(block) -> int:
        """Node này nạp được mấy nhân vật.

        Hai đường chạy có trần khác nhau và đó là sự thật của nhà cung cấp, không
        phải lựa chọn của app: công cụ Batch Media Master chỉ có hai ô nhân vật,
        còn nhánh ``r2v`` của API khai ``maxCharacters: 3``.
        """
        if (nodes.attr(getattr(block, "type", None), "extra", {}) or {}
                ).get("api_mode", False):
            return MAX_REFERENCE_IMAGES
        return MAX_CHARACTERS

    def _flow_prompt_list(self, inputs: list[StageOutput], mode: str) -> list[str]:
        """Convert upstream graph packets to the standalone tool's prompt list."""
        raw_values: list[str] = []
        for packet in inputs:
            if self._is_file_packet(packet):
                path = pathlib.Path(str(packet.file))
                if path.suffix.lower() in {".txt", ".md", ".csv", ".jsonl"} and path.is_file():
                    raw_values.append(path.read_text(encoding="utf-8-sig"))
                continue
            if str(packet.value or "").strip():
                raw_values.append(str(packet.value))

        prompts: list[str] = []
        if mode == "packets":
            candidates = raw_values
        else:
            candidates = []
            for value in raw_values:
                candidates.extend(value.splitlines())
        for raw in candidates:
            text = str(raw).strip()
            if not text:
                continue
            # Preserve the original FlowWorker behavior: only strip N. / N), not
            # values such as 16:9, 1990:, or 2-3 that are real prompt content.
            text = re.sub(r"^\s*\d+\s*[.)]\s*", "", text).strip()
            if text:
                prompts.append(text)
        return prompts

    def _flow_output_dir(self, item, block) -> pathlib.Path:
        """Thư mục media của node Flow — công thức nằm trong chính file node."""
        base = nodes.spec_of(block).result_dirs(item, block, self.cfg)[0]
        base.mkdir(parents=True, exist_ok=True)
        return base

    @staticmethod
    def _flow_barrier_signature(block) -> str:
        """Fingerprint Flow settings without its generated upstream prompts.

        A fully materialized Flow node is a resume barrier: its media is the
        durable value the graph needs, so a deleted GPT TXT used only to create
        that media must not force GPT to run again.  Flow's own settings still
        invalidate barriers produced by versions that store this fingerprint.
        """
        raw_type = getattr(block, "type", BlockType.FLOW)
        node_type = getattr(raw_type, "value", str(raw_type or "flow"))
        return digest({
            "type": node_type,
            "params": getattr(block, "params", {}) or {},
        })

    def _flow_resume_barrier(self, item, block) -> FlowResumeBarrier | None:
        """Load or resume Flow without evaluating its prompt-producing nodes.

        Complete legacy checkpoints need only their durable media. New
        checkpoints also keep the raw prompts and wired character snapshot, so
        a partial Flow run can regenerate only missing media without reopening
        GPT merely to reconstruct an already-consumed TXT file.
        """
        if not self._resume_on() or block.type not in FLOW_TYPES:
            return None
        output_dir = self._flow_output_dir(item, block)
        checkpoint = NodeCheckpoint(
            output_dir, node_id=block.id, node_type="flow")
        data = checkpoint.read()
        stored = data.get("prompts") if data else None
        if not isinstance(stored, dict) or not stored:
            return None
        barrier_signature = str(data.get("barrier_signature") or "")
        if (barrier_signature
                and barrier_signature != self._flow_barrier_signature(block)):
            return None
        try:
            numbers = sorted(int(value) for value in stored)
        except (TypeError, ValueError):
            return None
        if numbers != list(range(1, len(numbers) + 1)):
            return None

        raw_prompts = data.get("raw_prompts") or []
        prompts = [str(value) for value in raw_prompts] if isinstance(
            raw_prompts, list) else []
        prompts_valid = (
            len(prompts) == len(numbers)
            and all(stored.get(str(index)) == digest(prompts[index - 1])
                    for index in numbers)
        )
        raw_characters = data.get("character_images") or []
        character_images: list[tuple[str, str]] = []
        if isinstance(raw_characters, list):
            for value in raw_characters:
                if isinstance(value, (list, tuple)) and len(value) >= 2:
                    character_images.append((str(value[0]), str(value[1])))

        options = self._flow_options(block)
        min_bytes = self._min_media_bytes(options)
        media_index = media_guard.numbered_media_index(output_dir)
        packets: list[StageOutput] = []
        complete = True
        for number in numbers:
            paths = list(media_index.get(number, ()))
            paths.extend(renamed_paths(output_dir, f"{number}.*"))
            paths = [path for path in sorted(dict.fromkeys(paths))
                     if path.suffix.lower() in MEDIA_EXTS]
            media_guard.drop_undersized(
                paths, min_bytes=min_bytes,
                log=lambda message: log.warning("FLOW %s", message))
            usable = [path for path in paths if is_usable(path)]
            if not usable:
                complete = False
                continue
            path = str(usable[0])
            packets.append(StageOutput(path, path))
        if complete and not barrier_signature:
            # Upgrade checkpoints created by older app versions only after all
            # outputs passed validation. From now on, editing Flow settings
            # invalidates this reused barrier normally.
            checkpoint.write(
                signature=str(data.get("signature") or ""),
                prompts={int(number): str(value)
                         for number, value in stored.items()},
                done=True,
                outputs=[packet.file for packet in packets],
                extra={
                    "barrier_signature": self._flow_barrier_signature(block),
                    **({"raw_prompts": prompts} if prompts_valid else {}),
                    **({"character_images": character_images}
                       if character_images else {}),
                },
            )
        if complete:
            return FlowResumeBarrier(
                prompts=prompts if prompts_valid else [],
                character_images=character_images,
                cached_ports=[packets],
            )
        # Hashes alone cannot reconstruct a prompt. Old partial checkpoints
        # therefore fall back to their upstream graph exactly once; after that
        # run the new checkpoint contains raw prompts for future detached resume.
        if not prompts_valid:
            return None
        if any(not is_usable(path) for path, _name in character_images):
            return None
        return FlowResumeBarrier(
            prompts=prompts, character_images=character_images)

    def _adopt_orphaned_flow_output(
            self, item, block, output_dir: pathlib.Path, *, signature: str,
            hashes: list[str], min_bytes: int) -> None:
        """Move matching media from a replaced Flow node into the new node.

        Switching between Flow Fast and Flow Tool used to require deleting one
        node and adding the other. That changes ``block.id`` and therefore the
        isolated ``flow_<id>`` directory, even though both drivers produce the
        same numbered media contract. Only adopt an orphan whose checkpoint
        matches every current prompt and output-affecting option; a Flow node
        that still exists in the graph is never touched.
        """
        if not self._resume_on():
            return

        expected_prompts = {
            str(number): value for number, value in enumerate(hashes, 1)
        }
        active_flow_ids = {
            str(candidate.id)
            for candidate in (getattr(item, "blocks", None) or [])
            if getattr(candidate, "type", None) in FLOW_TYPES
        }
        candidates: list[tuple[int, float, pathlib.Path, list[pathlib.Path]]] = []
        for candidate_dir in output_dir.parent.glob("flow_*"):
            if candidate_dir == output_dir or not candidate_dir.is_dir():
                continue
            checkpoint_path = candidate_dir / CHECKPOINT_NAME
            try:
                data = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (not isinstance(data, dict)
                    or data.get("version") != CHECKPOINT_VERSION
                    or data.get("type") != "flow"
                    or data.get("signature") != signature
                    or data.get("prompts") != expected_prompts
                    or str(data.get("node") or "") in active_flow_ids):
                continue
            media = [
                path for path in candidate_dir.iterdir()
                if path.is_file()
                and path.suffix.lower() in MEDIA_EXTS
                and is_usable(path)
                and not media_guard.is_undersized(path, min_bytes)
            ]
            if media:
                candidates.append((
                    len(media), float(data.get("updated_at") or 0),
                    candidate_dir, media,
                ))

        if not candidates:
            return
        media_count, _updated_at, source_dir, source_media = max(
            candidates, key=lambda row: (row[0], row[1]))

        adopted = 0
        try:
            target_is_empty = not any(output_dir.iterdir())
        except OSError:
            target_is_empty = False
        if target_is_empty:
            try:
                output_dir.rmdir()
                source_dir.rename(output_dir)
                adopted = media_count
            except OSError as exc:
                output_dir.mkdir(parents=True, exist_ok=True)
                log.warning("Không thể chuyển nguyên thư mục Flow cũ %s: %s",
                            source_dir, exc)

        if not adopted:
            output_dir.mkdir(parents=True, exist_ok=True)
            movable = list(source_media)
            alias_path = source_dir / RENAME_ALIASES_NAME
            if alias_path.is_file():
                movable.append(alias_path)
            for source in movable:
                target = output_dir / source.name
                if target.exists():
                    if (source.suffix.lower() in MEDIA_EXTS
                            and media_guard.is_undersized(target, min_bytes)):
                        try:
                            target.unlink()
                        except OSError:
                            continue
                    else:
                        continue
                try:
                    shutil.move(str(source), str(target))
                    if source.suffix.lower() in MEDIA_EXTS:
                        adopted += 1
                except OSError as exc:
                    log.warning("Không thể nhận lại output Flow cũ %s: %s",
                                source, exc)

        if not adopted:
            return
        NodeCheckpoint(
            output_dir, node_id=block.id, node_type="flow",
        ).write(signature=signature, prompts={
            number: value for number, value in enumerate(hashes, 1)
        })
        log.info(
            "Flow nhận lại %d media từ node cũ %s cho node %s (đổi Fast/Công cụ).",
            adopted, source_dir.name, output_dir.name,
        )

    def _persist_flow_tool_ids(self, tool_ids: dict[str, str]) -> None:
        self.cfg.flow.tool_ids = dict(tool_ids)
        try:
            save_config(self.cfg)
        except Exception as exc:  # noqa: BLE001
            log.warning("Không lưu được Flow tool_ids: %s", exc)

    async def _open_flow_profile_until_ready(self, profile, *, start_kwargs: dict,
                                             flow_url: str):
        """Open one GPM Flow profile and attach CDP, retrying without a limit.

        Flow workers run concurrently. A profile that fails during the initial
        GPM start/CDP attach must therefore keep repairing *itself* instead of
        terminating its task and eventually failing the whole Flow stage. Other
        profiles remain completely independent and continue running meanwhile.

        There is intentionally no retry-count limit. Cancellation is the only
        normal exit before success. GPM start is refreshed periodically so a
        stale/half-started debugging endpoint does not trap the worker forever.
        """
        if self._using_graph_profiles:
            # The profile itself is shared for this graph, but Flow always gets
            # a dedicated tab. Its driver performs navigation on that tab.
            return await self._new_graph_page(
                profile, start_kwargs=start_kwargs)

        attempt = 0
        cdp_url = ""
        connect_failures = 0

        while True:
            if self._cancel.is_set():
                raise asyncio.CancelledError
            attempt += 1
            try:
                # Get/refresh the start payload when we do not yet have a usable
                # CDP endpoint. If CDP itself is merely still booting, keep trying
                # that endpoint for a few rounds before asking GPM for it again.
                if not cdp_url:
                    start = await self._gpm_start(profile.id, **start_kwargs)
                    cdp_url = cdp_url_from_start(start)
                    connect_failures = 0

                browser = await self._connect_profile_browser(cdp_url, profile.id)
                ctx, flow_page_ref = await flow_page(browser, flow_url)
                if attempt > 1:
                    log.info(
                        "FLOW [%s] mở profile/CDP thành công sau %d lần",
                        profile.name, attempt)
                return browser, ctx, flow_page_ref
            except asyncio.CancelledError:
                raise
            except (NativeChromeNotReady, ProfileVisibilityError):
                raise
            except GpmNotConnected as exc:
                raise self._gpm_not_connected_error(exc) from exc
            except Exception as exc:  # noqa: BLE001
                if is_native_profile_id(profile.id):
                    raise NativeChromeNotReady(
                        "Không kết nối được profile Chrome máy sau một lần "
                        f"xin quyền: {exc}. Hãy bấm Cho phép rồi chạy lại.") from exc
                connect_failures += 1
                msg = re.sub(r"\s+", " ", str(exc)).strip()[:260]
                log.warning(
                    "FLOW [%s] mở profile/CDP lần %d chưa được: %s -> thử lại",
                    profile.name, attempt, msg or "unknown error")

                recycle_after = max(1, int(getattr(
                    self.cfg.flow, "cdp_recycle_failures", 6)))
                if self._is_profile_in_use_error(exc):
                    await self._recycle_gpm_profile(
                        profile, reason="GPM báo ProfileInUse", prefix="FLOW")
                    cdp_url = ""
                    connect_failures = 0
                    continue
                if connect_failures >= recycle_after:
                    try:
                        await self._recycle_gpm_profile(
                            profile,
                            reason=(f"{'CDP từ chối kết nối' if cdp_url else 'GPM không mở được profile'} "
                                    f"{connect_failures} lần liên tiếp"),
                            prefix="FLOW",
                        )
                    except GpmProfileMissing as gone:
                        raise self._profile_gone_error(profile) from gone
                    cdp_url = ""
                    connect_failures = 0
                    continue
                await asyncio.sleep(min(5.0, 0.8 + attempt * 0.25))

    def _flow_resume(self, item, block, prompts: list[str], output_dir,
                     options: dict, character_images) -> ResumePlan:
        """Đối chiếu prompt Flow với media đã tải về trong thư mục của node.

        Batch Media Master ghi ``<số>.<đuôi>`` nên chỉ cần đếm file theo số thứ
        tự là biết prompt nào còn thiếu. Checkpoint xác nhận số đó đúng là của
        prompt hiện tại, tránh việc đổi prompt xong vẫn nhận nhầm video cũ.
        """
        output_dir = pathlib.Path(output_dir)
        checkpoint = NodeCheckpoint(output_dir, node_id=block.id, node_type="flow")
        hashes = [digest(value) for value in prompts]
        signature = digest({
            "type": "flow",
            "model": str(options.get("model") or ""),
            "prompt_mode": str(options.get("prompt_mode") or "lines"),
            "characters": [[name, *file_stamp(path)]
                           for path, name in (character_images or [])],
        })

        min_bytes = self._min_media_bytes(options)
        self._adopt_orphaned_flow_output(
            item, block, output_dir, signature=signature,
            hashes=hashes, min_bytes=min_bytes,
        )

        # Ảnh chụp thư mục lưu, quét đúng một lượt cho cả node. Trong hàm này
        # chỉ có thao tác XOÁ file hỏng, không có file mới nào sinh ra, nên ảnh
        # chụp không bao giờ cũ đi — và bước cuối vẫn kiểm tra file thật.
        media_index = media_guard.numbered_media_index(output_dir)

        def media_files(number: int):
            """File media của số này còn dùng được; hàng lỗi bị xoá tại chỗ.

            Chạy tiếp một mục dở mà gặp video 30 KB của lần trước thì phải coi
            như chưa có, chứ không phải "đã xong" rồi bỏ qua vĩnh viễn.
            """
            paths = list(media_index.get(int(number), ()))
            paths.extend(renamed_paths(output_dir, f"{number}.*"))
            paths = [path for path in sorted(dict.fromkeys(paths))
                     if path.suffix.lower() in MEDIA_EXTS]
            media_guard.drop_undersized(
                paths, min_bytes=min_bytes,
                log=lambda message: log.warning("FLOW %s", message))
            return [path for path in paths if is_usable(path)]

        def locate(number: int):
            found = media_files(number)
            return str(found[0]) if found else None

        previous = checkpoint.read()
        if self._resume_on():
            plan = checkpoint.plan(signature, hashes, locate)
        else:
            plan = full_run(
                len(prompts), reason="chạy lại từ đầu",
                stale=[number for number in range(1, len(prompts) + 1)
                       if media_files(number)])

        for number in plan.stale:
            self._drop_files(media_files(number))
        # Ngân sách retry là một phần của trạng thái chạy tiếp. Nếu app đóng/mở
        # giữa lượt API chính và lượt thử lại mà không giữ danh sách này, mọi số
        # thiếu lại được coi là lô đầu và có thể quay API vô hạn qua mỗi restart.
        stored_prompts = previous.get("prompts") if previous else None
        same_work = (
            self._resume_on()
            and previous.get("signature") == signature
            and isinstance(stored_prompts, dict)
            and stored_prompts == {
                str(number): hashes[number - 1]
                for number in range(1, len(prompts) + 1)
            }
        )
        # Sổ pha chỉ sống trong ĐÚNG lần chạy đã ghi ra nó. Mở app lên chạy lại
        # là một lần chạy khác: IP, phiên đăng nhập và điểm reCAPTCHA đều mới,
        # mà đó chính là những thứ khiến API hỏng. Sổ của tiến trình cũ không
        # được làm lượt chạy mới nhảy qua lô API chính.
        same_run = bool(previous) and str(
            previous.get("flow_phase_run_id") or "") == PROCESS_RUN_ID
        keep_phases = same_work and same_run
        retry_numbers = (previous.get("flow_api_retry_numbers") or []) if keep_phases else []
        # Khác với lỗi hạ tầng, hàng chờ 404/chính sách phải sống qua cả lần
        # Chạy tiếp sau. Nếu GPT đang viết lại mà tab bị đóng, prompt gốc tuyệt
        # đối không được quay về API chỉ vì app bắt đầu một lượt thực thi mới.
        safe_rewrite_pending = (
            previous.get("flow_safe_rewrite_pending") or {}
        ) if same_work else {}
        if same_work and not same_run and (
                previous.get("flow_api_retry_numbers") or []):
            log.info(
                "FLOW lần chạy mới -> xoá sổ pha cũ, %s được thử lại từ đường "
                "API chính",
                sorted({int(n) for n in
                        (previous.get("flow_api_retry_numbers") or [])
                        if str(n).lstrip("-").isdigit()})[:12])
        checkpoint.write(
            signature=signature,
            prompts={number: hashes[number - 1]
                     for number in range(1, len(prompts) + 1)},
            extra={
                "barrier_signature": self._flow_barrier_signature(block),
                "raw_prompts": list(prompts),
                "character_images": [list(value)
                                     for value in (character_images or [])],
                "flow_api_retry_numbers": retry_numbers,
                "flow_phase_run_id": PROCESS_RUN_ID,
                "flow_safe_rewrite_pending": safe_rewrite_pending,
            })
        self._emit_resume(item, block, plan, "flow")
        return plan

    def _flow_write_manifest(self, item, block, prompts: dict[int, str], output_dir,
                             saved_by_number: dict[int, str],
                             assignment_by_number: dict[int, str],
                             profile_names: dict[str, str], options: dict,
                             workers: int, *, reused: int = 0,
                             skipped: bool = False) -> list[StageOutput]:
        """Ghi manifest Flow và trả về media theo đúng thứ tự số."""
        rows = []
        packets: list[StageOutput] = []
        for number in sorted(saved_by_number):
            path = pathlib.Path(saved_by_number[number])
            self._verify_file(path)
            packets.append(StageOutput(str(path), str(path)))
            pid = assignment_by_number.get(number, "")
            rows.append({
                "index": number,
                "prompt": prompts.get(number, ""),
                "profile_id": pid,
                "profile_name": profile_names.get(pid, ""),
                "model": str(options.get("model") or ""),
                "output_file": str(path),
            })

        (output_dir / "manifest.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        with (output_dir / "manifest.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=[
                "index", "prompt", "profile_id", "profile_name", "model", "output_file"])
            writer.writeheader()
            writer.writerows(rows)

        self._emit(type="stage_done", item=item.id, platform="flow",
                   node=block.id, total=len(packets), workers=workers,
                   reused=reused, skipped=skipped)
        return packets

    async def _rewrite_failed_flow_prompts(
            self, item, flow_block, output_dir: pathlib.Path,
            rows: dict[int, tuple[str, str]], *, round_index: int = 1,
            ) -> tuple[dict[int, str], pathlib.Path, pathlib.Path]:
        """Upload policy/404 failures to GPT and download rewritten JSONL TXT.

        Vòng 2 trở đi ghi ra file riêng (``..._r2.txt``) thay vì đè lên vòng
        trước: người dùng cần đọc được cả chuỗi sửa để biết prompt nào bị Google
        chặn dai dẳng, chứ không chỉ bản cuối cùng.
        """
        rewrite_dir = output_dir / "safe_rewrite"
        rewrite_dir.mkdir(parents=True, exist_ok=True)
        suffix = "" if round_index <= 1 else f"_r{round_index}"
        failed_path = rewrite_dir / f"flow_failed_prompts{suffix}.txt"
        failed_path.write_text(
            flow_safe_rewrite_audit(rows, round_index=round_index),
            encoding="utf-8")

        harder = ""
        if round_index > 1:
            harder = (
                f"ĐÂY LÀ VÒNG VIẾT LẠI THỨ {round_index} cho ĐÚNG những prompt "
                "này: bản bạn trả về ở vòng trước vẫn bị Google từ chối. Lần "
                "này phải cắt bỏ hẳn chủ thể/hành động gây rủi ro và hạ mức mô "
                "tả xuống cảnh chung chung an toàn, chấp nhận mất phần lớn ý "
                "tưởng gốc; không diễn đạt lại nhẹ hơn một chút rồi thôi.\n\n")
        instruction = (
            harder +
            f"Đọc file {failed_path.name} đính kèm. Hãy viết lại TẤT CẢ "
            "prompt trong đó để tạo nội dung an toàn và tuân thủ chính sách, "
            "không tìm cách che giấu hay lách bộ lọc. Giữ bố cục, góc máy, "
            "không khí và ý tưởng vô hại khi có thể, nhưng phải bỏ hoặc thay "
            "thế triệt để chi tiết rủi ro. Người chưa thành niên/tuổi mơ hồ "
            "phải đổi thành người trưởng thành hư cấu ít nhất 25 tuổi trong "
            "bối cảnh an toàn; người thật/người nổi tiếng phải đổi thành nhân "
            "vật hư cấu không thể nhận diện; bạo lực phải đổi thành xung đột "
            "không bạo lực, không máu me; nội dung tình dục phải đổi thành "
            "trang phục đầy đủ và tương tác trung tính. Rà toàn bộ danh mục "
            "an toàn ghi ở đầu file, không chỉ mã lỗi quan sát được. Với dòng "
            "HTTP 404, cũng phải tạo một biến thể prompt mới, rõ ràng và gọn "
            "hơn; không được trả lại nguyên văn prompt cũ.\n\n"
            "Tạo đúng MỘT file tải xuống tên flow_safe_prompts.txt. File là "
            "UTF-8 JSON Lines: mỗi dòng đúng dạng "
            "{\"number\": <FLOW_ID>, \"prompt\": \"<prompt an toàn>\"}. "
            "Giữ nguyên mọi FLOW_ID, đúng đủ số dòng đầu vào, không thêm ID, "
            "không markdown, không lời giải thích và không để prompt rỗng."
        )
        gpt_block = Block(
            id=f"{flow_block.id}_rw{round_index}_r{flow_block.id[-7:]}",
            type=BlockType.GPT,
            params={
                "outputs": ["flow_safe_prompts"],
                "attachments": [str(failed_path)],
            },
        )
        self._emit(
            type="flow_safe_rewrite_start", item=item.id, node=flow_block.id,
            count=len(rows), numbers=sorted(rows)[:50], round=round_index,
            failed_file=str(failed_path))
        log.warning(
            "FLOW vòng %d: gom %d prompt lỗi chính sách/404 vào %s -> mở GPT "
            "viết lại", round_index, len(rows), failed_path)
        ports = await self._run_text_stage_multi(
            item, gpt_block, [instruction], graph_attachments=[str(failed_path)],
            allow_resume=False)
        if not ports or not ports[0]:
            raise RuntimeError("GPT không trả flow_safe_prompts.txt.")
        rewrites = parse_flow_safe_rewrites(
            ports[0][0].value, set(int(number) for number in rows))

        safe_path = rewrite_dir / f"flow_safe_prompts{suffix}.txt"
        safe_path.write_text(
            "\n".join(json.dumps(
                {"number": number, "prompt": rewrites[number]},
                ensure_ascii=False) for number in sorted(rewrites)) + "\n",
            encoding="utf-8")
        self._emit(
            type="flow_safe_rewrite_done", item=item.id, node=flow_block.id,
            count=len(rewrites), numbers=sorted(rewrites)[:50], round=round_index,
            failed_file=str(failed_path), safe_file=str(safe_path))
        log.info("FLOW đã tải/chuẩn hoá TXT prompt an toàn: %s", safe_path)
        return rewrites, failed_path, safe_path

    async def _flow_close_all_profiles(
            self, item, block, *, reason: str, wait_seconds: float) -> None:
        """Tắt HẲN mọi profile Flow rồi chờ, để lượt sau mở lại từ con số không.

        Đây là bậc nặng nhất của thang phục hồi và nó cố ý không chừa profile
        nào: khi cả node còn thiếu output, thứ hỏng thường là phiên/IP/reCAPTCHA
        dùng chung chứ không phải một profile riêng lẻ. Đóng tab hay reload
        không rửa được những thứ đó, đóng cả GPM profile thì có.

        Profile đang cho một lượt đăng YouTube bám nhờ được giữ nguyên
        (``_gpm_close`` tự kiểm tra): cắt trình duyệt giữa lúc upload là hỏng
        một video đã render xong, đắt hơn nhiều so với việc Flow phải chạy thêm
        một vòng nữa với profile đó chưa được làm mới.
        """
        try:
            profiles = [profile for profile in self.db.list_profiles()
                        if profile.supports(ProfileRole.FLOW)]
        except Exception as exc:  # noqa: BLE001
            log.warning("FLOW không đọc được danh sách profile để đóng: %s",
                        re.sub(r"\s+", " ", str(exc)).strip()[:160])
            profiles = []

        closed: list[str] = []
        for profile in profiles:
            name = profile.name or profile.id
            try:
                if self._using_graph_profiles:
                    await self._recycle_graph_profile_session(
                        profile, reason=reason)
                else:
                    await self._gpm_close(profile.id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("FLOW [%s] đóng profile chưa được: %s", name,
                            re.sub(r"\s+", " ", str(exc)).strip()[:160])
            else:
                closed.append(name)

        log.warning("FLOW %s -> đã đóng %d profile Flow (%s), chờ %.0fs rồi mở "
                    "lại toàn bộ", reason, len(closed), ", ".join(closed[:8]),
                    wait_seconds)
        self._emit(type="flow_profiles_reset", item=item.id, node=block.id,
                   reason=reason, closed=len(closed), profiles=closed[:20],
                   wait_seconds=wait_seconds)
        if wait_seconds > 0:
            await asyncio.sleep(wait_seconds)

    async def _flow_recovery_pass(
            self, item, block, prompts: dict[int, str],
            character_images: list[tuple[str, str]] | None,
            *, tag: str, extra_params: dict | None = None,
            ) -> tuple[dict[int, pathlib.Path], dict]:
        """Chạy lại đúng những số đang thiếu một lượt, trả về media lấy được.

        Lượt này KHÔNG được phép tự kết luận: ``require_all_outputs=False`` nên
        thiếu bao nhiêu cũng trả về bình thường, và cờ ``_safe_rewrite_attempted``
        chặn nó tự mở GPT hay tự bày thêm vòng phục hồi con. Mọi quyết định
        (viết lại prompt, đóng profile, lặp tiếp) thuộc về node gốc — nếu không
        thì mỗi lượt hỏng lại đẻ ra một cây lượt phục hồi lồng nhau.

        Nguồn sự thật là FILE trên đĩa chứ không phải danh sách packet trả về:
        lượt phụ có thể ném lỗi sau khi đã tải xong một nửa, và nửa đó phải được
        giữ lại thay vì chạy lại từ đầu.
        """
        numbers = sorted(prompts)
        params = dict(getattr(block, "params", None) or {})
        params.update({
            "_safe_rewrite_attempted": True,
            "prompt_mode": "packets",
            "require_all_outputs": False,
        })
        params.update(extra_params or {})
        pass_block = Block(
            id=f"{block.id}_rec{block.id[-5:]}",
            type=getattr(block, "type", None) or BlockType.FLOW_FAST,
            params=params,
        )
        pass_dir = self._flow_output_dir(item, pass_block)
        sink: dict = {}
        log.warning("FLOW lượt phục hồi [%s]: chạy lại %d prompt %s",
                    tag, len(numbers), numbers[:20])
        try:
            await self._run_flow_stage_packets(
                item, pass_block,
                [StageOutput(prompts[number]) for number in numbers],
                resume_characters=character_images,
                prompt_numbers=numbers, failure_sink=sink)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("FLOW lượt phục hồi [%s] dừng sớm: %s", tag,
                        re.sub(r"\s+", " ", str(exc)).strip()[:200])

        min_bytes = self._min_media_bytes(self._flow_options(pass_block))
        index = media_guard.numbered_media_index(pass_dir)
        found: dict[int, pathlib.Path] = {}
        for number in numbers:
            for candidate in index.get(number, ()):
                if media_guard.is_usable_media(candidate, min_bytes):
                    found[number] = candidate
                    break
        return found, sink

    async def _run_flow_stage_packets(
            self, item, block, inputs: list[StageOutput],
            character_inputs: list[StageOutput] | None = None, *,
            resume_characters: list[tuple[str, str]] | None = None,
            prompt_numbers: list[int] | None = None,
            failure_sink: dict | None = None,
            ) -> list[StageOutput]:
        """Run one Flow node across all Flow profiles and return ordered media.

        ``failure_sink`` là cái hộp để lượt chạy này khai lại vì sao từng số
        hỏng. Lượt phục hồi cuối node chạy trong một stage RIÊNG, nên nếu không
        có hộp này thì kết luận "bị bộ lọc chặn" của nó chết theo stage con và
        node gốc tưởng số đó chỉ hỏng vô cớ — vòng sau sẽ không gửi nó sang GPT
        viết lại nữa.

        ``inputs`` là cổng Prompt, ``character_inputs`` là cổng 'Ảnh nhân vật'.

        Work is distributed through a shared pool instead of a fixed per-profile
        slice that is only re-cut after every profile has stopped:

        * each profile still starts on its own balanced, contiguous slice, so
          Batch Media Master keeps writing distinct global numbers;
        * a profile that fails drops its still-missing numbers back into the
          pool and takes only an even share back — the profiles that already
          finished pick the rest up immediately and run it in parallel instead
          of idling until the broken profile burns its whole restart budget;
        * a profile that keeps running without downloading anything new, while
          another profile is already idle, hands its chunk over the same way;
        * a profile with nothing left to do closes its GPM browser right away
          (RAM) and parks; it re-opens itself if leftovers appear later.

        Riêng Flow Fast (đường API) còn đi xa hơn một bước: lô đầu chỉ bằng ĐÚNG
        số job chạy song song được, và driver tự xin thêm prompt từ hàng chờ
        chung ngay khi một job xong (``pull_more``). Không profile nào ôm sẵn
        phần việc chưa chạy tới, nên profile nhanh cứ thế làm tiếp phần của cả
        node thay vì ngồi chờ profile chậm — mà cũng không phải đóng/mở lô liên
        tục, vì việc mới rơi thẳng vào hàng đợi đang chạy.
        """
        options = self._flow_options(block)
        mode = str(options.get("prompt_mode") or "lines")
        prompts = self._flow_prompt_list(inputs, mode)
        if not prompts:
            raise GeneratedInputError(
                "Node FLOW chưa có prompt. Mặc định mỗi dòng đầu vào = 1 prompt.",
                target_ports=(0,))

        if prompt_numbers is None:
            numbers = list(range(1, len(prompts) + 1))
        else:
            numbers = [int(number) for number in prompt_numbers]
            if (len(numbers) != len(prompts) or len(set(numbers)) != len(numbers)
                    or any(number <= 0 for number in numbers)):
                raise RuntimeError(
                    "Danh sách số toàn cục của Flow không hợp lệ hoặc không "
                    "khớp số prompt.")
        prompt_by_number = dict(zip(numbers, prompts))

        graph_shared = self._using_graph_profiles
        output_dir = self._flow_output_dir(item, block)
        character_images = (list(resume_characters)
                            if resume_characters is not None
                            else self._flow_characters(
                                block, inputs, list(character_inputs or [])))
        if character_images:
            log.info("Flow nhân vật: %s", ", ".join(
                f"{name} ({pathlib.Path(path).name})"
                for path, name in character_images))

        # Batch bình thường dùng checkpoint/resume. Batch con do GPT sửa phải
        # giữ nguyên số toàn cục (ví dụ chỉ có #320), nên chạy đúng các số được
        # truyền vào thay vì enumerate lại thành #1. Thư mục block con chỉ là
        # vùng tạm của lượt sửa, vì thế không nhận media cũ của lần trước.
        if prompt_numbers is None:
            plan = self._flow_resume(
                item, block, prompts, output_dir, options, character_images)
        else:
            for number in numbers:
                self._drop_files(output_dir.glob(f"{number}.*"))
            plan = ResumePlan(
                total=len(numbers), todo=list(numbers),
                reason="chạy lại prompt GPT theo số toàn cục")
            NodeCheckpoint(
                output_dir, node_id=block.id, node_type="flow",
            ).write(
                signature=digest({
                    "type": "flow-safe-retry",
                    "model": str(options.get("model") or ""),
                    "numbers": numbers,
                }),
                prompts={number: digest(prompt_by_number[number])
                         for number in numbers},
                extra={
                    "raw_prompts": list(prompts),
                    "flow_phase_run_id": PROCESS_RUN_ID,
                })
            self._emit_resume(item, block, plan, "flow")
        reused_count = len(plan.reuse)
        if plan.complete:
            log.info("Bỏ qua node Flow: đủ %d/%d media trong %s.",
                     len(prompts), len(prompts), output_dir)
            return self._flow_write_manifest(
                item, block, prompt_by_number, output_dir,
                {int(number): str(path) for number, path in plan.reuse.items()},
                {}, {}, options, 0, reused=reused_count, skipped=True)

        flow_checkpoint = NodeCheckpoint(
            output_dir, node_id=block.id, node_type="flow")
        persisted_flow_state = flow_checkpoint.read()
        persisted_rewrite_rows: dict[int, tuple[str, str]] = {}
        persisted_rewrite_kinds: dict[int, str] = {}
        raw_pending_rewrites = persisted_flow_state.get(
            "flow_safe_rewrite_pending") or {}
        if prompt_numbers is None and isinstance(raw_pending_rewrites, dict):
            todo_set = {int(number) for number in plan.todo}
            for raw_number, value in raw_pending_rewrites.items():
                try:
                    number = int(raw_number)
                except (TypeError, ValueError):
                    continue
                if (number not in todo_set or not isinstance(value, dict)
                        or str(value.get("prompt") or "")
                        != prompt_by_number.get(number, "")):
                    continue
                reason = str(value.get("reason") or "Lỗi Flow cần viết lại prompt")
                kind = str(value.get("kind") or "filtered")
                persisted_rewrite_rows[number] = (
                    prompt_by_number[number], reason)
                persisted_rewrite_kinds[number] = (
                    "not_found" if kind == "not_found" else "filtered")
        held_for_rewrite = set(persisted_rewrite_rows)
        if held_for_rewrite:
            log.warning(
                "FLOW giữ %d prompt trong hàng chờ GPT từ lượt trước, không "
                "gửi lại prompt gốc vào Flow: %s",
                len(held_for_rewrite), sorted(held_for_rewrite)[:20])

        pool = self._resolve_flow_pool()
        if not pool:
            raise RuntimeError(
                "Không có profile nào được gán vai trò Flow. Vào Quản lý Profile "
                "và gán role Flow trước khi chạy.")

        # Same distribution as test(2): contiguous, balanced slices with global
        # 1-based numbering across the whole batch. Profiles with zero work are
        # released and not opened. Chỉ những số còn thiếu mới được chia việc;
        # số thứ tự vẫn là số toàn cục nên tên file không đổi.
        numbered = [(number, prompt_by_number[number]) for number in plan.todo
                    if number not in held_for_rewrite]
        # Sàn của cỡ lô phải bám mức song song THẬT của driver đang chạy. Chế độ
        # API chạy nhiều job hơn hẳn công cụ (không còn trần 5 của Batch Media
        # Master), nên lấy nhầm số của đường DOM là giao lô 13 prompt cho một
        # driver có 30 chỗ — hai phần ba công suất ngồi không.
        tool_concurrency = max(1, int(
            (options.get("api_concurrency") if options.get("api_mode") else None)
            or options.get("concurrency") or 5))
        fixed_chunk = max(0, int(options.get("chunk_prompts") or 0))
        api_mode = bool(options.get("api_mode", False))

        def chunk_cap(left: int, workers: int) -> int:
            """Cỡ một lô: đủ lớn để tool luôn đầy job, đủ nhỏ để còn dư chia lại.

            Giữ lại một phần trong hàng chờ chung chính là thứ xoá cái đuôi dài:
            profile nào chạy nhanh thì quay lại lấy tiếp, profile chậm không ôm
            khư khư phần của nó tới cuối buổi.

            Flow Fast (đường API) có trần cứng là ĐÚNG số job song song: driver
            tự xin thêm prompt ngay khi một job xong (xem ``pull_more``), nên
            cầm nhiều hơn số chỗ đang chạy chẳng nhanh thêm được tí nào — nó chỉ
            khoá prompt lại trong một profile trong khi profile khác đã rảnh.
            """
            if fixed_chunk > 0:
                return fixed_chunk
            workers = max(1, workers)
            if api_mode:
                return tool_concurrency
            return max(tool_concurrency, -(-max(0, left) // (workers * 2)))

        base, remainder = divmod(len(numbered), len(pool))
        first_cap = chunk_cap(len(numbered), len(pool))
        distribution: dict[str, list[tuple[int, str]]] = {}
        pos = 0
        active_profiles = []
        for index, profile in enumerate(pool):
            count = min(base + (1 if index < remainder else 0), first_cap)
            chunk = numbered[pos:pos + count]
            pos += count
            if chunk:
                distribution[profile.id] = chunk
                active_profiles.append(profile)
            elif not graph_shared:
                self.pm.release(profile.id)
        reserve = [number for number, _ in numbered[pos:]]

        assignment_by_number = {
            number: profile.id
            for profile in active_profiles
            for number, _ in distribution[profile.id]
        }
        profile_names = {profile.id: profile.name for profile in active_profiles}
        aggregate: dict[str, int] = {profile.id: 0 for profile in active_profiles}
        reported_output_paths: dict[int, str] = {}

        # Lưới cửa sổ chia theo SỐ cửa sổ sắp mở, nên phải nói trước con số đó:
        # để lưới tự lớn dần theo từng profile thì profile mở trước nằm theo
        # lưới cũ và bị profile sau đè lên.
        self._plan_window_grid(len(active_profiles))

        self._emit(type="stage_start", item=item.id, platform="flow",
                   node=block.id, total=len(prompts), todo=len(numbered),
                   reused=reused_count, workers=len(active_profiles),
                   model=str(options.get("model") or "Veo 3.1 - Lite"))
        log.info("Flow stage: %d/%d prompt(s) cần chạy, %d Flow profile(s), "
                 "model=%s -> %s",
                 len(numbered), len(prompts), len(active_profiles),
                 options.get("model"), output_dir)

        max_restarts = max(1, int(getattr(self.cfg.flow, "max_profile_restarts", 5)))
        redistribute = bool(getattr(self.cfg.flow, "redistribute_missing", True))
        handoff_after = max(0.0, float(getattr(
            self.cfg.flow, "handoff_stall_seconds", 900.0)))
        close_when_free = (bool(options.get("close_profile_after_done", True))
                           or bool(self.cfg.gpm.auto_close_after_done))
        start_kwargs = {
            "window_scale": float(options.get("window_scale") or 1.0),
            "window_size": str(options.get("window_size") or "1280,720"),
            "skip_proxy_check": str(bool(options.get("skip_proxy_check", True))).lower(),
        }

        # -- shared work pool ------------------------------------------------
        # Everything below is plain state on one event loop, so no locking is
        # needed: only whole, await-free helpers mutate it.
        saved_by_number: dict[int, str] = {
            int(number): str(path) for number, path in plan.reuse.items()}
        pending: list[int] = list(reserve)   # numbers nobody owns right now
        if pending:
            # Phần chưa giao nằm ở hàng chờ chung chứ không phải "chưa tới lượt
            # ai": nói thẳng ra để bảng chi tiết không hiện một dãy dòng trống.
            self._emit(type="flow_task_queued", item=item.id, node=block.id,
                       reason="chờ profile rảnh", numbers=list(pending))
        hungry: set[str] = set()             # profiles looking for work
        suspects: set[str] = set()           # hungry profiles that just failed/stalled
        waiters: dict[str, asyncio.Event] = {}
        live_workers = {profile.id for profile in active_profiles}
        dead_profiles: dict[str, str] = {}   # profile id -> reason it gave up
        closed_profiles: set[str] = set()    # profiles whose browser is closed now
        # Số thứ tự đang nằm trong tay một driver đang chạy. Vòng quét media
        # hỏng dùng nó để biết số vừa xoá đã có người chạy lại chưa, tránh việc
        # hai profile cùng sinh lại một video.
        running_numbers: dict[str, set[int]] = {}
        # A numbered prompt handed back by one profile should be tried by a
        # different live profile next.  Without this small exclusion map, the
        # failing worker can wake first and immediately take its own prompt back
        # from the shared pool, defeating the hand-off entirely.
        avoided_profiles_by_number: dict[int, set[str]] = {}
        # Số mà Google từ chối vì NỘI DUNG prompt (bộ lọc người nổi tiếng, bộ lọc
        # nguy hiểm...). Chuyền nó sang profile khác là vô nghĩa: bộ lọc đọc chữ
        # trong prompt chứ không nhìn profile hay IP. Trước đây không có sổ này
        # nên một prompt bị lọc quay vòng vô tận — profile trả nó về hàng chờ rồi
        # nhận lại chính nó sau nửa giây, mỗi vòng đẻ thêm một dự án Flow mới và
        # node không bao giờ kết thúc.
        blocked_numbers: dict[int, str] = {
            number: reason for number, (_prompt, reason)
            in persisted_rewrite_rows.items()
        }
        # Tách riêng nhóm bị BỘ LỌC NỘI DUNG chặn để sửa chữ trong prompt. 404
        # nằm ở sổ kế tiếp và cũng được GPT tạo biến thể mới; lỗi hạ tầng khác
        # (hết lượt thử) không bị đưa sang GPT.
        filtered_numbers: set[int] = {
            number for number, kind in persisted_rewrite_kinds.items()
            if kind == "filtered"
        }
        # 404 kết thúc ngay prompt CŨ: không retry API, không chuyển profile.
        # Cuối stage nó vẫn được gom TXT để GPT tạo một biến thể prompt MỚI.
        not_found_numbers: set[int] = {
            number for number, kind in persisted_rewrite_kinds.items()
            if kind == "not_found"
        }
        # Lưới an toàn cho những lý do hỏng KHÔNG nhận diện được là vĩnh viễn:
        # một số chỉ được chuyền tay tối đa chừng này vòng, hết thì thôi.
        handoff_rounds: dict[int, int] = {}
        max_handoff_rounds = max(1, int(getattr(
            self.cfg.flow, "max_handoff_rounds", 7)))
        # Flow Fast có hai pha API: lô chính và đúng một lượt cuối cho phần thiếu.
        # Lỗi bộ lọc nội dung không quay vòng qua profile; nó được gom TXT sau
        # khi mọi worker dừng và chuyển sang GPT để viết lại an toàn.
        todo_numbers = set(int(number) for number in plan.todo)

        # Sổ pha của một LẦN CHẠY KHÁC không có giá trị: IP/phiên/điểm
        # reCAPTCHA đã đổi. Đọc nhầm sổ cũ sẽ làm lần chạy mới bỏ qua lô API
        # chính dù nó chưa được thử lượt nào.
        phases_from_this_run = str(
            persisted_flow_state.get("flow_phase_run_id") or "") == PROCESS_RUN_ID

        def persisted_numbers(key: str) -> set[int]:
            if not phases_from_this_run:
                return set()
            values = persisted_flow_state.get(key) or []
            if not isinstance(values, list):
                return set()
            found: set[int] = set()
            for value in values:
                try:
                    number = int(value)
                except (TypeError, ValueError):
                    continue
                if number in todo_numbers:
                    found.add(number)
            return found

        # Một số đi vào set này chỉ sau khi pha chính đã trả thiếu; nhờ vậy
        # ``take_share`` giữ cả lượt thử lại tới cuối lô chính thay vì xen kẽ.
        api_retry_numbers: set[int] = persisted_numbers(
            "flow_api_retry_numbers")
        api_tail_retry_once = bool(
            options.get("api_tail_retry_once", True))

        idle_close_grace = max(0.0, float(
            options.get("idle_close_grace_seconds") or 0.0))
        keep_warm = bool(options.get("keep_tool_warm", True))
        min_media = self._min_media_bytes(options)
        sweep_every = max(0.0, float(options.get("media_sweep_seconds") or 0.0))

        def notify_pool() -> None:
            for event in list(waiters.values()):
                event.set()

        def persist_tail_phases() -> None:
            """Nhớ số nào đã tiêu pha nào — chỉ trong phạm vi LẦN CHẠY này.

            ``flow_phase_run_id`` đi kèm là thứ làm cho sổ này hết hiệu lực khi
            app mở lại: lần chạy sau đọc thấy id lạ thì bỏ qua cả sổ và cho mọi
            số thiếu quay về đường API.
            """
            flow_checkpoint.merge_extra({
                "flow_api_retry_numbers": sorted(api_retry_numbers),
                "flow_phase_run_id": PROCESS_RUN_ID,
            })

        def drop_bad_media(*, settle: float | None = None) -> list[int]:
            """Xoá media dưới ngưỡng trong thư mục lưu và trả số về hàng chờ.

            Nguồn sự thật là file thật, nên một video 20 KB phải biến mất khỏi
            đĩa VÀ khỏi ``saved_by_number``; số của nó quay lại hàng chờ chung
            đúng như khi chưa ai chạy. Profile nào rảnh trước thì nhận, kể cả
            khi profile sinh ra file hỏng đã bỏ cuộc từ lâu.
            """
            # Chỉ soi những số thuộc về node này: thư mục có thể còn file của
            # một lần chạy trước dài hơn, và đó không phải việc của node.
            bad = media_guard.sweep_numbered_media(
                output_dir, prompt_by_number, min_bytes=min_media,
                settle_seconds=settle,
                log=lambda message: log.warning("FLOW %s", message))
            if not bad:
                return []
            numbers = sorted(bad)
            for number in numbers:
                saved_by_number.pop(number, None)
            busy = set().union(*running_numbers.values()) if running_numbers else set()
            self._emit(type="flow_bad_media", item=item.id, node=block.id,
                       count=len(numbers), numbers=numbers[:50],
                       min_kb=int(min_media / 1024))
            if not redistribute:
                return numbers
            orphans = [number for number in numbers
                       if number not in busy and number not in pending
                       and number not in blocked_numbers
                       and number in prompt_by_number]
            if orphans:
                pending.extend(orphans)
                pending.sort()
                log.warning(
                    "FLOW %d media hỏng đã xoá, trả về hàng chờ để chạy lại: %s",
                    len(orphans), orphans[:12])
                notify_pool()
            return numbers

        async def media_sweeper() -> None:
            """Liên tục soi thư mục lưu suốt thời gian node Flow chạy."""
            while True:
                await asyncio.sleep(sweep_every)
                try:
                    drop_bad_media()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    log.warning("FLOW quét media hỏng lỗi: %s",
                                re.sub(r"\s+", " ", str(exc)).strip()[:160])

        def publish(profile, files: dict) -> dict[int, str]:
            """Ghi nhận file driver vừa trả về; trả lại phần THẬT SỰ nhận.

            Vòng quét media chạy song song với các profile, nên nó có thể vừa
            xoá đúng file này trong lúc driver còn đang trả về. Nhận bừa đường
            dẫn đó là số ấy vĩnh viễn coi như xong: không profile nào chạy lại
            nó nữa, và cuối node manifest trỏ vào một file không còn tồn tại.
            Nguồn sự thật vẫn là file trên đĩa, nên soi lại từng file ngay tại
            cửa vào.
            """
            accepted: dict[int, str] = {}
            for number, path in files.items():
                number = int(number)
                if not media_guard.is_usable_media(path, min_media):
                    # Dưới ngưỡng thì xoá hẳn (mất tích thì thôi), rồi để số đó
                    # đi tiếp đường "còn thiếu" bình thường của worker.
                    media_guard.drop_undersized(
                        [path], min_bytes=min_media, settle_seconds=0.0,
                        log=lambda message: log.warning("FLOW %s", message))
                    saved_by_number.pop(number, None)
                    reported_output_paths.pop(number, None)
                    log.warning(
                        "FLOW [%s] không nhận #%d: %s không còn dùng được, "
                        "trả về hàng chờ để chạy lại", profile.name, number, path)
                    continue
                accepted[number] = str(path)
                saved_by_number[number] = str(path)
                assignment_by_number[number] = profile.id
                avoided_profiles_by_number.pop(number, None)
                if reported_output_paths.get(number) != str(path):
                    reported_output_paths[number] = str(path)
                    self._emit(
                        type="flow_task_done", item=item.id, node=block.id,
                        index=number, prompt=prompt_by_number.get(number, ""),
                        profile_id=profile.id, profile=profile.name,
                        output_file=str(path), status="success")
            return accepted

        def give_back(profile, numbers, *, reason: str) -> None:
            """Return unfinished numbers to the pool so other profiles run them."""
            if not redistribute:
                return
            returned = sorted({int(n) for n in numbers
                               if int(n) not in saved_by_number
                               and int(n) in prompt_by_number})
            giving_up: list[int] = []
            keep: list[int] = []
            for number in returned:
                avoided_profiles_by_number.setdefault(number, set()).add(
                    profile.id)
                handoff_rounds[number] = handoff_rounds.get(number, 0) + 1
                if number in blocked_numbers:
                    giving_up.append(number)
                elif handoff_rounds[number] <= max_handoff_rounds:
                    keep.append(number)
                else:
                    blocked_numbers.setdefault(
                        number,
                        f"đã chuyền qua {handoff_rounds[number]} lượt profile mà vẫn hỏng")
                    giving_up.append(number)
            if giving_up:
                dropped = set(giving_up)
                pending[:] = [number for number in pending if number not in dropped]
                log.error(
                    "FLOW [%s] bỏ hẳn %d prompt, KHÔNG chuyền tiếp: %s | %s",
                    profile.name, len(giving_up), giving_up[:12],
                    blocked_numbers.get(giving_up[0], "")[:160])
                self._emit(type="flow_blocked", item=item.id, node=block.id,
                           profile=profile.name, count=len(giving_up),
                           numbers=giving_up[:50],
                           reason=blocked_numbers.get(giving_up[0], "")[:200])
                notify_pool()
            returned = keep
            fresh = [number for number in returned if number not in pending]
            if not fresh:
                return
            pending.extend(fresh)
            pending.sort()
            log.warning(
                "FLOW [%s] trả %d prompt về hàng chờ chung (%s): %s",
                profile.name, len(fresh), reason, fresh[:12])
            self._emit(type="flow_redistribute", item=item.id, node=block.id,
                       profile=profile.name, reason=reason, count=len(fresh),
                       numbers=fresh[:50])
            self._emit(type="flow_task_queued", item=item.id, node=block.id,
                       reason=reason, numbers=fresh)
            notify_pool()

        def take_share(profile_id: str, *, suspect: bool,
                       limit: int | None = None) -> list[tuple[int, str]]:
            """Pop this profile's even share of the pool, oldest numbers first.

            A profile that just failed or stalled never takes more than its exact
            share while a healthy profile is waiting, so the leftovers really are
            split across the profiles that are still working well.

            ``limit`` là số chỗ song song đang trống của một profile ĐANG CHẠY
            xin thêm việc giữa chừng. Phép chia đều bên dưới giữ nguyên, nên một
            profile đang chạy không thể hớt hết phần của những profile đang chờ.
            """
            if not pending:
                return []
            # Prefer a profile that has not failed this exact number. If every
            # currently-live profile has already tried it, allow another round
            # instead of deadlocking the pool forever.
            eligible = [
                number for number in pending
                if number not in blocked_numbers
                and (profile_id not in avoided_profiles_by_number.get(number, set())
                     or live_workers <= avoided_profiles_by_number.get(number, set()))
            ]
            if not eligible:
                return []
            # Hai pha tách hẳn nhau:
            #   1) toàn bộ lô API chính;
            #   2) đúng một lượt API cho đống thiếu;
            # Một pha chỉ mở khi cả hàng chờ lẫn mọi driver của pha trước đã
            # rỗng, nên profile nhanh không chạy retry khi profile chậm còn ở
            # giữa lô chính.
            initial_api_part = [
                number for number in eligible
                if number not in api_retry_numbers
            ]
            retry_api_part = [
                number for number in eligible
                if number in api_retry_numbers
            ]
            if initial_api_part:
                eligible = initial_api_part
            else:
                initial_api_running = any(
                    number not in api_retry_numbers
                    and number not in blocked_numbers
                    for numbers in running_numbers.values()
                    for number in numbers
                )
                if initial_api_running:
                    return []
                if retry_api_part:
                    eligible = retry_api_part
                else:
                    retry_api_running = any(
                        number in api_retry_numbers
                        and number not in blocked_numbers
                        for numbers in running_numbers.values()
                        for number in numbers
                    )
                    if retry_api_running:
                        return []
                    eligible = []
            if not eligible:
                return []
            peers = [pid for pid in hungry if pid != profile_id]
            sharers = len(peers) + 1
            if suspect and any(pid not in suspects for pid in peers):
                size = len(eligible) // sharers
            else:
                size = -(-len(eligible) // sharers)
            # Không cho một profile vét sạch hàng chờ: phần dư phải còn đó cho
            # profile kế tiếp xong việc, nếu không cái đuôi dài quay lại ngay.
            size = min(size, chunk_cap(len(eligible), len(live_workers)))
            if limit is not None:
                size = min(size, max(0, int(limit)))
            if size <= 0:
                return []
            numbers = eligible[:size]
            selected = set(numbers)
            pending[:] = [number for number in pending if number not in selected]
            return [(number, prompt_by_number[number]) for number in numbers]

        async def close_idle_profile(profile) -> None:
            """A profile with no work left keeps no browser open (RAM)."""
            if graph_shared or not close_when_free or profile.id in closed_profiles:
                return
            closed_profiles.add(profile.id)
            log.info("FLOW [%s] hết nhiệm vụ -> đóng profile cho nhẹ máy", profile.name)
            self._emit(type="flow_profile_idle", item=item.id, node=block.id,
                       profile=profile.name)
            try:
                await self._gpm_close(profile.id)
            except Exception as exc:  # noqa: BLE001
                log.warning("FLOW [%s] đóng profile rảnh chưa được: %s",
                            profile.name, re.sub(r"\s+", " ", str(exc)).strip()[:160])

        async def wait_for_work(profile, *, suspect: bool) -> list[tuple[int, str]]:
            """Park this profile until leftovers appear.

            Returns an empty list when there is provably nothing left to do:
            either every other worker has finished, or every live worker is
            parked here with an empty pool.
            """
            if not redistribute:
                return []
            event = asyncio.Event()
            hungry.add(profile.id)
            waiters[profile.id] = event
            if suspect:
                suspects.add(profile.id)
            # Let the profiles that are still running re-check "everybody idle".
            notify_pool()
            try:
                while True:
                    if self._cancel.is_set():
                        raise asyncio.CancelledError
                    chunk = take_share(profile.id, suspect=suspect)
                    if chunk:
                        log.info("FLOW [%s] nhận thêm %d prompt từ hàng chờ: %s",
                                 profile.name, len(chunk), [n for n, _ in chunk][:12])
                        return chunk
                    if not (live_workers - {profile.id}):
                        return []
                    if not pending and live_workers <= hungry:
                        return []
                    # Clear BEFORE closing the browser: closing takes seconds and
                    # work handed over meanwhile must not be slept through.
                    event.clear()
                    # Chia lô nhỏ nghĩa là profile ra vào hàng chờ liên tục.
                    # Đóng trình duyệt ngay lập tức sẽ bắt nó mở lại sau vài
                    # giây, nên nhịn một nhịp trước đã.
                    if idle_close_grace > 0 and profile.id not in closed_profiles:
                        try:
                            await asyncio.wait_for(
                                event.wait(), timeout=idle_close_grace)
                            continue
                        except asyncio.TimeoutError:
                            # KHÔNG clear lại ở đây: việc có thể vừa được giao
                            # đúng lúc hết giờ, clear là ngủ quên mất nó.
                            pass
                    await close_idle_profile(profile)
                    await event.wait()
            finally:
                hungry.discard(profile.id)
                suspects.discard(profile.id)
                waiters.pop(profile.id, None)

        async def open_flow_tab(profile):
            """Open (or re-open) this profile and hand back its Flow tab.

            Both paths are self-healing: a bad/slow GPM start keeps retrying
            while the other Flow workers continue in parallel.
            """
            closed_profiles.discard(profile.id)
            if graph_shared:
                return await self._new_graph_page(profile, start_kwargs=start_kwargs)
            return await self._open_flow_profile_until_ready(
                profile,
                start_kwargs=start_kwargs,
                flow_url=str(options.get("flow_url") or ""),
            )

        async def hard_restart_profile(profile, reason: str) -> None:
            """Close the whole GPM profile, not just the tab, and forget it.

            Reloading a page cannot repair a profile whose Chrome/proxy is
            broken (a failed proxy handshake leaves a tab with no usable
            execution context). The next attempt therefore starts the profile
            again from scratch and attaches a brand-new CDP session.
            """
            if graph_shared:
                await self._recycle_graph_profile_session(profile, reason=reason)
            else:
                await self._recycle_gpm_profile(profile, reason=reason, prefix="FLOW")

        async def watch_handoff(profile, state: dict, task: asyncio.Task) -> None:
            """Take a stuck profile off its chunk once a healthy one is idle.

            Only downloads reset the clock, exactly like the driver's own VPN
            watchdog. Nothing happens while every profile is busy: moving work
            then would only slow the node down.
            """
            interval = max(0.5, min(30.0, handoff_after / 4.0))
            while not task.done():
                await asyncio.sleep(interval)
                if task.done() or self._cancel.is_set():
                    return
                idle_peers = [pid for pid in hungry
                              if pid != profile.id and pid not in suspects]
                if not idle_peers:
                    continue
                waited = time.monotonic() - float(state.get("at") or 0.0)
                if waited < handoff_after:
                    continue
                state["handoff"] = True
                log.warning(
                    "FLOW [%s] %.0f phút không tải được media mới trong khi %d "
                    "profile đang rảnh -> chuyển phần còn lại cho profile khác",
                    profile.name, waited / 60.0, len(idle_peers))
                task.cancel()
                return

        async def run_chunk(factory, profile, state: dict) -> dict:
            """Await the Flow driver under the stall hand-off watchdog."""
            task = asyncio.create_task(factory(), name=f"flow-chunk:{profile.id}")
            watchdog = None
            if redistribute and handoff_after > 0:
                watchdog = asyncio.create_task(
                    watch_handoff(profile, state, task),
                    name=f"flow-handoff:{profile.id}")
            try:
                return await task
            except asyncio.CancelledError:
                # Stage cancellation must reach the driver too: awaiting a task
                # does not cancel it, so do it explicitly and wait for cleanup.
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                if state.get("handoff") and not self._cancel.is_set():
                    raise FlowHandoff(
                        f"[{profile.name}] bị kẹt, nhường phần việc cho profile rảnh"
                    ) from None
                raise
            finally:
                if watchdog is not None:
                    watchdog.cancel()
                    await asyncio.gather(watchdog, return_exceptions=True)

        async def worker(profile, initial: list[tuple[int, str]],
                         start_delay: float = 0.0) -> dict:
            """Run this profile's slice, then keep helping until the pool is dry.

            A failure closes the profile completely and opens it again, up to
            ``max_profile_restarts`` times for the whole stage, each time asking
            only for the numbers that are still missing. Files already downloaded
            by an earlier attempt are kept.
            """
            if start_delay > 0:
                log.info(
                    "FLOW [%s] chờ %.1fs để mở lệch profile trước",
                    profile.name, start_delay,
                )
                await asyncio.sleep(start_delay)
                if self._cancel.is_set():
                    raise asyncio.CancelledError

            saved: dict[int, str] = {}
            assigned = list(initial)
            failures = 0
            suspect = False
            flow_page_ref = None
            # Tab Flow + driver còn sống từ lô trước. Giữ lại được thì lô kế
            # tiếp chỉ tốn đúng "nạp danh sách + Bắt đầu tạo" (vài giây, không
            # reload trang) thay vì mở lại cả profile (~1-2 phút) — đây là thứ
            # làm cho việc chia lô nhỏ đáng giá.
            warm_ctx = None
            warm_driver = None

            try:
                while True:
                    if self._cancel.is_set():
                        raise asyncio.CancelledError
                    if not assigned:
                        running_numbers.pop(profile.id, None)
                        assigned = await wait_for_work(profile, suspect=suspect)
                        if not assigned:
                            return saved
                    remaining = [(number, text) for number, text in assigned
                                 if number not in saved_by_number]
                    if not remaining:
                        assigned = []
                        running_numbers.pop(profile.id, None)
                        continue
                    running_numbers[profile.id] = {number for number, _ in remaining}
                    for number, text in remaining:
                        assignment_by_number[number] = profile.id
                        self._emit(
                            type="flow_task_assigned", item=item.id, node=block.id,
                            index=number, prompt=text, profile_id=profile.id,
                            profile=profile.name)

                    span = f"#{remaining[0][0]}-#{remaining[-1][0]}"
                    if failures:
                        log.warning(
                            "FLOW [%s] mở lại profile lần %d/%d cho %s (%d prompt còn thiếu)",
                            profile.name, failures + 1, max_restarts, span, len(remaining))

                    base_saved = len(saved)
                    # One clock for the whole chunk: opening the profile can hang
                    # just as badly as generating, and both must be able to hand
                    # the work over to a profile that is already free.
                    stall_state = {"at": time.monotonic(), "handoff": False}
                    reuse_warm = (
                        keep_warm and not failures and warm_driver is not None
                        and flow_page_ref is not None and warm_ctx is not None
                        and profile.id not in closed_profiles
                        and not self._page_is_gone(flow_page_ref))
                    if reuse_warm:
                        ctx = warm_ctx
                        log.info("FLOW [%s] giữ tab đang mở cho %s (%d prompt)",
                                 profile.name, span, len(remaining))
                    try:
                        if not reuse_warm:
                            warm_driver = None
                            flow_page_ref = None
                            # Keep an explicit Flow-page reference. VPN/IP checks
                            # open their own temporary pages and never navigate or
                            # replace this object.
                            _browser, ctx, flow_page_ref = await run_chunk(
                                lambda: open_flow_tab(profile), profile, stall_state)
                            warm_ctx = ctx
                    except asyncio.CancelledError:
                        raise
                    except FlowHandoff:
                        left = [number for number, _ in remaining
                                if number not in saved_by_number]
                        assigned = []
                        suspect = True
                        failures += 1
                        if failures >= max_restarts:
                            dead_profiles[profile.id] = (
                                "không mở được Flow, đã nhường phần việc cho profile khác")
                            give_back(profile, left, reason="mở mãi không xong")
                            return saved
                        hungry.add(profile.id)
                        suspects.add(profile.id)
                        give_back(profile, left, reason="mở mãi không xong")
                        self._emit(type="flow_handoff", item=item.id, node=block.id,
                                   profile=profile.name, count=len(left))
                        await hard_restart_profile(
                            profile, reason="mở profile mãi không xong, đã nhường việc")
                        continue

                    def progress(payload: dict, base: int = base_saved,
                                 state: dict = stall_state) -> None:
                        payload = dict(payload or {})
                        # The driver counts only the current attempt, so add what
                        # earlier attempts already put on disk.
                        current = base + int(payload.get("saved") or 0)
                        previous = aggregate.get(profile.id, 0)
                        if current > previous:
                            # Only a real new download postpones the hand-off.
                            state["at"] = time.monotonic()
                            # Surface each result as soon as it lands on disk;
                            # a large Flow chunk must not wait for every prompt
                            # before the eye button becomes usable.
                            visible = self._flow_saved_by_number(
                                output_dir, [number for number, _ in remaining],
                                min_bytes=min_media)
                            for number, path in visible.items():
                                if reported_output_paths.get(number) == str(path):
                                    continue
                                reported_output_paths[number] = str(path)
                                self._emit(
                                    type="flow_task_done", item=item.id, node=block.id,
                                    index=number,
                                    prompt=prompt_by_number.get(number, ""),
                                    profile_id=profile.id, profile=profile.name,
                                    output_file=str(path), status="success")
                        aggregate[profile.id] = current
                        # The Flow driver also reports its own per-profile ``total``.
                        # Strip aggregate keys before forwarding so _emit never receives
                        # duplicate keyword arguments (the old code crashed on ``total``).
                        profile_total = payload.pop("total", None)
                        payload.pop("completed", None)
                        self._emit(type="flow_progress", item=item.id, node=block.id,
                                   completed=sum(aggregate.values()), total=len(prompts),
                                   profile_total=profile_total,
                                   **payload)

                    async def stall_recovery(ctx=ctx):
                        # Called only by FlowBatchMediaDriver after this exact profile
                        # still has missing assigned outputs and has gone 5 minutes
                        # (configurable) without a successful new media download.
                        if self.vpn_rotation is None:
                            return None
                        if graph_shared:
                            session = await self._graph_profile_session(profile)
                            # VPN is profile-wide even though tabs are independent.
                            # Never let two concurrent Flow tabs rotate it at once.
                            async with session.vpn_lock:
                                vpn_result = await self.vpn_rotation.rotate_after_stall(
                                    ctx, profile.name)
                        else:
                            vpn_result = await self.vpn_rotation.rotate_after_stall(
                                ctx, profile.name)
                        self._emit(
                            type="vpn_stall_recovery", item=item.id, node=block.id,
                            profile=profile.name, status=vpn_result.status.value,
                            target=vpn_result.target_country or "",
                        )
                        return vpn_result

                    try:
                        # Every download resets stall_state["at"] through
                        # progress(), so the hand-off watchdog below only fires on
                        # a chunk that is genuinely not moving.
                        # Driver sống cùng cái tab: giữ lại nó là giữ luôn dự
                        # án Flow đã mở và hàng download đã móc vào page.
                        driver = warm_driver if reuse_warm else self._make_flow_driver(
                            flow_page_ref, options,
                            progress=progress,
                            stall_recovery=stall_recovery if self.vpn_rotation is not None else None,
                        )
                        driver._progress_cb = progress
                        warm_driver = driver

                        # Scheduler đã tách riêng một pha retry API ở cuối, nên
                        # mỗi pha chỉ gửi MỘT lần. Nếu driver vẫn tự thử 2 lần
                        # thì tổng thực tế thành 2 + 2 = 4.
                        driver_options = options
                        if (bool(options.get("api_mode", False))
                                and api_tail_retry_once):
                            driver_options = dict(options)
                            driver_options["api_max_attempts"] = 1

                        async def pull_more(want: int, owned=remaining
                                            ) -> list[tuple[int, str]]:
                            """Giao thêm prompt cho một profile ĐANG CHẠY còn chỗ.

                            Đây là nửa còn lại của việc "không chia hết từ đầu":
                            hàng chờ chung giữ prompt tới đúng lúc có một chỗ
                            song song trống, nên profile nào xong trước thì tự
                            động làm tiếp phần của cả node — không ai ngồi
                            không trong khi hàng chờ vẫn còn việc.
                            """
                            if not redistribute or self._cancel.is_set():
                                return []
                            # Profile vừa lỗi/kẹt xong vẫn bị coi là "nghi": nó
                            # chỉ lấy đúng phần chia sàn khi còn profile khoẻ
                            # đang chờ, y như lúc nhận việc từ hàng chờ.
                            extra = take_share(profile.id, suspect=suspect,
                                               limit=want)
                            if not extra:
                                return []
                            owned.extend(extra)
                            running_numbers.setdefault(profile.id, set()).update(
                                number for number, _ in extra)
                            for number, text in extra:
                                assignment_by_number[number] = profile.id
                                self._emit(
                                    type="flow_task_assigned", item=item.id,
                                    node=block.id, index=number, prompt=text,
                                    profile_id=profile.id, profile=profile.name)
                            log.info(
                                "FLOW [%s] đang chạy, xin thêm %d prompt từ hàng "
                                "chờ chung (còn %d): %s",
                                profile.name, len(extra), len(pending),
                                [number for number, _ in extra][:12])
                            return extra

                        # Chỉ đường API mới xin thêm được giữa chừng: công cụ
                        # Batch Media Master nạp DANH SÁCH một lần rồi mới bấm
                        # chạy, thêm prompt lúc đó là phải nạp lại từ đầu.
                        live_pull = (pull_more
                                     if getattr(driver, "supports_pull", False)
                                     else None)

                        async def run_driver(chunk=remaining, warm=reuse_warm,
                                             call_options=driver_options,
                                             feed=live_pull):
                            kwargs = {"pull": feed} if feed is not None else {}
                            return await driver.run(
                                profile_id=profile.id,
                                profile_name=profile.name,
                                prompts=chunk,
                                output_folder=output_dir,
                                options=call_options,
                                character_images=character_images,
                                warm=warm,
                                **kwargs,
                            )

                        if graph_shared and not bool(options.get("create_new_project", True)):
                            # Two tabs controlling one existing Flow project/tool would
                            # overwrite each other's batch. Keep different profiles
                            # parallel, but serialize this explicitly shared project.
                            session = await self._graph_profile_session(profile)
                            async with session.shared_flow_project_lock:
                                got = await run_chunk(run_driver, profile, stall_state)
                        else:
                            got = await run_chunk(run_driver, profile, stall_state)
                        # 404 vào hàng lỗi ngay và KHÔNG phải lỗi nội dung, nên
                        # ghi riêng trước khi đọc sổ bộ lọc. Cả hai sổ đều phải
                        # được nhập TRƯỚC ``give_back`` để số không quay vòng.
                        for number, reason in dict(
                                getattr(driver, "terminal_errors", None) or {}).items():
                            blocked_numbers.setdefault(int(number), str(reason))
                            not_found_numbers.add(int(number))
                        for number, reason in dict(
                                getattr(driver, "blocked", None) or {}).items():
                            blocked_numbers.setdefault(int(number), str(reason))
                            filtered_numbers.add(int(number))
                        saved.update(publish(profile, got))
                        aggregate[profile.id] = len(saved)
                        left = [number for number, _ in remaining
                                if number not in saved_by_number]
                        if left:
                            # Flow Fast returns normally after exhausting the
                            # per-prompt attempt budget. Treat that partial return
                            # as a hand-off, not as a successful chunk; otherwise
                            # the missing numbers disappear from every worker's
                            # queue and the node only fails at the very end.
                            if not redistribute:
                                raise RuntimeError(
                                    f"Profile {profile.name} còn thiếu "
                                    f"{len(left)} output sau khi đã thử lại: {left[:12]}")
                            if graph_shared:
                                await self._close_page_quietly(flow_page_ref)
                                flow_page_ref = None
                                warm_driver = None
                                warm_ctx = None
                            # FlowApiDriver chỉ trả về bình thường sau khi mỗi
                            # prompt thiếu đã dùng hết ``api_max_attempts``. Lần
                            # đầu thiếu: gom vào pha thử lại API đúng MỘT lần.
                            # Lần thử lại vẫn thiếu thì dừng với lỗi hạ tầng.
                            # Bộ lọc nội dung đã nằm trong ``blocked_numbers``;
                            # cuối stage sẽ gom TXT và nhờ GPT sửa an toàn.
                            queued_for_api_retry: list[int] = []
                            api_exhausted: list[int] = []
                            if bool(options.get("api_mode", False)):
                                infrastructure_missing = [
                                    number for number in left
                                    if number not in blocked_numbers
                                ]
                                if api_tail_retry_once:
                                    queued_for_api_retry = [
                                        number for number in infrastructure_missing
                                        if number not in api_retry_numbers
                                    ]
                                    api_retry_numbers.update(queued_for_api_retry)
                                    api_exhausted = [
                                        number for number in infrastructure_missing
                                        if number in api_retry_numbers
                                        and number not in queued_for_api_retry
                                    ]
                                    for number in api_exhausted:
                                        blocked_numbers.setdefault(
                                            number,
                                            "Flow Fast vẫn thiếu output sau lô API "
                                            "chính và đúng một lượt API thử lại")
                                if queued_for_api_retry:
                                    persist_tail_phases()
                                if queued_for_api_retry:
                                    log.warning(
                                        "FLOW [%s] Flow Fast còn thiếu %d prompt "
                                        "sau lô chính -> gom lại để thử API "
                                        "thêm đúng 1 lượt ở cuối: %s",
                                        profile.name, len(queued_for_api_retry),
                                        queued_for_api_retry[:12])
                                    self._emit(
                                        type="flow_api_tail_retry", item=item.id,
                                        node=block.id, profile=profile.name,
                                        numbers=queued_for_api_retry[:50])
                                if api_exhausted:
                                    log.warning(
                                        "FLOW [%s] %d prompt vẫn thiếu sau 1 "
                                        "lượt thử lại API -> dừng, xác định là "
                                        "lỗi hạ tầng: %s",
                                        profile.name, len(api_exhausted),
                                        api_exhausted[:12])
                                    self._emit(
                                        type="flow_api_exhausted", item=item.id,
                                        node=block.id, profile=profile.name,
                                        numbers=api_exhausted[:50])
                            assigned = []
                            suspect = True
                            hungry.add(profile.id)
                            suspects.add(profile.id)
                            give_back(
                                profile, left,
                                reason=(
                                    "đã thử lại API đúng 1 lượt, dừng lỗi hạ tầng"
                                    if api_exhausted else (
                                        "gom số thiếu để thử lại API đúng 1 lượt "
                                        "sau khi lô chính chạy hết"
                                        if queued_for_api_retry else
                                        "đã thử đủ lượt, chuyển số thiếu sang "
                                        "profile khác"
                                    )
                                ))
                            self._emit(
                                type="flow_handoff", item=item.id, node=block.id,
                                profile=profile.name, count=len(left), numbers=left[:50])
                            continue
                        if graph_shared:
                            # The browser is shared with the rest of the graph, so
                            # give the Flow tab back after every chunk.
                            await self._close_page_quietly(flow_page_ref)
                            flow_page_ref = None
                            warm_driver = None
                            warm_ctx = None
                        assigned = []
                        suspect = False
                        continue
                    except asyncio.CancelledError:
                        raise
                    except FlowHandoff:
                        # Not a broken profile, just one that is not finishing.
                        salvaged = self._flow_saved_by_number(
                            output_dir, [number for number, _ in remaining],
                            min_bytes=min_media)
                        saved.update(publish(profile, salvaged))
                        aggregate[profile.id] = len(saved)
                        await self._close_page_quietly(flow_page_ref)
                        flow_page_ref = None
                        warm_driver = None
                        warm_ctx = None
                        left = [number for number, _ in remaining
                                if number not in saved_by_number]
                        assigned = []
                        suspect = True
                        failures += 1
                        if failures >= max_restarts:
                            dead_profiles[profile.id] = (
                                "kẹt quá lâu, đã nhường phần việc cho profile khác")
                            give_back(profile, left, reason="chạy mãi không xong")
                            return saved
                        # Queue up as a taker before handing the work over: the
                        # idle profiles start on it during this profile's restart
                        # and still leave it an even share.
                        hungry.add(profile.id)
                        suspects.add(profile.id)
                        give_back(profile, left, reason="chạy mãi không xong")
                        self._emit(type="flow_handoff", item=item.id, node=block.id,
                                   profile=profile.name, count=len(left))
                        await hard_restart_profile(
                            profile, reason="kẹt quá lâu, đã nhường việc")
                        continue
                    except Exception as exc:  # noqa: BLE001
                        failures += 1
                        # Surface the failure now, next to this profile's own log
                        # lines. Waiting for the other workers used to leave a dead
                        # profile completely silent for as long as the slowest ran.
                        log.error(
                            "FLOW [%s] DỪNG vì lỗi (%s) ở lần %d/%d: %s | %s",
                            profile.name, span, failures, max_restarts,
                            type(exc).__name__,
                            re.sub(r"\s+", " ", str(exc)).strip()[:400],
                        )
                        # Anything this attempt did download stays valid: the files
                        # are numbered, so pick them up instead of regenerating them.
                        salvaged = self._flow_saved_by_number(
                            output_dir, [number for number, _ in remaining],
                            min_bytes=min_media)
                        if salvaged:
                            saved.update(publish(profile, salvaged))
                            log.info("FLOW [%s] giữ lại %d file đã tải trước khi lỗi",
                                     profile.name, len(salvaged))
                        aggregate[profile.id] = len(saved)
                        await self._close_page_quietly(flow_page_ref)
                        flow_page_ref = None
                        warm_driver = None
                        warm_ctx = None
                        left = [number for number, _ in remaining
                                if number not in saved_by_number]
                        if not left:
                            assigned = []
                            suspect = False
                            continue
                        if failures >= max_restarts:
                            reason = re.sub(r"\s+", " ", str(exc)).strip()[:180]
                            dead_profiles[profile.id] = (
                                reason or "không mở được Flow sau nhiều lần mở lại profile")
                            log.error(
                                "FLOW [%s] bỏ cuộc sau %d lần mở lại profile; "
                                "còn thiếu %d prompt: %s",
                                profile.name, max_restarts, len(left), left[:12])
                            give_back(profile, left, reason="profile bỏ cuộc")
                            return saved
                        suspect = True
                        if redistribute:
                            # Hand the leftovers to whoever is free right now and
                            # take only an even share back on the next lap. This
                            # happens BEFORE the (slow) profile restart so the
                            # idle profiles are already running the leftovers
                            # while this one is still closing/reopening Chrome.
                            hungry.add(profile.id)
                            suspects.add(profile.id)
                            give_back(profile, left, reason="lỗi, chia đều cho profile khác")
                            assigned = []
                        else:
                            assigned = [(number, prompt_by_number[number]) for number in left]
                        await hard_restart_profile(
                            profile,
                            reason=f"Flow lỗi ({re.sub(r'[ ]+', ' ', str(exc)).strip()[:120]})")
                        continue
            finally:
                live_workers.discard(profile.id)
                running_numbers.pop(profile.id, None)
                hungry.discard(profile.id)
                suspects.discard(profile.id)
                waiters.pop(profile.id, None)
                # Waking the parked profiles is what ends the stage once the last
                # working profile stops.
                notify_pool()
                if not (graph_shared or self._cancel.is_set()):
                    # Out of work for good: give the machine its RAM back now
                    # instead of at the end of the whole node.
                    try:
                        await close_idle_profile(profile)
                    except Exception:  # noqa: BLE001
                        pass

        async def release_profiles(error: str | None) -> None:
            """Close/release the Flow profiles once, after every worker is done."""
            if graph_shared:
                if bool(options.get("close_profile_after_done", True)):
                    for profile in active_profiles:
                        self._request_graph_profile_close(profile.id)
                return
            still_open = [profile for profile in active_profiles
                          if profile.id not in closed_profiles]
            if close_when_free and still_open:
                # One settle pause for the whole stage, not one per profile.
                await asyncio.sleep(5)
                for profile in still_open:
                    try:
                        await self._gpm_close(profile.id)
                    except Exception:  # noqa: BLE001
                        pass
            for profile in active_profiles:
                if error == "cancelled":
                    self.pm.release(profile.id)
                else:
                    self.pm.release(profile.id, success=error is None, error=error)

        # One FLOW stage fans its balanced chunks out to ALL assigned Flow
        # profiles at the same time.  This is deliberately different from the UI
        # "Chạy tất cả" queue: workflows/items are still sequential, but workers
        # inside the current Flow node are concurrent.  Each worker owns only the
        # global prompt numbers it currently holds and its own browser/VPN state.
        #
        # Do not await workers one-by-one here: that would distribute data across
        # five profiles but physically open only one profile at a time.
        stagger = max(0.0, float(getattr(
            self.cfg.flow, "profile_start_stagger_seconds", 5.0)))
        release_error: str | None = None

        sweeper: asyncio.Task | None = None
        if min_media > 0 and sweep_every > 0:
            sweeper = asyncio.create_task(media_sweeper(), name="flow-media-sweeper")

        try:
            tasks: dict[asyncio.Task, object] = {}
            for profile_index, profile in enumerate(active_profiles):
                chunk = distribution.get(profile.id) or []
                tasks[asyncio.create_task(
                    worker(profile, chunk, profile_index * stagger))] = profile

            try:
                results = await asyncio.gather(*tasks.keys(), return_exceptions=True)
            except asyncio.CancelledError:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks.keys(), return_exceptions=True)
                raise
            finally:
                if sweeper is not None:
                    sweeper.cancel()
                    await asyncio.gather(sweeper, return_exceptions=True)

            # A worker only returns; a raised exception is either cancellation or
            # a real bug, and both must reach the caller.
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            if self._cancel.is_set():
                raise asyncio.CancelledError
        except asyncio.CancelledError:
            release_error = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001
            release_error = str(exc)
            raise
        finally:
            await release_profiles(release_error)

        # Không còn profile nào ghi file nữa: soi lượt cuối không cần chờ file
        # ổn định. Media hỏng lọt tới đây thì thà báo thiếu để lần chạy sau tạo
        # lại, còn hơn ghép một khung đen vào video.
        if min_media > 0:
            drop_bad_media(settle=0.0)

        expected = set(prompt_by_number)
        manifest_prompts = dict(prompt_by_number)
        missing: list[int] = []
        filtered_missing: list[int] = []
        not_found_missing: list[int] = []
        exhausted_missing: list[int] = []

        def recount() -> None:
            """Gom mọi thứ còn thiếu về MỘT chỗ, tách theo nguyên nhân.

            Chia theo nguyên nhân chứ không theo profile, vì hai nhóm cần hai
            cách chữa khác hẳn nhau: bộ lọc/404 phải sửa CHỮ trong prompt, còn
            nhóm hết lượt là phiên/IP/reCAPTCHA hỏng nên prompt giữ nguyên.
            """
            nonlocal missing, filtered_missing, not_found_missing, exhausted_missing
            missing = sorted(expected - set(saved_by_number))
            filtered_missing = sorted(n for n in missing if n in filtered_numbers)
            not_found_missing = sorted(n for n in missing if n in not_found_numbers)
            exhausted_missing = sorted(n for n in missing
                                       if n in blocked_numbers
                                       and n not in filtered_numbers
                                       and n not in not_found_numbers)

        recount()

        def learn(sink: dict, attempted: list[int]) -> None:
            """Chép kết luận của lượt phục hồi về sổ của node gốc.

            Chỉ nhận phần nói về những số lượt đó thực sự chạy: sổ của một
            stage con không được phép nói thay cho phần việc nó không đụng tới.
            """
            scope = set(attempted)
            blocked = sink.get("blocked") or {}
            for number, reason in blocked.items():
                if int(number) in scope:
                    blocked_numbers[int(number)] = str(reason)
            for number in (sink.get("filtered") or ()):
                if int(number) in scope:
                    filtered_numbers.add(int(number))
            for number in (sink.get("not_found") or ()):
                if int(number) in scope:
                    not_found_numbers.add(int(number))

        def absorb(found: dict[int, pathlib.Path]) -> list[int]:
            """Nhận media của một lượt phục hồi và xoá mọi phán quyết cũ về nó.

            Một số đã có file thì không còn là "bị lọc" hay "404" nữa: giữ lại
            các sổ đó sẽ khiến vòng sau gửi nó đi viết lại prompt lần nữa dù nó
            đã xong.
            """
            taken: list[int] = []
            for number in sorted(found):
                source = pathlib.Path(found[number])
                target = output_dir / f"{number}{source.suffix.lower()}"
                try:
                    if source.resolve() != target.resolve():
                        self._drop_files(output_dir.glob(f"{number}.*"))
                        shutil.move(str(source), str(target))
                    self._verify_file(target)
                except Exception as exc:  # noqa: BLE001
                    log.warning("FLOW không nhận được media #%d của lượt phục "
                                "hồi: %s", number,
                                re.sub(r"\s+", " ", str(exc)).strip()[:160])
                    continue
                saved_by_number[number] = str(target)
                filtered_numbers.discard(number)
                not_found_numbers.discard(number)
                blocked_numbers.pop(number, None)
                taken.append(number)
            return taken

        # ── Vòng bền bỉ: node Flow phải LÀM XONG, không trả về một mục lỗi ───
        # Lô chính chạy xong mới tới đây, nên mọi lỗi của cả node đã nằm gọn
        # trong ba nhóm ở trên. Mỗi vòng làm đúng ba việc, theo thứ tự đó:
        #   1. nhóm lỗi do CHỮ trong prompt -> GPT viết lại (mỗi vòng một lần,
        #      mỗi vòng một mức mạnh tay hơn); nhóm hết lượt giữ nguyên prompt;
        #   2. đóng HẲN mọi profile Flow, chờ, để lượt sau mở lại từ đầu;
        #   3. chạy lại toàn bộ phần thiếu, rồi phần vẫn lỗi được thử thêm vài
        #      lượt nữa với chế độ ép đổi IP.
        # Lượt phụ (``prompt_numbers`` khác None) KHÔNG chạy khối này: nó là một
        # mắt xích bên trong vòng, cho nó tự phục hồi nữa thì mỗi lượt hỏng lại
        # đẻ ra một cây vòng lồng nhau và không ai biết còn bao nhiêu profile
        # đang mở.
        is_root_run = (prompt_numbers is None
                       and bool(options.get("persistent_recovery", True)))
        # Doc tu ``options`` chu khong tu ``cfg.flow``: node dat rieng phai
        # thang cai dat chung, dung nhu moi tham so Flow khac.
        max_rounds = max(0, int(options.get("max_recovery_rounds") or 0))
        close_wait = max(0.0, float(
            options.get("recovery_close_wait_seconds") or 0.0))
        ip_rounds = max(0, int(options.get("recovery_ip_rotations") or 0))
        # Chỉ Flow Fast phân loại được lỗi bộ lọc/404 (đường công cụ không đọc
        # được mã lỗi của Google), nên chỉ nó mới có thứ để đưa sang GPT.
        can_rewrite = bool(options.get("api_mode", False))
        recovery_round = 0
        rewrite_round = 0

        while (is_root_run and missing and not self._cancel.is_set()
               and (max_rounds == 0 or recovery_round < max_rounds)):
            recovery_round += 1
            log.warning(
                "FLOW vòng phục hồi %d%s: còn thiếu %d/%d output "
                "(bộ lọc=%d, 404=%d, hết lượt=%d): %s",
                recovery_round, f"/{max_rounds}" if max_rounds else "",
                len(missing), len(expected), len(filtered_missing),
                len(not_found_missing), len(exhausted_missing), missing[:20])
            self._emit(
                type="flow_recovery_round", item=item.id, node=block.id,
                round=recovery_round, missing=len(missing),
                numbers=missing[:50], filtered=filtered_missing[:50],
                not_found=not_found_missing[:50],
                exhausted=exhausted_missing[:50])

            # 1) Lỗi do chữ trong prompt: viết lại TRƯỚC khi mở lại profile, để
            #    lượt chạy tiếp theo đã cầm sẵn bản an toàn.
            rewrite_missing = sorted(set(filtered_missing + not_found_missing))
            # Số đang chờ GPT viết lại: gửi lại nguyên văn bản bị lọc/404 chỉ
            # tốn quota và chắc chắn dính đúng lỗi cũ, nên nó nằm ngoài lượt
            # chạy lại của vòng này và đợi lần viết lại sau.
            held_for_gpt: set[int] = set()
            if rewrite_missing and can_rewrite:
                failed_rows = {
                    number: (
                        prompt_by_number[number],
                        blocked_numbers.get(number, "Lỗi Flow cần viết lại prompt"),
                    )
                    for number in rewrite_missing
                }
                # Ghi TRƯỚC khi mở GPT. Nếu GPT/tab/browser chết giữa chừng, lần
                # Chạy tiếp đọc sổ này và đi thẳng lại bước viết prompt an toàn,
                # không bao giờ gửi lại bản 404/chính sách gốc sang Flow.
                flow_checkpoint.merge_extra({
                    "flow_safe_rewrite_pending": {
                        str(number): {
                            "prompt": failed_rows[number][0],
                            "reason": failed_rows[number][1],
                            "kind": ("not_found" if number in not_found_numbers
                                     else "filtered"),
                        }
                        for number in rewrite_missing
                    }
                })
                rewrite_round += 1
                try:
                    rewrites, failed_txt, safe_txt = (
                        await self._rewrite_failed_flow_prompts(
                            item, block, output_dir, failed_rows,
                            round_index=rewrite_round))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    # GPT hỏng không được phép giết cả node, nhưng cũng không
                    # được biến thành cớ để bắn lại bản prompt mà Google vừa từ
                    # chối. Giữ nguyên nhóm đó cho vòng sau viết lại; phần lỗi
                    # hạ tầng của vòng này vẫn chạy tiếp bình thường.
                    held_for_gpt = set(rewrite_missing)
                    log.error(
                        "FLOW vòng %d: chưa lấy được prompt an toàn từ GPT (%s) "
                        "-> giữ %d prompt lại chờ viết lại, vòng này chỉ chạy "
                        "phần lỗi hạ tầng",
                        recovery_round,
                        re.sub(r"\s+", " ", str(exc)).strip()[:200],
                        len(rewrite_missing))
                else:
                    for number, prompt in rewrites.items():
                        prompt_by_number[number] = prompt
                        manifest_prompts[number] = prompt
                        # Prompt đã khác thì mọi phán quyết cũ về nó hết hiệu
                        # lực: bản mới phải được Flow chấm lại từ đầu.
                        filtered_numbers.discard(number)
                        not_found_numbers.discard(number)
                        blocked_numbers.pop(number, None)
                    flow_checkpoint.merge_extra({"flow_safe_rewrite_pending": {}})
                    log.warning(
                        "FLOW vòng %d: GPT đã viết lại %d prompt (%s), "
                        "nạp bản an toàn để chạy lại",
                        recovery_round, len(rewrites), safe_txt)
                    self._emit(
                        type="flow_safe_rewrite_applied", item=item.id,
                        node=block.id, round=rewrite_round,
                        count=len(rewrites), numbers=sorted(rewrites)[:50],
                        failed_file=str(failed_txt), safe_file=str(safe_txt))

            retry_numbers = [number for number in missing
                             if number not in held_for_gpt]
            if not retry_numbers:
                # Cả vòng chỉ còn nhóm đang đợi GPT: đóng profile rồi mở lại
                # cũng chẳng chữa được chữ trong prompt. Nghỉ đúng nhịp chờ rồi
                # thử viết lại ở vòng sau.
                log.warning(
                    "FLOW vòng %d: %d prompt còn lại đều đang chờ GPT viết lại, "
                    "chờ %.0fs rồi thử lại vòng sau",
                    recovery_round, len(missing), close_wait)
                self._emit(
                    type="flow_recovery_round_done", item=item.id, node=block.id,
                    round=recovery_round, gained=0, missing=len(missing),
                    numbers=missing[:50])
                if close_wait > 0:
                    await asyncio.sleep(close_wait)
                continue

            # 2) Đóng hẳn mọi profile Flow rồi chờ. Lượt phục hồi bên dưới tự
            #    xin lại profile từ đầu, nên không cần mở tay ở đây.
            await self._flow_close_all_profiles(
                item, block,
                reason=(f"vòng phục hồi {recovery_round}: còn thiếu "
                        f"{len(missing)} output"),
                wait_seconds=close_wait)
            if self._cancel.is_set():
                break

            # 3) Chạy lại toàn bộ phần thiếu trên profile vừa mở lại.
            before = len(saved_by_number)
            found, sink = await self._flow_recovery_pass(
                item, block,
                {number: prompt_by_number[number] for number in retry_numbers},
                character_images, tag=f"vòng {recovery_round}")
            learn(sink, retry_numbers)
            took = absorb(found)
            if took:
                log.warning("FLOW vòng %d: lấy thêm %d output sau khi mở lại "
                            "profile: %s", recovery_round, len(took), took[:20])
            recount()

            # 4) Phần vẫn lỗi: đổi IP rồi thử lại. ``fail_streak_rotate=1`` bắt
            #    driver đổi IP ngay khi có job hỏng đầu tiên thay vì đợi hết
            #    đồng hồ im lặng, và mỗi lượt chỉ cho đúng một lần đổi để lượt
            #    sau còn được đổi sang IP khác nữa.
            for attempt in range(1, ip_rounds + 1):
                retry_numbers = [number for number in missing
                                 if number not in held_for_gpt]
                if not retry_numbers or self._cancel.is_set():
                    break
                found, sink = await self._flow_recovery_pass(
                    item, block,
                    {number: prompt_by_number[number] for number in retry_numbers},
                    character_images,
                    tag=f"vòng {recovery_round} đổi IP {attempt}/{ip_rounds}",
                    extra_params={
                        "fail_streak_rotate": 1,
                        "max_stall_recoveries": 1,
                        "api_max_attempts": 2,
                        "api_tail_retry_once": False,
                    })
                learn(sink, retry_numbers)
                took = absorb(found)
                if took:
                    log.warning(
                        "FLOW vòng %d: đổi IP lượt %d lấy thêm %d output: %s",
                        recovery_round, attempt, len(took), took[:20])
                recount()

            self._emit(
                type="flow_recovery_round_done", item=item.id, node=block.id,
                round=recovery_round, gained=len(saved_by_number) - before,
                missing=len(missing), numbers=missing[:50])
            if not missing:
                log.warning("FLOW vòng phục hồi %d: đã đủ %d/%d output.",
                            recovery_round, len(saved_by_number), len(expected))

        if is_root_run and missing and self._cancel.is_set():
            # Người dùng bấm Dừng giữa vòng phục hồi: đó là huỷ, không phải
            # "Flow thiếu output" — báo nhầm sẽ làm node hiện lỗi đỏ oan.
            raise asyncio.CancelledError

        if failure_sink is not None:
            failure_sink["blocked"] = dict(blocked_numbers)
            failure_sink["filtered"] = set(filtered_numbers)
            failure_sink["not_found"] = set(not_found_numbers)
            failure_sink["saved"] = set(saved_by_number)

        if filtered_missing:
            detail = "; ".join(f"#{n}: {blocked_numbers[n][:120]}"
                               for n in filtered_missing[:6])
            log.error("FLOW %d prompt bị BỘ LỌC NỘI DUNG của Google chặn, thử lại "
                      "vô ích, phải sửa chữ trong prompt: %s (%s)",
                      len(filtered_missing), filtered_missing[:20], detail)
        if exhausted_missing:
            log.error("FLOW %d prompt hỏng hết lượt API/profile "
                      "(KHÔNG phải lỗi nội dung prompt): %s",
                      len(exhausted_missing), exhausted_missing[:20])
        if not_found_missing:
            log.error("FLOW %d prompt dính 404 đã vào hàng lỗi ngay, không thử "
                      "lại: %s", len(not_found_missing), not_found_missing[:20])
        if filtered_missing or exhausted_missing or not_found_missing:
            self._emit(type="flow_blocked_summary", item=item.id, node=block.id,
                       count=(len(filtered_missing) + len(exhausted_missing)
                              + len(not_found_missing)),
                       filtered=filtered_missing[:50],
                       not_found=not_found_missing[:50],
                       exhausted=exhausted_missing[:50])
        if dead_profiles:
            names = ", ".join(
                f"[{p.name}] {dead_profiles[p.id]}"
                for p in active_profiles if p.id in dead_profiles)
            if missing:
                raise RuntimeError(f"Flow lỗi: {names}. Còn thiếu {len(missing)} output: {missing}")
            log.warning("FLOW: %s — phần thiếu đã được profile khác chạy bù xong.", names)
        if missing and bool(options.get("require_all_outputs", True)):
            note = ""
            if recovery_round:
                note += (f" Đã chạy {recovery_round} vòng phục hồi (đóng hết "
                         f"profile Flow, chờ {close_wait:.0f}s, mở lại, viết lại "
                         f"prompt lỗi bằng GPT và đổi IP {ip_rounds} lượt mỗi "
                         "vòng) mà vẫn thiếu; đặt flow.max_recovery_rounds=0 "
                         "trong cài đặt để lặp tới khi xong.")
            if filtered_missing:
                note += (f" Trong đó {len(filtered_missing)} prompt bị bộ lọc nội "
                         f"dung của Google chặn cả sau khi GPT đã viết lại an toàn "
                         f"({filtered_missing[:12]}). Xem flow_failed_prompts.txt "
                         "và flow_safe_prompts.txt để kiểm tra.")
            if exhausted_missing:
                note += (f" {len(exhausted_missing)} prompt hỏng hết lượt API/profile "
                         f"({exhausted_missing[:12]}) — đây là lỗi hạ "
                         "tầng (reCAPTCHA/IP/phiên), prompt không có vấn đề gì.")
            if not_found_missing:
                note += (f" {len(not_found_missing)} prompt dính HTTP 404 "
                         f"({not_found_missing[:12]}) đã vào hàng lỗi ngay và "
                         "không được thử lại.")
            raise RuntimeError(
                f"Flow thiếu {len(missing)} output: {missing}. "
                f"Flow chưa được tính là hoàn thành.{note}")
        if not saved_by_number:
            raise RuntimeError("Flow không tải được media nào.")

        return self._flow_write_manifest(
            item, block, manifest_prompts, output_dir, saved_by_number,
            assignment_by_number, profile_names, options,
            len(active_profiles), reused=reused_count)

    def _voice_params(self, block) -> tuple[str, bool]:
        p = block.params or {}
        vcfg = self.cfg.voice
        mode = str(p.get("voice_mode") or "auto")
        voice_ref = str(p.get("voice_id") or "").strip() if mode == "fixed" else "auto"
        voice_ref = voice_ref or "auto"
        srt_enabled = bool(p.get("srt_enabled", vcfg.srt_enabled))
        return voice_ref, srt_enabled

    def _voice_signature(self, block, voice_ref: str, srt_enabled: bool) -> str:
        p = block.params or {}
        vcfg = self.cfg.voice
        return digest({
            "type": "voice",
            "voice": voice_ref,
            "srt": bool(srt_enabled),
            "model": vcfg.model,
            "dry_run": bool(vcfg.dry_run),
            "srt_model": vcfg.srt_model,
            "params": [
                int(p.get("num_step", 32)),
                float(p.get("guidance_scale", 2.0)),
                float(p.get("speed", 1.0)),
                float(p.get("output_gain", 0.5)),
                bool(p.get("normalize_text", False)),
                int(p.get("words_per_cue", vcfg.words_per_cue)),
            ],
        })

    def _voice_output_dir(self, item, block) -> pathlib.Path:
        from app.nodes import registry
        spec = registry.spec_of(block)
        if spec is not None and spec.result_dirs:
            return spec.result_dirs(item, block, self.cfg)[0]
        return (item_output_dir(item, self.cfg, platform="graph")
                / "voice_branches" / f"voice_{block.id[-6:]}")

    def _voice_resume_barrier(self, item, block) -> VoiceResumeBarrier | None:
        """Load Voice outputs directly without evaluating upstream prompt/script nodes.

        If voice.mp3 (and voice.srt if enabled) already exists for all prompts
        recorded in checkpoint and node settings match, upstream nodes
        (Claude/GPT/Prompt) are pruned so they do not regenerate already-consumed
        scripts when resuming after a cancellation.
        """
        if not self._resume_on() or block.type != BlockType.VOICE:
            return None
        node_dir = self._voice_output_dir(item, block)
        checkpoint = NodeCheckpoint(node_dir, node_id=block.id, node_type="voice")
        data = checkpoint.read()
        if not data:
            return None
        stored = data.get("prompts")
        if not isinstance(stored, dict) or not stored:
            return None
        try:
            numbers = sorted(int(value) for value in stored)
        except (TypeError, ValueError):
            return None
        if not numbers or numbers != list(range(1, len(numbers) + 1)):
            return None

        voice_ref, srt_enabled = self._voice_params(block)
        signature = self._voice_signature(block, voice_ref, srt_enabled)
        if str(data.get("signature") or "") != signature:
            return None

        mp3_packets: list[StageOutput] = []
        srt_packets: list[StageOutput] = []
        for index in numbers:
            sub = node_dir / f"{index:06d}"
            mp3, srt = sub / "voice.mp3", sub / "voice.srt"
            if not is_usable(mp3):
                return None
            if srt_enabled and not is_usable(srt):
                return None
            mp3_packets.append(StageOutput(str(mp3), str(mp3)))
            srt_path = str(srt) if is_usable(srt) else ""
            srt_packets.append(StageOutput(srt_path, srt_path))

        return VoiceResumeBarrier(cached_ports=[mp3_packets, srt_packets])

    def _voice_resume(self, item, block, prompts: list[str], node_dir,
                      voice_ref: str, srt_enabled: bool) -> ResumePlan:
        """Câu nào đã có voice.mp3 (và voice.srt nếu bật) thì khỏi đọc lại."""
        node_dir = pathlib.Path(node_dir)
        checkpoint = NodeCheckpoint(node_dir, node_id=block.id, node_type="voice")
        hashes = [digest(value) for value in prompts]
        signature = self._voice_signature(block, voice_ref, srt_enabled)

        def produced(index: int) -> list[pathlib.Path]:
            sub = node_dir / f"{index:06d}"
            return [path for path in (sub / "voice.mp3", sub / "voice.srt")
                    if is_usable(path)]

        def locate(index: int):
            sub = node_dir / f"{index:06d}"
            mp3, srt = sub / "voice.mp3", sub / "voice.srt"
            if not is_usable(mp3):
                return None
            if srt_enabled and not is_usable(srt):
                return None            # thiếu phụ đề -> đọc lại cả câu
            return (str(mp3), str(srt) if is_usable(srt) else "")

        if self._resume_on():
            plan = checkpoint.plan(signature, hashes, locate)
        else:
            plan = full_run(
                len(prompts), reason="chạy lại từ đầu",
                stale=[index for index in range(1, len(prompts) + 1)
                       if produced(index)])

        for index in plan.stale:
            self._drop_files(produced(index))
        checkpoint.write(
            signature=signature,
            prompts={index: hashes[index - 1]
                     for index in range(1, len(prompts) + 1)})
        self._emit_resume(item, block, plan, "voice")
        return plan

    async def _run_voice_stage_packets(self, item, prompts: list[str],
                                       voice_block) -> list[list[StageOutput]]:
        """Run the OmniVoice CLI once for the whole batch and route the outputs:
        port 0 = mp3, port 1 = srt. TTS is sequential inside the CLI (one GPU),
        so a Voice node never contends with itself."""
        p = voice_block.params or {}
        vcfg = self.cfg.voice
        py, script = vcfg.python_exe(), vcfg.script_path()
        if not pathlib.Path(py).exists():
            raise RuntimeError(
                f"Không thấy Python của VOICE: {py}. Kiểm tra Cài đặt → Voice.")
        if not pathlib.Path(script).exists():
            raise RuntimeError(f"Không thấy voice_cli.py: {script}")

        mode = str(p.get("voice_mode") or "auto")
        voice_ref = str(p.get("voice_id") or "").strip() if mode == "fixed" else "auto"
        voice_ref = voice_ref or "auto"
        srt_enabled = bool(p.get("srt_enabled", vcfg.srt_enabled))

        node_dir = (item_output_dir(item, self.cfg, platform="graph")
                    / "voice_branches" / f"voice_{voice_block.id[-6:]}")
        node_dir.mkdir(parents=True, exist_ok=True)

        # Chạy tiếp: câu nào đã có mp3 (và srt nếu bật) thì không đọc lại.
        plan = self._voice_resume(item, voice_block, prompts, node_dir,
                                  voice_ref, srt_enabled)
        mp3_by_index: dict[int, str] = {}
        srt_by_index: dict[int, str] = {}
        for index, (mp3, srt) in plan.reuse.items():
            mp3_by_index[index] = mp3
            if srt:
                srt_by_index[index] = srt
        if plan.complete:
            log.info("Bỏ qua node Voice: đủ %d/%d mp3 trong thư mục lưu.",
                     len(prompts), len(prompts))
            self._emit(type="stage_done", item=item.id, platform="voice",
                       total=len(mp3_by_index), node=voice_block.id,
                       reused=len(mp3_by_index), skipped=True)
            return [
                [StageOutput(path, path) for _, path in sorted(mp3_by_index.items())],
                [StageOutput(path, path) for _, path in sorted(srt_by_index.items())],
            ]

        # Chế độ auto dùng thẳng node GPT chạy bằng profile đã đăng nhập. Kết
        # quả locale được nhét vào spec, nên voice_cli không gọi Gemini API.
        languages: dict[int, dict] = {}
        if voice_ref == "auto":
            language_rows = [
                {"row_id": index, "text": prompts[index - 1]}
                for index in plan.todo
            ]
            languages = await self._detect_voice_languages_gpt(
                item, voice_block, language_rows)

        items_spec = []
        for index in plan.todo:
            sub = node_dir / f"{index:06d}"
            sub.mkdir(parents=True, exist_ok=True)
            entry = {
                "id": f"{index:06d}", "text": prompts[index - 1], "voice": voice_ref,
                "out_mp3": str(sub / "voice.mp3"), "out_srt": str(sub / "voice.srt"),
            }
            if index in languages:
                entry["_lang"] = languages[index]
            items_spec.append(entry)
        spec = {
            "model": vcfg.model, "device": vcfg.device, "dtype": vcfg.dtype,
            "dry_run": bool(vcfg.dry_run),
            # Đường dẫn, KHÔNG phải khoá: spec này nằm trong thư mục kết quả,
            # mà thư mục kết quả thì bị đem đi copy/nén/gửi đi. voice_cli tự
            # đọc khoá Groq từ file được trỏ tới (mã hoá DPAPI). Locale cho
            # giọng auto đã được GPT phía trên gắn thẳng vào từng item.
            "settings_path": str(voice_store.settings_path(self.cfg)),
            "params": {
                "num_step": int(p.get("num_step", 32)),
                "guidance_scale": float(p.get("guidance_scale", 2.0)),
                "speed": float(p.get("speed", 1.0)),
                "output_gain": float(p.get("output_gain", 0.5)),
                "normalize_text": bool(p.get("normalize_text", False)),
            },
            "srt": {
                "enabled": srt_enabled, "groq_keys": "",
                "model_id": vcfg.srt_model,
                "words_per_cue": int(p.get("words_per_cue", vcfg.words_per_cue)),
                "max_workers": int(vcfg.srt_workers),
            },
            "items": items_spec,
        }
        spec_path = node_dir / "voice_spec.json"
        spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2),
                             encoding="utf-8")

        self._emit(type="stage_start", item=item.id, platform="voice",
                   total=len(prompts), todo=len(items_spec),
                   reused=len(mp3_by_index), node=voice_block.id)
        log.info("Voice stage: %d/%d input(s) cần đọc, giọng=%s, srt=%s",
                 len(items_spec), len(prompts), voice_ref, srt_enabled)
        result = await self._run_voice_cli(
            py, script, str(spec_path), vcfg.project_dir, item, len(items_spec),
            node_id=voice_block.id, reused=len(mp3_by_index))

        failures: list[str] = []
        for entry in result.get("items", []):
            if not entry.get("ok"):
                failures.append(f"#{entry.get('id')}: {entry.get('error')}")
                continue
            try:
                index = int(str(entry.get("id") or "0"))
            except ValueError:
                continue
            mp3 = entry.get("mp3")
            if mp3 and is_usable(mp3):
                mp3_by_index[index] = str(mp3)
            srt = entry.get("srt")
            if srt and is_usable(srt):
                srt_by_index[index] = str(srt)
        # Thứ tự đầu ra luôn là thứ tự câu, dù câu nào lấy từ lần chạy trước.
        mp3_packets = [StageOutput(path, path)
                       for _, path in sorted(mp3_by_index.items())]
        srt_packets = [StageOutput(path, path)
                       for _, path in sorted(srt_by_index.items())]
        self._emit(type="stage_done", item=item.id, platform="voice",
                   total=len(mp3_packets), node=voice_block.id,
                   reused=len(plan.reuse))
        if not mp3_packets:
            detail = result.get("fatal") or "; ".join(failures) or "không rõ nguyên nhân"
            raise RuntimeError(f"Voice không tạo được MP3 nào. {detail}")
        if failures:
            log.warning("Voice: %d/%d mục lỗi (%s)",
                        len(failures), len(items_spec), "; ".join(failures))
        return [mp3_packets, srt_packets]

    async def _detect_voice_languages_gpt(
            self, item, voice_block, rows: list[dict]) -> dict[int, dict]:
        """Dùng node GPT trình duyệt để nhận diện locale theo lô, không tốn API."""
        if not rows:
            return {}
        locales = [str(voice.get("locale") or "").strip()
                   for voice in voice_store.catalog(self.cfg)
                   if str(voice.get("locale") or "").strip()]
        chunks = voice_language.chunk_rows(rows)
        prompts = [voice_language.build_prompt(chunk, locales) for chunk in chunks]
        detector = Block(
            id=f"{voice_block.id}_language_gpt",
            type=BlockType.GPT,
            params={"outputs": ["voice_languages"], "result_timeout": 900},
        )
        self._emit(type="voice_language_start", item=item.id,
                   node=voice_block.id, platform="gpt", total=len(rows),
                   batches=len(chunks))
        log.info("Voice auto: dùng GPT nhận diện ngôn ngữ cho %d văn bản (%d lô)",
                 len(rows), len(chunks))
        ports = await self._run_text_stage_multi(item, detector, prompts)
        if not ports or len(ports[0]) != len(chunks):
            raise RuntimeError("GPT không trả đủ lô nhận diện ngôn ngữ cho node Voice.")
        detected: dict[int, dict] = {}
        for chunk, packet in zip(chunks, ports[0]):
            expected = {int(row["row_id"]) for row in chunk}
            for result in voice_language.parse_results(packet.value, expected):
                detected[int(result["row_id"])] = result
        self._emit(type="voice_language_done", item=item.id,
                   node=voice_block.id, platform="gpt", total=len(detected),
                   batches=len(chunks))
        return detected

    async def _run_voice_cli(self, py, script, spec_path, cwd, item, total,
                             node_id: str = "", reused: int = 0):
        """Spawn the CLI, stream @@PROGRESS to the UI, return the @@RESULT dict.

        ``node_id`` phải có để gắn tiến độ vào đúng ô Voice trên sơ đồ; thiếu
        nó thì node Voice luôn hiện "Chưa chạy" dù CLI đang đọc dở. ``reused``
        là số câu lấy lại từ lần trước,
        đếm luôn vào phần đã xong để thanh tiến độ nói đúng phần việc của mục.
        """
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"          # keep the CLI's stdout UTF-8
        proc = await asyncio.create_subprocess_exec(
            py, script, spec_path, cwd=cwd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env)
        result: dict = {}
        logtail: deque = deque(maxlen=40)
        # Số câu CLI đã đọc xong; ``@@PROGRESS`` chỉ báo tiến độ trong MỘT câu
        # nên phải tự cộng ở đây mới ra tiến độ của cả node Voice.
        done = [0]
        # generous: model load + N sequential syntheses + SRT
        timeout = max(self.cfg.execution.result_timeout, 300.0) * max(1, total) + 600.0

        async def pump() -> None:
            nonlocal result
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                if self._cancel.is_set():
                    proc.kill()
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line.startswith("@@PROGRESS "):
                    try:
                        self._emit(**self._voice_progress_event(
                            item, node_id, json.loads(line[11:]),
                            done, total, reused))
                    except Exception:  # noqa: BLE001
                        pass
                elif line.startswith("@@RESULT "):
                    try:
                        result = json.loads(line[9:])
                    except Exception:  # noqa: BLE001
                        pass
                elif line.strip():
                    logtail.append(line)

        try:
            await asyncio.wait_for(pump(), timeout=timeout)
            await asyncio.wait_for(proc.wait(), timeout=30)
        except asyncio.CancelledError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:  # noqa: BLE001
                pass
            raise
        except asyncio.TimeoutError as exc:
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(f"Voice CLI quá thời gian ({timeout:g}s).") from exc
        if not result and proc.returncode:
            raise RuntimeError("Voice CLI lỗi: " + " | ".join(list(logtail)[-6:]))
        return result

    @staticmethod
    def _voice_progress_event(item, node_id: str, payload: dict,
                              done: list[int], total: int, reused: int) -> dict:
        """Đổi một dòng @@PROGRESS của voice_cli thành sự kiện của node Voice.

        voice_cli đếm theo từng khúc âm thanh trong MỘT câu, còn màn hình cần
        biết cả node đã đọc được bao nhiêu câu — nên ``completed``/``total`` ở
        đây là số câu, phần trăm trong câu đi kèm ở ``detail_percent``.
        """
        stage = str(payload.get("stage") or "")
        if stage in {"tts_done", "srt_done"}:
            done[0] = min(total, done[0] + 1) if stage == "tts_done" else done[0]
        event = {
            "type": "voice_progress", "item": item.id,
            "stage": stage or "tts",
            "completed": min(total + reused, done[0] + reused),
            "total": total + reused,
        }
        if node_id:
            event["node"] = node_id
        chunk, chunk_total = payload.get("current"), payload.get("total")
        try:
            if chunk is not None and chunk_total:
                event["detail_percent"] = round(float(chunk) * 100 / float(chunk_total))
        except (TypeError, ValueError, ZeroDivisionError):
            pass
        for key in ("index", "voice_id", "message", "error", "cues", "seconds"):
            if payload.get(key) not in (None, ""):
                event[key] = payload[key]
        return event

    @staticmethod
    def _rename_text_values(name_pkts: list[StageOutput]) -> list[str]:
        """Turn the Rename node's Name input into one or more base names.

        Prompt/Split/GPT packets carry their text in ``value``. A genuine text
        file packet is also accepted so a .txt branch can feed the Name port.
        If several values/lines arrive, the Rename stage uses the first one as
        the single common basename for every connected media file.
        """
        values: list[str] = []
        for pkt in name_pkts:
            text = str(pkt.value or "")
            if pkt.file and str(pkt.value) == str(pkt.file):
                path = pathlib.Path(str(pkt.file))
                if path.suffix.lower() in {".txt", ".md", ".csv", ".jsonl"} and path.exists():
                    try:
                        text = path.read_text(encoding="utf-8-sig")
                    except UnicodeDecodeError:
                        text = path.read_text(encoding="utf-8", errors="replace")
            for line in text.splitlines() or [text]:
                line = line.strip()
                if line:
                    values.append(line)
        return values

    @staticmethod
    def _safe_media_basename(value: str, fallback: str = "media") -> str:
        """Windows-safe filename stem supplied by the Name input."""
        raw = str(value or "").strip().strip('"\'')
        # If the supplied name already ends in a known media extension, keep the
        # source file's real extension instead of producing name.mp4.jpg, etc.
        suffix = pathlib.Path(raw).suffix.lower()
        if suffix in MEDIA_EXTS:
            raw = raw[:-len(suffix)]
        cleaned = re.sub(r'[\\/:*?"<>|]+', "_", raw)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")
        # Windows reserves these basenames even when an extension is present.
        if cleaned.upper() in {"CON", "PRN", "AUX", "NUL",
                                *(f"COM{i}" for i in range(1, 10)),
                                *(f"LPT{i}" for i in range(1, 10))}:
            cleaned = "_" + cleaned
        return (cleaned[:150].rstrip(" ._") or fallback)

    async def _run_rename_stage_packets(self, item, rename_block,
                                        name_pkts: list[StageOutput],
                                        media_pkts: list[StageOutput]
                                        ) -> list[list[StageOutput]]:
        """Rename the selected image/video files *in place*.

        Port 0 = Name (Prompt/Read file/GPT/Split text, including .txt packets)
        Port 1 = Video/Ảnh (any upstream branch whose packet is a real image or
        video file, e.g. Flow or Edit). Output port 0 contains renamed images;
        output port 1 contains renamed videos. No folder is created and no file
        is copied/linked: the original media file itself is renamed inside its
        current directory.
        """
        names = self._rename_text_values(name_pkts)
        if not names:
            raise GeneratedInputError(
                "Đổi tên: chưa có tên. Nối Prompt/GPT/Chia dữ liệu vào cổng Tên.",
                target_ports=(0,))

        media: list[pathlib.Path] = []
        invalid: list[str] = []
        seen: set[str] = set()
        for pkt in media_pkts:
            candidate = str(pkt.file or "") if pkt.file else ""
            if not candidate and str(pkt.value or ""):
                # Be forgiving for a custom node that passes a path as value.
                maybe = pathlib.Path(str(pkt.value))
                if maybe.exists():
                    candidate = str(maybe)
            if not candidate:
                continue
            path = pathlib.Path(candidate)
            if not path.exists() or not path.is_file():
                invalid.append(str(path))
                continue
            if path.suffix.lower() not in MEDIA_EXTS:
                invalid.append(path.name)
                continue
            # The same upstream file can reach the node through more than one
            # edge. Rename it once only; after the first rename the old path no
            # longer exists.
            try:
                key = os.path.normcase(str(path.resolve()))
            except OSError:
                key = os.path.normcase(str(path.absolute()))
            if key not in seen:
                seen.add(key)
                media.append(path)

        if invalid:
            sample = ", ".join(invalid[:5])
            raise GeneratedInputError(
                "Đổi tên: cổng Video/Ảnh chỉ nhận file ảnh hoặc video thực. "
                f"Không hợp lệ: {sample}", target_ports=(1,))
        if not media:
            raise GeneratedInputError(
                "Đổi tên: chưa có ảnh/video. Nối nhánh Media của Flow, đầu ra Edit "
                "hoặc node khác có file ảnh/video vào cổng Video/Ảnh.",
                target_ports=(1,))

        # One Name input controls every selected media file. Files in different
        # folders, or files with different extensions, can all receive exactly
        # the same basename. When two selected files with the same extension
        # live in the same folder, Windows cannot store both under one identical
        # filename, so the later files receive _2, _3, ... instead of overwriting
        # another file.
        common_stem = self._safe_media_basename(names[0], "media")

        image_packets: list[StageOutput] = []
        video_packets: list[StageOutput] = []

        self._emit(type="stage_start", item=item.id, platform="rename",
                   total=len(media), node=rename_block.id)

        # Reserve filenames case-insensitively per directory so behaviour is
        # predictable on Windows even when tests run on another OS. Existing
        # unrelated files are never overwritten.
        reserved: dict[str, set[str]] = defaultdict(set)
        for src in media:
            parent_key = os.path.normcase(str(src.parent.resolve()))
            try:
                for child in src.parent.iterdir():
                    if child.is_file():
                        reserved[parent_key].add(child.name.casefold())
            except OSError:
                pass

        for index, src in enumerate(media, 1):
            parent = src.parent
            parent_key = os.path.normcase(str(parent.resolve()))
            used = reserved[parent_key]
            suffix = src.suffix  # preserve the source extension/casing

            preferred_name = f"{common_stem}{suffix}"
            # If this exact source already has the requested name, keep it in
            # place. Otherwise choose the first free filename without touching
            # unrelated files that may already exist in the folder.
            if src.name.casefold() == preferred_name.casefold():
                dst = src.with_name(preferred_name)
            else:
                candidate_name = preferred_name
                n = 2
                while candidate_name.casefold() in used:
                    candidate_name = f"{common_stem}_{n}{suffix}"
                    n += 1
                dst = src.with_name(candidate_name)

            # Release the old name from the reservation and reserve the new one.
            used.discard(src.name.casefold())
            used.add(dst.name.casefold())

            if src != dst:
                # os.rename performs a true in-place rename/move within the same
                # directory. We deliberately do NOT mkdir/copy/link anything.
                os.rename(src, dst)
                record_rename_alias(src, dst)
            self._verify_file(dst)

            packet = StageOutput(str(dst), str(dst))
            if dst.suffix.lower() in IMAGE_EXTS:
                image_packets.append(packet)
            else:
                video_packets.append(packet)
            self._emit(type="stage_task_done", item=item.id, platform="rename",
                       index=index, node=rename_block.id, file=str(dst))

        self._emit(type="stage_done", item=item.id, platform="rename",
                   total=len(media), node=rename_block.id)
        record_anchor_completion(
            item, self.cfg, rename_block,
            [packet.file for packet in (*image_packets, *video_packets)])
        log.info("Rename stage: renamed %d original file(s) in place", len(media))
        return [image_packets, video_packets]

    def _optional_schedule_path(self, packets: list[StageOutput], manual_value,
                                node_dir: pathlib.Path, filename: str,
                                label: str) -> pathlib.Path | None:
        """Materialize one optional graph text/file input as a UTF-8 TXT file."""
        texts = [str(packet.value) for packet in packets
                 if not self._is_file_packet(packet) and str(packet.value).strip()]
        files = [str(packet.file) for packet in packets
                 if self._is_file_packet(packet) and packet.file]
        if texts:
            if len(texts) > 1:
                log.warning("Edit nhận %d TXT %s; chỉ dùng cái đầu.", len(texts), label)
            path = node_dir / filename
            path.write_text(texts[0], encoding="utf-8")
            return path
        if files:
            if len(files) > 1:
                log.warning("Edit nhận %d file %s; chỉ dùng cái đầu.", len(files), label)
            path = pathlib.Path(files[0])
        elif str(manual_value or "").strip():
            path = pathlib.Path(str(manual_value).strip())
        else:
            return None
        if not path.is_file():
            raise RuntimeError(f"Edit: không tìm thấy TXT {label}: {path}")
        return path

    @staticmethod
    def _read_schedule(path: pathlib.Path, label: str) -> str:
        try:
            return path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise RuntimeError(
                f"Edit: không đọc được TXT {label} dạng UTF-8: {path} ({exc})") from exc

    @staticmethod
    def _library_folder(packets: list[StageOutput], fallback, label: str) -> str:
        """Resolve a connected library-folder node, falling back to config."""
        values = [str(packet.file or packet.value).strip() for packet in packets
                  if str(packet.file or packet.value or "").strip()]
        if values:
            if len(values) > 1:
                log.warning("Edit nhận %d folder %s; chỉ dùng cái đầu.",
                            len(values), label)
            raw = values[0]
        else:
            raw = str(fallback or "").strip()
        if not raw:
            return ""
        path = pathlib.Path(raw)
        if not path.is_dir():
            raise RuntimeError(f"Edit: folder {label} không tồn tại: {path}")
        return str(path.resolve())

    # Cạnh NGẮN của mỗi preset, không phải chiều rộng: edit_cli suy ra W×H từ
    # tỉ lệ của video đầu, nên video dọc ra 2160×3840 thay vì bị crop mất hai bên.
    EDIT_SHORT_SIDES = {"4K (2160p)": 2160, "2K (1440p)": 1440, "1080p": 1080}

    @classmethod
    def _edit_render_settings(cls, p: dict, ecfg) -> dict:
        """Đổi tham số node Edit thành khối ``settings`` mà edit_cli chờ nhận.

        Mặc định là 4K kể cả khi clip Veo chỉ 720p: phóng to bằng bicubic trong
        EDIT.py (không phải AI, không thêm chi tiết thật), đổi lại YouTube xếp
        bản upload vào bậc 4K nên cấp bitrate cao hơn và mã hoá VP9/AV1.
        """
        resolution = str(p.get("resolution") or "").strip()
        if not resolution:
            # Bảng tham số chỉ ghi params khi người dùng mở node rồi bấm OK, nên
            # node để nguyên mặc định vẫn lưu params rỗng — "thiếu resolution"
            # KHÔNG đủ để kết luận là mẫu cũ. Chỉ mẫu cũ mới có sẵn auto_format
            # trong params: giữ đúng hành vi cũ cho chúng, còn lại chạy theo
            # mặc định của schema (4K) đúng như node đang hiển thị.
            if "auto_format" in p:
                resolution = "Theo video gốc" if p["auto_format"] else "Tuỳ chỉnh"
            else:
                resolution = EDIT_DEFAULT_RESOLUTION
        transition_enabled = bool(p.get(
            "transition_enabled", getattr(ecfg, "transition_enabled", True)))
        requested_fade_seconds = float(
            p.get("fade_seconds", ecfg.fade_seconds))
        settings = {
            "auto_format": resolution == "Theo video gốc",
            "zoom_percent": float(p.get("zoom_percent", ecfg.zoom_percent)),
            # edit_cli/EDIT.py đã coi 0 giây là hard cut một frame (expr=B),
            # không tạo frame đen và không cross-dissolve. Giữ công tắc ở bridge
            # giúp cả renderer chính lẫn checkpoint chunks nhận đúng một giá trị.
            "transition_enabled": transition_enabled,
            "fade_seconds": (max(0.0, requested_fade_seconds)
                             if transition_enabled else 0.0),
            "encoder_mode": str(p.get("encoder_mode", ecfg.encoder_mode)),
            "quality": int(p.get("quality", ecfg.quality)),
            "audio_mode": str(p.get("audio_mode", ecfg.audio_mode)),
            # Ảnh tĩnh: zoom/pan nhẹ để cảnh ảnh không đứng chết giữa các clip.
            # Node đặt riêng thì thắng cài đặt chung, như mọi tham số Edit khác.
            "image_motion": bool(p.get(
                "image_motion", getattr(ecfg, "image_motion", True))),
            "image_motion_amount": float(p.get(
                "image_motion_amount",
                getattr(ecfg, "image_motion_amount", 0.12))),
        }
        if not settings["auto_format"]:
            # FPS vẫn theo video đầu trừ khi người dùng gõ số: ép 30 lên clip Veo
            # 24fps là resample thừa, chỉ làm chuyển động giật nhẹ.
            settings["fps"] = str(p.get("fps") or "auto")
            if resolution in cls.EDIT_SHORT_SIDES:
                settings["target_short_side"] = cls.EDIT_SHORT_SIDES[resolution]
            else:
                settings["width"] = int(p.get("width", 1920))
                settings["height"] = int(p.get("height", 1080))
        return settings

    @staticmethod
    def _edit_ffmpeg_path(ecfg) -> str:
        found = shutil.which("ffmpeg")
        if found:
            return found
        project = pathlib.Path(ecfg.project_dir)
        candidates = [
            project / "ffmpeg.exe",
            project / "ffmpeg" / "bin" / "ffmpeg.exe",
            project.parent / "ffmpeg" / "bin" / "ffmpeg.exe",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        raise RuntimeError(
            "Edit: cần FFmpeg để ghép nhạc/SFX nhưng không tìm thấy trong PATH "
            "hoặc thư mục Edit.")

    async def _run_audio_mix_command(self, command: list[str], duration_ms: int,
                                     item, node_id: str, *,
                                     stage: str = "audio_mix",
                                     label: str = "EDIT (nhạc/SFX)",
                                     what: str = "ghép nhạc/SFX") -> None:
        """Chạy một lượt FFmpeg hậu kỳ và đẩy tiến độ lên giao diện.

        Dùng chung cho cả trộn nhạc/SFX lẫn dán lớp đè: hai việc khác nhau
        nhưng cùng một khuôn — đọc ``-progress``, nhịp tim khi lâu, giết tiến
        trình khi người dùng bấm huỷ.
        """
        proc = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stderr_tail: deque[str] = deque(maxlen=60)
        state = {"detail": f"{what} 0%"}
        heartbeat = self._start_heartbeat(label, state)

        async def pump_progress() -> None:
            assert proc.stdout is not None
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                if self._cancel.is_set():
                    proc.kill()
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if "=" not in line:
                    continue
                key, value = line.split("=", 1)
                if key not in {"out_time_us", "out_time_ms"}:
                    continue
                try:
                    elapsed_us = max(0, int(value))
                except ValueError:
                    continue
                percent = min(99, int(elapsed_us * 100 / max(1, duration_ms * 1000)))
                state["detail"] = f"{what} {percent}%"
                self._emit(type="edit_progress", item=item.id, node=node_id,
                           stage=stage, percent=percent)

        async def pump_errors() -> None:
            assert proc.stderr is not None
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    stderr_tail.append(line)

        timeout = max(self.cfg.execution.result_timeout, 600.0) + 1800.0
        try:
            await asyncio.wait_for(
                asyncio.gather(pump_progress(), pump_errors()), timeout=timeout)
            await asyncio.wait_for(proc.wait(), timeout=30)
        except asyncio.CancelledError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:  # noqa: BLE001
                pass
            raise
        except asyncio.TimeoutError as exc:
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(
                f"Edit: {what} quá thời gian ({timeout:g}s). "
                f"Tiến độ cuối: {state.get('detail')}") from exc
        finally:
            await self._stop_heartbeat(heartbeat)
        if proc.returncode:
            raise RuntimeError(
                f"Edit: FFmpeg {what} lỗi: "
                + " | ".join(list(stderr_tail)[-12:]))
        self._emit(type="edit_progress", item=item.id, node=node_id,
                   stage=stage, percent=100)

    async def _run_edit_stage_packets(self, item, edit_block,
                                      timeline_pkts: list[StageOutput],
                                      video_pkts: list[StageOutput],
                                      audio_pkts: list[StageOutput],
                                      music_pkts: list[StageOutput],
                                      sfx_pkts: list[StageOutput],
                                      music_folder_pkts: list[StageOutput],
                                      sfx_folder_pkts: list[StageOutput],
                                      ) -> list[StageOutput]:
        """Render ONE video (1 timeline + numbered videos + 1 audio) by shelling
        out to edit_cli.py, which runs EDIT.py's algorithm. Inputs arrive on
        seven ports: 0=timeline (text/file), 1=video/ảnh (media files),
        2=audio (mp3 from Voice), 3=BGM allocation TXT, 4=SFX allocation TXT.
        5=BGM library folder, 6=SFX library folder. Missing wired inputs fall
        back to node params/global settings; BGM/SFX are optional.
        """
        ecfg = self.cfg.edit
        py, script = ecfg.python_exe(), ecfg.script_path()
        if not pathlib.Path(script).exists():
            raise RuntimeError(
                f"Không thấy edit_cli.py: {script}. Kiểm tra Cài đặt → Edit.")
        p = edit_block.params or {}
        node_dir = (item_output_dir(item, self.cfg, platform="graph")
                    / "edit_branches" / f"edit_{edit_block.id[-6:]}")
        node_dir.mkdir(parents=True, exist_ok=True)

        # Optional allocation branches. Parse and resolve IDs before starting
        # the expensive base render so a bad TXT/library fails fast.
        music_schedule = self._optional_schedule_path(
            music_pkts, p.get("music_schedule_path"), node_dir,
            "music_schedule.txt", "phân bổ nhạc nền")
        sfx_schedule = self._optional_schedule_path(
            sfx_pkts, p.get("sfx_schedule_path"), node_dir,
            "sfx_schedule.txt", "phân bổ SFX")
        try:
            music_cues = (parse_schedule(
                self._read_schedule(music_schedule, "phân bổ nhạc nền"), "music")
                if music_schedule else [])
        except AudioMixError as exc:
            raise GeneratedInputError(
                f"Edit: TXT nhạc nền không hợp lệ: {exc}",
                target_ports=(3,)) from exc
        try:
            sfx_cues = (parse_schedule(
                self._read_schedule(sfx_schedule, "phân bổ SFX"), "sfx")
                if sfx_schedule else [])
        except AudioMixError as exc:
            raise GeneratedInputError(
                f"Edit: TXT SFX không hợp lệ: {exc}",
                target_ports=(4,)) from exc

        # Lớp đè đọc ở đây chứ không phải sau khi render: cấu hình sai thì
        # phải biết ngay, đừng để hỏng sau hai mươi phút mã hoá.
        try:
            overlay_spec = overlay_mod.OverlaySpec.from_params(p)
        except overlay_mod.OverlayError as exc:
            raise RuntimeError(f"Edit: {exc}") from exc

        # A missing library is configuration, not bad generated text, so keep
        # those errors ordinary and do not waste an AI retry on them.
        music_library = self._library_folder(
            music_folder_pkts,
            p.get("music_library") or ecfg.music_library,
            "kho nhạc nền")
        sfx_library = self._library_folder(
            sfx_folder_pkts,
            p.get("sfx_library") or ecfg.sfx_library,
            "kho SFX")
        try:
            resolved_music = (resolve_library(music_cues, music_library, "music")
                              if music_cues else [])
        except AudioMixError as exc:
            raise GeneratedInputError(
                f"Edit: TXT nhạc nền không hợp lệ: {exc}",
                target_ports=(3,)) from exc
        try:
            resolved_sfx = (resolve_library(sfx_cues, sfx_library, "sfx")
                            if sfx_cues else [])
        except AudioMixError as exc:
            raise GeneratedInputError(
                f"Edit: TXT SFX không hợp lệ: {exc}",
                target_ports=(4,)) from exc

        # -- timeline: a wired text packet (GPT/Prompt) -> timeline.txt, or a
        #    wired .txt file, or a manual path. 1-video mode: use the first.
        timeline_texts = [pkt.value for pkt in timeline_pkts
                          if not self._is_file_packet(pkt) and str(pkt.value).strip()]
        timeline_files = [pkt.file for pkt in timeline_pkts
                          if self._is_file_packet(pkt) and pkt.file]
        timeline_path: pathlib.Path | None = None
        if timeline_texts:
            if len(timeline_texts) > 1:
                log.warning("Edit nhận %d timeline; chế độ 1 video chỉ dùng cái đầu.",
                            len(timeline_texts))
            timeline_path = node_dir / "timeline.txt"
            timeline_path.write_text(timeline_texts[0], encoding="utf-8")
        elif timeline_files:
            timeline_path = pathlib.Path(timeline_files[0])
        elif str(p.get("timeline_path") or "").strip():
            timeline_path = pathlib.Path(str(p["timeline_path"]))
        if not timeline_path or not pathlib.Path(timeline_path).exists():
            raise GeneratedInputError(
                "Edit: chưa có timeline. Nối một nguồn văn bản/tệp .txt vào cổng "
                "Timeline, hoặc nhập đường dẫn trong tham số.",
                target_ports=(0,))

        # -- videos: stage wired file packets as 1.ext, 2.ext… in arrival order
        #    (kept in arrival order); or use a folder param.
        video_srcs = [pkt.file for pkt in video_pkts
                      if self._is_file_packet(pkt) and pkt.file]
        if video_srcs:
            video_folder = node_dir / "videos"
            if video_folder.exists():
                shutil.rmtree(video_folder, ignore_errors=True)
            video_folder.mkdir(parents=True, exist_ok=True)
            for index, src in enumerate(video_srcs, 1):
                src_path = pathlib.Path(src)
                dst = video_folder / f"{index}{src_path.suffix.lower()}"
                try:            # hardlink is instant + space-free on same volume
                    os.link(src_path, dst)
                except OSError:
                    shutil.copy2(src_path, dst)
        elif str(p.get("video_folder") or "").strip():
            video_folder = pathlib.Path(str(p["video_folder"]))
        else:
            raise GeneratedInputError(
                "Edit: chưa có video/ảnh. Nối nguồn tệp vào cổng Video/Ảnh, "
                "hoặc nhập folder trong tham số.", target_ports=(1,))

        # -- audio: first wired mp3 (Voice) or a manual path.
        audio_srcs = [pkt.file for pkt in audio_pkts
                      if self._is_file_packet(pkt) and pkt.file]
        audio_path: pathlib.Path | None = None
        if audio_srcs:
            audio_path = pathlib.Path(audio_srcs[0])
        elif str(p.get("audio_path") or "").strip():
            audio_path = pathlib.Path(str(p["audio_path"]))
        if not audio_path or not audio_path.exists():
            raise GeneratedInputError(
                "Edit: chưa có audio. Nối Voice vào cổng Audio, hoặc nhập đường "
                "dẫn mp3 trong tham số.", target_ports=(2,))

        output_path = node_dir / "output.mp4"
        base_render = node_dir / "render_base.mp4"
        settings = self._edit_render_settings(p, ecfg)
        music_volume = float(p.get("music_volume", ecfg.music_volume))
        sfx_volume = float(p.get("sfx_volume", ecfg.sfx_volume))
        # Có lượt hậu kỳ (nhạc/SFX/lớp đè) thì edit_cli render THẲNG vào bản
        # gốc và không ai ghi đè lên nó nữa: mọi lượt sau đều ghi ra file tạm
        # rồi ``os.replace`` sang ``output.mp4``. Nhờ vậy bản gốc luôn sạch, và
        # lần chỉnh logo kế tiếp chỉ tốn một lượt dán.
        post_passes = bool(resolved_music or resolved_sfx or overlay_spec)
        keep_base = post_passes and bool(getattr(ecfg, "keep_render_base", True))
        if not keep_base:
            # Tắt tính năng (hoặc node render trơn) thì đừng để lại một bản
            # video cỡ gigabyte nằm chết trong thư mục node.
            base_render.unlink(missing_ok=True)
        render_target = base_render if keep_base else output_path
        spec = {
            "timeline_path": str(timeline_path),
            "video_folder": str(video_folder),
            "audio_path": str(audio_path),
            "output_path": str(render_target),
            "settings": settings,
            "dry_run": bool(ecfg.dry_run),
            "audio_mix": {
                "music_schedule": str(music_schedule) if music_schedule else None,
                "sfx_schedule": str(sfx_schedule) if sfx_schedule else None,
                "music_library": music_library if music_cues else None,
                "sfx_library": sfx_library if sfx_cues else None,
                "music_volume": music_volume,
                "sfx_volume": sfx_volume,
                "music": [cue_dict(cue) for cue in resolved_music],
                "sfx": [cue_dict(cue) for cue in resolved_sfx],
            },
        }
        if overlay_spec is not None:
            spec["overlay"] = overlay_spec.as_dict()
        spec_path = node_dir / "edit_spec.json"
        spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2),
                             encoding="utf-8")

        # Chạy tiếp: render lại một video mất hàng chục phút, nên nếu bản render
        # cũ khớp từng byte đầu vào (timeline, video, audio, nhạc, SFX) thì giữ.
        checkpoint = NodeCheckpoint(node_dir, node_id=edit_block.id, node_type="edit")
        inputs_stamp = {
            "timeline": file_stamp(timeline_path),
            "audio": file_stamp(audio_path),
            "videos": sorted(
                file_stamp(path)
                for path in sorted(pathlib.Path(video_folder).glob("*"))
                if path.is_file()),
        }
        # Chữ ký luôn tính như thể đích đến là ``output.mp4``, kể cả khi edit_cli
        # được bảo ghi thẳng vào bản render gốc. Nơi ghi file KHÔNG phải là đầu
        # vào của bản dựng, và nếu để nó vào chữ ký thì ngày bật tính năng giữ
        # bản gốc là ngày mọi checkpoint đã có của người dùng hết hạn sạch.
        signature_payload = {"spec": {**spec, "output_path": str(output_path)},
                             **inputs_stamp}
        if overlay_spec is not None:
            # Thêm khoá này CHỈ khi có lớp đè: node không chèn gì vẫn cho ra
            # đúng chữ ký như trước, nên bản render cũ không bị coi là hết hạn.
            signature_payload["overlay"] = file_stamp(overlay_spec.path)
        signature = digest(signature_payload)
        # Chữ ký của riêng bản render gốc: đúng phần edit_cli đọc, KHÔNG gồm
        # nhạc nền/SFX/lớp đè. Nhờ nó, chỉnh vị trí logo rồi chạy lại chỉ tốn
        # một lượt dán (tính bằng phút) thay vì dựng lại cả video từ đầu.
        base_signature = digest({
            "spec": {key: value for key, value in spec.items()
                     if key not in {"audio_mix", "overlay", "output_path"}},
            **inputs_stamp,
        })
        self._recover_legacy_single_rename(output_path, checkpoint)
        resumed_output = resolve_renamed_path(output_path)
        if (self._resume_on() and is_usable(resumed_output)
                and checkpoint.node_done(signature)):
            log.info("Bỏ qua node Ghép video: %s đã render xong với đúng đầu vào này.",
                     resumed_output.name)
            self._emit(type="stage_done", item=item.id, platform="edit",
                       total=1, node=edit_block.id, reused=1, skipped=True)
            record_anchor_completion(
                item, self.cfg, edit_block, [resumed_output])
            return [StageOutput(str(resumed_output), str(resumed_output))]

        self._emit(type="stage_start", item=item.id, platform="edit",
                   total=1, node=edit_block.id)
        reuse_base = (
            keep_base and self._resume_on() and is_usable(base_render)
            and checkpoint.read().get("base_signature") == base_signature)
        duration_ms = 0
        if reuse_base:
            log.info(
                "Edit: giữ nguyên bản render gốc %s (đầu vào không đổi) -> "
                "chỉ chạy lại phần nhạc/SFX/lớp đè.", base_render.name)
            self._emit(type="edit_progress", item=item.id, node=edit_block.id,
                       stage="reuse_base", percent=100)
            out = str(base_render)
        else:
            log.info("Edit stage: timeline=%s, %d video/ảnh, audio=%s -> %s",
                     pathlib.Path(timeline_path).name, len(video_srcs),
                     pathlib.Path(audio_path).name, render_target.name)
            result = await self._run_edit_cli(py, script, str(spec_path),
                                              ecfg.project_dir, item)
            if not result.get("ok"):
                raise RuntimeError(
                    f"Edit lỗi: {result.get('error') or 'không rõ nguyên nhân'}")
            out = result.get("output") or str(render_target)
            self._verify_file(pathlib.Path(out))
            duration_ms = int(result.get("duration_ms") or 0)
        if post_passes and duration_ms <= 0:
            # Bỏ qua edit_cli thì không ai nói cho biết video dài bao nhiêu.
            # Kế hoạch trộn nhạc BẮT BUỘC phải có con số đó; lượt dán logo thì
            # chỉ dùng nó cho thanh tiến độ, thiếu cũng chạy được.
            try:
                duration_ms = await asyncio.to_thread(
                    overlay_mod.probe_duration_ms,
                    overlay_mod.ffprobe_beside(self._edit_ffmpeg_path(ecfg)), out)
            except (overlay_mod.OverlayError, RuntimeError) as exc:
                if resolved_music or resolved_sfx:
                    raise RuntimeError(f"Edit: {exc}") from exc
                log.warning("Edit: không đo được thời lượng bản render (%s); "
                            "vẫn dán logo, chỉ thiếu thanh tiến độ.", exc)
                duration_ms = 0
        if resolved_music or resolved_sfx:
            base_output = pathlib.Path(out)
            mixed_output = output_path.with_name(
                f".{output_path.stem}.audio_mix.part{output_path.suffix}")
            mixed_output.unlink(missing_ok=True)
            graph_path = node_dir / "audio_mix_graph.txt"
            try:
                command, graph, effective_cues = build_mix_command(
                    self._edit_ffmpeg_path(ecfg), base_output, mixed_output,
                    graph_path, resolved_music, resolved_sfx, duration_ms,
                    music_volume, sfx_volume,
                    on_skip=lambda message: log.warning("Edit audio mix: %s", message),
                )
            except AudioMixError as exc:
                raise RuntimeError(f"Edit: không tạo được kế hoạch nhạc/SFX: {exc}") from exc
            if not effective_cues:
                # Không cue nào rơi vào trong video: giữ nguyên bản render thay
                # vì mã hoá lại cho một bản trộn rỗng. Lớp đè — nếu có — vẫn
                # được dán bình thường ở bước dưới.
                log.warning(
                    "Edit: không có cue nhạc/SFX nào nằm trong video -> giữ nguyên bản render.")
            else:
                graph_path.write_text(graph, encoding="utf-8", newline="\n")
                spec["audio_mix"]["effective_cues"] = [
                    cue_dict(cue) for cue in effective_cues]
                spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
                log.info("Edit audio mix: %d nhạc nền, %d SFX -> %s",
                         len(resolved_music), len(resolved_sfx), base_output.name)
                try:
                    await self._run_audio_mix_command(
                        command, duration_ms, item, edit_block.id)
                    self._verify_file(mixed_output)
                    os.replace(mixed_output, output_path)
                    out = str(output_path)
                finally:
                    mixed_output.unlink(missing_ok=True)
                self._verify_file(output_path)
        if overlay_spec is not None:
            out = str(await self._apply_overlay(
                overlay_spec, pathlib.Path(out), output_path, node_dir,
                ecfg=ecfg, settings=settings, duration_ms=duration_ms,
                item=item, node_id=edit_block.id))
        if pathlib.Path(out) != output_path:
            # Không có lượt hậu kỳ nào chạy: bản render gốc chính là kết quả.
            self._link_or_copy(pathlib.Path(out), output_path)
            out = str(output_path)
        # Chỉ đóng dấu hoàn tất sau khi cả trộn nhạc lẫn lớp đè đã xong, để lần
        # chạy sau không nhận nhầm một bản còn thiếu nhạc/logo là đã đủ.
        checkpoint.write(signature=signature, done=True,
                         extra={"base_signature": base_signature}
                         if keep_base else None)
        self._emit(type="stage_done", item=item.id, platform="edit",
                   total=1, node=edit_block.id)
        record_anchor_completion(item, self.cfg, edit_block, [out])
        return [StageOutput(str(out), str(out))]

    @staticmethod
    def _link_or_copy(source: pathlib.Path, target: pathlib.Path) -> None:
        """Nhân bản một file trên cùng ổ đĩa: hardlink trước, chép là đường lùi.

        Hardlink không tốn byte nào và không tốn thời gian. Về sau ``os.replace``
        chỉ thay MỤC LỤC thư mục, nên bản gốc vẫn nguyên vẹn ở tên của nó.
        """
        if source == target:
            return
        target.unlink(missing_ok=True)
        try:
            os.link(source, target)
        except OSError:
            shutil.copy2(source, target)

    async def _apply_overlay(self, spec, source: pathlib.Path,
                             output_path: pathlib.Path, node_dir: pathlib.Path,
                             *, ecfg, settings: dict, duration_ms: int,
                             item, node_id: str) -> pathlib.Path:
        """Dán logo/video lên bản render bằng một lượt FFmpeg duy nhất.

        Lớp đè cháy vào hình nên luồng video buộc phải mã hoá lại; bù lại luồng
        tiếng được copy nguyên, phần xoá phông chỉ chạy trên lớp đè, và logo ảnh
        đã được nướng sẵn đúng cỡ nên lượt này không còn bộ lọc nào ngoài phép
        dán.
        """
        ffmpeg = self._edit_ffmpeg_path(ecfg)
        try:
            width, height = await asyncio.to_thread(
                overlay_mod.probe_video_size,
                overlay_mod.ffprobe_beside(ffmpeg), source)
            target_width = max(2, round(width * spec.width_percent / 100.0))
            overlay_input = spec.path
            baked = False
            if spec.is_image:
                baked_path = node_dir / "overlay_baked.png"
                await self._run_quick_ffmpeg(
                    overlay_mod.bake_image_command(
                        ffmpeg, spec, target_width=target_width,
                        baked_path=baked_path),
                    what="nướng logo")
                overlay_input = baked_path
                baked = True
            graph_path = node_dir / "overlay_graph.txt"
            graph_path.write_text(
                overlay_mod.build_overlay_graph(
                    spec, width=width, height=height,
                    target_width=target_width, baked=baked),
                encoding="utf-8", newline="\n")
            encoder = overlay_mod.pick_encoder(
                ffmpeg, str(settings.get("encoder_mode") or "auto"))
            command = overlay_mod.build_overlay_command(
                ffmpeg, source, overlay_input, output_path.with_name(
                    f".{output_path.stem}.overlay.part{output_path.suffix}"),
                graph_path=graph_path, spec=spec, duration_ms=duration_ms,
                encoder=encoder, quality=int(settings.get("quality") or 20))
        except overlay_mod.OverlayError as exc:
            raise RuntimeError(f"Edit: {exc}") from exc

        part = pathlib.Path(command[-1])
        part.unlink(missing_ok=True)
        log.info("Edit: dán %s (%s, rộng %d px) bằng %s -> %s",
                 spec.path.name, spec.position, target_width, encoder,
                 output_path.name)
        try:
            await self._run_audio_mix_command(
                command, duration_ms, item, node_id,
                stage="overlay", label="EDIT (chèn logo)",
                what="dán logo/video")
            self._verify_file(part)
            os.replace(part, output_path)
        finally:
            part.unlink(missing_ok=True)
        self._verify_file(output_path)
        return output_path

    async def _run_quick_ffmpeg(self, command: list[str], *, what: str) -> None:
        """Lượt FFmpeg tí hon (nướng logo): chạy xong trong tích tắc."""
        proc = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE)
        try:
            _out, err = await asyncio.wait_for(proc.communicate(), timeout=120)
        except asyncio.TimeoutError as exc:
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(f"Edit: {what} quá thời gian.") from exc
        if proc.returncode:
            detail = (err or b"").decode("utf-8", "replace").strip()[-400:]
            raise RuntimeError(f"Edit: {what} lỗi: {detail or 'không rõ'}")

    async def _run_edit_cli(self, py, script, spec_path, cwd, item):
        """Spawn edit_cli.py, stream @@PROGRESS to the UI, return @@RESULT."""
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = await asyncio.create_subprocess_exec(
            py, script, spec_path, cwd=cwd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env)
        result: dict = {}
        logtail: deque = deque(maxlen=40)
        # ffmpeg render can be long; be generous.
        timeout = max(self.cfg.execution.result_timeout, 600.0) + 1800.0
        started = time.monotonic()
        state = {"detail": "đang khởi động edit_cli"}
        heartbeat = self._start_heartbeat("EDIT", state)

        async def pump() -> None:
            nonlocal result
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                if self._cancel.is_set():
                    proc.kill()
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line.startswith("@@PROGRESS "):
                    try:
                        payload = json.loads(line[11:])
                    except Exception:  # noqa: BLE001
                        continue
                    state["detail"] = self._edit_progress_text(payload)
                    stage = str(payload.get("stage") or "")
                    if stage == "plan":
                        log.info("EDIT kế hoạch: %s", state["detail"])
                    elif stage in {"retry_nvenc", "fallback_x264",
                                   "retry_checkpoint", "fallback_checkpoint"}:
                        log.warning("EDIT: %s", state["detail"])
                    self._emit(type="edit_progress", item=item.id, **payload)
                elif line.startswith("@@RESULT "):
                    try:
                        result = json.loads(line[9:])
                    except Exception:  # noqa: BLE001
                        pass
                elif line.strip():
                    logtail.append(line)
                    # Keep the newest line so the heartbeat can show what
                    # ffmpeg/edit_cli is actually doing right now.
                    state["detail"] = line.strip()[:160]

        try:
            await asyncio.wait_for(pump(), timeout=timeout)
            await asyncio.wait_for(proc.wait(), timeout=30)
        except asyncio.CancelledError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:  # noqa: BLE001
                pass
            raise
        except asyncio.TimeoutError as exc:
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(
                f"Edit CLI quá thời gian ({timeout:g}s). Bước cuối cùng: "
                f"{state.get('detail') or 'không có'}") from exc
        finally:
            await self._stop_heartbeat(heartbeat)
        if not result and proc.returncode:
            raise RuntimeError("Edit CLI lỗi: " + " | ".join(list(logtail)[-6:]))
        log.info("EDIT render xong sau %s", self._elapsed_text(started))
        return result

    @staticmethod
    def _edit_progress_text(payload: dict) -> str:
        """One-line summary of an @@PROGRESS payload for the log/status bar."""
        stage = str(payload.get("stage") or payload.get("step") or "render")
        if stage == "plan":
            encoder = str(payload.get("encoder") or "?").upper()
            width, height = payload.get("width"), payload.get("height")
            fps = payload.get("fps")
            size = f"{width}×{height}" if width and height else "?"
            return f"kế hoạch {size} · {fps or '?'} FPS · encoder {encoder}"
        if stage == "retry_nvenc":
            percent = payload.get("failed_percent", "?")
            reason = re.sub(r"\s+", " ", str(payload.get("msg") or "")).strip()
            suffix = f" · {reason[:180]}" if reason else ""
            return f"NVENC lỗi ở {percent}% → thử lại NVENC một lần{suffix}"
        if stage == "fallback_x264":
            percent = payload.get("failed_percent", "?")
            reason = re.sub(r"\s+", " ", str(payload.get("msg") or "")).strip()
            suffix = f" · {reason[:180]}" if reason else ""
            return f"NVENC thử lại vẫn lỗi ở {percent}% → CPU veryfast{suffix}"
        if stage == "checkpoint_plan":
            return (f"chia {payload.get('scenes', '?')} cảnh thành "
                    f"{payload.get('chunks', '?')} checkpoint")
        if stage == "checkpoint":
            done, total = payload.get("done", 0), payload.get("total", "?")
            action = "đã dùng lại" if payload.get("reused") else "đã lưu"
            return f"checkpoint {done}/{total} · {action} · render {payload.get('percent', 0)}%"
        if stage == "retry_checkpoint":
            chunk, total = payload.get("chunk", "?"), payload.get("chunks", "?")
            reason = re.sub(r"\s+", " ", str(payload.get("msg") or "")).strip()
            suffix = f" · {reason[:180]}" if reason else ""
            return (f"checkpoint {chunk}/{total} lỗi → chỉ thử lại đoạn này"
                    f"{suffix}")
        if stage == "fallback_checkpoint":
            chunk, total = payload.get("chunk", "?"), payload.get("chunks", "?")
            reason = re.sub(r"\s+", " ", str(payload.get("msg") or "")).strip()
            suffix = f" · {reason[:180]}" if reason else ""
            return (f"checkpoint {chunk}/{total} NVENC vẫn lỗi → "
                    f"CPU veryfast riêng đoạn này{suffix}")
        if stage == "assemble":
            step = "nối video" if payload.get("step") == "concat" else "ghép audio"
            return f"{step} · {payload.get('percent', '?')}%"
        percent = payload.get("percent", payload.get("pct"))
        if percent is None:
            done, total = payload.get("done"), payload.get("total")
            if done is not None and total:
                return f"{stage} {done}/{total}"
            return stage
        try:
            return f"{stage} {int(float(percent))}%"
        except (TypeError, ValueError):
            return f"{stage} {percent}"

    @staticmethod
    def _file_source_packet(block) -> StageOutput:
        """Build a genuine file packet without reading file contents.

        ``read_file`` is retained only as the persisted block id so existing
        workflows still load. Runtime semantics are now strictly "Truyền tệp".
        """
        raw_path = str(block.params.get("path") or "").strip()
        if not raw_path:
            raise RuntimeError("Node Truyền tệp chưa chọn tệp.")
        path = pathlib.Path(raw_path).expanduser()
        if not path.is_file():
            raise RuntimeError(f"Node Truyền tệp: tệp không tồn tại: {path}")
        resolved = str(path.resolve())
        return StageOutput(resolved, resolved)

    @staticmethod
    def _packet_values(packets: list[StageOutput]) -> list[str]:
        return [packet.value for packet in packets
                if packet.value and str(packet.value).strip()]

    @staticmethod
    def _is_file_packet(packet: StageOutput) -> bool:
        """True when a packet stands for a real FILE (its value IS the path).

        Truyền tệp, Voice and downloaded media/files attach to GPT. Text packets
        from Prompt/Split or text-backed GPT outputs remain prompt text.
        """
        return bool(packet.file) and str(packet.value) == str(packet.file)

    # -- youtube ------------------------------------------------------------
    @staticmethod
    def _media_paths(packets: list[StageOutput], exts: set[str]) -> list[str]:
        """Đường dẫn file thật có đuôi mong muốn, giữ nguyên thứ tự, bỏ trùng."""
        found: list[str] = []
        for packet in packets:
            candidate = str(packet.file or packet.value or "")
            if not candidate:
                continue
            path = pathlib.Path(candidate)
            if path.suffix.lower() in exts and path.is_file():
                resolved = str(path)
                if resolved not in found:
                    found.append(resolved)
        return found

    def _packet_texts(self, packets: list[StageOutput]) -> list[str]:
        """Một chuỗi cho MỖI gói: đọc .txt nếu là file, còn lại lấy nguyên value.

        Giữ riêng từng gói (không gộp sẵn) để còn ghép được mô tả thứ i với
        video thứ i khi một node GPT sinh ra nhiều kết quả.
        """
        parts: list[str] = []
        for packet in packets:
            path_text = str(packet.file or "")
            if path_text and pathlib.Path(path_text).suffix.lower() in {
                    ".txt", ".md", ".csv"} and pathlib.Path(path_text).is_file():
                text = pathlib.Path(path_text).read_text(encoding="utf-8-sig")
            elif not self._is_file_packet(packet):
                text = str(packet.value or "")
            else:
                continue
            if text.strip():
                parts.append(text.strip())
        return parts

    @staticmethod
    def _per_video(values: list[str], count: int, fallback: str) -> list[str]:
        """Ghép văn bản với video: đủ cặp thì mỗi video một cái, không thì dùng chung.

        Một node GPT đặt N nhánh sẽ đưa sang N mô tả cho N video — mỗi video phải
        nhận đúng mô tả của nó, chứ gộp cả N vào từng video thì vô nghĩa.
        """
        if len(values) == count and count > 0:
            return values
        joined = "\n".join(values).strip() or fallback
        return [joined] * count

    @staticmethod
    def _publish_times(window: tuple[float, float], count: int) -> list[float]:
        """Giờ đăng cho từng video.

        Nhập một KHOẢNG ('18h-20h') thì mỗi video bốc một mốc ngẫu nhiên riêng
        trong khoảng đó — rải tự nhiên, không phải chuỗi cách đều tăm tắp.
        Nhập một mốc thì giữ nếp cũ: giãn mỗi video 10 phút để hai lượt đăng
        không giẫm chân nhau trên cùng một profile.
        """
        begin, end = window
        if count <= 0:
            return []
        if end <= begin:
            return [begin + index * 600 for index in range(count)]
        return sorted(pick_in_window(window) for _ in range(count))

    def _reject_wrong_video_kind(self, videos: list[str], kind: str) -> None:
        """Chặn ngay lúc xếp lịch khi file không hợp với loại video đã chọn.

        YouTube tự xếp video DỌC dài không quá 3 phút vào Shorts, không có nút
        nào ép khác đi. Nên "đăng Short" thực chất là "đưa cho YouTube đúng loại
        file" — và sai loại thì phải biết ở đây, lúc còn sửa được, chứ không
        phải sau khi video đã lên kênh nhầm chỗ.
        """
        if shorts.normalize_kind(kind) == shorts.KIND_AUTO:
            return
        ffprobe = overlay_mod.ffprobe_beside(self._edit_ffmpeg_path(self.cfg.edit))
        bad = [reason for reason in
               (shorts.kind_mismatch(video, kind, ffprobe) for video in videos)
               if reason]
        if not bad:
            return
        wanted = "Short" if shorts.normalize_kind(kind) == shorts.KIND_SHORT \
            else "video thường"
        raise RuntimeError(
            f"Đăng YouTube: node đang để 'Loại video = {wanted}' nhưng "
            + "; ".join(bad[:3])
            + (f" (và {len(bad) - 3} file nữa)" if len(bad) > 3 else "")
            + ". Sửa lại file, hoặc đổi tham số Loại video của node.")

    def _queue_youtube_uploads(self, item, block, video_pkts, thumb_pkts,
                               desc_pkts, tag_pkts) -> list[StageOutput]:
        """Xếp lịch đăng rồi TRẢ VỀ NGAY — không đứng chờ tới giờ đăng.

        Đây là điểm mấu chốt khiến node này tách bạch: mục workflow hoàn tất
        ngay khi Edit/Đổi tên xong, mục kế tiếp chạy tiếp, còn lượt đăng nằm
        trong hàng đợi và do vòng nền chạy khi tới giờ.
        """
        params = block.params or {}
        videos = self._media_paths(video_pkts, VIDEO_EXTS)
        if not videos:
            raise GeneratedInputError(
                "Đăng YouTube: cổng Video chưa nhận được file video thật. "
                "Nối đầu ra của Ghép video (Edit) hoặc Đổi tên vào cổng Video.",
                target_ports=(0,))
        thumbs = self._media_paths(thumb_pkts, IMAGE_EXTS)
        thumbs = [t for t in thumbs
                  if pathlib.Path(t).suffix.lower() in {".jpg", ".jpeg", ".png"}]
        descriptions = self._per_video(self._packet_texts(desc_pkts), len(videos),
                                       str(params.get("description") or ""))
        tag_texts = self._per_video(self._packet_texts(tag_pkts), len(videos),
                                    str(params.get("tags") or ""))

        # Kênh nào là do profile quyết định. Đoán bừa nghĩa là có ngày đăng nhầm
        # kênh, nên thà báo lỗi ngay lúc chạy workflow còn hơn tới giờ mới biết.
        profile = str(params.get("profile") or "").strip()
        if not profile:
            raise RuntimeError(
                "Đăng YouTube: chưa chọn Profile GPM. Hãy điền tên profile đã "
                "đăng nhập đúng kênh cần đăng vào tham số của node.")

        # Loại video: đo NGAY BÂY GIỜ, lúc chưa gửi gì lên YouTube. Để tới lúc
        # đăng mới biết file ngang thì video đã nằm trên máy chủ của họ rồi.
        kind = shorts.normalize_kind(params.get("video_kind"))
        self._reject_wrong_video_kind(videos, kind)

        ai_choice = str(params.get("ai_use") or "no").strip().lower()
        ai_altered = {"yes": True, "có": True, "no": False, "không": False}.get(ai_choice)
        # Node cũ có thể để trống ô này (khi nó còn nghĩa "đăng ngay"). Đổi
        # sang kho hằng ngày thì cho chúng khung mặc định an toàn thay vì làm
        # cả workflow lỗi; node mới luôn hiện sẵn giá trị này trên UI.
        daily_publish_at = str(params.get("publish_at") or "").strip() or "18h-20h"
        # Đây là giờ LẶP MỖI NGÀY, không phải ngày hẹn cho từng file. Cả lô
        # cùng nằm trong một kho: khi tới lượt này, hàng đợi mới bốc ngẫu nhiên
        # một video chưa đăng của đúng node/kênh đó.
        next_pool_run = parse_daily_publish_at(daily_publish_at)
        ffprobe = overlay_mod.ffprobe_beside(self._edit_ffmpeg_path(self.cfg.edit))
        kinds = [youtube_plan.measured_kind(video, kind, ffprobe) for video in videos]
        job_params = {
            "profile": profile,
            "pool_mode": True,
            "daily_publish_at": daily_publish_at,
            "visibility": str(params.get("visibility") or "public"),
            "video_kind": kind,
            "short_hashtag": bool(params.get("short_hashtag", True)),
            "playlist_first": bool(params.get("playlist_first", True)),
            "end_screen": bool(params.get("end_screen", True)),
            "vpn_off": bool(params.get("vpn_off", True)),
            "ai_altered": ai_altered,
            "checks_timeout": float(params.get("checks_timeout") or 3600),
            "upload_timeout": float(params.get("upload_timeout") or 1800),
            "human_like": bool(params.get("human_like", True)),
            "step_delay_min": float(params.get("step_delay_min") or 0.8),
            "step_delay_max": float(params.get("step_delay_max") or 2.5),
        }

        # Chạy tiếp: xếp lịch đăng là việc CÓ tác dụng phụ ra ngoài. Chạy lại
        # cùng một node với cùng đầu vào phải không được tạo lượt đăng trùng.
        node_dir = (item_output_dir(item, self.cfg, platform="graph")
                    / "youtube_branches" / f"youtube_{block.id[-6:]}")
        checkpoint = NodeCheckpoint(node_dir, node_id=block.id, node_type="youtube")
        signature = digest({
            "type": "youtube",
            "videos": [file_stamp(path) for path in videos],
            "thumbs": [file_stamp(path) for path in thumbs],
            "descriptions": descriptions,
            "tags": tag_texts,
            "publish_at": str(params.get("publish_at") or ""),
            "queue_mode": "daily_random_pool",
            "job": job_params,
        })
        cached = checkpoint.node_done(signature) if self._resume_on() else None
        if cached:
            lines = [str(line) for line in (cached.get("outputs") or [])]
            log.info("Bỏ qua node Đăng YouTube: %d lượt đăng đã xếp lịch từ lần chạy trước.",
                     len(lines))
            self._emit(type="stage_done", item=item.id, platform="youtube",
                       node=block.id, total=len(lines), reused=len(lines),
                       skipped=True)
            return [StageOutput(line) for line in lines]

        packets: list[StageOutput] = []
        for index, video in enumerate(videos):
            when = next_pool_run
            job_id = self.db.add_youtube_job({
                "item_id": item.id, "item_name": item.name, "node_id": block.id,
                "video_path": video,
                "thumb_path": thumbs[index] if index < len(thumbs) else (
                    thumbs[0] if thumbs else ""),
                "description": descriptions[index],
                "tags": ", ".join(
                    part.strip() for part in re.split(r"[,\n]", tag_texts[index])
                    if part.strip()),
                "params_json": json.dumps(
                    {**job_params, "kind_measured": kinds[index]},
                    ensure_ascii=False),
                "run_at": when,
            })
            label = "short" if kinds[index] == shorts.KIND_SHORT else "video dài"
            line = (f"{pathlib.Path(video).name} ({label}) -> vào kho của node; "
                    f"bốc ngẫu nhiên lúc {describe_when(when)} ({job_id})")
            packets.append(StageOutput(line))
            log.info("Đã xếp lịch đăng YouTube: %s", line)
            self._emit(type="youtube_scheduled", item=item.id, node=block.id,
                       job=job_id, video=video, run_at=when)
        checkpoint.write(signature=signature, done=True,
                         outputs=[packet.value for packet in packets])
        return packets

    async def _run_graph_node(
            self, item, block, incoming_edges,
            dependency_results: dict[str, list[list[StageOutput]]],
            *, repair_instruction: str = "",
            resume_flow: FlowResumeBarrier | None = None,
            ) -> list[list[StageOutput]]:
        """Execute one ready graph node using immutable predecessor results.

        Trần luồng được giữ QUANH ĐÂY chứ không quanh cả lượt sửa đầu ra: khi
        một node bị từ chối đầu vào và phải nhờ node AI phía trên chạy lại, suất
        của nó đã được nhả trước đó — nếu không, hai node cùng khoá tự khoá lẫn
        nhau và cả sơ đồ đứng im.
        """
        if self._cancel.is_set():
            raise asyncio.CancelledError

        key, limit = node_limit(block.type, self.cfg)

        def announce_wait() -> None:
            log.info("Node %s (%s) chờ suất: đã đủ %d node '%s' chạy song song",
                     block.type.value, block.id[-6:], limit, key)
            self._emit(type="graph_node_waiting", item=item.id, node=block.id,
                       platform=block.type.value, limit_key=key, limit=limit)

        async with self.node_gate.hold(key, limit, on_wait=announce_wait):
            if self._cancel.is_set():
                raise asyncio.CancelledError
            return await self._run_graph_node_body(
                item, block, incoming_edges, dependency_results,
                repair_instruction=repair_instruction, resume_flow=resume_flow)

    async def _run_graph_node_body(
            self, item, block, incoming_edges,
            dependency_results: dict[str, list[list[StageOutput]]],
            *, repair_instruction: str = "",
            resume_flow: FlowResumeBarrier | None = None,
            ) -> list[list[StageOutput]]:
        """Chạy đúng một node — phần việc thật, sau khi đã có suất luồng."""
        self._emit(type="graph_node_start", item=item.id, node=block.id,
                   platform=block.type.value)

        def edge_packets(edge) -> list[StageOutput]:
            source_ports = dependency_results.get(edge.source)
            if source_ports is None or edge.source_port >= len(source_ports):
                raise RuntimeError(
                    f"Cổng File {edge.source_port + 1} của node nguồn không có dữ liệu.")
            return source_ports[edge.source_port]

        inputs: list[StageOutput] = []
        for edge in incoming_edges:
            inputs.extend(edge_packets(edge))

        # Mỗi loại node tự khai hàm ``run`` trong file của nó ở ``app/nodes/``.
        # Trước đây chỗ này là một chuỗi ``elif block.type == ...`` dài, thêm
        # node là phải chen thêm một nhánh; giờ chỉ tra registry.
        spec = nodes.spec_of(block)
        if spec is None or spec.run is None:
            # Loại node không có file khai báo (file lưu cũ, node đã gỡ bỏ):
            # truyền thẳng dữ liệu qua để cả sơ đồ không chết vì một node lạ.
            ports = [inputs]
        else:
            ports = await spec.run(NodeRunContext(
                executor=self,
                item=item,
                block=block,
                inputs=inputs,
                incoming_edges=list(incoming_edges),
                edge_packets=edge_packets,
                repair_instruction=repair_instruction,
                resume_flow=resume_flow,
            ))

        detail_results = [
            {
                "index": packet_index,
                "port": port_index,
                "value": packet.value,
                "file": packet.file,
            }
            for port_index, port in enumerate(ports, 1)
            for packet_index, packet in enumerate(port, 1)
        ]
        self._record_material_completion(item, block, ports)
        self._emit(type="graph_node_done", item=item.id, node=block.id,
                   platform=block.type.value,
                   outputs=sum(len(port) for port in ports),
                   results=detail_results)
        return ports

    def _record_material_completion(self, item, block, ports) -> None:
        """Ghi dấu hoàn tất nếu node vừa xong là ĐÍCH VẬT LIỆU của sơ đồ.

        Ghép video và Đổi tên tự ghi dấu trong phần chạy của chúng. Sơ đồ không
        có hai node đó (chỉ Flow, hoặc GPT ghi ra .txt) thì đích là node bền
        cuối nhánh — không ghi dấu ở đây thì "Chạy tất cả" chạy lại mục đó mãi
        mãi dù kết quả đã đủ. ``record_anchor_completion`` tự bỏ qua node không
        phải đích, nên chỗ này gọi cho mọi node cũng an toàn.
        """
        try:
            files = [packet.file for port in ports for packet in port if packet.file]
            if files:
                record_anchor_completion(item, self.cfg, block, files)
        except Exception:  # noqa: BLE001 - ghi dấu hỏng không được làm chết lượt chạy
            log.debug("Không ghi được dấu hoàn tất cho node %s", block.id, exc_info=True)

    @staticmethod
    def _generated_repair_route(error: GeneratedInputError, incoming_edges,
                                blocks: dict[str, object], incoming_by_node
                                ) -> tuple[list[object], set[str]]:
        """AI producers and safe transforms feeding the rejected input ports."""
        wanted = set(error.target_ports)
        found: list[object] = []
        seen: set[str] = set()
        replay_nodes: set[str] = set()

        def visit(source_id: str) -> None:
            source = blocks.get(source_id)
            if source is None:
                return
            if source.type in BRANCHABLE_TYPES:
                if source.id not in seen:
                    seen.add(source.id)
                    found.append(source)
                return
            if source.type not in REPLAYABLE_REPAIR_TYPES:
                return
            if source.id in replay_nodes:
                return
            replay_nodes.add(source.id)
            for upstream in incoming_by_node.get(source.id, []):
                visit(upstream.source)

        for edge in incoming_edges:
            if wanted and edge.target_port not in wanted:
                continue
            visit(edge.source)
        return found, replay_nodes

    def _generated_input_repair_instruction(
            self, source, target, error: GeneratedInputError, edges,
            previous: list[list[StageOutput]] | None) -> str:
        """Build validator feedback appended to the original AI prompt."""
        target_labels = INPUT_PORT_LABELS.get(target.type, ())
        source_labels = self._branch_labels(source)
        routes: list[str] = []
        rejected: list[str] = []
        wanted = set(error.target_ports)
        for edge in edges:
            if edge.source != source.id or (wanted and edge.target_port not in wanted):
                continue
            source_label = (source_labels[edge.source_port]
                            if edge.source_port < len(source_labels)
                            else f"File {edge.source_port + 1}")
            target_label = (target_labels[edge.target_port]
                            if edge.target_port < len(target_labels)
                            else f"cổng {edge.target_port + 1}")
            routes.append(f"{source_label or f'File {edge.source_port + 1}'} → {target_label}")
            if previous and edge.source_port < len(previous):
                for packet in previous[edge.source_port][:1]:
                    value = str(packet.value or "").strip()
                    if value:
                        rejected.append(value[:1800])

        # With Chia/Lọc/Gộp/Chờ between the AI and consumer there is no direct
        # source edge here. Include a compact sample from every AI branch so the
        # model still knows exactly what the validator rejected downstream.
        if not rejected and previous:
            for port in previous:
                for packet in port[:1]:
                    value = str(packet.value or "").strip()
                    if value:
                        rejected.append(value[:1200])

        route_text = ", ".join(dict.fromkeys(routes)) or "đầu ra đang nối"
        old_text = ""
        if rejected:
            old_text = (
                "\n\nĐầu ra trước đã bị từ chối (chỉ để đối chiếu, không lặp lại "
                "nguyên lỗi):\n---\n" + "\n---\n".join(rejected) + "\n---"
            )
        expected = len(source_labels)
        return (
            "[YÊU CẦU SỬA ĐẦU RA TỰ ĐỘNG]\n"
            f"Node {target.type.value.upper()} từ chối {route_text}.\n"
            f"Lỗi kiểm tra chính xác: {error}\n"
            "Hãy làm lại kết quả của yêu cầu gốc và sửa đúng lỗi trên. "
            f"Vẫn phải trả đúng {expected} đầu ra theo đúng thứ tự các File của node. "
            "Không giải thích, không xin lỗi, không bọc thêm lời dẫn; chỉ tạo các "
            "đầu ra hoàn chỉnh để node kế tiếp đọc được."
            + old_text
        )

    async def _run_graph_node_with_repairs(
            self, item, block, incoming_edges, dependency_results,
            *, blocks, ordered_blocks, incoming_by_node, latest_results,
            repair_locks):
        """Run a consumer and regenerate a rejected direct AI input if needed."""
        max_repairs = max(1, int(item.retry_policy.max_attempts) - 1)
        repairs = 0
        repaired_names: list[str] = []

        while True:
            # A sibling may have repaired a shared AI producer since this node
            # was first scheduled. Always consume the newest completed value.
            current = {
                source_id: latest_results.get(source_id, value)
                for source_id, value in dict(dependency_results).items()
            }
            try:
                result = await self._run_graph_node(
                    item, block, incoming_edges, current)
                latest_results[block.id] = result
                return result
            except GeneratedInputError as exc:
                sources, replay_nodes = self._generated_repair_route(
                    exc, incoming_edges, blocks, incoming_by_node)
                # No AI (directly or through a side-effect-free transform)
                # produced the rejected port: preserve the original error.
                if not sources:
                    raise
                if repairs >= max_repairs:
                    names = ", ".join(dict.fromkeys(repaired_names))
                    raise RuntimeError(
                        f"{exc} Đã tự chạy lại {names or 'node AI nguồn'} "
                        f"{repairs} lần nhưng đầu ra vẫn không hợp lệ.") from exc

                repairs += 1
                for source in sources:
                    lock = repair_locks.setdefault(source.id, asyncio.Lock())
                    async with lock:
                        previous = latest_results.get(source.id)
                        instruction = self._generated_input_repair_instruction(
                            source, block, exc, incoming_edges, previous)
                        source_edges = incoming_by_node.get(source.id, [])
                        source_dependencies: dict[str, list[list[StageOutput]]] = {}
                        for edge in source_edges:
                            if edge.source not in latest_results:
                                raise RuntimeError(
                                    f"Không thể chạy lại {source.type.value.upper()}: "
                                    f"chưa có dữ liệu từ node {edge.source}.")
                            source_dependencies[edge.source] = latest_results[edge.source]

                        repaired_names.append(source.type.value.upper())
                        log.warning(
                            "Node %s từ chối đầu ra (%s) -> tự chạy lại %s lần %d/%d",
                            block.type.value, exc, source.type.value,
                            repairs, max_repairs)
                        self._emit(
                            type="graph_input_retry", item=item.id,
                            node=block.id, source=source.id,
                            platform=source.type.value, attempt=repairs,
                            max_attempts=max_repairs, error=str(exc))
                        regenerated = await self._run_graph_node(
                            item, source, source_edges, source_dependencies,
                            repair_instruction=instruction)
                        latest_results[source.id] = regenerated

                        # Re-evaluate Chia/Lọc/Gộp/Chờ nodes on the affected
                        # cone so the consumer sees the repaired AI value, not
                        # the transform result cached before regeneration.
                        for replay_block in ordered_blocks:
                            if replay_block.id not in replay_nodes:
                                continue
                            replay_edges = incoming_by_node.get(replay_block.id, [])
                            replay_dependencies: dict[
                                str, list[list[StageOutput]]] = {}
                            for edge in replay_edges:
                                if edge.source not in latest_results:
                                    raise RuntimeError(
                                        f"Không thể phát lại {replay_block.type.value}: "
                                        f"chưa có dữ liệu từ node {edge.source}.")
                                replay_dependencies[edge.source] = latest_results[edge.source]
                            latest_results[replay_block.id] = await self._run_graph_node(
                                item, replay_block, replay_edges, replay_dependencies)

    async def _run_graph(self, item) -> ItemStatus:
        """Run every node immediately after all of its dependencies are ready."""
        try:
            ordered, incoming, outgoing = self._graph_plan(item)
        except Exception as exc:  # noqa: BLE001
            return self._fail(item, str(exc), step="Kiểm tra sơ đồ")

        # A complete Flow result is a durable graph value. During ordinary
        # resume, stop dependency traversal there: upstream prompt/GPT nodes
        # that exist only to feed this already-finished Flow must not run just
        # because their temporary TXT was removed. A separate branch that still
        # needs the same GPT keeps it in ``required`` and runs normally.
        all_ordered = list(ordered)
        resume_barriers: dict[str, Any] = {}
        if self._resume_on():
            for candidate in all_ordered:
                cached = self._flow_resume_barrier(item, candidate)
                if cached is not None:
                    resume_barriers[candidate.id] = cached
                cached_voice = self._voice_resume_barrier(item, candidate)
                if cached_voice is not None:
                    resume_barriers[candidate.id] = cached_voice

        original_sinks = [block for block in all_ordered
                          if not outgoing.get(block.id)]
        required: set[str] = set()

        def require(node_id: str) -> None:
            if node_id in required:
                return
            required.add(node_id)
            if node_id in resume_barriers:
                return
            for edge in incoming.get(node_id, []):
                require(edge.source)

        for sink in original_sinks:
            require(sink.id)
        ordered = [block for block in all_ordered if block.id in required]
        pruned = [block for block in all_ordered if block.id not in required]

        self.db.delete_tasks(item.id)
        item.last_error = None
        item.last_step = None
        self.db.set_item_status(
            item.id, ItemStatus.RUNNING, started_at=now(), clear_failure=True)
        roots = sum(1 for block in ordered
                    if block.id in resume_barriers or not incoming.get(block.id))
        self._emit(type="item_start", item=item.id, total=len(ordered),
                   workers=max(1, roots))
        for block in pruned:
            self._emit(
                type="graph_node_skipped", item=item.id, node=block.id,
                platform=block.type.value, reason="downstream_complete",
                message="Node phía sau đã có đủ kết quả")
        blocks = {block.id: block for block in all_ordered}
        predecessors = {
            block.id: ([] if block.id in resume_barriers else
                       [edge.source for edge in incoming.get(block.id, [])
                        if edge.source in required])
            for block in ordered
        }
        latest_results: dict[str, list[list[StageOutput]]] = {}
        repair_locks: dict[str, asyncio.Lock] = {}
        self._begin_graph_profiles()

        # item_done is what makes the UI launch the NEXT "Chạy tất cả" item, so
        # it must not be emitted from inside the try: at that point this run
        # still holds every GPM profile lock. Collect the event and emit it in
        # the finally, after _end_graph_profiles() has released them, otherwise
        # item #2 hits "profile đang được workflow khác sử dụng" and fails in
        # milliseconds (and so does every item after it).
        done_event: dict | None = None
        try:
            async def execute(node_id, dependencies):
                block = blocks[node_id]
                barrier = resume_barriers.get(node_id)
                if barrier is not None and barrier.complete:
                    cached = barrier.cached_ports or []
                    self._emit(type="graph_node_start", item=item.id, node=block.id,
                               platform=block.type.value)
                    total = sum(len(port) for port in cached)
                    self._emit(type="node_resume", item=item.id, node=block.id,
                               platform=block.type.value, reused=total,
                               todo=0, total=total, barrier=True)
                    detail_results = [
                        {"index": packet_index, "port": port_index,
                         "value": packet.value, "file": packet.file}
                        for port_index, port in enumerate(cached, 1)
                        for packet_index, packet in enumerate(port, 1)
                    ]
                    self._record_material_completion(item, block, cached)
                    self._emit(
                        type="graph_node_done", item=item.id, node=block.id,
                        platform=block.type.value, outputs=total,
                        results=detail_results, skipped=True,
                        reason="resume_barrier")
                    latest_results[block.id] = cached
                    return cached
                if barrier is not None:
                    try:
                        # Checkpoint còn thiếu media nhưng đã giữ raw prompt và
                        # snapshot ảnh nhân vật: chạy riêng Flow từ dữ liệu đó,
                        # không đánh thức lại nhánh GPT đã bị cắt ở ``require``.
                        return await self._run_graph_node(
                            item, block, [], {}, resume_flow=barrier)
                    except asyncio.CancelledError:
                        raise
                    except GraphNodeError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        raise GraphNodeError(block, exc) from exc
                try:
                    return await self._run_graph_node_with_repairs(
                        item, block, incoming.get(node_id, []),
                        dict(dependencies), blocks=blocks,
                        ordered_blocks=ordered,
                        incoming_by_node=incoming,
                        latest_results=latest_results,
                        repair_locks=repair_locks)
                except asyncio.CancelledError:
                    raise
                except GraphNodeError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    raise GraphNodeError(block, exc) from exc

            results = await run_ready_graph(
                [block.id for block in ordered], predecessors, execute,
                cancel_event=self._cancel)

            sinks = [block for block in ordered if not outgoing.get(block.id)]
            if not sinks:
                raise RuntimeError("Sơ đồ không có node kết quả cuối.")
            final_dir = item_output_dir(item, self.cfg, platform="graph") / "final"
            final_dir.mkdir(parents=True, exist_ok=True)
            tasks: list[Task] = []
            task_index = 0
            for sink_no, block in enumerate(sinks, 1):
                node_ports = results.get(block.id, [])
                for port_index, label in enumerate(self._node_ports(block)):
                    packets = (node_ports[port_index]
                               if port_index < len(node_ports) else [])
                    for packet in packets:
                        task_index += 1
                        output_file = packet.file
                        if output_file:
                            self._verify_file(pathlib.Path(output_file))
                        else:
                            purpose = self._safe_part(
                                label, f"{block.type.value}_{sink_no}")
                            path = final_dir / (
                                f"{task_index:06d}_file_{port_index + 1:02d}_"
                                f"{purpose}.txt")
                            path.write_text(packet.value or "", encoding="utf-8")
                            self._verify_file(path)
                            output_file = str(path)
                        tasks.append(Task(
                            item_id=item.id, index=task_index,
                            prompt=(packet.value if not packet.file else ""),
                            platform=block.type.value, output_file=output_file,
                            status=TaskStatus.SUCCESS, attempts=1,
                            started_at=now(), completed_at=now()))

            if not tasks:
                raise RuntimeError(
                    "Các node cuối không tạo ra dữ liệu. Kiểm tra lại cổng nối và prompt.")
            self.db.add_tasks(tasks)
            counts = self.db.count_by_status(item.id)
            status = ItemStatus.COMPLETED
            self.db.set_item_status(
                item.id, status, ended_at=now(), clear_failure=True)
            root = item_output_dir(item, self.cfg, platform="graph")
            self.db.export_manifest(item.id, root / "manifest.csv")
            self.db.export_manifest(item.id, root / "manifest.json", fmt="json")
            done_event = dict(type="item_done", item=item.id, status=status.value,
                              counts=counts)
            log.info("Parallel graph item '%s' -> %s %s",
                     item.name, status.value, counts)
            return status
        except asyncio.CancelledError:
            self.db.set_item_status(item.id, ItemStatus.CANCELLED, ended_at=now())
            done_event = dict(type="item_done", item=item.id,
                              status=ItemStatus.CANCELLED.value, counts={})
            return ItemStatus.CANCELLED
        except GraphNodeError as exc:
            done_event = self._fail_event(
                item, exc.reason, step=exc.step, node=exc.node_id)
            return ItemStatus.FAILED
        except Exception as exc:  # noqa: BLE001
            done_event = self._fail_event(item, str(exc), step="Sơ đồ")
            return ItemStatus.FAILED
        finally:
            try:
                await self._end_graph_profiles()
            except Exception as exc:  # noqa: BLE001
                log.warning("Dọn profile sau graph lỗi: %s", exc)
            # Every profile lock is free now -> the next queued item can start.
            if done_event is not None:
                self._emit(**done_event)

    # -- run ---------------------------------------------------------------
    async def run(self, item, *, fresh: bool = False) -> ItemStatus:
        """Chạy một mục. ``fresh=True`` là 'chạy lại từ đầu': bỏ mọi checkpoint
        và xoá kết quả cũ của từng node trước khi node đó chạy."""
        self._engine_loop = asyncio.get_running_loop()
        self._fresh_run = bool(fresh)
        if self._should_run_graph(item):
            return await self._run_graph(item)
        for w in validate_pipeline(item):
            log.warning("pipeline: %s", w)
        platforms = [(index, block) for index, block in enumerate(item.blocks)
                     if block.enabled and block.type in BRANCHABLE_TYPES]
        if not platforms:
            return self._fail(
                item, "Mục chưa có khối GPT / Gemini / Claude để chạy.",
                step="Kiểm tra pipeline")
        terminal_index, terminal_block = platforms[-1]
        platform = terminal_block.type.value
        try:
            prompts = await self._prepare_inputs(item, terminal_index)
        except Exception as exc:  # noqa: BLE001
            return self._fail(
                item, str(exc), step=f"Chuẩn bị trước {platform.upper()}")
        if not prompts:
            return self._fail(
                item, "Chưa có prompt đầu vào — hãy nhập ở khối Prompt.",
                step="Prompt")
        if platform not in TEXT_PLATFORMS:
            return self._fail(
                item, "Mục chưa có khối GPT / Gemini / Claude để chạy.",
                step="Kiểm tra pipeline")

        pool = self._resolve_pool(platform)
        if not pool:
            return self._fail(
                item,
                f"Không có profile khả dụng cho {platform}. Hãy gán đúng vai "
                "trò trong Quản lý Profile.",
                step=platform.upper())

        # tasks: resume existing, else create fresh (§18)
        existing = self.db.list_tasks(item.id)
        if existing and not self._tasks_match(existing, prompts, platform):
            self.db.delete_tasks(item.id)
            existing = []
        if existing:
            for t in existing:
                if t.status in ACTIVE_TASK_STATUSES:  # crashed mid-run -> requeue
                    t.status = TaskStatus.PENDING
                    self.db.update_task(t)
            pending = self.db.list_tasks(item.id, statuses=[TaskStatus.PENDING, TaskStatus.RETRY])
        else:
            pending = [Task(item_id=item.id, index=i + 1, prompt=p, platform=platform)
                       for i, p in enumerate(prompts)]
            self.db.add_tasks(pending)

        total = len(self.db.list_tasks(item.id))
        item.last_error = None
        item.last_step = None
        self.db.set_item_status(
            item.id, ItemStatus.RUNNING, started_at=now(), clear_failure=True)
        self._emit(type="item_start", item=item.id, total=total, workers=len(pool))
        log.info("Run '%s': %d prompt(s), %d worker(s) [%s]",
                 item.name, len(pending), len(pool), platform)

        queue: asyncio.Queue = asyncio.Queue()
        for t in pending:
            queue.put_nowait(t)

        attachments = (self._resolve_attachments(terminal_block)
                       if platform in ATTACHMENT_PLATFORMS else [])
        workers = [asyncio.create_task(
                       self._worker(item, platform, p, queue, attachments))
                   for p in pool]
        await asyncio.gather(*workers, return_exceptions=True)

        counts = self.db.count_by_status(item.id)
        status = (ItemStatus.CANCELLED if self._cancel.is_set()
                  else compute_item_status(counts, total))
        failed_tasks = self.db.list_tasks(item.id, statuses=[TaskStatus.FAILED])
        failure_step = ""
        failure_reason = ""
        if failed_tasks:
            first = failed_tasks[0]
            failure_step = f"{str(first.platform or platform).upper()} · tác vụ #{first.index}"
            failure_reason = str(first.error or "Không tạo được đầu ra sau các lần thử.")
            if len(failed_tasks) > 1:
                failure_reason += f" (+{len(failed_tasks) - 1} tác vụ khác thất bại)"
            item.last_error = failure_reason
            item.last_step = failure_step
        else:
            item.last_error = None
            item.last_step = None
        self.db.set_item_status(
            item.id, status, ended_at=now(),
            failure_reason=failure_reason if failed_tasks else None,
            failure_step=failure_step if failed_tasks else None,
            clear_failure=not failed_tasks)

        out_dir = self._output_dir(item, platform)
        try:
            self.db.export_manifest(item.id, out_dir / "manifest.csv")
            self.db.export_manifest(item.id, out_dir / "manifest.json", fmt="json")
        except Exception as exc:  # noqa: BLE001
            log.warning("manifest export failed: %s", exc)
        self._emit(type="item_done", item=item.id, status=status.value, counts=counts,
                   error=failure_reason, step=failure_step)
        log.info("Item '%s' -> %s %s", item.name, status.value, counts)
        return status

    async def _worker(self, item, platform, profile, queue: asyncio.Queue,
                      attachments: list[str] | None = None) -> None:
        try:
            start = await self._gpm_start(profile.id)
            browser = await self._connect_profile_browser(
                cdp_url_from_start(start), profile.id)
            _ctx, page = await main_page(browser)
        except Exception as exc:  # noqa: BLE001
            log.error("worker %s could not open profile: %s", profile.name, exc)
            self.pm.release(profile.id, error=str(exc))
            return

        driver = make_driver(platform, page, self.store)
        url = getattr(self.cfg.urls, platform)
        out_dir = self._output_dir(item, platform)

        while not self._cancel.is_set():
            try:
                task = queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            task.profile_id = profile.id
            task.status = TaskStatus.WAITING
            task.attempts += 1
            task.started_at = now()
            self.db.update_task(task)
            self._emit(type="task_start", index=task.index, profile=profile.name,
                       attempt=task.attempts)
            try:
                await driver.open(url)
                extra = {"attachments": attachments} if attachments else {}
                resp = await driver.run_prompt(
                    task.prompt, timeout=self.cfg.execution.result_timeout, **extra)
                out = self._save_text(out_dir, task, profile, resp)
                self._verify_file(out)
                task.output_file = str(out)
                task.status = TaskStatus.SUCCESS
                task.completed_at = now()
                task.error = None
                self.db.update_task(task)
                self.db.bump_tasks_done(profile.id)
                self._emit(type="task_done", index=task.index, status="success")
            except Exception as exc:  # noqa: BLE001
                task.error = str(exc)[:600]
                await self._error_shot(page, item, task)
                if task.attempts < item.retry_policy.max_attempts:
                    task.status = TaskStatus.RETRY
                    self.db.update_task(task)
                    queue.put_nowait(task)
                    self._emit(type="task_retry", index=task.index, attempts=task.attempts)
                    log.warning("task %d failed (attempt %d), requeued: %s",
                                task.index, task.attempts, exc)
                else:
                    task.status = TaskStatus.FAILED
                    task.completed_at = now()
                    self.db.update_task(task)
                    self._emit(type="task_done", index=task.index, status="failed")
                    log.error("task %d FAILED after %d attempts: %s",
                              task.index, task.attempts, exc)
                if not self.cfg.execution.continue_on_task_failure:
                    break
            await asyncio.sleep(self.cfg.execution.inter_prompt_delay)

        if self.cfg.gpm.auto_close_after_done:
            try:
                await asyncio.sleep(5)
                await self._gpm_close(profile.id)
            except Exception:  # noqa: BLE001
                pass
        self.pm.release(profile.id, success=True)
