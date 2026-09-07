"""Va chạm giữa hàng đợi đăng và workflow đang chạy.

Tình huống thật: mục 2 đang chạy và đang giữ một profile, thì tới giờ đăng của
mục 1. Nếu lượt đăng chen vào profile đó, nó vừa không mở nổi GPM vừa ĐÓNG trình
duyệt ngay giữa lúc mục 2 đang làm việc.
"""
import asyncio
import datetime as dt
import json

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import ProfileRecord, ProfileRole, ProfileState, now
from app.engine.youtube_queue import YoutubePoster


class FakeGpm:
    def __init__(self):
        self.started: list[str] = []
        self.closed: list[str] = []

    def start(self, profile_id, **kwargs):
        self.started.append(profile_id)
        raise RuntimeError("không nên tới đây trong test này")

    def close_profile(self, profile_id):
        self.closed.append(profile_id)


class FakePm:
    """Khoá profile y như ProfileManager: giữ rồi thì người khác không lấy được."""

    def __init__(self, db):
        self.db = db

    def acquire(self, profile_id: str) -> bool:
        profile = self.db.get_profile(profile_id)
        if profile and profile.state == ProfileState.FREE:
            self.db.set_profile_state(profile_id, ProfileState.IN_USE)
            return True
        return False

    def release(self, profile_id: str, *, success: bool = False, error=None) -> None:
        self.db.set_profile_state(profile_id, ProfileState.FREE)


def _setup(tmp_path, names=("Kenh A",)):
    db = Database(tmp_path / "conflict.sqlite3")
    db.upsert_profiles([
        ProfileRecord(id=f"p{i}", name=name, role=ProfileRole.MIXED)
        for i, name in enumerate(names)])
    gpm = FakeGpm()
    poster = YoutubePoster(db, gpm=gpm, pm=FakePm(db), cfg=AppConfig(),
                           hub=object(), poll_seconds=30)
    return db, gpm, poster


def _job(db, profile: str, video: str = "a.mp4", run_at: float = 0.0) -> str:
    return db.add_youtube_job({
        "video_path": video, "run_at": run_at,
        "params_json": json.dumps({"profile": profile})})


def test_publish_goes_ahead_on_a_busy_profile_by_opening_its_own_tab(tmp_path):
    """Mục 2 đang chạy Flow/GPT trên profile, tới giờ đăng của mục 1: cứ đăng.

    Bám vào trình duyệt đang mở và làm việc trên MỘT TAB RIÊNG — không start GPM
    lần hai, không đóng trình duyệt, không cướp khoá của mục kia.
    """
    db, gpm, poster = _setup(tmp_path)
    started_pages: list[str] = []

    class FakePage:
        async def close(self):
            started_pages.append("đóng tab")

    class FakeContext:
        pages = ["tab-cua-muc-2"]

        async def new_page(self):
            started_pages.append("mở tab mới")
            return FakePage()

    class FakeBrowser:
        contexts = [FakeContext()]

    class FakeHub:
        async def connect(self, cdp):
            started_pages.append(f"nối {cdp}")
            return FakeBrowser()

    poster.hub = FakeHub()
    # Mục 2 đang giữ profile, và app biết trình duyệt của nó ở cổng nào.
    db.set_profile_state("p0", ProfileState.IN_USE)
    poster.open_profiles.remember("p0", "http://127.0.0.1:9999")
    try:
        _job(db, "Kenh A")
        asyncio.run(poster.run_due_jobs())

        assert "nối http://127.0.0.1:9999" in started_pages
        assert "mở tab mới" in started_pages       # KHÔNG đụng tab của mục 2
        assert gpm.started == []                   # không start GPM lần hai
        assert gpm.closed == []                    # không đóng trình duyệt mục kia
        assert db.get_profile("p0").state == ProfileState.IN_USE  # khoá còn nguyên
        assert poster.open_profiles.held("p0") is False           # đã trả cờ giữ chỗ
    finally:
        db.close()


def test_the_other_item_may_not_close_a_browser_a_publish_is_borrowing(tmp_path):
    """Cờ giữ chỗ: mục kia xong việc cũng không được đóng trình duyệt khi lượt
    đăng đang mượn nó."""
    from app.core.config import AppConfig as _Cfg
    from app.engine.executor import WorkflowExecutor

    db, gpm, poster = _setup(tmp_path)
    closed: list[str] = []

    class Gpm:
        def close_profile(self, pid):
            closed.append(pid)

    ex = WorkflowExecutor(db=db, gpm=Gpm(), pm=None, cfg=_Cfg(), store=None,
                          hub=object(), open_profiles=poster.open_profiles)
    try:
        poster.open_profiles.remember("p0", "http://127.0.0.1:9999")
        poster.open_profiles.hold("p0")
        asyncio.run(ex._gpm_close("p0"))
        assert closed == []                        # bị giữ lại, chưa đóng

        poster.open_profiles.unhold("p0")
        asyncio.run(ex._gpm_close("p0"))
        assert closed == ["p0"]                    # hết mượn thì đóng bình thường
        assert poster.open_profiles.cdp_url("p0") == ""
    finally:
        db.close()


def test_publish_waits_only_when_the_busy_browser_cannot_be_reached(tmp_path):
    """Phương án cuối: profile bận mà app KHÔNG biết cổng điều khiển của nó
    (ví dụ trình duyệt do lần chạy trước để lại). Khi đó thà hoãn còn hơn chen
    vào mù quáng."""
    db, gpm, poster = _setup(tmp_path)
    try:
        # Mục 2 đang chạy và đang giữ profile, sổ không có endpoint nào.
        db.set_profile_state("p0", ProfileState.IN_USE)
        job_id = _job(db, "Kenh A")

        asyncio.run(poster.run_due_jobs())

        job = db.list_youtube_jobs()[0]
        assert job["id"] == job_id
        assert job["status"] == "pending"          # vẫn nằm chờ, không mất
        assert job["run_at"] > now()               # đã lùi sang lượt quét sau
        assert "đang bận" in job["error"]
        assert gpm.started == []                   # không đụng vào GPM
        assert gpm.closed == []                    # KHÔNG đóng trình duyệt mục 2
        assert db.get_profile("p0").state == ProfileState.IN_USE   # khoá còn nguyên
    finally:
        db.close()


def test_the_job_runs_once_the_other_item_releases_the_profile(tmp_path):
    db, gpm, poster = _setup(tmp_path)
    try:
        db.set_profile_state("p0", ProfileState.IN_USE)
        _job(db, "Kenh A")
        asyncio.run(poster.run_due_jobs())
        assert db.list_youtube_jobs()[0]["status"] == "pending"

        # Mục 2 chạy xong, trả profile; lượt đăng tới giờ là chạy được.
        db.set_profile_state("p0", ProfileState.FREE)
        db.update_youtube_job(db.list_youtube_jobs()[0]["id"], run_at=0.0)
        asyncio.run(poster.run_due_jobs())

        job = db.list_youtube_jobs()[0]
        assert gpm.started == ["p0"]               # lần này mới thật sự mở
        assert job["status"] in ("pending", "failed")   # FakeGpm cố tình ném lỗi
        assert db.get_profile("p0").state == ProfileState.FREE    # đã trả khoá
    finally:
        db.close()


def test_two_channels_publish_at_the_same_time_instead_of_queueing(tmp_path):
    """Hai kênh khác nhau không liên quan gì nhau, không nên bắt kênh sau chờ
    kênh trước tải xong một video vài GB."""
    db, _gpm, poster = _setup(tmp_path, names=("Kenh A", "Kenh B"))
    order: list[str] = []

    async def fake_run_job(job):
        params = json.loads(job["params_json"])
        order.append(f"bắt đầu {params['profile']}")
        await asyncio.sleep(0.05)
        order.append(f"xong {params['profile']}")

    poster.run_job = fake_run_job
    try:
        _job(db, "Kenh A", "a.mp4")
        _job(db, "Kenh B", "b.mp4")
        asyncio.run(poster.run_due_jobs())
    finally:
        db.close()

    # Cả hai bắt đầu trước khi cái nào kết thúc -> chạy song song.
    assert order[:2] == ["bắt đầu Kenh A", "bắt đầu Kenh B"]


def test_two_videos_on_the_same_channel_stay_in_order(tmp_path):
    db, _gpm, poster = _setup(tmp_path)
    order: list[str] = []

    async def fake_run_job(job):
        order.append(f"bắt đầu {job['video_path']}")
        await asyncio.sleep(0.03)
        order.append(f"xong {job['video_path']}")

    poster.run_job = fake_run_job
    try:
        _job(db, "Kenh A", "mot.mp4", run_at=1.0)
        _job(db, "Kenh A", "hai.mp4", run_at=2.0)
        asyncio.run(poster.run_due_jobs())
    finally:
        db.close()

    # Một trình duyệt không đăng hai video cùng lúc -> phải nối đuôi, đúng thứ tự.
    assert order == ["bắt đầu mot.mp4", "xong mot.mp4",
                     "bắt đầu hai.mp4", "xong hai.mp4"]


def test_startup_rebalances_old_pending_videos_by_channel_and_day(tmp_path):
    """Lịch cũ có thể dồn ba video dài một ngày; khởi động phải dàn lại ngay."""
    db, _gpm, poster = _setup(tmp_path)
    day = dt.date.today()
    run_at = [
        dt.datetime.combine(day, dt.time(hour, minute)).timestamp()
        for hour, minute in ((18, 10), (19, 20), (20, 30))
    ]
    try:
        for index, when in enumerate(run_at):
            db.add_youtube_job({
                "video_path": f"long-{index}.mp4", "run_at": when,
                "params_json": json.dumps({"profile": "Kenh A",
                                              "kind_measured": "long"}),
            })

        assert poster.rebalance_pending_jobs() == 2
        jobs = sorted(db.list_youtube_jobs(), key=lambda job: job["run_at"])
    finally:
        db.close()

    assert [dt.datetime.fromtimestamp(job["run_at"]).date() for job in jobs] == [
        day, day + dt.timedelta(days=1), day + dt.timedelta(days=2)]
    assert [dt.datetime.fromtimestamp(job["run_at"]).time().replace(second=0,
                                                                        microsecond=0)
            for job in jobs] == [dt.time(18, 10), dt.time(19, 20), dt.time(20, 30)]


def test_daily_pool_picks_one_random_video_only_when_its_time_arrives(tmp_path):
    """Ba file trong cùng node không bị dàn ngày trước; đúng giờ mới bốc một."""
    db, _gpm, poster = _setup(tmp_path)
    selected: list[str] = []

    async def fake_run_job(job):
        selected.append(job["video_path"])
        db.update_youtube_job(job["id"], status="done", ended_at=now())

    poster.run_job = fake_run_job
    params = json.dumps({
        "profile": "Kenh A", "pool_mode": True, "daily_publish_at": "18h",
        "kind_measured": "long",
    })
    try:
        for index in range(3):
            db.add_youtube_job({
                "node_id": "node-kho", "video_path": f"video-{index}.mp4",
                "run_at": 0, "params_json": params,
            })
        asyncio.run(poster.run_due_jobs())
        jobs = db.list_youtube_jobs()
    finally:
        db.close()

    assert len(selected) == 1 and selected[0] in {"video-0.mp4", "video-1.mp4", "video-2.mp4"}
    waiting = [job for job in jobs if job["status"] == "pending"]
    assert len(waiting) == 2
    assert len({job["run_at"] for job in waiting}) == 1
    next_run = dt.datetime.fromtimestamp(waiting[0]["run_at"])
    assert next_run.date() == dt.date.today() + dt.timedelta(days=1)
    assert next_run.time().replace(second=0, microsecond=0) == dt.time(18)


def test_done_video_uses_the_daily_quota_before_a_pool_is_picked(tmp_path):
    """``done`` phải tính là đã đăng, nếu không kho lại đăng video dài thứ hai."""
    db, _gpm, poster = _setup(tmp_path)
    selected: list[str] = []

    async def fake_run_job(job):
        selected.append(job["video_path"])

    poster.run_job = fake_run_job
    params = json.dumps({
        "profile": "Kenh A", "pool_mode": True, "daily_publish_at": "18h",
        "kind_measured": "long",
    })
    try:
        db.add_youtube_job({
            "node_id": "da-dang", "video_path": "xong.mp4", "run_at": 0,
            "status": "done", "started_at": now(), "ended_at": now(),
            "params_json": json.dumps({"profile": "Kenh A", "kind_measured": "long"}),
        })
        for index in range(2):
            db.add_youtube_job({
                "node_id": "node-kho", "video_path": f"cho-{index}.mp4",
                "run_at": 0, "params_json": params,
            })
        asyncio.run(poster.run_due_jobs())
        waiting = db.list_youtube_jobs("pending")
    finally:
        db.close()

    assert selected == []
    assert len(waiting) == 2
    assert all(dt.datetime.fromtimestamp(job["run_at"]).date()
               == dt.date.today() + dt.timedelta(days=1) for job in waiting)


def test_a_queued_job_is_re_read_so_a_channel_change_still_lands(tmp_path):
    """Đổi kênh trong cửa sổ hàng đợi lúc video trước đang tải: vẫn phải ăn.

    Cả loạt cùng một kênh chạy nối đuôi và có khi mất hàng giờ. Nếu vòng đăng
    dùng bản ghi đã chụp từ đầu lượt quét thì mọi thao tác sửa trong lúc đó —
    đổi kênh, hoãn giờ — đều rơi vào hư không mà không ai báo gì.
    """
    db, _gpm, poster = _setup(tmp_path, names=("Kenh A", "Kenh B"))
    posted: list[tuple[str, str]] = []
    second = None

    async def fake_run_job(job):
        params = json.loads(job.get("params_json") or "{}")
        posted.append((job["video_path"], str(params.get("profile") or "")))
        if job["video_path"] == "mot.mp4":
            # Người dùng đổi kênh của việc đang xếp hàng ngay lúc này.
            db.update_youtube_job(
                second, params_json=json.dumps({"profile": "Kenh B"}))

    poster.run_job = fake_run_job
    try:
        _job(db, "Kenh A", "mot.mp4", run_at=1.0)
        second = _job(db, "Kenh A", "hai.mp4", run_at=2.0)
        asyncio.run(poster.run_due_jobs())
    finally:
        db.close()

    assert posted == [("mot.mp4", "Kenh A"), ("hai.mp4", "Kenh B")]


def test_a_job_deferred_while_the_batch_runs_is_not_posted_now(tmp_path):
    """Bấm «Hoãn 30 phút» lúc video trước đang tải thì phải hoãn thật."""
    db, _gpm, poster = _setup(tmp_path)
    posted: list[str] = []
    second = None

    async def fake_run_job(job):
        posted.append(job["video_path"])
        if job["video_path"] == "mot.mp4":
            db.update_youtube_job(second, run_at=now() + 1800)

    poster.run_job = fake_run_job
    try:
        _job(db, "Kenh A", "mot.mp4", run_at=1.0)
        second = _job(db, "Kenh A", "hai.mp4", run_at=2.0)
        asyncio.run(poster.run_due_jobs())
    finally:
        db.close()

    assert posted == ["mot.mp4"]
