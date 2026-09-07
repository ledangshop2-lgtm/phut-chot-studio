"""Profile classification panel (spec §5, §6.2).

Tick any combination of GPT/Gemini/Claude/Flow roles for each GPM profile.
Runners select profiles automatically from these roles, so there is no
per-workflow picker.
"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.core.config import save_config
from app.core.models import (
    ProfileRole, normalize_profile_roles, profile_roles_text,
)
from app.native_chrome import is_native_profile_id, stable_profile_name

ROLE_CHECKS = [
    (ProfileRole.GPT, "GPT"),
    (ProfileRole.GEMINI, "Gemini"),
    (ProfileRole.CLAUDE, "Claude"),
    (ProfileRole.FLOW, "Flow"),
    (ProfileRole.OTHER, "Khác"),
]


class _RoleChecks(QWidget):
    """Compact, always-visible multi-role editor for one profile row."""

    def __init__(self, roles=(), on_change=None, parent=None) -> None:
        super().__init__(parent)
        self._on_change = on_change
        self._boxes: dict[ProfileRole, QCheckBox] = {}
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(8)
        selected = normalize_profile_roles(roles)
        for role, label in ROLE_CHECKS:
            box = QCheckBox(label)
            box.setChecked(role in selected)
            box.stateChanged.connect(self._changed)
            layout.addWidget(box)
            self._boxes[role] = box
        layout.addStretch(1)

    def roles(self) -> set[ProfileRole]:
        return {role for role, box in self._boxes.items() if box.isChecked()}

    def set_roles(self, roles, *, notify: bool = True) -> None:
        selected = normalize_profile_roles(roles)
        for role, box in self._boxes.items():
            box.blockSignals(True)
            box.setChecked(role in selected)
            box.blockSignals(False)
        if notify and self._on_change is not None:
            self._on_change(self.roles())

    def checkbox(self, role: ProfileRole) -> QCheckBox:
        return self._boxes[role]

    def _changed(self, _state) -> None:
        if self._on_change is not None:
            self._on_change(self.roles())


class ProfilePanel(QDialog):
    def __init__(self, pm, db, cfg, parent=None) -> None:
        super().__init__(parent)
        self.pm = pm
        self.db = db
        self.cfg = cfg
        self.setWindowTitle("Quản lý & phân loại Profile")
        self.resize(1160, 540)
        self._profiles = []

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        sync_btn = QPushButton("⟳ Đồng bộ GPM + Chrome máy")
        sync_btn.clicked.connect(self._sync)
        unlock_btn = QPushButton("Mở khóa tất cả")
        unlock_btn.setToolTip("Đặt lại mọi profile về Rảnh (gỡ kẹt trạng thái error / đang dùng)")
        unlock_btn.clicked.connect(self._unlock_all)
        self.bulk_roles = _RoleChecks()
        bulk_btn = QPushButton("Gán cho mục đã tick")
        bulk_btn.clicked.connect(self._bulk)
        top.addWidget(sync_btn)
        top.addWidget(unlock_btn)
        top.addStretch(1)
        top.addWidget(QLabel("Gán hàng loạt (bỏ hết = chưa phân loại):"))
        top.addWidget(self.bulk_roles)
        top.addWidget(bulk_btn)
        root.addLayout(top)

        native_bar = QHBoxLayout()
        native_hint = QLabel(
            "Danh sách gồm các profile Chrome thật lưu trên máy. Trước khi chạy, bật "
            "Remote Debugging trong Chrome và bấm Allow khi được hỏi.")
        native_hint.setWordWrap(True)
        open_debug = QPushButton("Mở trang bật điều khiển Chrome")
        open_debug.clicked.connect(self._open_native_debug)
        check_debug = QPushButton("Kiểm tra kết nối")
        check_debug.clicked.connect(self._check_native_debug)
        native_bar.addWidget(native_hint, 1)
        native_bar.addWidget(open_debug)
        native_bar.addWidget(check_debug)
        root.addLayout(native_bar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["", "Tên", "Nguồn", "Nhóm", "Vai trò", "Trạng thái", "Đã chạy"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.table)

        btns = QDialogButtonBox(QDialogButtonBox.Close)
        btns.rejected.connect(self.accept)
        root.addWidget(btns)

        self.reload()

    def _sync(self) -> None:
        try:
            self.pm.sync()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "GPM", f"Lỗi đồng bộ: {exc}")
        self.reload()

    def _unlock_all(self) -> None:
        self.pm.unlock_all()
        self.reload()

    def _open_native_debug(self) -> None:
        try:
            self.pm.gpm.native.open_debug_settings()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Chrome máy", str(exc))

    def _check_native_debug(self) -> None:
        try:
            profile = self.pm.gpm.native.current_profile()
            if profile is None:
                raise RuntimeError("Không tìm thấy profile Chrome hiện tại trên máy.")
            endpoint = self.pm.gpm.native.endpoint()
            QMessageBox.information(
                self, "Chrome máy",
                f"Đã sẵn sàng điều khiển {profile.name}.\nCổng: {endpoint.port}")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Chrome máy", str(exc))

    def reload(self) -> None:
        self._profiles = self.db.list_profiles()
        self.table.setRowCount(len(self._profiles))
        for r, p in enumerate(self._profiles):
            self.table.setCellWidget(r, 0, QCheckBox())
            self.table.setItem(r, 1, QTableWidgetItem(p.name))
            self.table.setItem(r, 2, QTableWidgetItem(
                "Chrome máy" if is_native_profile_id(p.id) else "GPM"))
            self.table.setItem(r, 3, QTableWidgetItem(p.group_name or ""))
            checks = _RoleChecks(
                p.roles,
                on_change=lambda roles, pid=p.id, name=p.name:
                self._set_roles(pid, name, roles))
            self.table.setCellWidget(r, 4, checks)
            self.table.setItem(r, 5, QTableWidgetItem(p.state.value))
            self.table.setItem(r, 6, QTableWidgetItem(str(p.tasks_done)))
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(4, 390)

    def _set_roles(self, pid: str, name: str, roles) -> None:
        selected = normalize_profile_roles(roles)
        self.pm.set_roles(pid, selected)
        # Ghi theo ID, không theo tên: tên profile Chrome máy tự đổi theo Chrome
        # đang mở profile nào, và một khoá tên cũ nằm lại là ánh xạ không tắt
        # được. ``assign`` dọn luôn khoá tên của chính profile này.
        self.cfg.roles.assign(pid, profile_roles_text(selected),
                              name, stable_profile_name(name))
        save_config(self.cfg)

    def _bulk(self) -> None:
        selected = self.bulk_roles.roles()
        for r in range(self.table.rowCount()):
            chk = self.table.cellWidget(r, 0)
            if chk and chk.isChecked():
                p = self._profiles[r]
                checks = self.table.cellWidget(r, 4)
                checks.set_roles(selected, notify=False)
                self._set_roles(p.id, p.name, selected)
