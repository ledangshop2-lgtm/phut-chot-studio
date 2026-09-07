"""Chip Git sống trên thanh công cụ: trạng thái + nút đẩy, không cần mở bảng.

Một nút mở hộp thoại thì không ai bấm — phải mở ra mới biết có gì để sao lưu,
mà đã phải mở thì thà quên luôn. Chip này nói thẳng trên thanh công cụ *đang có
bao nhiêu thay đổi chưa lưu* và *bao nhiêu commit chưa đẩy*, nên nó tự nhắc.

Đọc trạng thái chạy ở luồng riêng (``git status`` trên kho 150 MB không nhanh
tức thì) theo đúng lối cái đèn GPM đang dùng: một lần hỏi đang bay là tối đa,
lượt sau thấy chưa xong thì bỏ qua chứ không xếp hàng chồng lên.
"""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from app.core import git_sync
from app.core.git_sync import GitError
from . import theme

# Màu chấm theo mức "cần chú ý", không theo "thành công/thất bại": kho sạch
# không phải thành tích, kho có 200 file chưa sao lưu mới là thứ cần nhìn thấy.
DOT_CLEAN = "#22c55e"
DOT_DIRTY = "#f59e0b"
DOT_OFF = "#64748b"
DOT_ERROR = "#ef4444"


class GitWorker(QThread):
    """Một lượt add/commit/push chạy ngoài luồng giao diện.

    Ở đây chứ không ở bảng, vì cả hai chỗ đều cần: nút ⬆ trên thanh công cụ và
    vòng tự đẩy của cửa sổ chính đẩy mà không mở bảng nào cả.
    """

    progress = Signal(str)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, message: str = "", *, push: bool = True, cfg=None,
                 parent=None) -> None:
        super().__init__(parent)
        self._message = message
        self._push = push
        self._cfg = cfg

    def run(self) -> None:  # noqa: D102
        try:
            log = git_sync.commit_and_push(
                self._message, push=self._push, progress=self.progress.emit,
                cfg=self._cfg)
        except GitError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 — luồng nền chết lặng thì tệ hơn
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        else:
            self.finished_ok.emit(log)


class GitChip(QWidget):
    """Chấm màu + tóm tắt + nút "⬆ Đẩy". Bấm vào phần chữ để mở bảng đầy đủ."""

    open_panel = Signal()
    push_now = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="git-status")
        self._probe: Future | None = None
        self._busy = False
        self.status: git_sync.GitStatus | None = None

        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(6)

        self._chip = QFrame()
        self._chip.setObjectName("StatusChip")
        self._chip.setCursor(Qt.PointingHandCursor)
        self._chip.setToolTip("Bấm để mở bảng Git: địa chỉ kho, token, tự đẩy.")
        chip_lay = QHBoxLayout(self._chip)
        chip_lay.setContentsMargins(8, 2, 8, 2)
        chip_lay.setSpacing(6)

        self._dot = QLabel("●")
        chip_lay.addWidget(self._dot)
        self._text = QLabel("Git…")
        chip_lay.addWidget(self._text)
        self._chip.mousePressEvent = lambda _ev: self.open_panel.emit()
        lay.addWidget(self._chip)

        self._push = QPushButton("⬆ Đẩy")
        self._push.setCursor(Qt.PointingHandCursor)
        self._push.clicked.connect(self.push_now.emit)
        lay.addWidget(self._push)

        self._render()

    # -- vòng làm mới ------------------------------------------------------
    def refresh(self) -> None:
        """Đọc kết quả lượt trước rồi đặt lượt mới — không chờ ai cả."""
        probe = self._probe
        if probe is not None:
            if not probe.done():
                return
            self._probe = None
            try:
                self.status = probe.result()
            except Exception:  # noqa: BLE001
                self.status = git_sync.GitStatus(is_repo=False, error="đọc trạng thái hỏng")
            self._render()
        try:
            self._probe = self._pool.submit(git_sync.status)
        except RuntimeError:
            self._probe = None          # cửa sổ đang đóng, pool đã tắt

    def set_busy(self, busy: bool, text: str = "đang đẩy…") -> None:
        """Khoá nút trong lúc một lượt đẩy đang chạy."""
        self._busy = busy
        self._push.setEnabled(not busy)
        if busy:
            self._paint(DOT_OFF, f"Git · {text}")
        else:
            self._render()

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    # -- vẽ ----------------------------------------------------------------
    def _render(self) -> None:
        if self._busy:
            return
        st = self.status
        if st is None:
            self._paint(DOT_OFF, "Git · …")
            self._push.setEnabled(False)
            return
        if st.error:
            self._paint(DOT_ERROR, "Git · lỗi")
            self._chip.setToolTip(st.error)
            self._push.setEnabled(False)
            return
        if not st.is_repo:
            self._paint(DOT_OFF, "Git · chưa tạo kho")
            self._chip.setToolTip(
                "Thư mục này chưa phải kho Git. Bấm để mở bảng và tạo.")
            self._push.setEnabled(False)
            return

        # Viết chữ chứ không dùng ↑/↓: mũi tên ở cỡ chữ 13px trên nền tối đọc
        # ra thành chữ số, "↑3" thành "13".
        bits = []
        if st.total_changes:
            bits.append(f"{st.total_changes} thay đổi")
        if st.ahead:
            bits.append(f"{st.ahead} chưa đẩy")
        if st.behind:
            bits.append(f"{st.behind} cần kéo về")
        if not st.remote_url:
            bits.append("chưa gắn kho")
        tail = " · ".join(bits) if bits else "đã sao lưu"
        self._paint(DOT_DIRTY if (st.dirty or st.ahead) else DOT_CLEAN,
                    f"{st.branch or 'git'} · {tail}")
        self._chip.setToolTip(
            f"{st.summary()}\n{st.last_commit or 'chưa có commit nào'}\n\n"
            "Bấm để mở bảng Git.")
        self._push.setEnabled(bool(st.dirty or st.ahead))

    def _paint(self, color: str, text: str) -> None:
        self._dot.setStyleSheet(f"color: {color};")
        self._text.setText(text)
        self._text.setStyleSheet(f"color: {theme.active_palette()['fg']};")
