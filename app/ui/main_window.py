"""Main window: workflow cards in a 4-column grid + graph-template library."""
from __future__ import annotations

import copy
import re
import time
from concurrent.futures import Future, ThreadPoolExecutor

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QMainWindow,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSplitter, QToolBar,
    QToolButton, QVBoxLayout, QWidget,
)

from app.core.config import save_config
from app.core.models import Block, BlockType, Edge, Item, ItemStatus
from app.core.templates import item_from_template, template_from_item
from app.core.template_excel import (
    TemplateExcelError, export_template_excel, items_from_template_excel, safe_excel_filename,
)
from app.blocks.base import item_output_dir
from app.engine.item_completion import item_has_completed_local_output
from .card_grid import CardGrid
from .effects import app_icon, busy_cursor, install_interaction_effects
from .engine_bridge import EngineBridge
from .git_button import GitChip, GitWorker
from .graph_editor import GraphEditor
from .save_template_dialog import SaveTemplateDialog
from .settings_dialog import SettingsDialog
from .template_panel import TemplatePanel
from . import theme
from .theme import build_stylesheet
from .icons import icon
from .workflow_row import WorkflowRow

# Danh sách mục xếp thành lưới 4 cột; 4 hàng đầu vừa khít khung nhìn, phần
# còn lại cuộn tiếp bên dưới (nên thực tế là "4x4 mỗi màn").
GRID_COLUMNS = 4
GRID_VISIBLE_ROWS = 4
GRID_SPACING = 10
# Khớp với WorkflowRow.setMinimumWidth/Height để cửa sổ mở ra vừa đúng 4x4.
CARD_MIN_WIDTH = 248
CARD_MIN_HEIGHT = 172


class MainWindow(QMainWindow):
    def __init__(self, runtime) -> None:
        super().__init__()
        self.rt = runtime
        self.cfg = runtime.cfg
        self.db = runtime.db
        self.rows: dict[str, WorkflowRow] = {}
        self._editors: dict[str, GraphEditor] = {}
        # Keep the latest run's node events even when the graph window is
        # closed. Opening it mid-run can therefore reconstruct live detail
        # tables instead of only seeing events emitted after that moment.
        self._event_history: dict[str, list[dict]] = {}

        # "Chạy tất cả" chạy NHIỀU mục cùng lúc, tối đa
        # ``cfg.concurrency.max_items`` (đặt 1 là quay lại kiểu tuần tự cũ).
        # Mỗi lần một mục báo item_done là một suất trống ra và mục kế tiếp
        # trong hàng đợi được thả vào ngay.
        #
        # Đây KHÔNG phải là "mở hết trình duyệt một lượt": trần thật nằm ở hai
        # chỗ sâu hơn — trần theo loại node (Voice/Edit/Flow = 1) và sổ profile
        # dùng chung, nên hai mục cùng cần một profile vẫn chỉ mở một Chrome.
        self._run_all_queue: list[str] = []
        # Danh sách (không phải set) vì THỨ TỰ thả mục vào chạy chính là
        # thứ tự thẻ trên màn hình — đó là thứ người dùng sắp bằng tay.
        self._run_all_active: list[str] = []
        self._run_all_total = 0
        self._run_all_finished = 0
        self._batch_label = "Chạy tất cả"

        self.setWindowTitle("PHÚT CHÓT — Automation Studio")
        # Đặt stylesheet TRƯỚC khi dựng widget: mấy thẻ tự vẽ đọc bảng màu đang
        # dùng ngay lúc khởi tạo, nên bảng màu phải sẵn sàng từ trước.
        self.setStyleSheet(build_stylesheet(self.cfg.ui))
        app = QApplication.instance()
        if app is not None:
            install_interaction_effects(app)
            app.setWindowIcon(app_icon())
        self.setWindowIcon(app_icon())
        # Mở ra vừa đủ 4 cột x 4 hàng thẻ; phần dư cuộn tiếp bên dưới.
        grid_w = GRID_COLUMNS * CARD_MIN_WIDTH + (GRID_COLUMNS - 1) * GRID_SPACING
        grid_h = GRID_VISIBLE_ROWS * (CARD_MIN_HEIGHT + GRID_SPACING)
        self._grid_pane_width = grid_w + 72          # lề trái/phải + thanh cuộn
        self.setMinimumSize(1240, 700)
        initial_width, initial_height = self._grid_pane_width + 400, grid_h + 190
        screen = self.screen()
        if screen is not None:
            available = screen.availableGeometry()
            initial_width = min(initial_width, available.width())
            initial_height = min(initial_height, max(700, available.height() - 40))
        self.resize(initial_width, initial_height)

        self.bridge = EngineBridge()
        self.bridge.event.connect(self._on_event)

        self._build_toolbar()
        self._build_workspace()

        bar = self.statusBar()
        bar.setSizeGripEnabled(True)
        self._root_lbl = QLabel()
        self._root_lbl.setObjectName("StatusChip")
        # Chạy nhiều mục cùng lúc mà không nói ra đang có bao nhiêu node loại
        # nào chạy/chờ thì mọi lượt chờ hợp lệ đều đọc ra thành "app treo".
        self._threads_lbl = QLabel()
        self._threads_lbl.setObjectName("StatusChip")
        self._threads_lbl.setVisible(False)
        self._gpm_lbl = QLabel()
        self._gpm_lbl.setObjectName("StatusChip")
        bar.addPermanentWidget(self._threads_lbl)
        bar.addPermanentWidget(self._root_lbl)
        bar.addPermanentWidget(self._gpm_lbl)
        self._update_root_label()

        # Đèn GPM hỏi qua HTTP, nên nó chạy ở một luồng riêng: hỏi thẳng trên
        # luồng giao diện là cứ vài giây cửa sổ lại đứng chờ mạng một nhịp.
        self._gpm_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gpm-ping")
        self._gpm_probe: Future | None = None
        self._set_gpm_label(None)

        # Chip Git: đọc trạng thái theo nhịp riêng (mặc định 20s, chỉnh trong
        # bảng Git) chứ không theo nhịp 2s của thanh trạng thái — ``git status``
        # trên kho 150 MB không đáng chạy mỗi hai giây.
        self._git_worker: GitWorker | None = None
        self._git_status_at = 0.0
        self.git_chip.refresh()

        self._load_items()
        self._refresh_gpm()
        self._update_batch_bar()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(2000)

    # -- layout ------------------------------------------------------------
    def _build_toolbar(self) -> None:
        tb = QToolBar()
        tb.setObjectName("MainToolbar")
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setIconSize(QSize(18, 18))
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.addToolBar(tb)
        tb.addWidget(self._build_brand())
        tb.addSeparator()
        actions = [
            ("Mục mới", "plus", self._new_item, "Tạo workflow mới", True),
            ("Chạy mục chọn", "play", self._run_selected, "Chạy các mục đã chọn", False),
            ("Chạy tất cả", "workflow", self._run_all, "Chạy các mục chưa xong theo số luồng đã cài", False),
            ("Dừng tất cả", "square", self._stop_all, "Dừng các mục đang chạy và xóa hàng chờ", False),
        ]
        self._icon_actions = []
        for label, glyph, slot, tip, primary in actions:
            action = self._add_tool_action(tb, label, slot, primary=primary, tip=tip)
            self._icon_actions.append((action, glyph, primary))
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        spacer.setStyleSheet("background: transparent;")
        tb.addWidget(spacer)
        self.git_chip = GitChip()
        self.git_chip.open_panel.connect(self._open_git)
        self.git_chip.push_now.connect(self._push_git_now)
        tb.addWidget(self.git_chip)

        nav = QToolBar("Điều hướng")
        nav.setObjectName("NavigationRail")
        nav.setMovable(False)
        nav.setFloatable(False)
        nav.setIconSize(QSize(22, 22))
        nav.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.addToolBar(Qt.LeftToolBarArea, nav)
        for label, glyph, slot, tip in [
            ("Profile", "users", self._open_profiles, "Quản lý và phân vai profile"),
            ("Đồng bộ", "refresh-cw", self._sync_profiles, "Đồng bộ danh sách profile từ GPM"),
            ("Đăng video", "upload", self._open_youtube_queue, "Xem lịch và hàng đợi đăng YouTube"),
            ("Nuôi kênh", "sprout", self._open_nurture, "Mở bảng nuôi kênh"),
            ("Thư mục", "folder-open", self._pick_root_folder, "Chọn thư mục lưu kết quả"),
        ]:
            action = self._add_tool_action(nav, label, slot, tip=tip)
            self._icon_actions.append((action, glyph, False))
        nav.addSeparator()
        action = self._add_tool_action(nav, "Cài đặt", self._open_settings,
                                       tip="Giao diện, API và thông số thực thi")
        self._icon_actions.append((action, "settings-2", False))
        self._refresh_action_icons()

    def _refresh_action_icons(self) -> None:
        for action, glyph, primary in self._icon_actions:
            color = theme.active_palette()["on_accent" if primary else "fg"]
            action.setIcon(icon(glyph, color))

    def _build_brand(self) -> QWidget:
        """Ô nhận diện đầu thanh công cụ: dấu app + tên + dòng mô tả ngắn."""
        brand = QFrame()
        brand.setObjectName("BrandMark")
        lay = QHBoxLayout(brand)
        lay.setContentsMargins(4, 0, 10, 0)
        lay.setSpacing(9)

        mark = QLabel()
        mark.setPixmap(app_icon().pixmap(26, 26))
        mark.setFixedSize(26, 26)
        lay.addWidget(mark)

        texts = QVBoxLayout()
        texts.setSpacing(0)
        name = QLabel("PHÚT CHÓT")
        name.setObjectName("BrandName")
        sub_lbl = QLabel("AUTOMATION STUDIO")
        sub_lbl.setObjectName("Dim")
        texts.addWidget(name)
        texts.addWidget(sub_lbl)
        lay.addLayout(texts)
        return brand

    def _add_tool_action(self, tb: QToolBar, text: str, slot, *,
                         primary: bool = False, tip: str = "") -> QAction:
        """Thêm một nút vào thanh công cụ, có tuỳ chọn cho nó là nút bậc chính."""
        act = QAction(text, self)
        if tip:
            act.setToolTip(tip)
        act.triggered.connect(slot)
        tb.addAction(act)
        if primary:
            button = tb.widgetForAction(act)
            if isinstance(button, QToolButton):
                button.setObjectName("ToolbarPrimary")
        return act

    def _build_workspace(self) -> None:
        splitter = QSplitter(Qt.Horizontal)
        splitter.setObjectName("WorkspaceSplitter")
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(1)

        # Left: workflow list + batch controls.
        left = QWidget()
        left.setObjectName("WorkflowPane")
        left_root = QVBoxLayout(left)
        left_root.setContentsMargins(18, 18, 18, 14)
        left_root.setSpacing(14)

        self._build_overview(left_root)

        header = QFrame()
        header.setObjectName("WorkspaceHeader")
        h = QHBoxLayout(header)
        h.setContentsMargins(14, 10, 12, 10)
        h.setSpacing(10)

        titles = QVBoxLayout()
        titles.setSpacing(1)
        kicker = QLabel("KHÔNG GIAN LÀM VIỆC")
        kicker.setObjectName("Kicker")
        titles.addWidget(kicker)
        title_line = QHBoxLayout()
        title = QLabel("Workflow của bạn")
        title.setObjectName("SectionTitle")
        self.item_count_lbl = QLabel("0")
        self.item_count_lbl.setObjectName("CountBadge")
        title_line.addWidget(title)
        title_line.addWidget(self.item_count_lbl)
        title_line.addStretch(1)
        titles.addLayout(title_line)
        h.addLayout(titles, 1)

        self.select_all = QCheckBox("Chọn tất cả")
        self.select_all.stateChanged.connect(self._on_select_all)
        h.addWidget(self.select_all)
        self.selected_lbl = QLabel("0 đã chọn")
        self.selected_lbl.setObjectName("Muted")
        h.addWidget(self.selected_lbl)
        self.rename_selected_btn = QPushButton("✎ Đổi tên hàng loạt")
        self.rename_selected_btn.setToolTip(
            "Đặt lại tên mục theo kênh của node Đăng YouTube + ngày "
            "(YT 001_31-08). Không tick mục nào thì áp cho tất cả.")
        self.rename_selected_btn.clicked.connect(self._rename_selected)
        h.addWidget(self.rename_selected_btn)
        self.delete_selected_btn = QPushButton("Xóa đã chọn")
        self.delete_selected_btn.setObjectName("DangerButton")
        self.delete_selected_btn.clicked.connect(self._delete_selected)
        h.addWidget(self.delete_selected_btn)
        left_root.addWidget(header)

        self.container = CardGrid()
        self.container.cardMoved.connect(self._move_card)
        self.grid = QGridLayout(self.container)
        self.grid.setContentsMargins(0, 0, 2, 0)
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(10)
        self.grid.setAlignment(Qt.AlignTop)
        # Bốn cột chia đều; cột trống của hàng cuối vẫn giữ chỗ nên thẻ lẻ
        # không bị kéo giãn hết bề ngang.
        for column in range(GRID_COLUMNS):
            self.grid.setColumnStretch(column, 1)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("WorkflowScroll")
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.container)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.container.attach_scroll(self.scroll)
        self.container.columnsChanged.connect(self._reflow_grid)
        left_root.addWidget(self.scroll, 1)

        # Right: named reusable templates.
        self.templates = TemplatePanel(self.db)
        self.templates.saveSelectedRequested.connect(self._save_selected_as_template)
        self.templates.useTemplateRequested.connect(self._use_template)
        self.templates.exportTemplateExcelRequested.connect(self._export_template_excel)
        self.templates.importTemplateExcelRequested.connect(self._import_template_excel)
        self.templates.deleteTemplateRequested.connect(self._delete_template)

        splitter.addWidget(left)
        splitter.addWidget(self.templates)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([self._grid_pane_width, 400])
        self.setCentralWidget(splitter)

    def _build_overview(self, layout) -> None:
        welcome = QHBoxLayout()
        title = QLabel("Từ ý tưởng đến video.")
        title.setObjectName("StudioTitle")
        welcome.addWidget(title)
        welcome.addStretch()
        hint = QLabel("Sáng tạo  /  Tự động hóa  /  Xuất bản")
        hint.setObjectName("Muted")
        welcome.addWidget(hint)
        layout.addLayout(welcome)

        cards = QHBoxLayout()
        cards.setSpacing(10)
        self._overview_values = {}
        for key, label, glyph, color in [
            ("total", "TỔNG WORKFLOW", "layers", "#8b9cf7"),
            ("running", "ĐANG CHẠY", "activity", "#60a5fa"),
            ("completed", "HOÀN THÀNH", "circle-check", "#34d399"),
            ("attention", "CẦN KIỂM TRA", "circle-alert", "#fbbf24"),
        ]:
            card = QFrame()
            card.setObjectName("OverviewCard")
            box = QHBoxLayout(card)
            box.setContentsMargins(14, 12, 14, 12)
            texts = QVBoxLayout()
            texts.setSpacing(2)
            caption = QLabel(label)
            caption.setObjectName("MetricCaption")
            value = QLabel("0")
            value.setObjectName("MetricValue")
            texts.addWidget(caption)
            texts.addWidget(value)
            box.addLayout(texts, 1)
            mark = QLabel()
            mark.setPixmap(icon(glyph, color).pixmap(24, 24))
            box.addWidget(mark)
            cards.addWidget(card, 1)
            self._overview_values[key] = value
        layout.addLayout(cards)

        privacy = QFrame()
        privacy.setObjectName("PrivacyBar")
        row = QHBoxLayout(privacy)
        row.setContentsMargins(12, 8, 12, 8)
        self.background_toggle = QCheckBox("Chạy ẩn profile AI")
        self.background_toggle.setChecked(self.cfg.gpm.hide_workflow_profiles)
        self.background_toggle.setToolTip(
            "Áp dụng cho profile GPM mở mới trên Windows. Chrome máy vẫn hiện. "
            "Profile đang đăng YouTube luôn được ưu tiên hiển thị.")
        self.background_toggle.toggled.connect(self._toggle_background)
        row.addWidget(self.background_toggle)
        detail = QLabel("GPM · GPT, Claude, Gemini, Flow   /   Đăng video vẫn hiện")
        detail.setObjectName("Muted")
        row.addWidget(detail, 1)
        self.reveal_profiles_btn = QPushButton("Hiện profile")
        self.reveal_profiles_btn.setIcon(icon("eye"))
        self.reveal_profiles_btn.setToolTip("Hiện profile để đăng nhập hoặc kiểm tra; tắt chạy ẩn cho lượt mở tiếp theo")
        self.reveal_profiles_btn.clicked.connect(self._reveal_profiles)
        row.addWidget(self.reveal_profiles_btn)
        layout.addWidget(privacy)

    def _toggle_background(self, enabled: bool) -> None:
        self.cfg.gpm.hide_workflow_profiles = bool(enabled)
        save_config(self.cfg)
        if not enabled:
            backend = getattr(self.rt, "gpm", None)
            if backend is not None and hasattr(backend, "reveal_profiles"):
                backend.reveal_profiles()
        self.statusBar().showMessage(
            "Đã bật chạy ẩn cho lượt mở GPM mới." if enabled else "Đã tắt chạy ẩn và hiện lại profile.", 5000)

    def _reveal_profiles(self) -> None:
        if self.background_toggle.isChecked():
            self.background_toggle.setChecked(False)
        else:
            self._toggle_background(False)

    def _refresh_overview(self) -> None:
        if not hasattr(self, "_overview_values"):
            return
        states = [row.wf.status.value for row in self.rows.values()]
        values = {
            "total": len(states), "running": states.count("running"),
            "completed": states.count("completed"),
            "attention": sum(states.count(s) for s in ("failed", "partial", "completed_with_errors")),
        }
        for key, value in values.items():
            self._overview_values[key].setText(str(value))

    # -- items -------------------------------------------------------------
    def _load_items(self) -> None:
        items = self.db.list_items()
        if not items:
            items = [self._create_default()]
        for it in items:
            self._add_row(it)

    def _create_default(self) -> Item:
        it = Item(name="Mục mới", blocks=[Block(type=BlockType.PROMPT),
                                          Block(type=BlockType.GPT)])
        self.db.upsert_item(it)
        return it

    def _add_row(self, item: Item) -> WorkflowRow:
        row = WorkflowRow(item, self.db, self.cfg)
        row.runRequested.connect(self._run_row)
        row.rerunRequested.connect(lambda r: self._run_row(r, fresh=True))
        row.cancelRequested.connect(self._cancel_row)
        row.deleteRequested.connect(self._delete_row)
        row.duplicateRequested.connect(self._duplicate_row)
        row.markDoneRequested.connect(self._mark_row_done)
        row.graphRequested.connect(self._open_graph)
        row.saveTemplateRequested.connect(self._save_row_as_template)
        row.selectionChanged.connect(lambda _checked: self._update_batch_bar())
        self.rows[item.id] = row
        self._renumber_rows()
        self._update_batch_bar()
        return row

    def _new_item(self) -> None:
        row = self._add_row(self._create_default())
        self.scroll.ensureWidgetVisible(row)

    def _renumber_rows(self) -> None:
        self._reflow_grid()
        for index, row in enumerate(self.rows.values(), start=1):
            row.set_number(index)
        if hasattr(self, "item_count_lbl"):
            self.item_count_lbl.setText(str(len(self.rows)))

    def _reflow_grid(self) -> None:
        """Xếp lại toàn bộ thẻ theo thứ tự, trái sang phải, 4 thẻ mỗi hàng."""
        rows = list(self.rows.values())
        # takeAt chỉ gỡ khỏi layout, widget vẫn là con của container nên không
        # bị hủy hay nháy hình khi được đặt lại ngay bên dưới.
        for _ in range(self.grid.count()):
            self.grid.takeAt(0)
        for stale_row in range(self.grid.rowCount()):
            self.grid.setRowStretch(stale_row, 0)
        columns = self.container.columns
        for column in range(GRID_COLUMNS):
            self.grid.setColumnStretch(column, 1 if column < columns else 0)
        for index, row in enumerate(rows):
            self.grid.addWidget(row, index // columns, index % columns)
        used_rows = (len(rows) + columns - 1) // columns
        # Hàng đệm cuối nhận toàn bộ chiều cao thừa để các thẻ bám mép trên.
        self.grid.setRowStretch(used_rows, 1)
        # Vùng nhận thả cần đúng thứ tự này để tính chỗ chèn khi kéo thẻ.
        self.container.set_cards(rows)

    def _move_card(self, item_id: str, target: int) -> None:
        """Thả thẻ ``item_id`` vào vị trí ``target`` rồi ghi nhớ thứ tự mới.

        ``target`` đếm theo danh sách CÒN NGUYÊN (trước khi nhấc thẻ ra), nên
        khi kéo một thẻ xuống dưới thì mọi thẻ phía sau đã tự lùi lên một chỗ —
        phải trừ đi một, nếu không thẻ luôn rơi quá đích một ô.
        """
        order = list(self.rows)
        if item_id not in order:
            return
        source = order.index(item_id)
        order.pop(source)
        if source < target:
            target -= 1
        target = max(0, min(target, len(order)))
        if target == source:
            return
        order.insert(target, item_id)
        self.rows = {iid: self.rows[iid] for iid in order}
        self._renumber_rows()
        self.db.set_item_order(order)
        moved = self.rows[item_id]
        self.statusBar().showMessage(
            f"Đã chuyển '{moved.wf.name}' tới vị trí {target + 1}.", 3000)

    def _selected_rows(self) -> list[WorkflowRow]:
        return [r for r in self.rows.values() if r.is_selected()]

    def _on_select_all(self, state: int) -> None:
        checked = state == Qt.CheckState.Checked.value
        for row in self.rows.values():
            row.set_selected(checked)
        self._update_batch_bar()

    def _update_batch_bar(self) -> None:
        if not hasattr(self, "select_all"):
            return
        total = len(self.rows)
        selected = self._selected_rows()
        selected_count = len(selected)
        deletable = [r for r in selected if r.wf.status != ItemStatus.RUNNING]

        blocker = QSignalBlocker(self.select_all)
        self.select_all.setTristate(total > 0 and 0 < selected_count < total)
        if total and selected_count == total:
            self.select_all.setCheckState(Qt.CheckState.Checked)
        elif selected_count:
            self.select_all.setCheckState(Qt.CheckState.PartiallyChecked)
        else:
            self.select_all.setCheckState(Qt.CheckState.Unchecked)
        del blocker

        self.selected_lbl.setText(f"{selected_count} đã chọn")
        self.item_count_lbl.setText(str(total))
        self.delete_selected_btn.setEnabled(bool(deletable))
        self.delete_selected_btn.setText(
            f"Xóa đã chọn ({len(deletable)})" if deletable else "Xóa đã chọn")
        self.delete_selected_btn.setToolTip(
            "Mục đang chạy sẽ không bị xóa." if selected_count != len(deletable) else "")
        self.rename_selected_btn.setText(
            f"✎ Đổi tên ({selected_count})" if selected_count else "✎ Đổi tên hàng loạt")
        self.rename_selected_btn.setEnabled(total > 0)
        self.templates.set_save_enabled(selected_count == 1)
        self._refresh_overview()

    def _run_row(self, row: WorkflowRow, *, fresh: bool = False) -> bool:
        """Thả một mục vào chạy. False = chưa thả được (đã báo lý do)."""
        # Một mục đang chạy thì bấm Chạy lần nữa là mở hai executor trên cùng
        # thư mục lưu — hai lượt ghi đè lên nhau. Đây là điều duy nhất bị chặn;
        # các mục KHÁC vẫn chạy song song thoải mái.
        if row.wf.id in self._run_all_active:
            self.statusBar().showMessage(
                f"{row.wf.name} đang chạy trong lượt {self._batch_label}.", 4000)
            return False
        if not self._profile_backend_ready():
            QMessageBox.warning(
                self, "Profile",
                "Không có nguồn profile nào sẵn sàng. Hãy mở GPM hoặc bật Remote "
                "Debugging cho Chrome máy trong màn Quản lý Profile.")
            return False
        row.set_status("running")
        self.rt.submit_item(
            row.wf,
            progress=lambda ev, iid=row.wf.id: self.bridge.event.emit({**ev, "item": iid}),
            fresh=fresh)
        self.statusBar().showMessage(
            f"{'Chạy lại từ đầu' if fresh else 'Đang chạy'}: {row.wf.name}", 4000)
        self._update_batch_bar()
        return True

    def _run_selected(self) -> None:
        selected = self._selected_rows()
        if not selected:
            self.statusBar().showMessage("Chưa chọn mục nào.", 3000)
            return
        # Đi qua đúng hàng đợi của "Chạy tất cả": tick 30 mục rồi bấm Chạy mà
        # thả hết một lượt thì 30 sơ đồ cùng mở trình duyệt. Trần số mục chạy
        # cùng lúc phải áp cho cả hai nút, không riêng nút nào.
        self._start_batch(selected, skip_completed=False, label="Chạy mục chọn")

    def _items_with_completed_output(self) -> set[str]:
        """IDs whose current-name folder contains the current final output.

        Card/DB statuses are deliberately ignored: a stale ``completed`` label
        is not evidence after the user changes the name or graph contents.
        """
        try:
            items = self.db.list_items()
        except Exception:  # noqa: BLE001
            items = [row.wf for row in self.rows.values()]
        return {
            item.id for item in items
            if item_has_completed_local_output(item, self.cfg)
        }

    def _output_key(self, row: WorkflowRow) -> str:
        """Thư mục lưu của một mục, dạng so sánh được.

        Khi đã chọn "Thư mục lưu" thì đường dẫn là ``<gốc>/<tên mục>`` — hai
        mục trùng tên dùng CHUNG một thư mục. Chạy nối tiếp thì chúng ghi đè
        nhau (chuyện cũ, người dùng tự quyết), nhưng chạy song song thì hai
        tiến trình cùng ghi vào một chỗ giữa chừng — hỏng cả hai.
        """
        try:
            return str(item_output_dir(row.wf, self.cfg, platform="graph")).casefold()
        except Exception:  # noqa: BLE001 — không tính được thì coi như riêng biệt
            return row.wf.id

    def _run_all_slots(self) -> int:
        """Bao nhiêu mục được chạy cùng lúc. 0 trong cài đặt = không giới hạn."""
        limit = int(getattr(self.cfg.concurrency, "max_items", 1) or 0)
        if limit <= 0:
            return max(1, len(self.rows))
        return limit

    def _run_all(self) -> None:
        rows = list(self.rows.values())
        if not rows:
            self.statusBar().showMessage("Chưa có mục nào để chạy.", 3000)
            return
        self._start_batch(rows, skip_completed=True, label="Chạy tất cả")

    def _start_batch(self, rows, *, skip_completed: bool, label: str) -> None:
        """Xếp *rows* vào hàng đợi chạy và mở tối đa số suất cho phép."""
        if self._run_all_active or self._run_all_queue:
            self.statusBar().showMessage(
                f"{self._batch_label} đang hoạt động — các mục sẽ tiếp tục khi "
                "có suất trống.", 4000)
            return
        if not self._profile_backend_ready():
            QMessageBox.warning(
                self, "Profile",
                "Không có nguồn profile nào sẵn sàng. Hãy mở GPM hoặc bật Remote "
                "Debugging cho Chrome máy trong màn Quản lý Profile.")
            return

        # Mục đang chạy tay thì bỏ khỏi lượt này — chạy đè lên chính nó là hai
        # executor cùng ghi vào một thư mục lưu. Các mục còn lại vẫn chạy.
        queued = [row for row in rows if row.wf.status != ItemStatus.RUNNING]
        if skip_completed:
            # Completion comes from the current item name -> current output
            # folder -> final local Edit/Rename evidence. Never trust the label.
            completed_ids = self._items_with_completed_output()
            queued = [row for row in queued if row.wf.id not in completed_ids]
        if not queued:
            self.statusBar().showMessage(
                "Không có mục nào cần chạy (đã xong hoặc đang chạy).", 6000)
            return

        self._batch_label = label
        self._run_all_queue = [row.wf.id for row in queued]
        self._run_all_active = []
        self._run_all_total = len(self._run_all_queue)
        self._run_all_finished = 0
        self.rt.begin_run_all_vpn_session()
        self._pump_run_all()

    def _pump_run_all(self) -> None:
        """Lấp đầy các suất trống bằng mục kế tiếp trong hàng đợi.

        Mỗi lần một mục báo ``item_done`` là hàm này chạy lại và thả tiếp một
        mục vào chỗ vừa trống, nên đủ suất tới đâu chạy tới đó thay vì phải chờ
        cả một "đợt" xong mới sang đợt sau.
        """
        slots = self._run_all_slots()
        started: list[str] = []
        # Hai mục CÙNG THƯ MỤC LƯU (thư mục lưu là <gốc>/<tên mục>, nên hai mục
        # trùng tên là trùng thư mục) tuyệt đối không được chạy cùng lúc: chúng
        # sẽ ghi đè kết quả của nhau ngay giữa chừng. Chạy nối tiếp thì vẫn là
        # chuyện của người dùng, nhưng chạy chồng lên nhau là do mình gây ra.
        busy_folders = {self._output_key(self.rows[item_id])
                        for item_id in self._run_all_active
                        if item_id in self.rows}
        deferred: list[str] = []

        while self._run_all_queue and len(self._run_all_active) < slots:
            item_id = self._run_all_queue.pop(0)
            row = self.rows.get(item_id)
            if row is None:
                self._run_all_finished += 1
                continue

            folder = self._output_key(row)
            if folder in busy_folders:
                deferred.append(item_id)
                self.statusBar().showMessage(
                    f"«{row.wf.name}» dùng chung thư mục lưu với một mục đang "
                    "chạy — để chạy sau cho khỏi ghi đè lên nhau.", 8000)
                continue

            # Re-check the disk at the exact moment of submission. The item may
            # have completed after the queue was built.
            if item_id in self._items_with_completed_output():
                row.set_status(ItemStatus.COMPLETED.value)
                self._run_all_finished += 1
                continue

            if not self._profile_backend_ready():
                # Mục bị hoãn cũng thuộc phần "chưa chạy", và nhãn "Xếp hàng"
                # của chúng phải được gỡ như mọi mục còn lại trong hàng đợi.
                self._run_all_queue[:0] = deferred
                remaining = len(self._run_all_queue) + 1
                self._clear_run_queue()
                if not self._run_all_active:
                    self._finish_run_all(aborted=True)
                QMessageBox.warning(
                    self, "Profile",
                    f"GPM Login đã offline. Đã dừng Chạy tất cả, còn {remaining} "
                    "mục chưa chạy.")
                return

            # Ghi tên vào danh sách đang chạy SAU khi thả thành công: ghi trước
            # thì chính ``_run_row`` thấy mục đã "đang chạy" và từ chối nó.
            if not self._run_row(row):
                self._run_all_queue.insert(0, item_id)
                break
            self._run_all_active.append(item_id)
            busy_folders.add(folder)
            started.append(row.wf.name)

        # Mục bị hoãn vì trùng thư mục quay lại ĐẦU hàng đợi: nó vẫn là mục ưu
        # tiên nhất, chỉ là chưa tới lượt an toàn của nó.
        if deferred:
            self._run_all_queue[:0] = deferred

        # Thẻ còn xếp hàng phải NÓI ra là nó đang xếp hàng. Không có nhãn này
        # thì trong lưới, mục đang chờ tới lượt nhìn y hệt mục chưa ai đụng tới.
        for item_id in self._run_all_queue:
            row = self.rows.get(item_id)
            if row is not None:
                row.set_status("queued")

        if started:
            done = self._run_all_finished
            root = (self.cfg.folders.output_root or "").strip()
            where = f" — lưu vào {root}\\<tên mục>" if root else ""
            self.statusBar().showMessage(
                f"{self._batch_label}: {len(self._run_all_active)} mục đang chạy, "
                f"{done}/{self._run_all_total} xong, "
                f"{len(self._run_all_queue)} đang chờ{where}")
            return

        if not self._run_all_active:
            # Không thả được mục nào VÀ cũng không còn mục nào đang chạy. Nếu
            # hàng đợi vẫn còn thì sẽ không có ``item_done`` nào tới đánh thức
            # nó nữa — kết thúc lượt, đừng để hàng đợi treo im lặng.
            self._finish_run_all(aborted=bool(self._run_all_queue))

    def _clear_run_queue(self) -> None:
        """Bỏ hàng đợi và TRẢ LẠI nhãn thật cho những thẻ đang mang "Xếp hàng".

        Nhãn đó chỉ là nhãn tạm, không có trong CSDL; bỏ hàng đợi mà không gỡ
        nó là để lại một thẻ nói dối cho tới lần mở app sau.
        """
        for item_id in self._run_all_queue:
            row = self.rows.get(item_id)
            if row is not None:
                row.set_status(row.wf.status.value)
        self._run_all_queue.clear()

    def _finish_run_all(self, *, aborted: bool = False) -> None:
        total = self._run_all_total
        label = self._batch_label
        self._clear_run_queue()
        self._run_all_active = []
        self._run_all_total = 0
        self._run_all_finished = 0
        self.rt.end_run_all_vpn_session()
        if aborted:
            return
        self.statusBar().showMessage(
            f"{label}: đã chạy xong {total} mục." if total
            else "Đã chạy xong tất cả mục.", 6000)

    def _stop_all(self) -> None:
        """Dừng mọi mục đang chạy và xoá phần còn lại trong hàng đợi.

        Trước đây muốn dừng một loạt 30 mục thì phải bấm Dừng trên từng thẻ,
        mà mỗi lần một mục dừng là hàng đợi lại thả mục kế tiếp vào chạy — coi
        như không dừng được. Nút này xoá hàng đợi TRƯỚC rồi mới hủy.
        """
        queued = len(self._run_all_queue)
        self._clear_run_queue()
        running = [row for row in self.rows.values()
                   if row.wf.status == ItemStatus.RUNNING]
        for row in running:
            self._cancel_row(row)
        if not running:
            self._finish_run_all(aborted=True)
        self.statusBar().showMessage(
            f"Đã dừng {len(running)} mục đang chạy" +
            (f" và bỏ {queued} mục đang chờ." if queued else "."), 8000)

    def _cancel_row(self, row: WorkflowRow) -> None:
        self.rt.cancel_item(row.wf.id)
        row.set_status("cancelled")
        self._update_batch_bar()

    def _remove_row_widget(self, row: WorkflowRow) -> None:
        editor = self._editors.pop(row.wf.id, None)
        self._event_history.pop(row.wf.id, None)
        if editor is not None:
            editor.close()
        self.rows.pop(row.wf.id, None)
        row.setParent(None)
        row.deleteLater()
        self._renumber_rows()
        self._update_batch_bar()

    def _delete_row(self, row: WorkflowRow) -> None:
        if row.wf.status == ItemStatus.RUNNING:
            QMessageBox.information(self, "Đang chạy", "Hãy hủy mục này trước khi xóa.")
            return
        if QMessageBox.question(self, "Xóa mục", f"Xóa '{row.wf.name}'?") != QMessageBox.Yes:
            return
        self.db.delete_item(row.wf.id)
        self._remove_row_widget(row)

    def _delete_selected(self) -> None:
        selected = self._selected_rows()
        deletable = [r for r in selected if r.wf.status != ItemStatus.RUNNING]
        skipped = len(selected) - len(deletable)
        if not deletable:
            return
        msg = f"Xóa {len(deletable)} mục đã chọn?"
        if skipped:
            msg += f"\n\n{skipped} mục đang chạy sẽ được giữ lại."
        if QMessageBox.question(self, "Xóa hàng loạt", msg) != QMessageBox.Yes:
            return
        for row in list(deletable):
            self.db.delete_item(row.wf.id)
            self._remove_row_widget(row)
        self.statusBar().showMessage(f"Đã xóa {len(deletable)} mục.", 3500)

    def _mark_row_done(self, row: WorkflowRow) -> None:
        """Ghi dấu "mục này xong rồi" từ file đang có, cho thư mục cũ.

        Bằng chứng hoàn tất được dò lại theo tên mục hiện tại và theo những
        node đích của sơ đồ; mục chạy xong từ bản cũ (chưa có dấu) vì thế bị
        "Chạy tất cả" chạy lại. Đây là chỗ người dùng nói "tôi biết nó xong",
        chứ app vẫn không tự suy ra từ trạng thái thẻ.
        """
        from app.engine.item_completion import mark_item_completed
        ok, message = mark_item_completed(row.wf, self.cfg)
        if ok:
            row.set_status(ItemStatus.COMPLETED.value)
            row.wf.status = ItemStatus.COMPLETED
            self.db.upsert_item(row.wf)
            self.statusBar().showMessage(f"{row.wf.name}: {message}", 5000)
        else:
            QMessageBox.information(self, "Chưa đánh dấu được", message)

    def _rename_selected(self) -> None:
        """Đổi tên hàng loạt theo kênh đăng; không tick gì thì áp cho tất cả."""
        rows = self._selected_rows() or list(self.rows.values())
        if not rows:
            return
        from app.ui.rename_dialog import RenameItemsDialog
        dialog = RenameItemsDialog(
            [row.wf for row in rows], self.db.list_profiles(), self.db, self.cfg,
            running_ids=self.rt.running_items(), parent=self)
        if not dialog.exec():
            return
        # DB đã đổi; thẻ trên lưới đang giữ đối tượng Item cũ nên nạp lại tên.
        names = {item.id: item.name for item in self.db.list_items()}
        for row in self.rows.values():
            fresh = names.get(row.wf.id)
            if fresh and fresh != row.wf.name:
                row.wf.name = fresh
                row.name.setText(fresh)
        summary = dialog.result_summary
        if summary is None:
            return
        message = f"Đã đổi tên {summary.renamed} mục"
        if summary.moved:
            message += f", dời {summary.moved} thư mục kết quả"
        self.statusBar().showMessage(message + ".", 5000)
        if summary.errors:
            QMessageBox.warning(self, "Đổi tên hàng loạt",
                                chr(10).join(summary.errors[:12]))

    def _duplicate_row(self, row: WorkflowRow) -> None:
        src = row.wf
        idmap: dict[str, str] = {}
        blocks: list[Block] = []
        for b in src.blocks:
            nb = Block(type=b.type, enabled=b.enabled,
                       params=copy.deepcopy(b.params), x=b.x, y=b.y)
            idmap[b.id] = nb.id
            blocks.append(nb)
        edges = [Edge(source=idmap[e.source], target=idmap[e.target],
                      source_port=e.source_port, target_port=e.target_port)
                 for e in src.edges if e.source in idmap and e.target in idmap]
        clone = Item(name=src.name + " (bản sao)", blocks=blocks, edges=edges,
                     retry_policy=src.retry_policy.model_copy(deep=True))
        self.db.upsert_item(clone)
        new_row = self._add_row(clone)
        self.scroll.ensureWidgetVisible(new_row)

    def _open_graph(self, row: WorkflowRow) -> None:
        ed = self._editors.get(row.wf.id)
        if ed is not None:
            ed.raise_()
            ed.activateWindow()
            return
        ed = GraphEditor(row.wf, self.db, self.cfg, self)
        self._editors[row.wf.id] = ed
        for event in self._event_history.get(row.wf.id, []):
            ed.handle_engine_event(event)
        ed.runRequested.connect(lambda _it, r=row: self._run_row(r))
        ed.finished.connect(lambda _res, iid=row.wf.id, r=row: self._on_graph_closed(iid, r))
        ed.show()

    def _on_graph_closed(self, item_id: str, row: WorkflowRow) -> None:
        self._editors.pop(item_id, None)
        row.refresh_blocks()

    # -- graph templates ---------------------------------------------------
    def _save_selected_as_template(self) -> None:
        selected = self._selected_rows()
        if len(selected) != 1:
            self.statusBar().showMessage("Chọn đúng 1 mục để lưu thành mẫu.", 3000)
            return
        self._save_row_as_template(selected[0])

    def _save_row_as_template(self, row: WorkflowRow) -> None:
        dlg = SaveTemplateDialog(row.wf, self)
        if not dlg.exec():
            return
        name = dlg.template_name()
        if not name:
            return
        keep_ids = dlg.kept_block_ids()

        existing = self.db.get_template_by_name(name)
        if existing is not None:
            if QMessageBox.question(
                    self, "Ghi đè mẫu",
                    f"Mẫu '{name}' đã tồn tại. Ghi đè bằng sơ đồ hiện tại?") != QMessageBox.Yes:
                return
            tpl = template_from_item(
                row.wf, name, keep_block_ids=keep_ids,
                template_id=existing.id, created_at=existing.created_at)
        else:
            tpl = template_from_item(row.wf, name, keep_block_ids=keep_ids)
        self.db.upsert_template(tpl)
        self.templates.refresh()
        kept = dlg.kept_content_count()
        detail = (f"giữ nguyên dữ liệu của {kept} node đã tích"
                  if kept else "không lưu prompt/tệp/ảnh đầu vào")
        self.statusBar().showMessage(f"Đã lưu mẫu '{name}' — {detail}.", 4500)

    def _use_template(self, template) -> None:
        item = item_from_template(template)
        self.db.upsert_item(item)
        row = self._add_row(item)
        self.scroll.ensureWidgetVisible(row)
        self.statusBar().showMessage(f"Đã tạo 1 mục mới từ mẫu '{template.name}'.", 3500)

    def _export_template_excel(self, template) -> None:
        default_name = safe_excel_filename(template.name)
        path, _ = QFileDialog.getSaveFileName(
            self, f"Tải Excel mẫu — {template.name}", default_name, "Excel (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            # Tên profile để dòng thông số hiện "Kênh ABC" thay vì một dãy uuid.
            try:
                profile_names = {p.id: p.name for p in self.db.list_profiles()}
            except Exception:  # noqa: BLE001 - không có profile thì vẫn xuất được
                profile_names = {}
            export_template_excel(template, path, profile_names)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Tạo Excel mẫu", f"Không tạo được Excel:\n{exc}")
            return
        self.statusBar().showMessage(
            f"Đã tạo Excel riêng cho mẫu '{template.name}': {path}", 6000)
        QMessageBox.information(
            self, "Excel mẫu đã sẵn sàng",
            "Đã tạo file Excel.\n\n"
            "• Sheet NHAP_DU_LIEU — DÒNG 2 ghi sẵn thông số mẫu đang cài (chỉ để "
            "xem, không tạo mục), gõ dữ liệu từ DÒNG 3, mỗi dòng = 1 mục mới.\n"
            "• Bảng chỉ giữ vài ô thật sự đổi theo từng mục: Prompt, tệp truyền "
            "vào, GPT ra ảnh hay .txt, kênh/giờ đăng/nhãn AI của node Đăng YouTube, "
            "nhân vật Flow.\n"
            "• Ô trống = giữ đúng thông số đã cài trong mẫu.\n"
            "• Sheet HUONG_DAN: giải thích từng cột, kèm bảng ĐẦY ĐỦ thông số của "
            "mọi node trong mẫu (model, giọng đọc, encoder…).")

    def _import_template_excel(self, template) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, f"Tạo hàng loạt từ Excel — {template.name}", "", "Excel (*.xlsx)")
        if not path:
            return
        try:
            try:
                known_profiles = {p.id: p.name for p in self.db.list_profiles()}
            except Exception:  # noqa: BLE001 - không đọc được thì bỏ qua bước kiểm
                known_profiles = None
            with busy_cursor():
                items = items_from_template_excel(template, path, known_profiles)
        except TemplateExcelError as exc:
            QMessageBox.warning(self, "Excel chưa hợp lệ", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Nhập Excel", f"Không đọc được Excel:\n{exc}")
            return

        # Persist only after the entire workbook has validated successfully.
        created_rows = []
        try:
            for item in items:
                self.db.upsert_item(item)
                created_rows.append(self._add_row(item))
        except Exception as exc:  # noqa: BLE001
            # Best-effort rollback if persistence/UI creation fails mid-way.
            for row in list(created_rows):
                try:
                    self.db.delete_item(row.wf.id)
                    self._remove_row_widget(row)
                except Exception:
                    pass
            for item in items[len(created_rows):]:
                try:
                    self.db.delete_item(item.id)
                except Exception:
                    pass
            QMessageBox.critical(self, "Tạo mục từ Excel", f"Không tạo được các mục:\n{exc}")
            return

        if created_rows:
            self.scroll.ensureWidgetVisible(created_rows[0])
        self.statusBar().showMessage(
            f"Đã tạo {len(items)} mục từ Excel của mẫu '{template.name}'.", 6000)
        QMessageBox.information(
            self, "Tạo từ Excel hoàn tất",
            f"Đã sinh {len(items)} mục.\nMỗi dòng dữ liệu trong Excel tương ứng đúng 1 mục.")

    def _delete_template(self, template) -> None:
        if QMessageBox.question(
                self, "Xóa mẫu", f"Xóa mẫu sơ đồ '{template.name}'?") != QMessageBox.Yes:
            return
        self.db.delete_template(template.id)
        self.templates.refresh()
        self.statusBar().showMessage(f"Đã xóa mẫu '{template.name}'.", 3000)

    # -- engine events -----------------------------------------------------
    def _on_event(self, ev: dict) -> None:
        item_id = ev.get("item")
        if item_id == "__nurture__":
            self._on_nurture_event(ev)
            return
        if item_id:
            if ev.get("type") == "item_start":
                self._event_history[item_id] = []
            history = self._event_history.setdefault(item_id, [])
            history.append(dict(ev))
            # Progress callbacks can be chatty during long renders. Preserve
            # task/result events and a generous recent tail without unbounded RAM.
            if len(history) > 5000:
                del history[:1000]
        editor = self._editors.get(item_id)
        if editor is not None:
            editor.handle_engine_event(ev)

        row = self.rows.get(item_id)
        if not row:
            return
        t = ev.get("type")
        if t == "item_start":
            row.set_status("running")
        elif t == "node_resume":
            # Nói rõ đã tận dụng được gì, để không ai tưởng app bỏ sót việc.
            platform = str(ev.get("platform", "")).upper()
            self.statusBar().showMessage(
                f"{platform} · {row.wf.name}: chạy tiếp — đã có sẵn "
                f"{ev.get('reused', 0)}/{ev.get('total', 0)}, còn "
                f"{ev.get('todo', 0)} phải chạy.", 10000)
        elif t == "graph_node_skipped":
            platform = str(ev.get("platform") or "NODE").upper()
            self.statusBar().showMessage(
                f"{platform} · {row.wf.name}: không chạy lại — node phía sau "
                "đã có đủ kết quả.", 8000)
        elif t == "stage_start":
            row.set_status("running")
            platform = str(ev.get("platform", "")).upper()
            total = ev.get("total", 0)
            todo = ev.get("todo")
            workers = ev.get("workers")
            on = f" trên {workers} profile" if workers and workers > 1 else ""
            scope = (f"{todo}/{total} đầu vào còn thiếu"
                     if todo is not None and todo != total
                     else f"{total} đầu vào")
            self.statusBar().showMessage(
                f"Đang chạy {platform} ({scope}){on}, "
                "các node đã đủ đầu vào vẫn chạy song song…")
        elif t == "stage_done":
            platform = str(ev.get("platform", "")).upper()
            total = ev.get("total", 0)
            if ev.get("skipped"):
                self.statusBar().showMessage(
                    f"{platform} đã có đủ {total} kết quả từ lần chạy trước → bỏ qua.",
                    8000)
            else:
                self.statusBar().showMessage(
                    f"{platform} đã xong ({total} kết quả), đang mở các node vừa đủ dữ liệu…")
        elif t == "graph_input_retry":
            platform = str(ev.get("platform") or "AI").upper()
            attempt = ev.get("attempt") or 1
            maximum = ev.get("max_attempts") or 1
            error = re.sub(r"\s+", " ", str(ev.get("error") or "")).strip()
            self.statusBar().showMessage(
                f"{row.wf.name}: đầu ra sai định dạng → đang tự chạy lại "
                f"{platform} ({attempt}/{maximum}) · {error[:140]}", 12000)
        elif t == "flow_progress":
            done, total = ev.get("completed"), ev.get("total")
            if total:
                self.statusBar().showMessage(
                    f"FLOW · {row.wf.name}: đã tải {done}/{total} media…", 8000)
        elif t in ("flow_redistribute", "flow_handoff"):
            # A profile failed or got stuck: its prompts were split across the
            # profiles that are free, so say so instead of looking frozen.
            profile = str(ev.get("profile") or "?")
            count = ev.get("count") or 0
            self.statusBar().showMessage(
                f"FLOW · {row.wf.name}: [{profile}] nhường {count} prompt cho "
                "các profile đang rảnh chạy tiếp…", 10000)
        elif t == "flow_bad_media":
            # Ảnh/video tải về quá nhỏ = hàng lỗi. File đã bị xoá và số của nó
            # quay lại hàng chờ, nên nói rõ thay vì để tiến độ tự nhiên tụt lùi.
            count = ev.get("count") or 0
            numbers = list(ev.get("numbers") or [])[:8]
            self.statusBar().showMessage(
                f"FLOW · {row.wf.name}: {count} media hỏng (< "
                f"{ev.get('min_kb') or '?'} KB) đã xoá, chạy lại {numbers}…",
                10000)
        elif t == "flow_recovery_round":
            # Lô chính xong mà còn thiếu: node bước vào vòng chạy lại. Nói rõ
            # đang ở vòng mấy, nếu không thì 20 giây chờ đóng/mở profile trông
            # y hệt lúc treo.
            missing = ev.get("missing") or 0
            self.statusBar().showMessage(
                f"FLOW · {row.wf.name}: vòng chạy lại #{ev.get('round') or 1} — "
                f"còn {missing} media thiếu (lọc={len(ev.get('filtered') or [])}, "
                f"404={len(ev.get('not_found') or [])}, "
                f"hạ tầng={len(ev.get('exhausted') or [])})…", 12000)
        elif t == "flow_profiles_reset":
            wait = ev.get("wait_seconds") or 0
            self.statusBar().showMessage(
                f"FLOW · {row.wf.name}: đã đóng {ev.get('closed') or 0} profile "
                f"Flow, chờ {wait:.0f}s rồi mở lại để chạy phần còn thiếu…",
                12000)
        elif t in ("flow_safe_rewrite_start", "flow_safe_rewrite_applied"):
            count = ev.get("count") or 0
            verb = ("đang nhờ GPT viết lại" if t == "flow_safe_rewrite_start"
                    else "đã nạp bản GPT viết lại cho")
            self.statusBar().showMessage(
                f"FLOW · {row.wf.name}: {verb} {count} prompt bị chặn/404 "
                f"(vòng {ev.get('round') or 1})…", 12000)
        elif t == "flow_profile_idle":
            profile = str(ev.get("profile") or "?")
            self.statusBar().showMessage(
                f"FLOW · {row.wf.name}: [{profile}] hết việc → đã đóng profile "
                "cho nhẹ máy.", 8000)
        elif t == "edit_progress":
            # A render can run for many minutes; keep saying it is alive.
            stage = str(ev.get("stage") or "render")
            percent = ev.get("percent")
            if stage == "plan":
                detail = (
                    f"kế hoạch {ev.get('width')}×{ev.get('height')} · "
                    f"{ev.get('fps')} FPS · {str(ev.get('encoder') or '?').upper()}")
            elif stage == "retry_nvenc":
                detail = (
                    f"NVENC lỗi ở {ev.get('failed_percent', '?')}% · "
                    "đang thử lại NVENC")
            elif stage == "fallback_x264":
                detail = (
                    f"NVENC vẫn lỗi ở {ev.get('failed_percent', '?')}% · "
                    "chuyển CPU veryfast")
            elif stage == "checkpoint_plan":
                detail = (f"chia {ev.get('scenes', '?')} cảnh thành "
                          f"{ev.get('chunks', '?')} checkpoint")
            elif stage == "checkpoint":
                action = "dùng lại" if ev.get("reused") else "đã lưu"
                detail = (f"checkpoint {ev.get('done', 0)}/{ev.get('total', '?')} · "
                          f"{action} · render {ev.get('percent', 0)}%")
            elif stage == "retry_checkpoint":
                detail = (f"checkpoint {ev.get('chunk', '?')}/{ev.get('chunks', '?')} "
                          "lỗi · chỉ chạy lại đoạn này")
            elif stage == "fallback_checkpoint":
                detail = (f"checkpoint {ev.get('chunk', '?')}/{ev.get('chunks', '?')} "
                          "· CPU veryfast riêng đoạn này")
            elif stage == "assemble":
                action = ("nối video" if ev.get("step") == "concat" else
                          "ghép audio")
                detail = f"{action} · {ev.get('percent', '?')}%"
            else:
                detail = (f"{stage} {int(percent)}%"
                          if isinstance(percent, (int, float)) else stage)
            self.statusBar().showMessage(f"EDIT · {row.wf.name}: {detail}…", 8000)
        elif t == "item_done":
            row.set_status(
                ev.get("status", ItemStatus.COMPLETED.value),
                error=ev.get("error"), step=ev.get("step"))
            if ev.get("error"):
                failed_step = str(ev.get("step") or "Không rõ bước")
                self.statusBar().showMessage(
                    f"⚠ {row.wf.name} · {failed_step}: {ev['error']}", 15000)

            # Một mục xong là một suất trống ra: thả ngay mục kế tiếp vào đó.
            # Không đợi cả đợt, nên mục ngắn không bị mục dài giữ chân.
            if row.wf.id in self._run_all_active:
                self._run_all_active.remove(row.wf.id)
                self._run_all_finished += 1
                QTimer.singleShot(0, self._pump_run_all)
        row.refresh_counts()
        self._update_batch_bar()

    def _on_nurture_event(self, ev: dict) -> None:
        """Việc nuôi kênh chỉ báo ở thanh trạng thái — nó không thuộc mục nào."""
        kind = ev.get("type")
        profile = str(ev.get("profile") or "?")
        if kind == "nurture_session_start":
            self.statusBar().showMessage(
                f"🌱 Nuôi kênh · {profile}: bắt đầu phiên ({ev.get('videos')} video)…",
                8000)
        elif kind == "nurture_video":
            what = "đã comment" if ev.get("commented") else "đã xem"
            self.statusBar().showMessage(
                f"🌱 {profile}: {what} — {str(ev.get('title') or '')[:60]}", 8000)
        elif kind == "nurture_session_done":
            self.statusBar().showMessage(
                f"🌱 {profile}: xong phiên — xem {ev.get('watched')} video, "
                f"comment {ev.get('commented')}.", 10000)
        elif kind == "nurture_keywords_batch":
            # Cả nhóm kênh sắp chạy xin từ khoá bằng MỘT lượt gọi Groq.
            self.statusBar().showMessage(
                f"🌱 Nuôi kênh: xin từ khoá cho {ev.get('channels')} kênh trong "
                f"1 lượt gọi ({ev.get('per_channel')} cụm/kênh)…", 8000)
        elif kind == "nurture_error":
            self.statusBar().showMessage(f"⚠ Nuôi kênh · {profile}: {ev.get('error')}",
                                         12000)

    # -- save folder -------------------------------------------------------
    def _update_root_label(self) -> None:
        root = (self.cfg.folders.output_root or "").strip()
        if root:
            self._root_lbl.setText(f"📁  {root}\\<tên mục>")
            self._root_lbl.setToolTip(f"Mỗi mục lưu vào: {root}\\<tên mục>")
        else:
            self._root_lbl.setText("📁  Thư mục mặc định")
            self._root_lbl.setToolTip(
                "Chưa chọn thư mục lưu — kết quả vào thư mục mặc định của từng nền tảng.")

    def _pick_root_folder(self) -> None:
        start = (self.cfg.folders.output_root or self.cfg.folders.base or "").strip()
        path = QFileDialog.getExistingDirectory(self, "Chọn thư mục lưu kết quả", start)
        if not path:
            return
        self.cfg.folders.output_root = path
        try:
            save_config(self.cfg)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Lưu cài đặt", f"Không lưu được cấu hình: {exc}")
        self._update_root_label()
        self.statusBar().showMessage(f"Đã chọn thư mục lưu: {path}", 4000)

    # -- misc --------------------------------------------------------------
    def _sync_profiles(self) -> None:
        try:
            with busy_cursor():
                profs = self.rt.pm.sync()
            self.statusBar().showMessage(f"Đồng bộ {len(profs)} profile.", 4000)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Đồng bộ", f"Lỗi đồng bộ profile: {exc}")

    def _open_profiles(self) -> None:
        from .profile_panel import ProfilePanel
        ProfilePanel(self.rt.pm, self.rt.db, self.cfg, self).exec()

    def _open_nurture(self) -> None:
        """Mở ô Nuôi kênh. Không modal: nó chạy song song nên người dùng vẫn
        phải bấm chạy mục, sửa sơ đồ bình thường trong lúc nó đang nuôi."""
        panel = getattr(self, "_nurture_panel", None)
        if panel is not None and panel.isVisible():
            panel.raise_()
            panel.activateWindow()
            return
        from .nurture_panel import NurturePanel
        self.rt.nurture.progress = lambda ev: self.bridge.event.emit(
            {**ev, "item": "__nurture__"})
        self._nurture_panel = NurturePanel(self.rt, self)
        self._nurture_panel.show()

    def _open_youtube_queue(self) -> None:
        """Mở hàng đợi đăng. Không modal: vòng đăng vẫn chạy nền như thường."""
        panel = getattr(self, "_queue_panel", None)
        if panel is not None and panel.isVisible():
            panel.raise_()
            panel.activateWindow()
            return
        from .youtube_queue_panel import YoutubeQueuePanel
        self._queue_panel = YoutubeQueuePanel(self.rt, self)
        self._queue_panel.show()

    def _open_git(self) -> None:
        """Mở bảng Git. Không modal: một lượt push mất vài chục giây, và không
        có lý do gì để chặn người dùng sửa sơ đồ trong lúc đó."""
        panel = getattr(self, "_git_panel", None)
        if panel is not None and panel.isVisible():
            panel.raise_()
            panel.activateWindow()
            return
        from .git_panel import GitPanel
        self._git_panel = GitPanel(self.cfg, self)
        # Đẩy từ trong bảng cũng phải làm chip ngoài này tươi lại ngay, không
        # đợi hết nhịp 20 giây.
        self._git_panel.pushed.connect(self.git_chip.refresh)
        self._git_panel.show()

    # -- Git ---------------------------------------------------------------
    def _refresh_git(self) -> None:
        """Nhịp riêng cho chip Git — CHỈ đọc trạng thái, không đẩy gì cả.

        Cố ý không có nhịp tự đẩy nào: đẩy lên mạng là việc nhìn thấy được từ
        bên ngoài, chỉ xảy ra khi người dùng bấm nút. Chip này chỉ có mỗi việc
        nói cho biết còn bao nhiêu thứ chưa sao lưu.
        """
        now = time.monotonic()
        if now - self._git_status_at >= max(5.0, float(self.cfg.git.status_seconds)):
            self._git_status_at = now
            self.git_chip.refresh()

    def _push_git_now(self) -> None:
        """Người dùng vừa bấm ⬆ Đẩy — đường DUY NHẤT dẫn tới một lượt push."""
        if self._git_worker is not None and self._git_worker.isRunning():
            return
        if not self.cfg.git.remote_url.strip():
            self._open_git()          # chưa khai kho thì mở bảng để nhập
            return
        self.git_chip.set_busy(True)
        self.statusBar().showMessage("Đang đẩy lên Git…", 8000)
        worker = GitWorker("", push=True, cfg=self.cfg, parent=self)
        worker.progress.connect(lambda text: self.statusBar().showMessage(text, 8000))
        worker.finished_ok.connect(self._git_push_done)
        worker.failed.connect(self._git_push_failed)
        self._git_worker = worker
        worker.start()

    def _git_push_done(self, log: str) -> None:
        self._git_worker = None
        self.git_chip.set_busy(False)
        self.git_chip.refresh()
        last = next((line for line in reversed(log.splitlines()) if line.strip()),
                    "Đã đẩy lên Git.")
        self.statusBar().showMessage(last, 6000)

    def _git_push_failed(self, message: str) -> None:
        self._git_worker = None
        self.git_chip.set_busy(False)
        self.git_chip.refresh()
        first = message.splitlines()[0] if message else "Đẩy lên Git thất bại."
        self.statusBar().showMessage("Git: " + first, 12000)
        QMessageBox.critical(self, "Đẩy lên Git thất bại", message)

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.cfg, self)
        if dlg.exec():
            self.setStyleSheet(build_stylesheet(self.cfg.ui))
            self._refresh_action_icons()
            with QSignalBlocker(self.background_toggle):
                self.background_toggle.setChecked(self.cfg.gpm.hide_workflow_profiles)
            if not self.cfg.gpm.hide_workflow_profiles:
                self._toggle_background(False)
            try:
                self.rt.pm.reclassify_all()
            except Exception:  # noqa: BLE001
                pass
            # Key Groq có nhớ đệm; vừa đổi nguồn key xong mà vòng nuôi vẫn xài
            # bản cũ thì người dùng sẽ tưởng cài đặt không ăn.
            try:
                self.rt.nurture.groq.resolve_keys(refresh=True)
            except Exception:  # noqa: BLE001
                pass
            self.statusBar().showMessage("Đã lưu cài đặt.", 3000)

    def _set_gpm_label(self, online: bool | None) -> None:
        """Đèn GPM: chấm màu + chữ, và cả con chip đổi tông theo trạng thái."""
        palette = theme.active_palette()
        if online is None:
            color, text = palette["dim"], "đang hỏi…"
        elif online:
            color, text = "#22c55e", "online"
        else:
            color, text = "#ef4444", "offline"
        self._gpm_lbl.setText(f"<span style='color:{color}'>●</span>&nbsp; GPM {text}")
        self._gpm_lbl.setStyleSheet(
            f"color:{theme.mix(color, palette['fg'], 0.55)};"
            f"background:{theme.mix(color, palette['bg'], 0.13)};"
            f"border:1px solid {theme.mix(color, palette['bg'], 0.40)};"
            "border-radius:9px; padding:2px 10px;")
        self._gpm_lbl.setToolTip(
            "Trạng thái kết nối tới GPM Login — mọi node chạy trình duyệt đều "
            "cần nó bật.")

    def _profile_backend_ready(self) -> bool:
        """Runtime compatibility while accepting GPM or native Chrome.

        Small test/embedding runtimes from older builds expose only
        ``gpm_online``; the real Runtime exposes the combined readiness check.
        """
        combined = getattr(self.rt, "profile_backend_ready", None)
        if callable(combined):
            return bool(combined())
        return bool(self.rt.gpm_online())

    def _refresh_gpm(self) -> None:
        """Đọc kết quả ping lượt trước rồi đặt lượt mới — không chờ ai cả.

        Chỉ có tối đa một lần hỏi đang bay: GPM treo thì lượt tick sau thấy nó
        chưa xong và bỏ qua, thay vì xếp hàng thêm một lần hỏi nữa.
        """
        probe = self._gpm_probe
        if probe is not None:
            if not probe.done():
                return
            self._gpm_probe = None
            try:
                self._set_gpm_label(bool(probe.result()))
            except Exception:  # noqa: BLE001
                self._set_gpm_label(False)
        try:
            self._gpm_probe = self._gpm_pool.submit(self.rt.gpm_online)
        except RuntimeError:
            self._gpm_probe = None      # cửa sổ đang đóng, pool đã tắt

    def _tick(self) -> None:
        self._refresh_overview()
        for row in self.rows.values():
            if row.wf.status in (ItemStatus.RUNNING,):
                row.refresh_counts()
        self._refresh_gpm()
        self._refresh_threads_label()
        self._refresh_git()

    def _refresh_threads_label(self) -> None:
        """Chip "đang chạy gì": ``GPT 3 · Claude 5/5 · Voice 1 (chờ 2)``.

        Đọc thẳng từ van của Runtime nên nó là sự thật, không phải ước lượng
        theo số thẻ. Không có van (runtime rút gọn trong test) thì ẩn chip đi.
        """
        gate = getattr(self.rt, "node_gate", None)
        load = gate.load() if gate is not None else {}
        if not load:
            self._threads_lbl.setVisible(False)
            return

        from app.engine.concurrency import node_limit
        from app.nodes import registry

        # Nhãn đẹp cho từng khoá trần: "flow" -> "Flow công cụ + Flow Fast" là
        # quá dài cho thanh trạng thái, nên lấy nhãn của node đầu tiên trong họ.
        names: dict[str, str] = {}
        limits: dict[str, int] = {}
        for spec in registry.all_specs():
            key = spec.concurrency_key or spec.family or spec.type
            names.setdefault(key, spec.label)
            if key not in limits:
                limits[key] = node_limit(spec.type, self.cfg)[1]

        parts = []
        for key in sorted(load):
            running, waiting = load[key]
            limit = limits.get(key, 0)
            text = f"{names.get(key, key)} {running}"
            if limit:
                text += f"/{limit}"
            if waiting:
                text += f" (chờ {waiting})"
            parts.append(text)
        self._threads_lbl.setText("⚙  " + " · ".join(parts))
        self._threads_lbl.setToolTip(
            "Số node đang chạy trên toàn app, cộng dồn mọi mục. "
            "Sửa trần ở Cài đặt → Số luồng.")
        self._threads_lbl.setVisible(True)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        try:
            self._gpm_pool.shutdown(wait=False, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass
        # Một lượt đẩy đang bay thì chờ nó xong: tắt app giữa ``git push`` để
        # lại kho khoá dở (.git/index.lock) và lần mở sau báo lỗi khó hiểu.
        worker = self._git_worker
        if worker is not None and worker.isRunning():
            worker.wait(30_000)
        try:
            self.git_chip.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.rt.shutdown()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)
