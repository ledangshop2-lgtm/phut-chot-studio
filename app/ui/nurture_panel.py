"""Ô "Nuôi kênh" — cửa sổ riêng, không dính gì tới sơ đồ node.

Mỗi dòng là MỘT KÊNH: chọn profile GPM, gán nước (quyết định tiếng đi tìm kiếm)
và chủ đề. Bật công tắc là vòng nền tự chạy: tới lượt kênh nào thì mở profile của
kênh đó, tìm bằng đúng thứ tiếng đã gán, vuốt chọn đại một video để xem, âm thầm
lấy phụ đề, và 15% số lượt thì để lại một comment.

Cửa sổ này đóng lại KHÔNG làm dừng việc nuôi — vòng nền nằm ở Runtime, không nằm
ở đây. Muốn dừng thì bấm đúng nút "Tắt nuôi".
"""
from __future__ import annotations

import datetime as dt

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from app.core.config import save_config
from app.nurture.languages import DEFAULT_COUNTRY, country_items, language_of

COLUMNS = ["Bật", "Profile (kênh)", "Nước", "Ngôn ngữ tìm kiếm", "Chủ đề",
           "Đã xem", "Đã cmt", "Lượt sau", "Tình trạng"]

OK_STATE = "Bình thường"


class NurturePanel(QDialog):
    def __init__(self, rt, parent=None) -> None:
        super().__init__(parent)
        self.rt = rt
        self.db = rt.db
        self.cfg = rt.cfg
        self.setWindowTitle("Nuôi kênh YouTube — chạy song song, tách biệt sơ đồ")
        self.resize(1080, 620)
        self._rows: list[dict] = []

        root = QVBoxLayout(self)
        root.addWidget(self._build_header())
        root.addLayout(self._build_toolbar())

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        root.addWidget(self.table, 3)

        root.addWidget(QLabel("Nhật ký gần đây"))
        self.log_table = QTableWidget(0, 4)
        self.log_table.setHorizontalHeaderLabels(["Lúc", "Việc", "Video", "Chi tiết"])
        self.log_table.verticalHeader().setVisible(False)
        self.log_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        root.addWidget(self.log_table, 2)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.accept)
        root.addWidget(buttons)

        self.reload()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_live)
        self._timer.start(5000)

    # -- layout -------------------------------------------------------------
    def _build_header(self) -> QLabel:
        label = QLabel(
            "Vòng nuôi chạy nền, độc lập với mọi mục workflow. Đóng cửa sổ này "
            "không làm dừng nuôi.\nProfile đang chạy workflow sẽ được nhường — "
            "phần nuôi chỉ mở thêm một tab riêng, không bao giờ đóng trình duyệt "
            "của mục đang chạy.")
        label.setObjectName("Muted")
        label.setWordWrap(True)
        return label

    def _build_toolbar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        self.power_btn = QPushButton()
        self.power_btn.clicked.connect(self._toggle_power)
        bar.addWidget(self.power_btn)

        self.state_lbl = QLabel()
        bar.addWidget(self.state_lbl)
        bar.addStretch(1)

        add_btn = QPushButton("＋ Thêm kênh")
        add_btn.clicked.connect(self._add_channel)
        bar.addWidget(add_btn)

        run_btn = QPushButton("▶ Chạy ngay kênh đã chọn")
        run_btn.setToolTip("Bỏ qua giờ hẹn, cho kênh đang chọn vào lượt kế tiếp.")
        run_btn.clicked.connect(self._run_now)
        bar.addWidget(run_btn)

        del_btn = QPushButton("Xóa kênh")
        del_btn.setObjectName("DangerButton")
        del_btn.clicked.connect(self._delete_channel)
        bar.addWidget(del_btn)
        return bar

    # -- dữ liệu ------------------------------------------------------------
    def reload(self) -> None:
        self._rows = self.db.list_nurture_channels()
        profiles = self.db.list_profiles()
        self.table.setRowCount(len(self._rows))
        for index, row in enumerate(self._rows):
            self._fill_row(index, row, profiles)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self._refresh_live()

    def _fill_row(self, index: int, row: dict, profiles) -> None:
        enabled = QCheckBox()
        enabled.setChecked(bool(row.get("enabled", 1)))
        enabled.stateChanged.connect(
            lambda state, cid=row["id"]:
            self.db.update_nurture_channel(cid, enabled=1 if state else 0))
        self.table.setCellWidget(index, 0, enabled)

        profile_box = QComboBox()
        for profile in profiles:
            profile_box.addItem(profile.name or profile.id, profile.id)
        current = profile_box.findData(row.get("profile_id") or "")
        if current < 0:
            current = profile_box.findText(row.get("profile_name") or "")
        profile_box.setCurrentIndex(max(0, current))
        profile_box.currentIndexChanged.connect(
            lambda _i, cid=row["id"], box=profile_box: self.db.update_nurture_channel(
                cid, profile_id=box.currentData() or "", profile_name=box.currentText()))
        self.table.setCellWidget(index, 1, profile_box)

        country_box = QComboBox()
        for code, label in country_items():
            country_box.addItem(label, code)
        pos = country_box.findData((row.get("country") or DEFAULT_COUNTRY).upper())
        country_box.setCurrentIndex(max(0, pos))
        self.table.setCellWidget(index, 2, country_box)

        language = QLineEdit(row.get("language") or "")
        language.setPlaceholderText(language_of(row.get("country") or DEFAULT_COUNTRY))
        language.setToolTip(
            "Để trống = dùng tiếng của nước đã gán. Điền tay khi kênh nói về "
            "nước này nhưng khán giả lại ở nước khác (vd 'kinh tế Hàn' cho người "
            "Việt xem → điền tiếng Việt).")
        self.table.setCellWidget(index, 3, language)

        topic = QLineEdit(row.get("topic") or "")
        topic.setPlaceholderText("vd: kinh tế Hàn Quốc, nấu ăn tại nhà, bóng đá…")
        self.table.setCellWidget(index, 4, topic)

        # Ô nước/ngôn ngữ/chủ đề lưu khi rời ô, không lưu từng ký tự: gõ giữa
        # chừng mà đã ghi xuống DB thì vòng nền có thể bốc nhằm một chủ đề cụt.
        country_box.currentIndexChanged.connect(
            lambda _i, cid=row["id"], box=country_box, lang=language:
            (self.db.update_nurture_channel(cid, country=box.currentData()),
             lang.setPlaceholderText(language_of(box.currentData()))))
        language.editingFinished.connect(
            lambda cid=row["id"], w=language:
            self.db.update_nurture_channel(cid, language=w.text().strip()))
        topic.editingFinished.connect(
            lambda cid=row["id"], w=topic:
            self.db.update_nurture_channel(cid, topic=w.text().strip()))

        for column, value in ((5, row.get("videos_watched", 0)),
                              (6, row.get("comments_posted", 0))):
            cell = QTableWidgetItem(str(value or 0))
            cell.setTextAlignment(Qt.AlignCenter)
            cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(index, column, cell)
        self.table.setItem(index, 7, QTableWidgetItem(_when(row.get("next_run_at"))))
        self.table.setItem(index, 8, self._state_cell(row))

    def _refresh_live(self) -> None:
        running = self.rt.nurture.running
        self.power_btn.setText("■ Tắt nuôi" if running else "▶ Bật nuôi")
        active = len(self.rt.nurture._active)
        enabled = sum(1 for row in self.db.list_nurture_channels(enabled_only=True))
        self.state_lbl.setText(
            f"{'Đang chạy' if running else 'Đang tắt'} · {enabled} kênh bật · "
            f"{active} kênh đang trong phiên")
        self.state_lbl.setStyleSheet(
            "color:#22c55e" if running else "color:#94a3b8")

        # Cập nhật số liệu và giờ hẹn tại chỗ, không dựng lại bảng: dựng lại sẽ
        # xoá mất ô người dùng đang gõ dở.
        by_id = {row["id"]: row for row in self.db.list_nurture_channels()}
        for index, row in enumerate(self._rows):
            fresh = by_id.get(row["id"])
            if not fresh:
                continue
            self.table.item(index, 5).setText(str(fresh.get("videos_watched") or 0))
            self.table.item(index, 6).setText(str(fresh.get("comments_posted") or 0))
            self.table.item(index, 7).setText(_when(fresh.get("next_run_at")))
            # Kênh bị tắt vì đăng xuất phải nói ra lý do NGAY ở dòng của nó.
            # Chỉ bỏ dấu tích mà không giải thích thì người dùng tưởng mình lỡ
            # tay bấm, tích lại, và lại đốt thêm một phiên vô ích nữa.
            self._apply_state(self.table.item(index, 8), fresh)
        self._reload_log()

    def _state_cell(self, row: dict) -> QTableWidgetItem:
        cell = QTableWidgetItem()
        cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
        self._apply_state(cell, row)
        return cell

    @staticmethod
    def _apply_state(cell, row: dict) -> None:
        """Ô tình trạng: lỗi gần nhất, hoặc 'Bình thường' nếu không có gì."""
        if cell is None:
            return
        problem = str(row.get("last_error") or "").strip()
        cell.setText(problem or OK_STATE)
        cell.setToolTip(problem or "Kênh này chạy bình thường.")
        cell.setForeground(QColor("#ef4444" if problem else "#22c55e"))

    def _reload_log(self) -> None:
        rows = self.db.list_nurture_log(limit=120)
        self.log_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            when = dt.datetime.fromtimestamp(row.get("at") or 0).strftime("%d/%m %H:%M:%S")
            for column, value in enumerate((when, row.get("kind", ""),
                                            row.get("title", ""), row.get("detail", ""))):
                self.log_table.setItem(index, column, QTableWidgetItem(str(value)))
        self.log_table.resizeColumnsToContents()
        self.log_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)

    # -- hành động ----------------------------------------------------------
    def _toggle_power(self) -> None:
        if self.rt.nurture.running:
            self.rt.stop_nurture()
            self.cfg.nurture.enabled = False
        else:
            missing = self._missing_setup()
            if missing:
                QMessageBox.warning(self, "Chưa đủ cấu hình", missing)
                return
            self.rt.start_nurture()
            self.cfg.nurture.enabled = True
        try:
            save_config(self.cfg)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Lưu cài đặt", f"Không lưu được cấu hình: {exc}")
        self._refresh_live()

    def _missing_setup(self) -> str:
        if not self.rt.nurture.groq.resolve_keys(refresh=True):
            return ("Chưa có API key Groq nào dùng được.\n\n"
                    "Mặc định phần nuôi mượn key mà dự án VOICE đã lưu — mở "
                    "Cài đặt → Groq (Nuôi kênh) xem dòng 'Trạng thái' báo gì, "
                    "hoặc dán thêm key thẳng vào đó.")
        if not self.db.list_nurture_channels(enabled_only=True):
            return "Chưa có kênh nào được bật. Thêm kênh và tích cột 'Bật'."
        for row in self.db.list_nurture_channels(enabled_only=True):
            if not (row.get("profile_id") or row.get("profile_name")):
                return "Có kênh chưa chọn profile — mỗi kênh phải gắn đúng 1 profile."
        return ""

    def _add_channel(self) -> None:
        profiles = self.db.list_profiles()
        if not profiles:
            QMessageBox.information(
                self, "Chưa có profile",
                "Chưa đồng bộ profile nào từ GPM. Bấm '⟳ Đồng bộ profile' ở cửa "
                "sổ chính trước đã.")
            return
        first = profiles[0]
        self.db.upsert_nurture_channel({
            "profile_id": first.id, "profile_name": first.name,
            "country": DEFAULT_COUNTRY, "topic": "", "enabled": 0,
        })
        self.reload()

    def _selected_row(self) -> dict | None:
        index = self.table.currentRow()
        if 0 <= index < len(self._rows):
            return self._rows[index]
        return None

    def _run_now(self) -> None:
        row = self._selected_row()
        if row is None:
            QMessageBox.information(self, "Chạy ngay", "Hãy chọn một dòng kênh.")
            return
        self.db.update_nurture_channel(row["id"], next_run_at=0, enabled=1)
        if not self.rt.nurture.running:
            missing = self._missing_setup()
            if missing:
                QMessageBox.warning(self, "Chưa đủ cấu hình", missing)
                return
            self.rt.start_nurture()
        self.reload()

    def _delete_channel(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        name = row.get("profile_name") or row["id"]
        if QMessageBox.question(self, "Xóa kênh",
                                f"Bỏ kênh '{name}' khỏi danh sách nuôi?") != QMessageBox.Yes:
            return
        self.db.delete_nurture_channel(row["id"])
        self.reload()


def _when(moment) -> str:
    if not moment:
        return "ngay lượt tới"
    return dt.datetime.fromtimestamp(float(moment)).strftime("%d/%m %H:%M")
