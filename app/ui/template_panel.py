"""Right-hand reusable workflow-template library."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from app.core.models import WorkflowTemplate
from .effects import HoverCard


class TemplateCard(HoverCard):
    """Một mẫu sơ đồ. Cùng hiệu ứng nổi lên khi trỏ chuột vào như thẻ mục."""

    useRequested = Signal(object)
    exportExcelRequested = Signal(object)
    importExcelRequested = Signal(object)
    deleteRequested = Signal(object)

    card_radius = 12

    def __init__(self, template: WorkflowTemplate, parent=None) -> None:
        super().__init__(parent)
        self.template = template
        self.setObjectName("TemplateCard")
        self.setToolTip(f"Mẫu: {template.name}")
        root = QVBoxLayout(self)
        root.setContentsMargins(15, 11, 12, 12)
        root.setSpacing(8)

        name = QLabel(template.name)
        name.setObjectName("TemplateName")
        name.setWordWrap(True)
        root.addWidget(name)

        edge_count = len(template.edges)
        meta = QLabel(f"{len(template.blocks)} node  •  {edge_count} liên kết")
        meta.setObjectName("Muted")
        root.addWidget(meta)

        # Normal one-off creation and template-specific Excel download.
        row1 = QHBoxLayout()
        row1.setSpacing(6)
        use = QPushButton("Dùng mẫu")
        use.setObjectName("AccentButton")
        use.setToolTip("Tạo ngay 1 mục mới từ mẫu, dùng các giá trị mặc định")
        use.clicked.connect(lambda: self.useRequested.emit(self.template))
        excel = QPushButton("↓ Excel mẫu")
        excel.setObjectName("MiniButton")
        excel.setToolTip(
            "Tải file Excel riêng của mẫu này. Mỗi dòng dữ liệu sau đó sẽ tạo 1 mục.")
        excel.clicked.connect(lambda: self.exportExcelRequested.emit(self.template))
        row1.addWidget(use, 1)
        row1.addWidget(excel)
        root.addLayout(row1)

        # Bulk creation is the primary action once the Excel file has been filled.
        row2 = QHBoxLayout()
        row2.setSpacing(6)
        bulk = QPushButton("⚡ Tạo từ Excel")
        bulk.setObjectName("Primary")
        bulk.setToolTip(
            "Chọn Excel đã điền. 6 dòng dữ liệu = tạo 6 mục và tự điền prompt/thông số.")
        bulk.clicked.connect(lambda: self.importExcelRequested.emit(self.template))
        delete = QPushButton("Xóa")
        delete.setObjectName("DangerButton")
        delete.setToolTip("Xoá mẫu này khỏi thư viện")
        delete.clicked.connect(lambda: self.deleteRequested.emit(self.template))
        row2.addWidget(bulk, 1)
        row2.addWidget(delete)
        root.addLayout(row2)


class TemplatePanel(QFrame):
    saveSelectedRequested = Signal()
    useTemplateRequested = Signal(object)
    exportTemplateExcelRequested = Signal(object)
    importTemplateExcelRequested = Signal(object)
    deleteTemplateRequested = Signal(object)

    def __init__(self, db, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self.setObjectName("Sidebar")
        self.setMinimumWidth(330)
        self.setMaximumWidth(460)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        kicker = QLabel("THƯ VIỆN")
        kicker.setObjectName("Kicker")
        root.addWidget(kicker)
        title = QLabel("Mẫu sơ đồ")
        title.setObjectName("SectionTitle")
        root.addWidget(title)

        desc = QLabel(
            "Lưu cấu trúc để dùng lại. Có thể tải Excel riêng cho từng mẫu rồi nhập hàng loạt: "
            "mỗi dòng Excel sinh 1 mục; ô trống giữ mặc định, prompt bắt buộc phải có.")
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        root.addWidget(desc)

        self.save_btn = QPushButton("＋ Lưu mục đang chọn thành mẫu")
        self.save_btn.setObjectName("Primary")
        self.save_btn.clicked.connect(lambda: self.saveSelectedRequested.emit())
        root.addWidget(self.save_btn)

        divider = QFrame()
        divider.setObjectName("Divider")
        divider.setFrameShape(QFrame.HLine)
        root.addWidget(divider)

        label_row = QHBoxLayout()
        lib = QLabel("Mẫu đã lưu")
        lib.setObjectName("SubTitle")
        self.count_lbl = QLabel("0")
        self.count_lbl.setObjectName("CountBadge")
        label_row.addWidget(lib)
        label_row.addStretch(1)
        label_row.addWidget(self.count_lbl)
        root.addLayout(label_row)

        self.list_container = QWidget()
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(9)
        self.list_layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setObjectName("TemplateScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.list_container)
        root.addWidget(scroll, 1)

        self.refresh()

    def set_save_enabled(self, enabled: bool) -> None:
        self.save_btn.setEnabled(enabled)
        self.save_btn.setToolTip(
            "" if enabled else "Chọn đúng 1 mục ở cột bên trái để lưu thành mẫu")

    def refresh(self) -> None:
        while self.list_layout.count() > 1:
            item = self.list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        templates = self.db.list_templates()
        self.count_lbl.setText(str(len(templates)))
        if not templates:
            empty = QLabel(
                "Chưa có mẫu.\nChọn một mục bên trái rồi bấm “Lưu thành mẫu”.\n\n"
                "Sau đó mỗi mẫu sẽ có nút tải Excel riêng.")
            empty.setObjectName("EmptyState")
            empty.setAlignment(Qt.AlignCenter)
            empty.setWordWrap(True)
            empty.setMinimumHeight(135)
            self.list_layout.insertWidget(0, empty)
            return
        for tpl in templates:
            card = TemplateCard(tpl)
            card.useRequested.connect(self.useTemplateRequested.emit)
            card.exportExcelRequested.connect(self.exportTemplateExcelRequested.emit)
            card.importExcelRequested.connect(self.importTemplateExcelRequested.emit)
            card.deleteRequested.connect(self.deleteTemplateRequested.emit)
            self.list_layout.insertWidget(self.list_layout.count() - 1, card)
