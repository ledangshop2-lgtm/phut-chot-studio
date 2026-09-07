"""Xóa mục phải HỦY luôn các lượt đăng đã xếp hàng của nó.

Tình huống thật: node Đăng YouTube ghi việc vào hàng đợi rồi kết thúc ngay, nên
mục đã "xong" từ lâu trong khi lượt đăng còn nằm chờ tới giờ. Người dùng xóa mục
để hủy, nhưng hàng đợi ở bảng riêng — nếu không dọn theo thì vòng quét nền vẫn
mở profile đăng tiếp, và mỗi lần lỗi lại hẹn thử lại sau 5 phút.
"""
import asyncio
import json

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import Item, ProfileRecord, ProfileRole
from app.engine.youtube_queue import YoutubePoster


class FakeGpm:
    def __init__(self):
        self.started: list[str] = []

    def start(self, profile_id, **kwargs):
        self.started.append(profile_id)
        raise RuntimeError("không nên tới đây trong test này")

    def close_profile(self, profile_id):
        pass


class _PmAlwaysBusy:
    """Profile luôn bận -> lượt đăng bám nhờ trình duyệt đang mở, không start GPM."""

    def acquire(self, profile_id: str) -> bool:
        return False

    def release(self, profile_id: str, **kwargs) -> None:
        pass


class _FakePage:
    async def close(self):
        pass


class _FakeContext:
    pages: list = []

    async def new_page(self):
        return _FakePage()


class _FakeHub:
    async def connect(self, cdp):
        return type("B", (), {"contexts": [_FakeContext()]})()


def _setup(tmp_path):
    db = Database(tmp_path / "cancel.sqlite3")
    db.upsert_profiles([ProfileRecord(id="p0", name="Kenh A", role=ProfileRole.MIXED)])
    gpm = FakeGpm()
    poster = YoutubePoster(db, gpm=gpm, pm=None, cfg=AppConfig(),
                           hub=object(), poll_seconds=30)
    return db, gpm, poster


def test_deleting_an_item_drops_its_queued_uploads(tmp_path):
    db, gpm, poster = _setup(tmp_path)
    try:
        item = Item(name="mục sẽ bị xóa")
        db.upsert_item(item)
        db.add_youtube_job({"item_id": item.id, "video_path": "a.mp4", "run_at": 0.0,
                            "params_json": json.dumps({"profile": "Kenh A"})})
        db.add_youtube_job({"item_id": item.id, "video_path": "b.mp4", "run_at": 0.0,
                            "params_json": json.dumps({"profile": "Kenh A"})})
        assert len(db.due_youtube_jobs()) == 2

        db.delete_item(item.id)

        assert db.due_youtube_jobs() == []
        assert asyncio.run(poster.run_due_jobs()) == 0
        assert gpm.started == []            # không mở profile nào nữa
    finally:
        db.close()


def test_a_job_deleted_mid_upload_is_not_retried(tmp_path, monkeypatch):
    """Xóa mục GIỮA CHỪNG: lượt đang chạy hỏng vì trình duyệt đóng, nhưng đó là
    do người dùng hủy — không được hẹn thử lại."""
    db, gpm, poster = _setup(tmp_path)
    try:
        item = Item(name="xóa giữa chừng")
        db.upsert_item(item)
        job_id = db.add_youtube_job({
            "item_id": item.id, "video_path": "a.mp4", "run_at": 0.0,
            "params_json": json.dumps({"profile": "Kenh A", "max_attempts": 3})})

        class FakeDriver:
            def __init__(self, page, **kwargs):
                pass

            async def upload(self, **kwargs):
                # Người dùng bấm xóa đúng lúc video đang tải lên; trình duyệt
                # đóng giữa chừng nên Playwright ném đúng lỗi dưới đây.
                db.delete_item(item.id)
                raise RuntimeError("Page.wait_for_timeout: Target page, context "
                                   "or browser has been closed")

        monkeypatch.setattr("app.engine.youtube_queue.YoutubeDriver", FakeDriver)
        poster.pm = _PmAlwaysBusy()
        poster.hub = _FakeHub()
        poster.open_profiles.remember("p0", "http://127.0.0.1:9999")

        result = asyncio.run(poster.run_job(db.due_youtube_jobs()[0]))

        assert result == {"cancelled": True}
        assert db.youtube_job_exists(job_id) is False
        assert db.due_youtube_jobs() == []      # không có lượt hẹn lại
    finally:
        db.close()


def test_deleting_a_youtube_node_cancels_only_its_unpublished_uploads(tmp_path,
                                                                     monkeypatch):
    """Xóa node Đăng YouTube trong sơ đồ: hủy việc còn chờ, GIỮ lịch sử đã đăng.

    Mục vẫn tồn tại nên link video đã lên kênh còn phải tra được.
    """
    import types

    from app.ui import graph_editor

    db = Database(tmp_path / "node.sqlite3")
    try:
        item = Item(name="sơ đồ")
        db.upsert_item(item)
        common = {"item_id": item.id, "params_json": json.dumps({"profile": "Kenh A"})}
        waiting = db.add_youtube_job({**common, "node_id": "yt1",
                                      "video_path": "chua-dang.mp4", "run_at": 0.0})
        published = db.add_youtube_job({**common, "node_id": "yt1", "status": "done",
                                        "video_path": "da-dang.mp4", "run_at": 0.0,
                                        "video_url": "https://youtu.be/abc"})
        other_node = db.add_youtube_job({**common, "node_id": "yt2",
                                         "video_path": "node-khac.mp4", "run_at": 0.0})

        shown: list[str] = []
        monkeypatch.setattr(graph_editor.QMessageBox, "information",
                            lambda *a, **k: shown.append(a[2]))
        graph_editor.GraphEditor._cancel_queued_uploads(
            types.SimpleNamespace(db=db), "yt1")

        assert db.youtube_job_exists(waiting) is False       # đã hủy
        assert db.youtube_job_exists(published) is True      # lịch sử còn nguyên
        assert db.youtube_job_exists(other_node) is True     # node khác không đụng
        assert shown and "1" in shown[0]                     # có báo cho người dùng
    finally:
        db.close()


def test_a_job_deleted_while_queued_behind_another_is_skipped(tmp_path):
    """Việc xếp sau bị xóa trong lúc việc trước còn chạy: bỏ qua, đừng đăng."""
    db, gpm, poster = _setup(tmp_path)
    try:
        job_id = db.add_youtube_job({
            "item_id": "khong-con", "video_path": "a.mp4", "run_at": 0.0,
            "params_json": json.dumps({"profile": "Kenh A"})})
        due = db.due_youtube_jobs()
        db.delete_youtube_jobs(job_id=job_id)   # xóa sau khi đã bốc khỏi hàng đợi

        # run_due_jobs vẫn nhận danh sách cũ, nhưng phải tra lại trước khi đăng.
        assert asyncio.run(poster.run_due_jobs()) == 0
        assert due and gpm.started == []
    finally:
        db.close()
