"""Cửa sổ hàng đợi đăng — chỗ duy nhất nhìn thấy khâu đăng.

Node Đăng YouTube xếp việc rồi kết thúc, mục workflow báo hoàn thành, còn video
thì nằm chờ vài giờ. Trước cửa sổ này, toàn bộ quãng đó diễn ra trong bóng tối:
bảng ``youtube_jobs`` ghi đủ giờ hẹn, số lần thử, lỗi và link — nhưng cả
``app/ui/`` chỉ đụng vào nó đúng một lần, để XOÁ việc khi người dùng xoá node.

Nhóm test này giữ hai thứ: bảng phải nói đúng những gì DB đang có, và mấy nút
can thiệp phải sửa đúng cột, không đụng vào việc đang chạy dở.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
import pathlib

import pytest
from PySide6.QtCore import QItemSelectionModel
from PySide6.QtWidgets import QApplication, QMessageBox

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import now
from app.ui.youtube_queue_panel import (
    COLUMNS, DEFER_MINUTES, YoutubeQueuePanel, describe_run_at,
)


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


class _Runtime:
    def __init__(self, db, cfg) -> None:
        self.db = db
        self.cfg = cfg


@pytest.fixture()
def panel(qt_app, tmp_path, monkeypatch):
    """Cửa sổ gắn vào một DB thật, đã có sẵn bốn việc ở bốn trạng thái."""
    db = Database(tmp_path / "queue.sqlite3")
    video = tmp_path / "phim.mp4"
    video.write_bytes(b"video")
    base = now()
    db.add_youtube_job({
        "id": "j-cho", "item_name": "Mục 1", "video_path": str(video),
        "params_json": json.dumps({"profile": "Kênh A"}),
        "run_at": base + 3600, "status": "pending"})
    db.add_youtube_job({
        "id": "j-chay", "item_name": "Mục 2", "video_path": str(video),
        "params_json": json.dumps({"profile": "Kênh B"}),
        "run_at": base - 60, "status": "running"})
    db.add_youtube_job({
        "id": "j-hong", "item_name": "Mục 3", "video_path": str(video),
        "params_json": json.dumps({"profile": "Kênh C"}),
        "run_at": base - 7200, "status": "failed", "attempts": 3,
        "error": "YouTube bắt xác minh"})
    db.add_youtube_job({
        "id": "j-xong", "item_name": "Mục 4", "video_path": str(video),
        "params_json": json.dumps({"profile": "Kênh D"}),
        "run_at": base - 9000, "status": "done",
        "video_url": "https://youtu.be/abc123"})
    # Không có hộp thoại nào được phép chặn test.
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.Yes))
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda *a, **k: QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *a, **k: QMessageBox.Ok))
    widget = YoutubeQueuePanel(_Runtime(db, AppConfig()))
    widget._timer.stop()          # test tự gọi reload, khỏi chạy nền
    yield widget
    widget.close()


def _select(panel, job_id: str) -> None:
    panel._select_id(job_id)
    assert panel._selected_id() == job_id


def _job(panel, job_id: str) -> dict:
    return next(job for job in panel.db.list_youtube_jobs()
                if job["id"] == job_id)


class TestBang:
    def test_every_queued_job_shows_up(self, panel):
        assert panel.table.rowCount() == 4
        assert panel.table.columnCount() == len(COLUMNS)

    def test_the_row_says_item_file_channel_and_status(self, panel):
        _select(panel, "j-cho")
        row = panel.table.currentRow()
        cells = [panel.table.item(row, col).text() for col in range(len(COLUMNS))]
        assert cells[0] == "Mục 1"
        assert cells[1] == "phim.mp4"
        assert cells[2] == "Kênh A"          # đọc ra từ params đã lưu
        assert cells[4] == "Đang chờ"

    def test_a_failed_job_shows_why_instead_of_a_link(self, panel):
        _select(panel, "j-hong")
        row = panel.table.currentRow()
        assert panel.table.item(row, 5).text() == "3"
        assert "xác minh" in panel.table.item(row, 6).text()

    def test_a_finished_job_shows_its_link(self, panel):
        _select(panel, "j-xong")
        row = panel.table.currentRow()
        assert panel.table.item(row, 6).text() == "https://youtu.be/abc123"

    def test_the_filter_narrows_the_list(self, panel):
        panel.filter_combo.setCurrentIndex(1)        # Đang chờ
        assert [job["id"] for job in panel._rows] == ["j-cho"]
        panel.filter_combo.setCurrentIndex(4)        # Thất bại
        assert [job["id"] for job in panel._rows] == ["j-hong"]

    def test_the_summary_counts_everything_not_just_the_filter(self, panel):
        panel.filter_combo.setCurrentIndex(1)
        text = panel.summary.text()
        assert "Đang chờ: 1" in text
        assert "Thất bại: 1" in text
        assert "Đã đăng: 1" in text

    def test_an_empty_queue_says_so(self, panel):
        for job in panel.db.list_youtube_jobs():
            panel.db.delete_youtube_jobs(job_id=job["id"])
        panel.reload()
        assert panel.summary.text() == "Hàng đợi trống."


class TestCanThiep:
    def test_post_now_pulls_the_job_forward(self, panel):
        _select(panel, "j-cho")
        panel._post_now()
        assert _job(panel, "j-cho")["run_at"] <= now() + 1

    def test_defer_pushes_it_back_from_now_not_from_the_old_time(self, panel):
        """Việc đã quá hạn mà cộng dồn vào giờ cũ thì hoãn xong vẫn tới hạn ngay."""
        _select(panel, "j-hong")
        panel.db.update_youtube_job("j-hong", status="pending")
        panel.reload()
        _select(panel, "j-hong")

        panel._defer()

        left = (_job(panel, "j-hong")["run_at"] - now()) / 60
        assert left == pytest.approx(DEFER_MINUTES, abs=1)

    def test_retry_puts_a_failed_job_back_with_a_clean_slate(self, panel):
        _select(panel, "j-hong")
        panel._retry()
        job = _job(panel, "j-hong")
        assert job["status"] == "pending"
        assert job["attempts"] == 0
        assert not job["error"]

    def test_retry_refuses_a_job_that_did_not_fail(self, panel):
        _select(panel, "j-xong")
        panel._retry()
        assert _job(panel, "j-xong")["status"] == "done"

    def test_a_running_job_is_never_touched(self, panel):
        """Vòng nền đang đăng dở — kéo giờ hay xoá lúc này là phá ngang."""
        _select(panel, "j-chay")
        panel._post_now()
        panel._delete()
        job = _job(panel, "j-chay")
        assert job["status"] == "running"
        assert panel.db.youtube_job_exists("j-chay")

    def test_delete_removes_only_the_selected_job(self, panel):
        _select(panel, "j-cho")
        panel._delete()
        assert not panel.db.youtube_job_exists("j-cho")
        assert len(panel.db.list_youtube_jobs()) == 3

    def test_acting_without_a_selection_does_not_crash(self, panel):
        panel.table.setCurrentCell(-1, -1)
        panel._post_now()
        panel._defer()
        panel._retry()
        panel._delete()
        assert len(panel.db.list_youtube_jobs()) == 4


class TestGioDang:
    def test_a_time_in_the_future_says_how_long_is_left(self):
        assert "còn 59 phút" in describe_run_at(now() + 3599)
        assert "còn 2.0 giờ" in describe_run_at(now() + 7200)
        assert "còn 2 ngày" in describe_run_at(now() + 86400 * 2.5)

    def test_a_time_already_past_says_so(self):
        assert "(tới giờ)" in describe_run_at(now() - 5)

    def test_rubbish_does_not_raise(self):
        assert describe_run_at(None) == ""
        assert describe_run_at("không phải số") == ""
        assert describe_run_at(0) == ""


class TestDoiKenh:
    """Đổi profile của việc ĐÃ lên lịch — không phải sửa node rồi chạy lại."""

    def _profiles(self, panel):
        from app.core.models import ProfileRecord
        panel.db.upsert_profiles([
            ProfileRecord(id="pf-001", name="Kênh Mới", group_name="YouTube"),
            ProfileRecord(id="pf-002", name="Kênh Dự Phòng", group_name="YouTube"),
        ])
        panel._profiles(refresh=True)

    def _answer(self, panel, monkeypatch, value):
        """Trả lời hộp thoại chọn kênh bằng *value* (None = bấm Huỷ)."""
        from app.ui import youtube_queue_panel as module
        monkeypatch.setattr(module.ChangeChannelDialog, "ask",
                            lambda self: value)

    def test_a_pending_job_gets_the_new_channel(self, panel, monkeypatch):
        self._profiles(panel)
        self._answer(panel, monkeypatch, "pf-001")
        _select(panel, "j-cho")
        was_due = _job(panel, "j-cho")["run_at"]

        panel._change_channel()

        job = _job(panel, "j-cho")
        assert panel._channel_of(job) == "pf-001"
        # Chỉ đổi kênh: giờ đăng và trạng thái giữ nguyên.
        assert job["run_at"] == pytest.approx(was_due)
        assert job["status"] == "pending"

    def test_cancelling_the_dialog_changes_nothing(self, panel, monkeypatch):
        self._profiles(panel)
        self._answer(panel, monkeypatch, None)
        _select(panel, "j-cho")

        panel._change_channel()

        assert panel._channel_of(_job(panel, "j-cho")) == "Kênh A"

    def test_the_rest_of_the_params_survive(self, panel, monkeypatch):
        panel.db.update_youtube_job("j-cho", params_json=json.dumps(
            {"profile": "Kênh A", "visibility": "unlisted", "tags": "a,b"}))
        panel.reload()
        self._profiles(panel)
        self._answer(panel, monkeypatch, "pf-001")
        _select(panel, "j-cho")

        panel._change_channel()

        params = panel.job_params(_job(panel, "j-cho"))
        assert params == {"profile": "pf-001", "visibility": "unlisted",
                          "tags": "a,b"}

    def test_a_running_or_finished_job_is_refused(self, panel, monkeypatch):
        self._profiles(panel)
        self._answer(panel, monkeypatch, "pf-001")
        for job_id, was in (("j-chay", "Kênh B"), ("j-xong", "Kênh D")):
            _select(panel, job_id)
            panel._change_channel()
            assert panel._channel_of(_job(panel, job_id)) == was

    def test_a_failed_job_can_be_requeued_with_the_new_channel(
            self, panel, monkeypatch):
        """Đổi kênh vì kênh cũ bị chặn — hỏi luôn có xếp lại hàng không."""
        self._profiles(panel)
        self._answer(panel, monkeypatch, "pf-002")
        _select(panel, "j-hong")

        panel._change_channel()          # fixture đã trả lời Yes cho question()

        job = _job(panel, "j-hong")
        assert panel._channel_of(job) == "pf-002"
        assert job["status"] == "pending"
        assert job["attempts"] == 0

    def test_several_selected_jobs_move_together(self, panel, monkeypatch):
        panel.db.add_youtube_job({
            "id": "j-cho-2", "item_name": "Mục 5",
            "video_path": str(pathlib.Path("phim2.mp4")),
            "params_json": json.dumps({"profile": "Kênh A"}),
            "run_at": now() + 7200, "status": "pending"})
        panel.reload()
        self._profiles(panel)
        self._answer(panel, monkeypatch, "pf-001")
        model = panel.table.selectionModel()
        model.clearSelection()
        for job_id in ("j-cho", "j-cho-2"):
            row = next(i for i, job in enumerate(panel._rows)
                       if job["id"] == job_id)
            model.select(panel.table.model().index(row, 0),
                         QItemSelectionModel.Select | QItemSelectionModel.Rows)

        panel._change_channel()

        assert panel._channel_of(_job(panel, "j-cho")) == "pf-001"
        assert panel._channel_of(_job(panel, "j-cho-2")) == "pf-001"

    def test_the_channel_column_shows_the_name_not_the_id(self, panel):
        self._profiles(panel)
        panel.db.update_youtube_job(
            "j-cho", params_json=json.dumps({"profile": "pf-001"}))
        panel.reload()
        _select(panel, "j-cho")

        row = panel.table.currentRow()
        assert panel.table.item(row, 2).text() == "Kênh Mới"

    def test_an_unknown_profile_value_is_shown_as_it_is(self, panel):
        """Profile đã bị xoá khỏi GPM: vẫn phải thấy chữ cũ, không thành trống."""
        self._profiles(panel)
        _select(panel, "j-cho")

        row = panel.table.currentRow()
        assert panel.table.item(row, 2).text() == "Kênh A"

    def test_changing_the_channel_without_a_selection_does_not_crash(
            self, panel, monkeypatch):
        self._answer(panel, monkeypatch, "pf-001")
        panel.table.clearSelection()
        panel.table.setCurrentCell(-1, -1)

        panel._change_channel()

        assert panel._channel_of(_job(panel, "j-cho")) == "Kênh A"

    def test_a_job_that_started_posting_since_the_last_refresh_is_left_alone(
            self, panel, monkeypatch):
        """Bảng vẽ lại 5 giây/lần: dòng đang chọn có thể vừa bắt đầu đăng."""
        self._profiles(panel)
        self._answer(panel, monkeypatch, "pf-001")
        _select(panel, "j-cho")
        # Vòng nền nhận việc ngay sau lượt vẽ bảng gần nhất.
        panel.db.update_youtube_job("j-cho", status="running")

        panel._change_channel()

        assert panel._channel_of(_job(panel, "j-cho")) == "Kênh A"

    def test_the_write_itself_refuses_a_job_that_is_no_longer_editable(self, panel):
        """Chốt cuối nằm trong câu UPDATE, không phải ở lớp kiểm tra phía trên."""
        from app.ui.youtube_queue_panel import EDITABLE_STATUSES

        assert panel.db.update_youtube_job_if_status(
            "j-cho", EDITABLE_STATUSES, error="thử")
        assert not panel.db.update_youtube_job_if_status(
            "j-chay", EDITABLE_STATUSES, error="không được ghi")
        assert _job(panel, "j-chay")["error"] in (None, "")
