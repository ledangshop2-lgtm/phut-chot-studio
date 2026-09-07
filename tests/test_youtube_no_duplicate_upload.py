"""Lỗi SAU KHI video đã gửi lên YouTube thì TUYỆT ĐỐI không đăng lại.

Tình huống thật: video tải lên xong (Studio đã có bản nháp), tới bước thumbnail
thì lỗi. Cách cũ đóng tab rồi 5 phút sau đăng lại từ đầu — trong khi bản nháp
kia vẫn còn, và video có khi vẫn đang tải nốt. Kết quả: hai video y hệt trên
kênh. Đã gửi video rồi thì phải dừng hẳn và để nguyên hiện trường.
"""
import asyncio
import json

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import ProfileRecord, ProfileRole
from app.engine import youtube_queue as yq
from app.engine.youtube_queue import YoutubePoster


class FakeGpm:
    def __init__(self):
        self.closed: list[str] = []

    def start(self, profile_id, **kwargs):
        return {"remote_debugging_port": 9999}

    def close_profile(self, profile_id):
        self.closed.append(profile_id)


class FakePage:
    def __init__(self, closed: list):
        self._closed = closed

    async def close(self):
        self._closed.append("tab đã đóng")


def _hub(closed: list):
    class FakeContext:
        pages: list = []

        async def new_page(self):
            return FakePage(closed)

    class FakeHub:
        async def connect(self, cdp):
            return type("B", (), {"contexts": [FakeContext()]})()

    return FakeHub()


def _setup(tmp_path, name="dup.sqlite3"):
    db = Database(tmp_path / name)
    db.upsert_profiles([ProfileRecord(id="p0", name="Kenh A", role=ProfileRole.MIXED)])
    gpm = FakeGpm()
    poster = YoutubePoster(db, gpm=gpm, pm=None, cfg=AppConfig(),
                           hub=object(), poll_seconds=30)
    return db, gpm, poster


def _job(db) -> str:
    return db.add_youtube_job({
        "item_id": "i1", "video_path": "a.mp4", "run_at": 0.0,
        "params_json": json.dumps({"profile": "Kenh A", "max_attempts": 3})})


def _driver_failing(video_sent: bool):
    """Driver giả: hỏng ở giữa, có/chưa kịp gửi video tuỳ tham số."""

    class FakeDriver:
        def __init__(self, page, **kwargs):
            self.video_sent = False

        async def upload(self, **kwargs):
            self.video_sent = video_sent
            raise RuntimeError("Thumbnail bị YouTube từ chối")

    return FakeDriver


def test_no_retry_once_the_video_reached_youtube(tmp_path, monkeypatch):
    db, gpm, poster = _setup(tmp_path)
    closed: list[str] = []
    try:
        job_id = _job(db)
        monkeypatch.setattr(yq, "YoutubeDriver", _driver_failing(video_sent=True))
        poster.hub = _hub(closed)

        result = asyncio.run(poster.run_job(db.due_youtube_jobs()[0]))

        assert result["video_sent"] is True
        row = db.list_youtube_jobs()[0]
        assert row["status"] == "failed"          # dừng hẳn ngay lần đầu
        assert db.due_youtube_jobs() == []        # không có lượt hẹn lại
        assert "KHÔNG tự đăng lại" in row["error"]
        assert closed == []                       # tab KHÔNG bị đóng
        assert gpm.closed == []                   # trình duyệt cũng không bị đóng
        assert job_id == row["id"]
    finally:
        db.close()


def test_a_failure_before_the_video_is_sent_still_retries_and_cleans_up(tmp_path,
                                                                       monkeypatch):
    """Hỏng trước khi gửi video (chưa có bản nháp nào): đăng lại là an toàn,
    và phải dọn tab/trình duyệt như cũ."""
    db, gpm, poster = _setup(tmp_path, "safe.sqlite3")
    closed: list[str] = []
    try:
        _job(db)
        monkeypatch.setattr(yq, "YoutubeDriver", _driver_failing(video_sent=False))
        poster.hub = _hub(closed)

        result = asyncio.run(poster.run_job(db.due_youtube_jobs()[0]))

        assert result["video_sent"] is False
        row = db.list_youtube_jobs()[0]
        assert row["status"] == "pending"         # còn được hẹn lại
        assert row["run_at"] > 0
        assert closed == ["tab đã đóng"]          # dọn tab như cũ
        assert gpm.closed == ["p0"]               # đóng trình duyệt như cũ
    finally:
        db.close()


def test_the_driver_marks_the_point_of_no_return_when_the_file_is_attached(tmp_path):
    """Cờ `video_sent` bật đúng lúc file được giao cho YouTube, không sớm hơn."""
    from app.automation.platforms.youtube import YoutubeDriver

    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    seen: list[bool] = []

    class FakePage:
        async def wait_for_selector(self, *a, **k):
            seen.append(True)       # tới đây thì file đã nạp xong

        async def wait_for_timeout(self, *a, **k):
            pass

    driver = YoutubeDriver(FakePage(), human=False)
    attached: list[str] = []

    async def fake_attach(selector, path):
        assert driver.video_sent is False    # CHƯA bật trước khi nạp file
        attached.append(path)

    driver.attach_file = fake_attach
    asyncio.run(driver.select_video(str(video)))

    assert attached and seen
    assert driver.video_sent is True
