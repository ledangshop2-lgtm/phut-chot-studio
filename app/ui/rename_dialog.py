"""Hộp thoại "Đổi tên hàng loạt" — đặt lại tên mục theo kênh đăng + ngày.

Luật đặt tên nằm ở ``app/core/rename_items.py``; ở đây chỉ có bảng xem trước và
mấy ô chọn. Bảng xem trước là phần chính:
đổi tên hàng loạt mà không nhìn thấy trước kết quả thì không ai dám bấm.
"""
from __future__ import annotations

import datetime as dt

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from app.core.rename_items import (
    DATE_CHOICES, DEFAULT_DATE_FORMAT, apply_renames, plan_renames,
)


class RenameItemsDialog(QDialog):
    def __init__(self, items, profiles, db, cfg, *, running_ids=(), parent=None) -> None:
        super().__init__(parent)
        self.items = list(items)
        self.profiles = list(profiles)
        self.db, self.cfg = db, cfg
        self.running_ids = set(running_ids)
        self.result_summary = None
        self.setWindowTitle("Đổi tên hàng loạt")
        self.resize(760, 560)

        root = QVBoxLayout(self)
        intro = QLabel(
            "Tên mới lấy theo <b>profile mà node Đăng YouTube của mục đang "
            "trỏ tới</b>, cộng ngày: <code>YT 001_31-08</code>.<br>"
            "Mục không có node đăng (hoặc chưa chọn kênh) sẽ dùng <b>tên mặc "
            "định</b> bên dưới.")
        intro.setWordWrap(True)
        intro.setObjectName("Muted")
        root.addWidget(intro)

        form = QFormLayout()
        self.fallback = QLineEdit()
        self.fallback.setPlaceholderText("vd: nháp — để trống thì mục không có kênh bị bỏ qua")
        self.fallback.textChanged.connect(self.refresh)
        form.addRow("Tên mặc định", self.fallback)

        self.date_kind = QComboBox()
        for label, code in DATE_CHOICES:
            self.date_kind.addItem(label, code)
        self.date_kind.setCurrentIndex(
            max(0, next((i for i, (_l, code) in enumerate(DATE_CHOICES)
                         if code == DEFAULT_DATE_FORMAT), 0)))
        self.date_kind.currentIndexChanged.connect(self.refresh)

        self.date_value = QDateEdit(dt.date.today())
        self.date_value.setCalendarPopup(True)
        self.date_value.setDisplayFormat("dd/MM/yyyy")
        self.date_value.dateChanged.connect(self.refresh)

        date_row = QHBoxLayout()
        date_row.addWidget(self.date_kind, 1)
        date_row.addWidget(QLabel("Ngày:"))
        date_row.addWidget(self.date_value)
        form.addRow("Dạng ngày", date_row)
        root.addLayout(form)

        self.move_output = QCheckBox(
            "Dời luôn thư mục kết quả sang tên mới (nên bật)")
        self.move_output.setChecked(True)
        self.move_output.setToolTip(
            "Thư mục lưu được dựng từ tên mục. Không dời thì mục đã xong bỗng "
            "bị coi là chưa chạy và 'Chạy tất cả' sẽ làm lại từ đầu.")
        root.addWidget(self.move_output)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Tên hiện tại", "Tên mới", "Ghi chú"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        root.addWidget(self.table, 1)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("Đổi tên")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)

        self.plans = []
        self.refresh()

    # -- xem trước ---------------------------------------------------------
    def _when(self) -> dt.datetime:
        chosen = self.date_value.date().toPython()
        now = dt.datetime.now()
        return dt.datetime(chosen.year, chosen.month, chosen.day, now.hour, now.minute)

    def refresh(self) -> None:
        self.plans = plan_renames(
            self.items, self.profiles,
            fallback=self.fallback.text(),
            date_format=self.date_kind.currentData() or DEFAULT_DATE_FORMAT,
            when=self._when(), all_items=self.db.list_items())
        self.table.setRowCount(len(self.plans))
        for row, plan in enumerate(self.plans):
            note = plan.reason
            if not note and plan.item_id in self.running_ids:
                note = "Đang chạy — bỏ qua"
            elif not note and not plan.changed:
                note = "Đã đúng tên"
            elif not note:
                note = ("theo kênh " + plan.profile_name if plan.source == "profile"
                        else "tên mặc định")
            for column, text in enumerate((plan.old_name, plan.new_name or "—", note)):
                cell = QTableWidgetItem(text)
                if plan.skipped or plan.item_id in self.running_ids:
                    cell.setForeground(Qt.GlobalColor.gray)
                self.table.setItem(row, column, cell)
        changing = [p for p in self.plans
                    if p.changed and p.item_id not in self.running_ids]
        blocked = [p for p in self.plans if p.skipped]
        self.summary.setText(
            f"<b>{len(changing)}</b> mục sẽ đổi tên"
            + (f" · {len(blocked)} mục bị bỏ qua (chưa có kênh và chưa có tên mặc định)"
               if blocked else ""))
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(bool(changing))

    # -- áp dụng -----------------------------------------------------------
    def accept(self) -> None:
        self.result_summary = apply_renames(
            self.db, self.cfg, self.plans,
            move_output=self.move_output.isChecked(),
            running_ids=self.running_ids)
        super().accept()
