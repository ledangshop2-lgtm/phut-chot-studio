"""Compact workflow card used by the 4-column workspace grid."""
from __future__ import annotations

import html
import os
import pathlib

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import QAction, QDrag
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QProgressBar, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from app.blocks.base import item_output_dir, uses_branched_graph, validate_pipeline
from app.core.config import AppConfig
from app.core.models import Item, ItemStatus, TaskStatus, now
from . import theme
from .effects import HoverCard
from .theme import STATUS_COLORS

# Kéo thẻ đi đâu cũng chỉ mang theo đúng một thứ: id của mục. Dùng kiểu MIME
# riêng để lưới chỉ nhận thẻ của chính app, không nhận file hay chữ kéo từ ngoài.
CARD_MIME = "application/x-phutchot-item"

DRAG_TIP = "Giữ chuột trái và kéo thẻ để đổi vị trí (đổi luôn thứ tự 'Chạy tất cả')"

RESUME_TIP = (
    "Chạy mục này. Phần đã xong ở lần chạy trước (file có sẵn trong thư mục "
    "lưu) được giữ nguyên, chỉ chạy tiếp phần còn thiếu.\n"
    "Chuột phải vào thẻ để chọn 'Chạy lại từ đầu'."
)

STATUS_TEXT = {
    "draft": "Bản nháp", "pending": "Đang chờ", "running": "Đang chạy",
    "paused": "Tạm dừng", "partial": "Một phần", "completed": "Hoàn thành",
    "completed_with_errors": "Có lỗi", "failed": "Thất bại",
    "cancelled": "Đã hủy",
    # "queued" KHÔNG phải trạng thái lưu trong CSDL: nó chỉ là nhãn tạm cho
    # mục đang xếp hàng trong một lượt Chạy tất cả. Chạy nhiều mục cùng lúc mà
    # thẻ đang chờ trông y hệt thẻ chưa ai đụng tới thì nhìn vào lưới không
    # biết được lượt chạy đang tới đâu.
    "queued": "Xếp hàng",
}


class WorkflowRow(HoverCard):
    """Một mục trong lưới. Tự vẽ thân thẻ nên nổi dần lên khi trỏ chuột vào,
    và dải màu mép trái luôn nói đúng trạng thái của mục."""

    runRequested = Signal(object)
    rerunRequested = Signal(object)
    cancelRequested = Signal(object)
    deleteRequested = Signal(object)
    duplicateRequested = Signal(object)
    graphRequested = Signal(object)
    saveTemplateRequested = Signal(object)
    markDoneRequested = Signal(object)
    selectionChanged = Signal(bool)

    def __init__(self, workflow: Item, db, cfg: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("WorkflowCard")
        self.wf = workflow
        self.db = db
        self.cfg = cfg
        # Thẻ nằm trong lưới 4 cột nên xếp dọc thay vì dàn ngang như trước.
        # Bề rộng tối thiểu vừa đủ cho hàng nút "Mở / Mẫu / Bản sao / Xóa".
        self.setMinimumWidth(248)
        self.setMinimumHeight(182)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_menu)
        # Bàn tay mở: dấu hiệu duy nhất cho biết thẻ cầm lên được. Các nút và ô
        # nhập bên trong tự đặt con trỏ riêng nên không bị ảnh hưởng.
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip(DRAG_TIP)
        # Điểm bắt đầu nhấn chuột trái, để phân biệt "bấm" với "kéo".
        self._drag_from = None

        outer = QVBoxLayout(self)
        # Chừa lề trái rộng hơn để không đè lên dải màu trạng thái tự vẽ.
        outer.setContentsMargins(16, 12, 13, 12)
        outer.setSpacing(7)

        # Hàng đầu: ô chọn + số thứ tự trong lưới + trạng thái.
        head = QHBoxLayout()
        head.setSpacing(6)
        self.select = QCheckBox()
        self.select.setToolTip("Chọn mục")
        self.select.toggled.connect(self.selectionChanged.emit)
        self.index_lbl = QLabel("1")
        self.index_lbl.setObjectName("IndexBadge")
        self.index_lbl.setAlignment(Qt.AlignCenter)
        self.index_lbl.setFixedSize(26, 26)
        self.status_lbl = QLabel()
        self.status_lbl.setObjectName("StatusPill")
        self.status_lbl.setAttribute(Qt.WA_TranslucentBackground, False)
        self.status_lbl.setAlignment(Qt.AlignCenter)
        self.status_lbl.setToolTipDuration(30000)
        head.addWidget(self.select, 0)
        head.addWidget(self.index_lbl, 0)
        head.addStretch(1)
        head.addWidget(self.status_lbl, 0)
        outer.addLayout(head)

        self.name = QLineEdit(self.wf.name)
        self.name.setObjectName("Title")
        self.name.setToolTip("Tên mục — bấm để sửa")
        self.name.editingFinished.connect(self._on_name)
        outer.addWidget(self.name)

        self.progress = QProgressBar()
        self.progress.setObjectName("SlimProgress")
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(7)
        self.progress.setToolTip("Tiến trình chạy mục")
        outer.addWidget(self.progress)

        # Ô hẹp: số liệu và cảnh báo xuống dòng thay vì bị cắt cụt.
        self.counts_lbl = QLabel("")
        self.counts_lbl.setObjectName("Muted")
        self.counts_lbl.setWordWrap(True)
        outer.addWidget(self.counts_lbl)

        self.warn_lbl = QLabel("")
        self.warn_lbl.setObjectName("WarningText")
        self.warn_lbl.setWordWrap(True)
        outer.addWidget(self.warn_lbl)

        outer.addStretch(1)

        # Hai hàng nút nằm dưới đáy thẻ.
        actions = QWidget()
        actions.setObjectName("ActionRail")
        action_lay = QVBoxLayout(actions)
        action_lay.setContentsMargins(0, 6, 0, 0)
        action_lay.setSpacing(6)

        primary = QHBoxLayout()
        primary.setSpacing(5)
        self.run_btn = self._button(
            "▶ Chạy", RESUME_TIP, "RunButton",
            lambda: self.runRequested.emit(self))
        self.graph_btn = self._button("Sơ đồ", "Mở sơ đồ node", "AccentButton",
                                      lambda: self.graphRequested.emit(self))
        self.cancel_btn = self._button("■", "Dừng mục đang chạy", "MiniButton",
                                       lambda: self.cancelRequested.emit(self))
        self.cancel_btn.setFixedWidth(34)
        primary.addWidget(self.run_btn, 1)
        primary.addWidget(self.graph_btn, 1)
        primary.addWidget(self.cancel_btn, 0)
        action_lay.addLayout(primary)

        secondary = QHBoxLayout()
        secondary.setSpacing(5)
        secondary.addWidget(self._button("Mở", "Mở thư mục kết quả", "MiniButton",
                                         self._open_output), 1)
        secondary.addWidget(self._button("Mẫu", "Lưu sơ đồ này thành mẫu", "MiniButton",
                                         lambda: self.saveTemplateRequested.emit(self)), 1)
        secondary.addWidget(self._button("Bản sao", "Nhân bản mục", "MiniButton",
                                         lambda: self.duplicateRequested.emit(self)), 1)
        secondary.addWidget(self._button("Xóa", "Xóa mục", "DangerButton",
                                         lambda: self.deleteRequested.emit(self)), 1)
        action_lay.addLayout(secondary)
        outer.addWidget(actions, 0)

        self._apply_status(self.wf.status.value)
        self.refresh_counts()
        self._check_pipeline()

    # -- kéo thả đổi vị trí -------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._drag_from = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        """Nhấn rồi rê đủ xa mới tính là kéo, chứ không phải mọi cú bấm.

        Sự kiện này chỉ tới được thẻ khi con trỏ KHÔNG nằm trên nút, ô tên hay
        ô chọn — mấy thứ đó nuốt chuột của riêng chúng — nên bấm nút không bao
        giờ vô tình biến thành kéo thẻ.
        """
        if self._drag_from is None or not (event.buttons() & Qt.LeftButton):
            return super().mouseMoveEvent(event)
        moved = (event.position().toPoint() - self._drag_from).manhattanLength()
        if moved < QApplication.startDragDistance():
            return super().mouseMoveEvent(event)

        hot_spot = self._drag_from
        self._drag_from = None
        # Thả tay ra ngoài thẻ thì ``mouseReleaseEvent`` không tới nữa, nên phải
        # tự tắt trạng thái "đang bấm" ở đây, không thì thẻ kẹt màu lún xuống.
        self._pressed = False
        self.update()
        payload = QMimeData()
        payload.setData(CARD_MIME, str(self.wf.id).encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(payload)
        # Ảnh thẻ đi theo con trỏ, giữ nguyên điểm đã cầm vào.
        drag.setPixmap(self.grab())
        drag.setHotSpot(hot_spot)
        self.setCursor(Qt.ClosedHandCursor)
        try:
            drag.exec(Qt.MoveAction)
        finally:
            self.setCursor(Qt.OpenHandCursor)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_from = None
        super().mouseReleaseEvent(event)

    def _show_menu(self, point) -> None:
        """Chuột phải vào thẻ: chọn giữa chạy tiếp và làm lại từ đầu."""
        self.run_menu().exec(self.mapToGlobal(point))

    def run_menu(self) -> QMenu:
        """Menu chạy của thẻ, tách riêng để kiểm thử được mà không mở popup."""
        menu = QMenu(self)
        resume = QAction("▶ Chạy tiếp (bỏ qua phần đã xong)", self)
        resume.setToolTip(RESUME_TIP)
        resume.triggered.connect(lambda: self.runRequested.emit(self))
        rerun = QAction("⟲ Chạy lại từ đầu (bỏ kết quả cũ)", self)
        rerun.setToolTip(
            "Xoá kết quả cũ của từng node rồi chạy lại toàn bộ. Dùng khi nghi "
            "ngờ file cũ bị hỏng, chứ không phải khi chỉ muốn chạy nốt phần thiếu.")
        rerun.triggered.connect(lambda: self.rerunRequested.emit(self))
        mark = QAction("✓ Đánh dấu đã xong (Chạy tất cả sẽ bỏ qua)", self)
        mark.setToolTip(
            "Dùng cho mục chạy xong từ trước khi app biết ghi dấu hoàn tất: "
            "app đọc lại file thật trong thư mục của mục và ghi dấu theo đúng "
            "những file đang có. Thiếu file thì nó báo, không đánh dấu bừa.")
        mark.triggered.connect(lambda: self.markDoneRequested.emit(self))
        menu.addAction(resume)
        menu.addAction(rerun)
        menu.addSeparator()
        menu.addAction(mark)
        return menu

    @staticmethod
    def _button(text: str, tip: str, object_name: str, slot) -> QPushButton:
        btn = QPushButton(text)
        btn.setObjectName(object_name)
        btn.setToolTip(tip)
        btn.clicked.connect(slot)
        btn.setCursor(Qt.PointingHandCursor)
        return btn

    def set_number(self, number: int) -> None:
        self.index_lbl.setText(str(number))

    # -- persistence -------------------------------------------------------
    def _persist(self) -> None:
        self.wf.updated_at = now()
        self.db.upsert_item(self.wf)

    def _on_name(self) -> None:
        self.wf.name = self.name.text().strip() or "Workflow"
        self.name.setText(self.wf.name)
        self._persist()

    # -- status / counts ---------------------------------------------------
    def rail_color(self) -> str:
        """Dải dọc mép trái thẻ mang màu trạng thái của mục."""
        return STATUS_COLORS.get(getattr(self, "_status_key", ""), "#6b7280")

    def _apply_status(self, status: str) -> None:
        self._status_key = status
        palette = theme.active_palette()
        color = STATUS_COLORS.get(status, "#6b7280")
        self.status_lbl.setText(STATUS_TEXT.get(status, status))
        # Viên trạng thái dùng nền mờ + viền cùng tông thay vì khối màu đặc:
        # đọc rõ hơn hẳn và không hút hết mắt khỏi nút Chạy.
        self.status_lbl.setStyleSheet(theme.status_pill(color, palette))
        self.progress.setStyleSheet(
            "QProgressBar::chunk {background: qlineargradient("
            f"x1:0, y1:0, x2:1, y2:0, stop:0 {theme.mix(color, palette['bg'], 0.75)}, "
            f"stop:1 {color}); border-radius:4px;}}")
        self._update_failure_tooltip(status)
        self.update()                     # dải mép trái đổi màu theo

    def _update_failure_tooltip(self, status: str) -> None:
        """Explain the failed step/reason when hovering the red status pill."""
        failed_statuses = {
            ItemStatus.FAILED.value,
            ItemStatus.COMPLETED_WITH_ERRORS.value,
            ItemStatus.PARTIAL.value,
        }
        if status not in failed_statuses:
            self.status_lbl.setToolTip(STATUS_TEXT.get(status, status))
            self.status_lbl.setCursor(Qt.ArrowCursor)
            return

        step = str(self.wf.last_step or "").strip()
        reason = str(self.wf.last_error or "").strip()
        # Legacy/multi-task runs keep their detailed errors on task rows. Use
        # those as a fallback and include the first few failed task numbers.
        try:
            failed_tasks = self.db.list_tasks(
                self.wf.id, statuses=[TaskStatus.FAILED])
        except Exception:  # noqa: BLE001
            failed_tasks = []
        if failed_tasks:
            first = failed_tasks[0]
            if not step:
                step = f"{str(first.platform or 'AI').upper()} · tác vụ #{first.index}"
            details = [
                f"#{task.index}: {task.error or 'Không tạo được đầu ra'}"
                for task in failed_tasks[:5]
            ]
            if len(failed_tasks) > 5:
                details.append(f"… và {len(failed_tasks) - 5} tác vụ khác")
            if not reason:
                reason = "\n".join(details)

        step = step or "Không xác định được bước (lỗi từ lần chạy cũ)"
        reason = reason or "Không có chi tiết lỗi được lưu. Hãy chạy lại mục này."
        safe_step = html.escape(step)
        safe_reason = html.escape(reason).replace("\n", "<br>")
        self.status_lbl.setToolTip(
            "<div style='max-width:520px'>"
            f"<b>Bước thất bại:</b> {safe_step}<br><br>"
            f"<b>Lý do:</b> {safe_reason}</div>")
        self.status_lbl.setCursor(Qt.WhatsThisCursor)

    def set_status(self, status: str, *, error: str | None = None,
                   step: str | None = None) -> None:
        try:
            self.wf.status = ItemStatus(status)
        except ValueError:
            pass
        if status == ItemStatus.RUNNING.value:
            self.wf.last_error = None
            self.wf.last_step = None
        else:
            if error is not None:
                self.wf.last_error = str(error).strip() or None
            if step is not None:
                self.wf.last_step = str(step).strip() or None
        self._apply_status(status)

    def refresh_counts(self) -> None:
        counts = self.db.count_by_status(self.wf.id)
        total = sum(counts.values())
        success = counts.get("success", 0)
        failed = counts.get("failed", 0)
        retry = counts.get("retry", 0)
        pending = counts.get("pending", 0)
        cancelled = counts.get("cancelled", 0)
        running = max(0, total - success - failed - retry - pending - cancelled)
        if total:
            self.counts_lbl.setText(
                f"{total} tác vụ  •  ✓ {success}  •  lỗi {failed}\n"
                f"chạy {running}  •  chờ {pending}")
        else:
            self.counts_lbl.setText("Chưa có dữ liệu chạy")
        self._update_progress(total, done=success + failed + cancelled)

    def _update_progress(self, total: int, done: int) -> None:
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(done)
            pct = int(round((done / total) * 100)) if total else 0
            self.progress.setToolTip(f"Tiến trình: {done}/{total} ({pct}%)")
        elif self.wf.status == ItemStatus.RUNNING:
            self.progress.setRange(0, 0)
            self.progress.setToolTip("Đang chạy…")
        else:
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
            self.progress.setToolTip("Chưa chạy")

    def _check_pipeline(self) -> None:
        if uses_branched_graph(self.wf):
            self.warn_lbl.clear()
            return
        warns = validate_pipeline(self.wf)
        self.warn_lbl.setText(("⚠ " + " ".join(warns)) if warns else "")
        self.warn_lbl.setToolTip(" ".join(warns) if warns else "")

    def refresh_blocks(self) -> None:
        self._check_pipeline()
        self.refresh_counts()

    # -- misc --------------------------------------------------------------
    def output_dir(self) -> pathlib.Path:
        platform = "graph" if uses_branched_graph(self.wf) else None
        return item_output_dir(self.wf, self.cfg, platform=platform)

    def _open_output(self) -> None:
        d = self.output_dir()
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(d))  # noqa: S606  (Windows)
        except Exception:  # noqa: BLE001
            pass

    def is_selected(self) -> bool:
        return self.select.isChecked()

    def set_selected(self, checked: bool) -> None:
        self.select.setChecked(bool(checked))
