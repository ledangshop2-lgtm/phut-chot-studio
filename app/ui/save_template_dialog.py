"""Save-as-template dialog: name + per-node "keep my data" checklist.

A template normally stores only structure and technical settings. Nodes ticked
here are stored complete instead: prompt text, file/image paths, attachments,
branch names — everything configured for that node comes back with the template.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.core.models import Item
from app.core.templates import block_display_names, content_summary

_COL_CHECK, _COL_NODE, _COL_DATA = 0, 1, 2


class SaveTemplateDialog(QDialog):
    """Returns the template name plus the ids of nodes whose data is kept."""

    def __init__(self, item: Item, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.item = item
        self.setWindowTitle("Lưu mẫu sơ đồ")
        self.setMinimumSize(680, 480)
        self._boxes: list[tuple[str, QCheckBox]] = []   # (block_id, checkbox)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        title = QLabel("Lưu mẫu sơ đồ")
        title.setObjectName("SectionTitle")
        root.addWidget(title)

        desc = QLabel(
            "Tích vào node nào thì mẫu sẽ lưu lại nguyên vẹn mọi thứ đã cài cho node đó "
            "(prompt, tệp, ảnh nhân vật, tên nhánh…). Node không tích chỉ giữ cấu trúc và "
            "thông số kỹ thuật, phần nội dung nhập tay sẽ để trống.")
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        root.addWidget(desc)

        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_lbl = QLabel("Tên mẫu:")
        self.name_edit = QLineEdit(item.name)
        self.name_edit.setPlaceholderText("Ví dụ: Quy trình video 3 nhân vật")
        self.name_edit.textChanged.connect(self._update_ok_state)
        name_row.addWidget(name_lbl)
        name_row.addWidget(self.name_edit, 1)
        root.addLayout(name_row)

        head_row = QHBoxLayout()
        head_row.setSpacing(8)
        self.all_box = QCheckBox("Tích tất cả node")
        self.all_box.setTristate(True)
        self.all_box.clicked.connect(self._on_all_clicked)
        none_btn = QPushButton("Bỏ tích tất cả")
        none_btn.setObjectName("MiniButton")
        none_btn.setCursor(Qt.PointingHandCursor)
        none_btn.clicked.connect(lambda: self._set_all(False))
        self.count_lbl = QLabel()
        self.count_lbl.setObjectName("Muted")
        head_row.addWidget(self.all_box)
        head_row.addWidget(none_btn)
        head_row.addStretch(1)
        head_row.addWidget(self.count_lbl)
        root.addLayout(head_row)

        self.table = QTableWidget(len(item.blocks), 3)
        self.table.setObjectName("NodeTable")
        self.table.setHorizontalHeaderLabels(["Lưu dữ liệu", "Node", "Dữ liệu đã cài"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(_COL_CHECK, QHeaderView.Fixed)
        header.setSectionResizeMode(_COL_NODE, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(_COL_DATA, QHeaderView.Stretch)
        self.table.setColumnWidth(_COL_CHECK, 96)
        root.addWidget(self.table, 1)

        self._fill_rows()

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self._ok_btn = buttons.button(QDialogButtonBox.Ok)
        self._ok_btn.setText("Lưu mẫu")
        self._ok_btn.setObjectName("Primary")
        buttons.button(QDialogButtonBox.Cancel).setText("Hủy")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._update_ok_state()
        self._sync_summary()
        self.name_edit.setFocus()
        self.name_edit.selectAll()

    # -- rows ---------------------------------------------------------------
    def _fill_rows(self) -> None:
        names = block_display_names(self.item.blocks)
        for row, (block, name) in enumerate(zip(self.item.blocks, names)):
            summary = content_summary(block)

            cell = QWidget()
            lay = QHBoxLayout(cell)
            lay.setContentsMargins(10, 2, 4, 2)
            box = QCheckBox()
            box.setChecked(True)
            if not summary:
                # Nothing here is ever dropped, so the choice would be a no-op.
                box.setEnabled(False)
                box.setToolTip(
                    "Node này không có nội dung nhập tay — mọi thông số luôn được lưu.")
            else:
                box.setToolTip(f"Lưu kèm dữ liệu của {name}")
            box.toggled.connect(lambda _checked: self._sync_summary())
            lay.addWidget(box)
            lay.addStretch(1)
            self.table.setCellWidget(row, _COL_CHECK, cell)
            self._boxes.append((block.id, box))

            node_item = QTableWidgetItem(name if block.enabled else f"{name}  (đang tắt)")
            node_item.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(row, _COL_NODE, node_item)

            data_item = QTableWidgetItem(
                summary or "Chỉ có thông số kỹ thuật — luôn được lưu")
            data_item.setFlags(Qt.ItemIsEnabled)
            if summary:
                data_item.setToolTip(summary)
            self.table.setItem(row, _COL_DATA, data_item)
        self.table.resizeRowsToContents()

    # -- check-all ----------------------------------------------------------
    def _selectable(self) -> list[QCheckBox]:
        return [box for _bid, box in self._boxes if box.isEnabled()]

    def _on_all_clicked(self) -> None:
        # Clicking the tri-state master always means "all" or "none", never partial.
        self._set_all(self.all_box.checkState() != Qt.Unchecked)

    def _set_all(self, checked: bool) -> None:
        for box in self._selectable():
            box.setChecked(checked)
        self._sync_summary()

    def _sync_summary(self) -> None:
        boxes = self._selectable()
        checked = sum(1 for b in boxes if b.isChecked())
        self.all_box.blockSignals(True)
        if not boxes or checked == len(boxes):
            self.all_box.setCheckState(Qt.Checked)
        elif checked == 0:
            self.all_box.setCheckState(Qt.Unchecked)
        else:
            self.all_box.setCheckState(Qt.PartiallyChecked)
        self.all_box.setEnabled(bool(boxes))
        self.all_box.blockSignals(False)
        total = len(self._boxes)
        if boxes:
            self.count_lbl.setText(
                f"Lưu kèm dữ liệu: {checked}/{len(boxes)} node có nội dung  •  {total} node")
        else:
            self.count_lbl.setText(f"{total} node — không node nào có nội dung nhập tay")

    def _update_ok_state(self) -> None:
        self._ok_btn.setEnabled(bool(self.name_edit.text().strip()))

    # -- results ------------------------------------------------------------
    def template_name(self) -> str:
        return self.name_edit.text().strip()

    def kept_block_ids(self) -> set[str]:
        return {bid for bid, box in self._boxes if box.isChecked()}

    def kept_content_count(self) -> int:
        return sum(1 for _bid, box in self._boxes if box.isEnabled() and box.isChecked())
