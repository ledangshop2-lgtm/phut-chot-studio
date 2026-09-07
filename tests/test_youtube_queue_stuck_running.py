"""Lượt đăng kẹt ở "Đang đăng" sau khi app chết giữa chừng.

``run_job`` đặt trạng thái ``running`` NGAY TRƯỚC khi mở trình duyệt và chỉ dọn
nó ở cuối. Tắt app (hoặc mất điện) giữa hai mốc đó thì bản ghi nằm lại ở
"Đang đăng" mãi mãi: vòng nền chỉ nhận việc ``pending``, còn cửa sổ hàng đợi thì
chặn xoá/đổi kênh/thử lại vì tưởng trình duyệt vẫn đang cầm profile.
"""
import asyncio
import json

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import ProfileRecord, ProfileRole, now
from app.engine.youtube_queue import YoutubePoster
from app.ui.youtube_queue_panel import STUCK_AFTER_HOURS, running_too_long


def _poster(tmp_path):
    db = Database(tmp_path / "stuck.sqlite3")
    db.upsert_profiles([ProfileRecord(id="p0", name="Kenh A", role=ProfileRole.MIXED)])
    poster = YoutubePoster(db, gpm=None, pm=None, cfg=AppConfig(), hub=object(),
                           poll_seconds=30)
    return db, poster


def _job(db, status: str, **fields) -> str:
    job_id = db.add_youtube_job({
        "video_path": "a.mp4", "run_at": now() - 3600,
        "params_json": json.dumps({"profile": "p0"})})
    db.update_youtube_job(job_id, status=status, **fields)
    return job_id


def test_stuck_running_job_is_reclaimed_as_failed(tmp_path):
    """Khởi động lại: lượt kẹt thành "Thất bại" để người dùng còn xử lý được."""
    db, poster = _poster(tmp_path)
    job_id = _job(db, "running", started_at=now() - 130 * 3600, attempts=1)

    assert poster.reclaim_stuck_jobs() == 1

    job = db.get_youtube_job(job_id)
    assert job["status"] == "failed"
    assert job["ended_at"]
    assert "Studio" in job["error"]


def test_reclaim_does_not_requeue_by_itself(tmp_path):
    """KHÔNG tự xếp lại hàng: video có thể đã lên kênh, đăng lại là trùng."""
    db, poster = _poster(tmp_path)
    job_id = _job(db, "running", started_at=now() - 130 * 3600)

    poster.reclaim_stuck_jobs()

    assert db.get_youtube_job(job_id)["status"] != "pending"
    assert not db.due_youtube_jobs()


def test_reclaim_leaves_other_states_alone(tmp_path):
    """Việc đang chờ, đã đăng, đã hỏng đều không bị đụng tới."""
    db, poster = _poster(tmp_path)
    ids = {state: _job(db, state) for state in ("pending", "done", "failed")}

    assert poster.reclaim_stuck_jobs() == 0
    for state, job_id in ids.items():
        assert db.get_youtube_job(job_id)["status"] == state


def test_start_reclaims_before_counting_quota(tmp_path):
    """``start()`` gỡ lượt kẹt trước khi dàn lịch — xác cũ không ăn hạn mức."""
    db, poster = _poster(tmp_path)
    job_id = _job(db, "running", started_at=now() - 130 * 3600)
    seen: list[dict] = []
    poster.progress = seen.append

    async def boot() -> None:
        poster.start()
        await poster.stop()

    asyncio.run(boot())

    assert db.get_youtube_job(job_id)["status"] == "failed"
    assert any(event.get("type") == "youtube_job_reclaimed" for event in seen)


def test_panel_only_unlocks_jobs_running_far_too_long(tmp_path):
    """Cửa sổ hàng đợi vẫn che chắn lượt đang đăng thật."""
    fresh = {"status": "running", "started_at": now() - 60}
    stuck = {"status": "running", "started_at": now() - (STUCK_AFTER_HOURS + 1) * 3600}
    assert not running_too_long(fresh)
    assert running_too_long(stuck)
    assert not running_too_long({"status": "pending", "started_at": 0})
    # Bản ghi cũ chưa từng có started_at: không đoán bừa là nó kẹt.
    assert not running_too_long({"status": "running", "started_at": None})
