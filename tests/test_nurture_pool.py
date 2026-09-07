"""Vòng nuôi phải giữ đủ số profile và tự mở lại profile hỏng.

Ba điều được chốt ở đây:

* pool luôn đủ N profile — kênh nào hết giờ là kênh kế tiếp lên thay ngay, chứ
  không phải chờ cả mẻ cùng xong (cách cũ dùng ``gather`` bỏ trống chỗ hàng chục
  phút);
* mỗi phiên dừng theo khoảng thời gian bốc ngẫu nhiên đã cài, không theo số
  video đặt trước;
* profile mở lỗi thì bị đóng HẲN rồi mở lại, tối đa ``open_retries`` lượt.

Không mở Chrome thật: GPM, trình duyệt và driver đều là bản giả, còn thời gian
thì dùng đồng hồ ảo nên một phiên 30 phút chạy xong trong vài mili giây.
"""
import asyncio
import unittest
from types import SimpleNamespace

from app.core.config import AppConfig
from app.nurture import runner as runner_module
from app.nurture.runner import NurtureRunner

CLOCK = {"t": 0.0}
_REAL_SLEEP = asyncio.sleep


async def _fake_sleep(seconds):
    CLOCK["t"] += float(seconds)
    await _REAL_SLEEP(0)


class FakeGpm:
    def __init__(self, fail_first: dict[str, int] | None = None,
                 in_use_first: dict[str, int] | None = None) -> None:
        self.started: list[str] = []
        self.closed: list[str] = []
        self.fail_first = dict(fail_first or {})
        self.in_use_first = dict(in_use_first or {})

    def start(self, profile_id, **kwargs):
        self.started.append(profile_id)
        stale = self.in_use_first.get(profile_id, 0)
        if stale:
            self.in_use_first[profile_id] = stale - 1
            raise RuntimeError("ProfileInUse")
        left = self.fail_first.get(profile_id, 0)
        if left:
            self.fail_first[profile_id] = left - 1
            raise RuntimeError("GPM: không mở được profile")
        return {"remote_debugging_port": 9222}

    def close_profile(self, profile_id):
        self.closed.append(profile_id)
        return {}


class FakePm:
    def __init__(self) -> None:
        self.held: set[str] = set()

    def acquire(self, profile_id) -> bool:
        if profile_id in self.held:
            return False
        self.held.add(profile_id)
        return True

    def release(self, profile_id, **kwargs) -> None:
        self.held.discard(profile_id)


class FakePage:
    def __init__(self, context=None) -> None:
        self.context = context

    def is_closed(self):
        return False

    async def close(self):
        return None


class FakeContext:
    def __init__(self) -> None:
        self.pages = [FakePage(self)]

    async def new_page(self):
        page = FakePage(self)
        self.pages.append(page)
        return page


class FakeHub:
    async def connect(self, cdp):
        return SimpleNamespace(contexts=[FakeContext()])


class FakeDb:
    def __init__(self, channels) -> None:
        self.channels = {row["id"]: dict(row) for row in channels}
        self.logs: list[tuple] = []
        self.counters: dict[str, dict] = {}

    def list_nurture_channels(self, enabled_only=False):
        return [dict(row) for row in self.channels.values()]

    def update_nurture_channel(self, channel_id, **fields):
        self.channels[channel_id].update(fields)

    def add_nurture_log(self, channel_id, kind, **fields):
        self.logs.append((channel_id, kind, fields))

    def bump_nurture_counters(self, channel_id, **fields):
        self.counters[channel_id] = fields

    def list_profiles(self):
        return [SimpleNamespace(id=f"p{i}", name=f"Profile {i}") for i in range(1, 12)]


class FakeDriver:
    """Xem mỗi video hết đúng 30 giây ảo rồi báo cáo như thật."""

    signed_in_state: bool | None = True

    def __init__(self, page, human=None, hl="en") -> None:
        self.page = page

    async def signed_in(self, *, tries: int = 6):
        return type(self).signed_in_state

    async def open_home(self):
        CLOCK["t"] += 2.0

    async def search(self, query):
        CLOCK["t"] += 3.0
        return True

    async def watch_one(self, *, settings, comment_writer=None, should_stop=None):
        CLOCK["t"] += 30.0
        return {"ok": True, "video_id": "abc", "title": "video",
                "planned": 30.0, "duration": 300.0, "commented": False}


def _channels(count: int) -> list[dict]:
    return [{"id": f"c{i}", "profile_id": f"p{i}", "profile_name": f"Profile {i}",
             "country": "US", "topic": "test", "next_run_at": 0}
            for i in range(1, count + 1)]


def _build(channels, *, fail_first=None, in_use_first=None, parallel=5):
    cfg = AppConfig()
    cfg.nurture.enabled = True
    cfg.nurture.max_parallel_channels = parallel
    cfg.nurture.session_minutes = (20.0, 30.0)
    cfg.nurture.watch_percent = (0.50, 0.70)
    cfg.nurture.piggyback_when_busy = False
    cfg.nurture.poll_seconds = 0.01
    db = FakeDb(channels)
    gpm = FakeGpm(fail_first, in_use_first)
    runner = NurtureRunner(db, gpm, FakePm(), cfg, hub=FakeHub())

    async def keywords(channel, language, *, budget_s=0.0):
        return [f"từ khoá {i}" for i in range(1, 9)]

    runner._keywords = keywords

    # Nhóm test này nói về POOL profile, không phải về Groq. Lượt nạp kho từ
    # khoá theo lô có test riêng (test_nurture_keyword_batch.py); để nguyên ở
    # đây thì vòng nền sẽ gọi API thật trước khi mở phiên nào.
    async def no_refill(rows=None):
        return 0

    runner.refill_keyword_pools = no_refill
    return runner, db, gpm, cfg


class NurturePoolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        CLOCK["t"] = 0.0
        self._saved = (runner_module.time, asyncio.sleep,
                       runner_module.NurtureDriver, runner_module.Human)
        runner_module.time = SimpleNamespace(monotonic=lambda: CLOCK["t"])
        asyncio.sleep = _fake_sleep
        runner_module.NurtureDriver = FakeDriver
        runner_module.Human = lambda page, step_delay=None: None

    def tearDown(self) -> None:
        (runner_module.time, asyncio.sleep,
         runner_module.NurtureDriver, runner_module.Human) = self._saved

    async def test_pool_stays_full_and_every_channel_gets_a_turn(self):
        runner, db, gpm, _cfg = _build(_channels(8))
        running: dict = {}
        peak = 0
        for _ in range(500):
            runner._fill_slots(running)
            peak = max(peak, len(running))
            await _REAL_SLEEP(0)
            runner._reap(running)
            if len(db.counters) == 8:
                break
        self.assertLessEqual(peak, 5)
        self.assertEqual(peak, 5, "pool phải chạy đủ 5 profile cùng lúc")
        self.assertEqual(len(db.counters), 8)
        self.assertEqual(len(gpm.closed), 8, "xong phiên là đóng hẳn profile")

    async def test_background_loop_replaces_a_finished_profile(self):
        runner, db, gpm, _cfg = _build(_channels(8))
        peak = {"n": 0}
        fill = runner._fill_slots

        def watched(running):
            added = fill(running)
            peak["n"] = max(peak["n"], len(running))
            return added

        runner._fill_slots = watched
        runner.start()
        for _ in range(3000):
            await _REAL_SLEEP(0)
            if len(db.counters) == 8:
                break
        await runner.stop()
        self.assertEqual(peak["n"], 5)
        self.assertEqual(len(db.counters), 8)

    async def test_session_ends_inside_the_configured_minutes(self):
        channels = _channels(1)
        runner, db, _gpm, _cfg = _build(channels)
        started = CLOCK["t"]
        await runner.run_session(channels[0])
        spent_minutes = (CLOCK["t"] - started) / 60.0
        # Bốc trong 20–30 phút; video đang xem dở được xem nốt nên cho dôi 1 nhịp.
        self.assertGreaterEqual(spent_minutes, 20.0)
        self.assertLessEqual(spent_minutes, 32.0)
        self.assertGreater(db.counters["c1"]["videos"], 10)

    async def test_broken_profile_is_reopened_then_works(self):
        channels = _channels(1)
        runner, db, gpm, _cfg = _build(channels, fail_first={"p1": 3})
        await runner.run_session(channels[0])
        self.assertEqual(len(gpm.started), 4, "phải mở lại tới khi được")
        self.assertIn("c1", db.counters)

    async def test_broken_profile_gives_up_after_five_attempts(self):
        channels = _channels(1)
        runner, db, gpm, cfg = _build(channels, fail_first={"p1": 99})
        result = await runner.run_session(channels[0])
        self.assertEqual(len(gpm.started), cfg.nurture.open_retries)
        self.assertGreaterEqual(len(gpm.closed), cfg.nurture.open_retries,
                                "mỗi lượt hỏng phải đóng hẳn profile")
        self.assertIn("mở lại", result.get("error", ""))
        self.assertNotIn("c1", db.counters)


    async def test_profile_in_use_waits_instead_of_burning_attempts(self):
        """GPM báo ProfileInUse = Chrome cũ chưa tắt, không phải profile hỏng.

        Lỗi thật ngày 2026-08-11: đóng xong start lại sau 2 giây, GPM còn giữ
        profile nên lượt cuối chết vì ProfileInUse và cả phiên bị bỏ.
        """
        channels = _channels(1)
        runner, db, gpm, cfg = _build(channels, in_use_first={"p1": 3})
        await runner.run_session(channels[0])
        # 3 lần chờ + 1 lần mở được; không lượt nào trong 5 lượt bị tiêu.
        self.assertEqual(len(gpm.started), 4)
        self.assertIn("c1", db.counters, "phải mở được chứ không bỏ phiên")

    async def test_profile_in_use_forever_still_gives_up(self):
        channels = _channels(1)
        runner, db, gpm, cfg = _build(channels, in_use_first={"p1": 99})
        result = await runner.run_session(channels[0])
        from app.nurture.runner import STALE_PROFILE_WAITS
        self.assertEqual(len(gpm.started),
                         STALE_PROFILE_WAITS + cfg.nurture.open_retries)
        self.assertIn("mở lại", result.get("error", ""))


class WatchLengthTests(unittest.TestCase):
    """Xem 50–70% độ dài video, quãng quảng cáo không tính vào đó."""

    def test_percent_window_is_fifty_to_seventy(self):
        from app.nurture.human import pick_watch_seconds
        cfg = AppConfig().nurture
        for duration in (180.0, 600.0):
            values = [pick_watch_seconds(duration, cfg.watch_percent,
                                         cfg.watch_seconds_cap, cfg.watch_seconds)
                      for _ in range(200)]
            self.assertGreaterEqual(min(values), duration * 0.50 - 0.01)
            self.assertLessEqual(max(values), duration * 0.70 + 0.01)

    def test_fixed_seconds_override_wins_when_set(self):
        from app.nurture.human import pick_watch_seconds
        value = pick_watch_seconds(600.0, (0.5, 0.7), (45.0, 900.0), (30.0, 30.0))
        self.assertEqual(value, 30.0)


if __name__ == "__main__":
    unittest.main()
