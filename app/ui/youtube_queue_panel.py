"""Cửa sổ hàng đợi đăng YouTube.

Node "Đăng YouTube" ghi việc vào hàng đợi rồi kết thúc ngay, nên mục workflow
báo hoàn thành trong khi video còn nằm chờ tới giờ. Việc đăng thật diễn ra hàng
giờ sau, ở một vòng nền — và trước cửa sổ này thì diễn ra hoàn toàn trong bóng
tối: không nhìn thấy cái gì đang chờ, không biết việc nào đã thất bại ba lần rồi
bỏ cuộc, cũng không hoãn hay đăng lại được.

Bảng ``youtube_jobs`` đã lưu đủ mọi thứ cần thiết (giờ đăng, trạng thái, số lần
thử, lỗi, link video). Cửa sổ này chỉ bày nó ra và cho phép can thiệp.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import subprocess

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from app.core.models import now
from app.ui.block_params import build_profile_combo, profile_choice_of

COLUMNS = ["Mục", "Video", "Kênh (profile)", "Giờ đăng", "Trạng thái",
           "Lần thử", "Ghi chú"]

# Nhãn tiếng Việt + màu cho từng trạng thái trong bảng.
STATUS_TEXT = {
    "pending": "Đang chờ",
    "running": "Đang đăng",
    "done": "Đã đăng",
    "failed": "Thất bại",
}
STATUS_COLOR = {
    "pending": "#94a3b8",
    "running": "#38bdf8",
    "done": "#22c55e",
    "failed": "#ef4444",
}
FILTERS = [("Tất cả", None), ("Đang chờ", "pending"), ("Đang đăng", "running"),
           ("Đã đăng", "done"), ("Thất bại", "failed")]

DEFER_MINUTES = 30

# Chỉ hai trạng thái này mới sửa được: việc đang đăng thì trình duyệt đã
# cầm profile, việc đã đăng thì video nằm sẵn trên kênh cũ.
EDITABLE_STATUSES = ("pending", "failed")

# Một lượt đăng thật lâu nhất cũng chỉ vài giờ (hạn kiểm tra mặc định là 90
# phút). Quá ngưỡng này mà vẫn "Đang đăng" nghĩa là chẳng còn ai chạy nó —
# app bị tắt ngang, hoặc vòng nền treo. Vòng nền tự gỡ những lượt như vậy lúc
# khởi động; đây là cửa thoát cho trường hợp app vẫn đang mở.
STUCK_AFTER_HOURS = 6


def running_too_long(job: dict) -> bool:
    """Việc còn ở "Đang đăng" quá lâu để tin là còn ai đang đăng thật."""
    if str(job.get("status") or "") != "running":
        return False
    started = float(job.get("started_at") or 0)
    return bool(started) and (now() - started) > STUCK_AFTER_HOURS * 3600


class YoutubeQueuePanel(QDialog):
    """Xem và can thiệp vào hàng đợi đăng — không đụng gì tới vòng nền."""

    def __init__(self, rt, parent=None) -> None:
        super().__init__(parent)
        self.rt = rt
        self.db = rt.db
        self.setWindowTitle("Hàng đợi đăng YouTube")
        self.resize(1120, 620)
        self._rows: list[dict] = []
        self._profiles_cache: list | None = None
        self._names_cache: dict[str, str] | None = None

        root = QVBoxLayout(self)
        note = QLabel(
            "Node Đăng YouTube chỉ xếp việc vào đây rồi kết thúc, nên mục "
            "workflow xong trước còn video thì chờ tới giờ mới lên kênh.\n"
            "Đóng cửa sổ này không dừng gì cả — vòng đăng vẫn chạy nền.")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        root.addWidget(note)
        root.addLayout(self._build_toolbar())

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
        self.table.itemDoubleClicked.connect(lambda _item: self._open_link())
        root.addWidget(self.table, 1)

        self.summary = QLabel()
        self.summary.setObjectName("Muted")
        root.addWidget(self.summary)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.accept)
        root.addWidget(buttons)

        self.reload()
        # Vòng nền đổi trạng thái sau lưng; 5 giây một lần là đủ theo kịp.
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.reload)
        self._timer.start(5000)

    # -- thanh công cụ ------------------------------------------------------
    def _build_toolbar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        self.filter_combo = QComboBox()
        for label, _status in FILTERS:
            self.filter_combo.addItem(label)
        self.filter_combo.currentIndexChanged.connect(self.reload)
        bar.addWidget(QLabel("Lọc:"))
        bar.addWidget(self.filter_combo)
        bar.addStretch(1)

        for text, tip, slot, danger in (
            ("▶ Đăng ngay", "Bỏ qua giờ hẹn, đưa việc này vào lượt quét kế tiếp.",
             self._post_now, False),
            (f"⏱ Hoãn {DEFER_MINUTES} phút", "Đẩy giờ đăng lùi lại.",
             self._defer, False),
            ("⟲ Thử lại",
             "Việc đã thất bại — hoặc kẹt ở Đang đăng vì app tắt giữa chừng — "
             "xếp lại vào hàng đợi để đăng lại.",
             self._retry, False),
            ("🔀 Đổi kênh…",
             "Đổi profile (kênh) của việc ĐÃ lên lịch — chọn nhiều dòng thì đổi "
             "cả loạt. Node Đăng YouTube giữ nguyên cài đặt của nó.",
             self._change_channel, False),
            ("📂 Mở thư mục", "Mở thư mục chứa file video của việc này.",
             self._open_folder, False),
            ("🔗 Mở video", "Mở video đã đăng trên YouTube (nhấp đúp cũng được).",
             self._open_link, False),
            ("Xóa khỏi hàng đợi", "Bỏ hẳn việc này. Video đã đăng thì không gỡ.",
             self._delete, True),
        ):
            button = QPushButton(text)
            button.setToolTip(tip)
            if danger:
                button.setObjectName("DangerButton")
            button.clicked.connect(slot)
            bar.addWidget(button)
        return bar

    # -- dữ liệu ------------------------------------------------------------
    def reload(self) -> None:
        keep = self._selected_id()
        status = FILTERS[max(0, self.filter_combo.currentIndex())][1]
        self._rows = self.db.list_youtube_jobs(status)
        self.table.setRowCount(len(self._rows))
        for index, job in enumerate(self._rows):
            self._fill_row(index, job)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
        if keep:
            self._select_id(keep)
        self._refresh_summary()

    def _fill_row(self, index: int, job: dict) -> None:
        status = str(job.get("status") or "pending")
        cells = [
            str(job.get("item_name") or ""),
            pathlib.Path(str(job.get("video_path") or "")).name,
            self._channel_text(job),
            describe_job_run_at(job),
            STATUS_TEXT.get(status, status),
            str(job.get("attempts") or 0),
            str(job.get("video_url") or job.get("error") or ""),
        ]
        for column, text in enumerate(cells):
            item = QTableWidgetItem(text)
            if column == 4:
                item.setForeground(QColor(STATUS_COLOR.get(status, "#e2e8f0")))
            if column == 6 and job.get("error") and not job.get("video_url"):
                item.setForeground(QColor(STATUS_COLOR["failed"]))
            item.setToolTip(text)
            self.table.setItem(index, column, item)

    @staticmethod
    def job_params(job: dict) -> dict:
        """Bản sao params đã lưu của một việc (hỏng thì coi như rỗng)."""
        try:
            params = json.loads(job.get("params_json") or "{}")
        except (TypeError, ValueError):
            return {}
        return dict(params) if isinstance(params, dict) else {}

    @classmethod
    def _channel_of(cls, job: dict) -> str:
        """Giá trị profile ĐANG lưu của việc — id, hoặc tên với file cũ."""
        return str(cls.job_params(job).get("profile") or "")

    def _channel_text(self, job: dict) -> str:
        """Cột "Kênh": đổi id profile thành TÊN kênh cho người đọc được.

        Node lưu id (đổi tên profile không làm hỏng workflow), nhưng một dãy id
        trong bảng thì không nói lên video sắp lên kênh nào — mà đó đúng là câu
        hỏi duy nhất người ta mở cửa sổ này để trả lời.
        """
        value = self._channel_of(job)
        return self._profile_names().get(value.lower(), value)

    def _profile_names(self, *, refresh: bool = False) -> dict[str, str]:
        """{id thường hoá: tên profile}. Đọc DB một lần rồi nhớ lại."""
        if refresh or self._names_cache is None:
            self._names_cache = {
                str(profile.id).lower(): (profile.name or str(profile.id))
                for profile in self._profiles(refresh=refresh)}
        return self._names_cache

    def _profiles(self, *, refresh: bool = False) -> list:
        if refresh or self._profiles_cache is None:
            try:
                self._profiles_cache = sorted(
                    self.db.list_profiles(),
                    key=lambda p: ((p.group_name or "").lower(),
                                   (p.name or "").lower()))
            except Exception:  # noqa: BLE001 - không có profile thì vẫn mở được
                self._profiles_cache = []
            self._names_cache = None
        return self._profiles_cache

    def _refresh_summary(self) -> None:
        everything = self.db.list_youtube_jobs()
        counts: dict[str, int] = {}
        for job in everything:
            key = str(job.get("status") or "pending")
            counts[key] = counts.get(key, 0) + 1
        parts = [f"{STATUS_TEXT.get(key, key)}: {counts[key]}"
                 for key in ("pending", "running", "failed", "done") if counts.get(key)]
        soonest = [job for job in everything if job.get("status") == "pending"]
        if soonest:
            nearest = min(float(job.get("run_at") or 0) for job in soonest)
            parts.append(f"gần nhất {describe_run_at(nearest)}")
        self.summary.setText(" · ".join(parts) or "Hàng đợi trống.")

    # -- chọn dòng ----------------------------------------------------------
    def _selected_id(self) -> str:
        row = self.table.currentRow()
        if 0 <= row < len(self._rows):
            return str(self._rows[row].get("id") or "")
        return ""

    def _select_id(self, job_id: str) -> None:
        for index, job in enumerate(self._rows):
            if str(job.get("id")) == job_id:
                self.table.selectRow(index)
                return

    def _selected_jobs(self) -> list[dict]:
        """Mọi dòng đang chọn (đổi kênh thường là đổi cả loạt), hoặc dòng hiện tại."""
        model = self.table.selectionModel()
        rows = sorted({index.row() for index in model.selectedRows()}) if model else []
        if not rows and self.table.currentRow() >= 0:
            rows = [self.table.currentRow()]
        jobs = [self._rows[row] for row in rows if 0 <= row < len(self._rows)]
        if not jobs:
            QMessageBox.information(self, "Hàng đợi", "Hãy chọn một dòng trước.")
        return jobs

    def _selected_job(self) -> dict | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._rows):
            return self._rows[row]
        QMessageBox.information(self, "Hàng đợi", "Hãy chọn một dòng trước.")
        return None

    # -- hành động ----------------------------------------------------------
    def _post_now(self) -> None:
        job = self._selected_job()
        if job is None:
            return
        if job.get("status") == "running":
            QMessageBox.information(self, "Đang đăng",
                                    "Việc này đang chạy rồi.")
            return
        self.db.update_youtube_job(str(job["id"]), status="pending",
                                   run_at=now(), error="")
        self.reload()

    def _defer(self) -> None:
        job = self._selected_job()
        if job is None:
            return
        # Tính từ BÂY GIỜ chứ không cộng vào giờ cũ: việc đã quá hạn mà cộng dồn
        # thì bấm hoãn xong nó vẫn tới hạn ngay.
        base = max(float(job.get("run_at") or 0), now())
        self.db.update_youtube_job(str(job["id"]), status="pending",
                                   run_at=base + DEFER_MINUTES * 60)
        self.reload()

    def _retry(self) -> None:
        job = self._selected_job()
        if job is None:
            return
        if job.get("status") != "failed" and not running_too_long(job):
            QMessageBox.information(
                self, "Thử lại", "Chỉ việc đã thất bại mới cần xếp lại hàng.")
            return
        # Lượt kẹt "Đang đăng" có thể đã kịp gửi file lên YouTube trước khi app
        # chết. Đăng lại là ra hai video y hệt, nên phải hỏi trước.
        if job.get("status") == "running" and QMessageBox.question(
                self, "Việc này kẹt ở Đang đăng",
                f"Lượt này bắt đầu hơn {STUCK_AFTER_HOURS} giờ trước và không "
                "còn ai chạy nó.\nVideo CÓ THỂ đã lên kênh (kể cả dạng nháp) — "
                "hãy mở YouTube Studio kiểm tra trước.\n\nĐã chắc chưa có "
                "trên kênh, xếp lại hàng đợi để đăng?") != QMessageBox.Yes:
            return
        # Đếm lại từ đầu: người dùng vừa sửa nguyên nhân (đăng nhập lại, đổi
        # profile…), không nên bị trần số lần thử của lượt hỏng cũ chặn.
        self.db.update_youtube_job(str(job["id"]), status="pending", run_at=now(),
                                   attempts=0, error="", started_at=None,
                                   ended_at=None)
        self.reload()

    def _change_channel(self) -> None:
        """Đổi profile (kênh) của việc ĐÃ lên lịch, không phải sửa lại node.

        Giờ đăng đã hẹn từ trước, nhưng kênh thì hay đổi ý sau: kênh kia vừa bị
        cảnh cáo, hoặc xếp nhầm cả loạt video sang kênh khác. Trước đây chỉ còn
        cách xoá việc, sửa node rồi chạy lại cả mục — trong khi thứ cần đổi chỉ
        là một chữ trong ``params`` của việc. Vòng đăng nền đọc lại ``params``
        mỗi lượt quét, nên đổi xong là có hiệu lực ngay, không cần khởi động lại.
        """
        jobs = self._selected_jobs()
        if not jobs:
            return
        # Bảng được vẽ lại 5 giây một lần, nên dòng đang chọn có thể đã cũ: đọc
        # lại trạng thái thật trước khi quyết định việc nào đổi được.
        fresh = {str(job.get("id")): job for job in self.db.list_youtube_jobs()}
        jobs = [fresh.get(str(job.get("id")), job) for job in jobs]
        editable = [job for job in jobs
                    if str(job.get("status") or "pending") in EDITABLE_STATUSES]
        if not editable:
            QMessageBox.information(
                self, "Không đổi kênh được",
                "Chỉ việc đang chờ hoặc đã thất bại mới đổi kênh được.\n"
                "Việc đang đăng thì profile đã mở rồi; việc đã đăng xong thì "
                "video nằm sẵn trên kênh cũ, đổi ở đây không dời được nó.")
            return

        current = self._channel_of(editable[0])
        chosen = ChangeChannelDialog(
            self._profiles(refresh=True), current, len(editable), self).ask()
        if chosen is None:
            return
        if not chosen:
            QMessageBox.information(self, "Chưa chọn kênh",
                                    "Hãy chọn một profile để đăng.")
            return

        changed: list[dict] = []
        for job in editable:
            params = self.job_params(job)
            params["profile"] = chosen
            # Có điều kiện: nếu vòng nền vừa bắt đầu đăng việc này thì bỏ qua nó
            # chứ không đổi kênh của một lượt đăng đang chạy.
            if self.db.update_youtube_job_if_status(
                    str(job["id"]), EDITABLE_STATUSES,
                    params_json=json.dumps(params, ensure_ascii=False)):
                changed.append(job)
        if len(changed) < len(editable):
            QMessageBox.information(
                self, "Có việc vừa bắt đầu đăng",
                f"{len(editable) - len(changed)} việc đã chuyển sang Đang đăng "
                "ngay lúc bấm, nên giữ nguyên kênh cũ.")

        failed = [job for job in changed if job.get("status") == "failed"]
        if failed and QMessageBox.question(
                self, "Xếp lại hàng đợi",
                f"{len(failed)} việc đang ở trạng thái Thất bại. Xếp lại vào "
                "hàng đợi để đăng bằng kênh mới?") == QMessageBox.Yes:
            for job in failed:
                self.db.update_youtube_job(
                    str(job["id"]), status="pending", run_at=now(), attempts=0,
                    error="", started_at=None, ended_at=None)
        self.reload()

    def _open_folder(self) -> None:
        job = self._selected_job()
        if job is None:
            return
        path = pathlib.Path(str(job.get("video_path") or ""))
        if not path.exists():
            QMessageBox.warning(self, "Không thấy tệp",
                                f"Không còn tệp video:\n{path}")
            return
        try:
            if os.name == "nt":
                subprocess.Popen(["explorer", "/select,", str(path)])
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
        except OSError as exc:
            QMessageBox.warning(self, "Không mở được", str(exc))

    def _open_link(self) -> None:
        job = self._selected_job()
        if job is None:
            return
        url = str(job.get("video_url") or "").strip()
        if not url:
            QMessageBox.information(self, "Chưa có link",
                                    "Việc này chưa đăng xong nên chưa có link.")
            return
        QDesktopServices.openUrl(QUrl(url))

    def _delete(self) -> None:
        job = self._selected_job()
        if job is None:
            return
        if job.get("status") == "running" and not running_too_long(job):
            QMessageBox.information(
                self, "Đang đăng",
                "Việc đang chạy — hãy chờ nó xong rồi hãy xóa.")
            return
        name = pathlib.Path(str(job.get("video_path") or "")).name
        if QMessageBox.question(
                self, "Xóa khỏi hàng đợi",
                f"Bỏ việc đăng '{name}'?\nVideo đã lên kênh thì KHÔNG bị gỡ.") \
                != QMessageBox.Yes:
            return
        self.db.delete_youtube_jobs(job_id=str(job["id"]))
        self.reload()


class ChangeChannelDialog(QDialog):
    """Chọn profile mới cho một (hoặc nhiều) việc đã nằm trong hàng đợi."""

    def __init__(self, profiles, current: str, count: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Đổi kênh đăng")
        root = QVBoxLayout(self)
        target = ("việc đang chọn" if count == 1 else f"{count} việc đang chọn")
        note = QLabel(
            f"Đổi kênh (profile) cho {target}. Giờ đăng, mô tả, từ khoá và "
            "video giữ nguyên.\nNode Đăng YouTube trong sơ đồ KHÔNG bị sửa — "
            "lần chạy sau vẫn dùng kênh đã đặt ở node.")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        root.addWidget(note)

        self.combo = build_profile_combo(profiles, current)
        root.addWidget(self.combo)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def ask(self) -> str | None:
        """Giá trị profile đã chọn, hoặc None nếu người dùng bấm Huỷ."""
        if self.exec() != QDialog.Accepted:
            return None
        return profile_choice_of(self.combo)


def describe_run_at(moment) -> str:
    """Giờ đăng dưới dạng người đọc được, kèm còn bao lâu nữa."""
    try:
        stamp = float(moment or 0)
    except (TypeError, ValueError):
        return ""
    if stamp <= 0:
        return ""
    when = dt.datetime.fromtimestamp(stamp)
    left = stamp - now()
    if left <= 0:
        return when.strftime("%d/%m %H:%M") + " (tới giờ)"
    if left < 3600:
        return when.strftime("%d/%m %H:%M") + f" (còn {int(left // 60)} phút)"
    if left < 86400:
        return when.strftime("%d/%m %H:%M") + f" (còn {left / 3600:.1f} giờ)"
    return when.strftime("%d/%m %H:%M") + f" (còn {int(left // 86400)} ngày)"


def describe_job_run_at(job: dict) -> str:
    """Kho hằng ngày hiện giờ lặp, không làm người dùng tưởng đã chọn ngày."""
    try:
        params = json.loads(job.get("params_json") or "{}")
    except (TypeError, ValueError):
        params = {}
    daily_at = str(params.get("daily_publish_at") or "").strip() \
        if isinstance(params, dict) and params.get("pool_mode") else ""
    if daily_at:
        return f"Mỗi ngày {daily_at} · lượt tới {describe_run_at(job.get('run_at'))}"
    return describe_run_at(job.get("run_at"))
