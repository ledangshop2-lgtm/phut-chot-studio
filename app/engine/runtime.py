"""Runtime facade — wires DB, GPM, profiles, browser hub, engine loop, executor.

This is the single object the UI (and tests) talk to. It owns startup
(reset crashed locks §18, optional profile sync) and clean shutdown (stop the
Playwright hub on the loop BEFORE closing the loop, avoiding the Windows
proactor teardown warning).
"""
from __future__ import annotations

import threading

from app.automation.browser import BrowserHub
from app.automation.element_store import ElementStore
from app.automation.open_profiles import OpenProfiles
from app.automation.temp_cleanup import sweep_after_run, sweep_temp
from app.automation.urban_vpn import VpnRotationManager
from app.core.config import AppConfig, load_config
from app.core.db import Database
from app.core.logging_setup import get_logger, setup_logging
from app.gpm.profiles import ProfileManager
from app.profile_backends import ProfileBackendClient
from app.nurture import NurtureRunner

from .concurrency import NodeGate
from .executor import WorkflowExecutor
from .loop import EngineLoop
from .profile_sessions import SharedProfileSessions
from .youtube_queue import YoutubePoster

log = get_logger("runtime")


class Runtime:
    def __init__(self, cfg: AppConfig | None = None) -> None:
        self.cfg = cfg or load_config()
        setup_logging(self.cfg.folders.ensure("logs"))
        self.db = Database(self.cfg.db_path)
        # Unified facade: ordinary GPM IDs still go to the GPM API, while
        # native_chrome:* IDs attach to the user's permission-gated Chrome.
        self.gpm = ProfileBackendClient(self.cfg)
        self.pm = ProfileManager(self.db, self.gpm, self.cfg)
        self.store = ElementStore()
        self.loop = EngineLoop()
        self.hub = BrowserHub()
        self.vpn_rotation = VpnRotationManager(self.cfg)
        # Hai thứ dùng chung cho MỌI mục đang chạy — đây là cái làm cho "chạy
        # nhiều mục cùng lúc" thành khả thi thay vì thành tranh giành:
        #   * node_gate: trần "bao nhiêu node cùng loại chạy một lúc" (GPT
        #     không giới hạn, Claude 5, Voice/Edit/Flow 1…).
        #   * sessions: một profile chỉ mở MỘT trình duyệt dù mấy mục cùng cần,
        #     mỗi node một tab, và chỉ đóng khi mục cuối cùng buông ra.
        self.node_gate = NodeGate()
        self.sessions = SharedProfileSessions()
        self._executors: dict[str, WorkflowExecutor] = {}
        self._executors_lock = threading.RLock()
        self._started = False
        # Sổ profile đang mở, dùng chung giữa workflow và hàng đợi đăng: nhờ nó
        # lượt đăng tới giờ bám được vào trình duyệt đang chạy thay vì phải chờ.
        self.open_profiles = OpenProfiles()
        # Vòng nền đăng YouTube: chạy độc lập với mọi workflow, nên một mục đã
        # xếp lịch đăng vẫn kết thúc ngay và mục sau chạy tiếp.
        self.youtube = YoutubePoster(self.db, self.gpm, self.pm, self.cfg, self.hub,
                                     open_profiles=self.open_profiles)
        # Nuôi kênh: vòng nền THỨ HAI, độc lập với cả workflow lẫn hàng đợi đăng.
        # Nó dùng chung sổ profile đang mở nên vẫn nhường profile cho mục đang
        # chạy thay vì tranh trình duyệt.
        self.nurture = NurtureRunner(self.db, self.gpm, self.pm, self.cfg, self.hub,
                                     open_profiles=self.open_profiles)

    def _make_executor(self, progress=None) -> WorkflowExecutor:
        return WorkflowExecutor(
            self.db, self.gpm, self.pm, self.cfg, self.store, self.hub,
            progress=progress, vpn_rotation=self.vpn_rotation,
            open_profiles=self.open_profiles,
            node_gate=self.node_gate, sessions=self.sessions,
        )

    def running_items(self) -> list[str]:
        """ID các mục đang chạy trên vòng lặp engine ngay lúc này."""
        with self._executors_lock:
            return list(self._executors)

    def max_parallel_items(self) -> int:
        """Bao nhiêu mục được chạy cùng lúc (0 = không giới hạn)."""
        return max(0, int(getattr(self.cfg.concurrency, "max_items", 1) or 0))

    def begin_run_all_vpn_session(self) -> None:
        """Reset the stall-recovery country sequence for one UI Run All."""
        self.vpn_rotation.begin_session()

    def end_run_all_vpn_session(self) -> None:
        self.vpn_rotation.end_session()

    def start(self, sync: bool | None = None) -> None:
        if self._started:
            return
        self.loop.start()
        # Playwright để lại vài trăm MB trong %TEMP% mỗi lần app không tắt sạch.
        # Quét lúc khởi động là thời điểm an toàn nhất: chưa phiên nào chạy.
        try:
            sweep_temp()
        except Exception as exc:  # noqa: BLE001
            log.debug("dọn TEMP bỏ qua: %s", exc)
        self.pm.reset_transient_states()
        do_sync = self.cfg.gpm.auto_sync_profiles if sync is None else sync
        if do_sync:
            try:
                self.pm.sync()
            except Exception as exc:  # noqa: BLE001
                log.warning("profile sync failed: %s", exc)
        self._started = True
        # Bật hàng đợi đăng trên chính vòng lặp engine (nó dùng Playwright async).
        try:
            self.loop.run(self._start_youtube_poster(), timeout=10)
        except Exception as exc:  # noqa: BLE001
            log.warning("không bật được hàng đợi đăng YouTube: %s", exc)
        # Nuôi kênh chỉ tự bật lại nếu lần trước người dùng để nó bật — nó mở
        # trình duyệt thật, không được phép tự chạy sau lưng ai.
        if self.cfg.nurture.enabled:
            self.start_nurture()
        log.info("Runtime started")

    async def _start_youtube_poster(self) -> None:
        self.youtube.start()

    # -- nuôi kênh (vòng nền tách biệt) -----------------------------------
    def start_nurture(self, progress=None) -> None:
        if progress is not None:
            self.nurture.progress = progress
        try:
            self.loop.run(self._start_nurture(), timeout=10)
        except Exception as exc:  # noqa: BLE001
            log.warning("không bật được vòng nuôi kênh: %s", exc)

    async def _start_nurture(self) -> None:
        self.nurture.start()

    def stop_nurture(self) -> None:
        try:
            self.loop.run(self.nurture.stop(), timeout=20)
        except Exception as exc:  # noqa: BLE001
            log.warning("không tắt sạch vòng nuôi kênh: %s", exc)

    def gpm_online(self) -> bool:
        try:
            return self.gpm.ping()
        except Exception:  # noqa: BLE001
            return False

    def profile_backend_ready(self) -> bool:
        """At least one controllable profile source is currently available."""
        try:
            return self.gpm.any_backend_ready()
        except Exception:  # noqa: BLE001
            return False

    def submit_item(self, item, progress=None, *, fresh: bool = False):
        """Non-blocking run (for the UI). Returns a concurrent.futures.Future.

        ``fresh=True`` ứng với lệnh "Chạy lại từ đầu": bỏ qua kết quả cũ trong
        thư mục lưu thay vì chạy tiếp phần còn thiếu.
        """
        with self._executors_lock:
            if item.id in self._executors:
                raise RuntimeError("Mục này đang chạy.")
            ex = self._make_executor(progress)
            self._executors[item.id] = ex
            try:
                fut = self.loop.submit(ex.run(item, fresh=fresh))
            except BaseException:
                self._executors.pop(item.id, None)
                raise
            fut.add_done_callback(lambda f, iid=item.id: self._item_finished(iid))
        return fut

    def _item_finished(self, item_id: str) -> None:
        """Mục chạy xong: quên executor và dọn file tạm nó để lại."""
        with self._executors_lock:
            self._executors.pop(item_id, None)
        try:
            sweep_after_run()
        except Exception as exc:  # noqa: BLE001
            log.debug("dọn TEMP sau khi chạy bỏ qua: %s", exc)

    def cancel_item(self, item_id: str) -> None:
        with self._executors_lock:
            ex = self._executors.get(item_id)
        if ex:
            ex.cancel()

    def shutdown(self) -> None:
        if not self._started:
            return
        self._started = False
        try:
            self.loop.run(self.nurture.stop(), timeout=20)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.loop.run(self.youtube.stop(), timeout=10)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.loop.run(self.hub.stop(), timeout=15)
        except Exception:  # noqa: BLE001
            pass
        # Sau khi driver dừng, thư mục artifacts của phiên này không còn ai giữ.
        # Quét nốt ở đây để lần đóng app nào cũng để lại TEMP sạch.
        try:
            sweep_temp()
        except Exception as exc:  # noqa: BLE001
            log.debug("dọn TEMP lúc thoát bỏ qua: %s", exc)
        self.loop.stop()
        try:
            self.gpm.close()
        except Exception:  # noqa: BLE001
            pass
        self.db.close()
        log.info("Runtime shut down")
