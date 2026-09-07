"""Hàng đợi đăng YouTube chạy TÁCH BẠCH khỏi workflow.

Node "Đăng YouTube" không tự đứng chờ tới giờ đăng. Nó ghi việc vào hàng đợi rồi
kết thúc ngay, nên mục workflow hoàn tất và các mục sau chạy tiếp bình thường.
Một vòng lặp nền (`YoutubePoster`) chốc chốc quét hàng đợi, tới giờ việc nào thì
mở profile và đăng việc đó.

Nhờ vậy: Edit xong -> mục coi như xong -> mục khác chạy ngay; 3 giờ sau tới giờ
đăng thì lượt đăng mới diễn ra, không ai phải chờ ai.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import random
import re

from app.automation.browser import BrowserHub, cdp_url_from_start
from app.native_chrome import is_native_profile_id
from app.automation.open_profiles import OpenProfiles
from app.automation.platforms.youtube import YoutubeDriver, YoutubeUploadError
from app.automation.urban_vpn import VPN_STILL_ON, turn_off_urban_vpn
from app.core.logging_setup import get_logger
from app.core.models import now
from app.engine import youtube_plan
from app.media import shorts

log = get_logger("youtube-queue")


def short_shaped(video: str) -> bool | None:
    """File này có khổ của một Short không; None = không đo được.

    Cần TRƯỚC khi mở trình duyệt, vì mô tả phải điền ở bước Details mà hộp
    thoại thì chưa nói thật về loại video cho tới bước sau. Đây là thứ duy nhất
    biết chắc được từ sớm, nên #Shorts đi theo nó.
    """
    shape = shorts.probe_shape(video)
    return None if shape is None else shape.is_short

# Trình đọc lịch cũ: còn giữ để mở/điều khiển các lượt đã xếp từ phiên bản
# trước. Lịch mới dùng ``parse_daily_publish_window`` ở dưới: chỉ giờ, lặp hằng
# ngày; tuyệt đối không chọn ngày trước cho từng video.
_REL_RE = re.compile(r"^\+\s*(\d+(?:[.,]\d+)?)\s*([mhd])", re.I)
_CLOCK_RE = re.compile(r"^(\d{1,2})\s*(?:[:h]\s*(\d{1,2}))?\s*h?$", re.I)
_RANGE_RE = re.compile(r"^(.*?)\s*[-–—~]\s*(.+)$")
_DATE_PART_RE = re.compile(r"^(\d{1,4}[/-]\d{1,2}(?:[/-]\d{1,4})?)\s+(.+)$")
_DATE_FORMATS = (
    "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M", "%d-%m-%Y %H:%M",
    "%Y/%m/%d %H:%M", "%d/%m %H:%M",
)
_DATE_ONLY_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%Y/%m/%d", "%d/%m")


def _clock(text: str) -> tuple[int, int] | None:
    """'18' / '18h' / '18h30' / '18:30' -> (giờ, phút)."""
    match = _CLOCK_RE.match(text.strip())
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def _on_day(day: dt.datetime, clock: tuple[int, int]) -> dt.datetime:
    return day.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)


def _parse_date_prefix(text: str, year: int) -> tuple[dt.datetime | None, str]:
    """Tách phần ngày ở đầu chuỗi, trả về (ngày, phần còn lại)."""
    match = _DATE_PART_RE.match(text)
    if not match:
        return None, text
    for fmt in _DATE_ONLY_FORMATS:
        try:
            parsed = dt.datetime.strptime(match.group(1), fmt)
        except ValueError:
            continue
        if "%Y" not in fmt:
            parsed = parsed.replace(year=year)
        return parsed, match.group(2)
    return None, text


def parse_publish_window(value: str, *, base: float | None = None
                         ) -> tuple[float, float]:
    """Đổi ô 'giờ đăng' thành KHOẢNG (đầu, cuối) tính bằng timestamp.

    Nhập một mốc thì đầu == cuối. Nhập một khoảng như '18h-20h' thì trả về đúng
    hai đầu mút, để bên gọi bốc ngẫu nhiên — mỗi video một mốc riêng, nhìn tự
    nhiên hơn là đăng đúng phút tròn hay cách nhau đều tăm tắp.
    """
    text = str(value or "").strip()
    started = dt.datetime.fromtimestamp(base if base is not None else now())
    if not text:
        return started.timestamp(), started.timestamp()

    relative = _REL_RE.match(text)
    if relative:
        amount = float(relative.group(1).replace(",", "."))
        minutes = amount * {"m": 1, "h": 60, "d": 1440}[relative.group(2).lower()]
        moment = (started + dt.timedelta(minutes=minutes)).timestamp()
        return moment, moment

    for fmt in _DATE_FORMATS:                  # ngày + giờ chính xác
        try:
            parsed = dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
        if "%Y" not in fmt:
            parsed = parsed.replace(year=started.year)
        return parsed.timestamp(), parsed.timestamp()

    day, rest = _parse_date_prefix(text, started.year)
    anchor = day or started

    span = _RANGE_RE.match(rest)
    if span:
        first, second = _clock(span.group(1)), _clock(span.group(2))
        if first and second:
            begin = _on_day(anchor, first)
            end = _on_day(anchor, second)
            if end <= begin:                   # '22h-2h' vắt qua nửa đêm
                end += dt.timedelta(days=1)
            if day is None and end <= started:  # cả khoảng đã trôi qua -> mai
                begin += dt.timedelta(days=1)
                end += dt.timedelta(days=1)
            return begin.timestamp(), end.timestamp()

    point = _clock(rest)
    if point:
        moment = _on_day(anchor, point)
        if day is None and moment <= started:
            moment += dt.timedelta(days=1)
        return moment.timestamp(), moment.timestamp()

    raise ValueError(
        f"Không hiểu thời gian đăng {text!r}. Dùng '18h', '18:30', "
        "'18h-20h' (bốc ngẫu nhiên trong khoảng), '20/08/2026 21:30' "
        "hoặc '+30m' / '+2h'.")


def pick_in_window(window: tuple[float, float]) -> float:
    """Bốc một mốc ngẫu nhiên trong khoảng, làm tròn xuống phút."""
    begin, end = window
    if end <= begin:
        return begin
    return float(int(random.uniform(begin, end) // 60) * 60)


def parse_publish_at(value: str, *, base: float | None = None) -> float:
    """Một mốc đăng cụ thể; nhập khoảng thì bốc ngẫu nhiên trong khoảng đó."""
    return pick_in_window(parse_publish_window(value, base=base))


def _daily_clock_parts(value: str) -> tuple[tuple[int, int], tuple[int, int] | None]:
    """Đọc riêng giờ hằng ngày, không nhận ngày tuyệt đối hay ``+2h``.

    Một node Đăng YouTube là một kho video: người dùng chỉ nói "mỗi ngày lúc
    mấy giờ", còn video cụ thể sẽ được bốc khi chuông giờ đó tới. Chấp nhận
    ngày ở đây sẽ âm thầm quay lại cách dàn lịch cũ, nên báo rõ để sửa node.
    """
    text = str(value or "").strip()
    if not text:
        raise ValueError("Đăng YouTube: hãy nhập giờ hằng ngày, ví dụ '18h30' "
                         "hoặc '18h-20h'.")
    if _REL_RE.match(text) or _DATE_PART_RE.match(text):
        raise ValueError("Đăng YouTube chỉ nhận GIỜ hằng ngày, không nhận ngày "
                         "hay '+2h'. Dùng '18h30' hoặc '18h-20h'.")
    span = _RANGE_RE.match(text)
    if span:
        first, second = _clock(span.group(1)), _clock(span.group(2))
        if first and second:
            return first, second
    point = _clock(text)
    if point:
        return point, None
    raise ValueError("Đăng YouTube chỉ nhận giờ hằng ngày như '18h30' hoặc "
                     "khoảng '18h-20h'.")


def _daily_window_on(value: str, day: dt.date) -> tuple[float, float]:
    first, second = _daily_clock_parts(value)
    anchor = dt.datetime.combine(day, dt.time())
    begin = _on_day(anchor, first)
    if second is None:
        return begin.timestamp(), begin.timestamp()
    end = _on_day(anchor, second)
    if end <= begin:                   # 22h-2h: đi qua nửa đêm
        end += dt.timedelta(days=1)
    return begin.timestamp(), end.timestamp()


def parse_daily_publish_window(value: str, *, base: float | None = None
                               ) -> tuple[float, float]:
    """Lượt GIỜ kế tiếp của lịch hằng ngày (chỉ có giờ, không có ngày)."""
    started = dt.datetime.fromtimestamp(base if base is not None else now())
    begin, end = _daily_window_on(value, started.date())
    # Mốc đơn đã qua, hoặc cả khoảng đã kết thúc, thì là lượt ngày mai. Khoảng
    # còn đang mở vẫn là lượt hôm nay — tới giờ, video sẽ được bốc ngay.
    if (end == begin and begin <= started.timestamp()) or \
            (end > begin and end <= started.timestamp()):
        begin += 86400.0
        end += 86400.0
    elif end > begin and begin <= started.timestamp() < end:
        # Node vừa chạy giữa khung 18h-20h: chỉ bốc phần thời gian CÒN LẠI,
        # không bốc 18:10 đã qua rồi khiến hàng đợi vừa tạo đã quá hạn.
        next_minute = float((int(started.timestamp() // 60) + 1) * 60)
        if next_minute < end:
            begin = next_minute
        else:
            begin += 86400.0
            end += 86400.0
    return begin, end


def parse_daily_publish_at(value: str, *, base: float | None = None) -> float:
    """Bốc một thời điểm của lượt hằng ngày kế tiếp trong khung giờ đã chọn."""
    return pick_in_window(parse_daily_publish_window(value, base=base))


def next_daily_publish_at(value: str, *, after: float | None = None) -> float:
    """Bốc mốc mới ở NGÀY SAU lượt ``after`` cho kho video còn lại."""
    anchor = dt.datetime.fromtimestamp(after if after is not None else now()).date()
    begin, end = _daily_window_on(value, anchor + dt.timedelta(days=1))
    return pick_in_window((begin, end))


def describe_when(run_at: float) -> str:
    return dt.datetime.fromtimestamp(run_at).strftime("%d/%m/%Y %H:%M")


def _daily_pool_key(job: dict) -> tuple[str, str, str, str] | None:
    """Kho ứng viên của một node/kênh/loại video, hoặc ``None`` cho lịch cũ."""
    params = youtube_plan.job_params(job)
    if not bool(params.get("pool_mode")) or youtube_plan.job_forced(job):
        return None
    daily_at = str(params.get("daily_publish_at") or "").strip()
    node_id = str(job.get("node_id") or "").strip()
    profile = youtube_plan.job_profile(job)
    if not daily_at or not node_id or not profile:
        return None
    return profile, node_id, youtube_plan.job_kind(job), daily_at


class YoutubePoster:
    """Vòng lặp nền: tới giờ thì mở profile và đăng."""

    def __init__(self, db, gpm, pm, cfg, hub: BrowserHub | None = None,
                 progress=None, poll_seconds: float = 30.0,
                 open_profiles=None) -> None:
        self.open_profiles = open_profiles or OpenProfiles()
        self.db = db
        self.gpm = gpm
        self.pm = pm
        self.cfg = cfg
        self.hub = hub or BrowserHub()
        self.progress = progress
        self.poll_seconds = max(5.0, float(poll_seconds))
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    # -- vòng đời ----------------------------------------------------------
    def start(self) -> None:
        if self._task is None or self._task.done():
            stuck = self.reclaim_stuck_jobs()
            if stuck:
                log.warning("đã gỡ %d lượt kẹt ở 'đang đăng' của phiên trước", stuck)
            moved = self.rebalance_pending_jobs()
            if moved:
                log.info("đã dàn lại %d lượt đăng chờ theo hạn mức từng kênh", moved)
            self._stop.clear()
            self._task = asyncio.create_task(self._loop(), name="youtube-poster")
            log.info("hàng đợi đăng YouTube đã bật (quét mỗi %.0fs)", self.poll_seconds)

    async def stop(self) -> None:
        self._stop.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    def _emit(self, **event) -> None:
        if self.progress:
            try:
                self.progress(event)
            except Exception:  # noqa: BLE001
                pass

    def reclaim_stuck_jobs(self) -> int:
        """Gỡ những lượt còn kẹt ở "đang đăng" từ một phiên đã chết.

        Trạng thái ``running`` chỉ có nghĩa khi tiến trình đang giữ lượt đó còn
        sống: nó được đặt ngay trước khi mở trình duyệt và chỉ được xoá ở cuối
        ``run_job``. App bị tắt ngang, máy khởi động lại hay Playwright chết
        giữa chừng thì không ai chạy nốt đoạn cuối, và bản ghi nằm lại ở
        "Đang đăng" VĨNH VIỄN: vòng nền không nhận (nó chỉ lấy ``pending``),
        còn cửa sổ hàng đợi thì chặn hết xoá/đổi kênh/thử lại vì tưởng trình
        duyệt đang cầm profile. Người dùng hết đường can thiệp.

        Lúc ``start()`` chạy thì chưa lượt nào của phiên này kịp bắt đầu, nên
        mọi ``running`` còn sót đều là xác của phiên trước. Chuyển chúng sang
        ``failed`` chứ KHÔNG tự xếp lại hàng: lượt chết có thể đã kịp gửi video
        lên YouTube, đăng lại là ra hai video y hệt — đúng luật mà ``run_job``
        đã theo khi gặp lỗi sau lúc gửi file. Người dùng xem Studio, chưa có
        thì bấm "Thử lại".
        """
        reclaimed = 0
        for job in self.db.list_youtube_jobs("running"):
            job_id = str(job.get("id") or "")
            started = float(job.get("started_at") or job.get("run_at") or now())
            note = (f"Lượt đăng bắt đầu {describe_when(started)} nhưng app dừng "
                    "giữa chừng, không rõ đã đi tới bước nào. VIDEO CÓ THỂ ĐÃ "
                    "LÊN KÊNH (kể cả dạng nháp) — kiểm tra YouTube Studio "
                    "trước, chưa thấy thì bấm 'Thử lại'.")
            if self.db.update_youtube_job_if_status(
                    job_id, ("running",), status="failed", ended_at=now(),
                    error=note):
                reclaimed += 1
                self._emit(type="youtube_job_reclaimed", job=job_id,
                           item=job.get("item_name"), error=note)
                log.warning("gỡ lượt kẹt từ phiên trước (bắt đầu %s): %s",
                            describe_when(started),
                            job.get("item_name") or job_id)
        return reclaimed

    def rebalance_pending_jobs(self) -> int:
        """Dàn lại những việc cũ còn chờ để màn hình hàng đợi nói đúng lịch.

        Các việc tạo trước khi có luật hạn mức có thể cùng nằm trong một ngày.
        Chờ đến đúng giờ mới dời thì YouTube vẫn không bị đăng quá số lượng,
        nhưng người dùng nhìn hàng đợi sẽ tưởng hệ thống sai. Vì vậy lúc app
        khởi động ta giữ lượt sớm nhất của mỗi kênh/ngày, rồi dời các lượt
        xung đột sang ngày trống kế tiếp. Chỉ đụng ``pending``; lượt đang đăng,
        đã xong, lỗi và lệnh "Đăng ngay" của người dùng đều được giữ nguyên.
        """
        if not youtube_plan.quota_enabled(self.cfg):
            return 0

        jobs = self.db.list_youtube_jobs()
        quotas = youtube_plan.quotas_of(self.cfg)
        today = dt.date.today()
        moved_count = 0

        profiles = {
            youtube_plan.job_profile(job)
            for job in jobs
            if str(job.get("status") or "") == "pending"
            and not youtube_plan.job_forced(job)
            and _daily_pool_key(job) is None
        }
        for profile in profiles:
            # Lượt đã/đang đăng là sự thật, không được xê dịch. Pending sẽ
            # được duyệt theo giờ cũ để việc sớm nhất giữ ngày đã hẹn.
            used = youtube_plan.usage(
                jobs, profile, states=youtube_plan.POSTED_STATES)
            pending = sorted(
                (job for job in jobs
                 if str(job.get("status") or "") == "pending"
                 and not youtube_plan.job_forced(job)
                 and _daily_pool_key(job) is None
                 and youtube_plan.job_profile(job) == profile),
                key=lambda job: (float(job.get("run_at") or 0), str(job.get("id") or "")),
            )
            for job in pending:
                kind = youtube_plan.job_kind(job)
                quota = int(quotas.get(kind, 0) or 0)
                if quota <= 0:
                    continue

                scheduled = dt.datetime.fromtimestamp(float(job.get("run_at") or now()))
                base_day = max(scheduled.date(), today)
                offset = youtube_plan.next_free_day(
                    kind, used=used, quota=quota, base_day=base_day,
                    max_days=int(getattr(self.cfg.youtube, "max_spread_days", 365) or 365),
                )
                target_day = base_day + dt.timedelta(days=offset)
                used[(target_day.strftime("%Y-%m-%d"), kind)] = (
                    used.get((target_day.strftime("%Y-%m-%d"), kind), 0) + 1)

                if target_day == scheduled.date():
                    continue
                moved = youtube_plan.move_to_day(float(job.get("run_at") or now()),
                                                  target_day)
                # Vòng nền có thể vừa lấy việc này để đăng. UPDATE có điều
                # kiện tránh đổi lịch một video đã rời hàng chờ.
                if self.db.update_youtube_job_if_status(
                        str(job.get("id") or ""), ("pending",), run_at=moved):
                    moved_count += 1
                    self._emit(type="youtube_schedule_rebalanced",
                               job=str(job.get("id") or ""), profile=profile,
                               kind=kind, run_at=moved)
        return moved_count

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.run_due_jobs()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("vòng quét hàng đợi lỗi: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.poll_seconds)
            except asyncio.TimeoutError:
                continue

    # -- chạy việc ---------------------------------------------------------
    async def run_due_jobs(self) -> int:
        """Chạy việc đã tới giờ: khác profile thì song song, cùng profile nối đuôi.

        Một profile là một trình duyệt, không thể đăng hai video cùng lúc trên
        đó. Nhưng hai kênh khác nhau thì chẳng liên quan gì nhau — bắt kênh B
        chờ kênh A tải xong một video 4 GB là phí vô ích.

        Lịch mới đưa nhiều video vào *kho* của một node. Khi kho tới giờ, chỉ
        một ứng viên được bốc ngẫu nhiên; các file không được chọn vẫn chờ lượt
        ngày mai. Nhờ vậy người dùng không phải chọn ngày cho 10 video từ đầu.
        """
        due = self.db.due_youtube_jobs()
        if not due:
            return 0

        # Một entry là một việc bình thường, hoặc cả kho ứng viên của một node.
        # Gom trước theo profile để vẫn chạy các kênh khác nhau song song.
        by_profile: dict[str, list[tuple[float, list[dict], tuple | None]]] = {}
        pools: dict[tuple[str, str, str, str], list[dict]] = {}
        for job in due:
            key = _daily_pool_key(job)
            if key is not None:
                pools.setdefault(key, []).append(job)
                continue
            profile = youtube_plan.job_profile(job)
            by_profile.setdefault(profile, []).append(
                (float(job.get("run_at") or 0), [job], None))
        for key, jobs in pools.items():
            by_profile.setdefault(key[0], []).append(
                (min(float(job.get("run_at") or 0) for job in jobs), jobs, key))

        async def one_profile(entries: list[tuple[float, list[dict], tuple | None]]) -> None:
            for _when, jobs, pool_key in sorted(entries, key=lambda entry: entry[0]):
                if self._stop.is_set():
                    return
                if pool_key is not None:
                    await self._run_due_daily_pool(pool_key)
                    continue
                job = jobs[0]
                # Việc xếp hàng phía sau có thể đã bị xóa, bị hoãn hoặc ĐỔI KÊNH
                # trong lúc việc trước chạy (cả loạt có khi mất hàng giờ). Đọc
                # lại nguyên bản ghi ngay trước khi đăng, chứ không dùng bản đã
                # chụp từ đầu lượt quét — nếu không thì cửa sổ hàng đợi sửa gì
                # cũng vô nghĩa với những việc đang xếp hàng.
                fresh = self.db.get_youtube_job(job["id"])
                if fresh is None:
                    log.info("bỏ qua việc đã bị xóa: %s",
                             job.get("item_name") or job["id"])
                    continue
                if str(fresh.get("status") or "") != "pending":
                    log.info("bỏ qua việc không còn ở trạng thái chờ (%s): %s",
                             fresh.get("status"), fresh.get("item_name") or job["id"])
                    continue
                if float(fresh.get("run_at") or 0) > now():
                    log.info("bỏ qua việc vừa được hoãn sang %.0f: %s",
                             float(fresh.get("run_at") or 0),
                             fresh.get("item_name") or job["id"])
                    continue
                if not self._quota_allows(fresh):
                    continue
                await self.run_job(fresh)

        await asyncio.gather(*(one_profile(jobs) for jobs in by_profile.values()),
                             return_exceptions=True)
        return len(due)

    def _daily_pool_candidates(self, pool_key: tuple[str, str, str, str]) -> list[dict]:
        """Đọc mới kho ứng viên — bảng hàng đợi có thể vừa bị người dùng sửa."""
        return [
            job for job in self.db.list_youtube_jobs("pending")
            if _daily_pool_key(job) == pool_key
        ]

    def _pool_quota_allows(self, job: dict) -> bool:
        """Kiểm tra suất hôm nay nhưng KHÔNG tự dời một video riêng lẻ."""
        if youtube_plan.job_forced(job):
            return True
        kind = youtube_plan.job_kind(job)
        quota = youtube_plan.quotas_of(self.cfg).get(kind, 0)
        if quota <= 0:
            return True
        posted = youtube_plan.usage(
            self.db.list_youtube_jobs(), youtube_plan.job_profile(job),
            states=youtube_plan.POSTED_STATES, exclude_id=str(job.get("id") or ""))
        return posted.get((dt.date.today().strftime("%Y-%m-%d"), kind), 0) < quota

    def _move_pool_to_tomorrow(self, jobs: list[dict]) -> float | None:
        """Tất cả ứng viên chưa chọn cùng chuyển sang lượt kế tiếp của node."""
        if not jobs:
            return None
        params = youtube_plan.job_params(jobs[0])
        daily_at = str(params.get("daily_publish_at") or "").strip()
        if not daily_at:
            return None
        # Nếu app khởi động muộn sau giờ hẹn, vẫn tính lượt kế tiếp từ HÔM NAY,
        # không dựa trên timestamp đã cũ của một job legacy.
        anchor = max(float(job.get("run_at") or 0) for job in jobs)
        anchor = max(anchor, now())
        moved = next_daily_publish_at(daily_at, after=anchor)
        for job in jobs:
            self.db.update_youtube_job_if_status(
                str(job.get("id") or ""), ("pending",), run_at=moved, error="")
        return moved

    async def _run_due_daily_pool(self, pool_key: tuple[str, str, str, str]) -> None:
        """Bốc đúng một video từ kho của node khi khung giờ hôm nay tới."""
        candidates = self._daily_pool_candidates(pool_key)
        if not candidates:
            return
        # Có thể người dùng vừa hoãn cả kho trong lúc vòng quét đang gom nhóm.
        due = [job for job in candidates if float(job.get("run_at") or 0) <= now()]
        if not due:
            return
        selected = random.choice(due)
        if not self._pool_quota_allows(selected):
            moved = self._move_pool_to_tomorrow(candidates)
            log.info("Kênh %s đã đủ suất %s hôm nay — kho node %s chuyển sang %s",
                     pool_key[0], pool_key[2], pool_key[1],
                     describe_when(moved) if moved else "lượt sau")
            return

        # Chọn xong mới dời *những* video còn lại. Video được bốc giữ nguyên
        # trạng thái pending để ``run_job`` nhận và chuyển nó sang running.
        others = [job for job in candidates if str(job.get("id")) != str(selected.get("id"))]
        moved = self._move_pool_to_tomorrow(others)
        self._emit(type="youtube_pool_selected", job=str(selected.get("id") or ""),
                   node=pool_key[1], profile=pool_key[0], kind=pool_key[2],
                   remaining=len(others), next_run_at=moved)
        await self.run_job(selected)

    def _quota_allows(self, job: dict) -> bool:
        """Kênh này hôm nay còn suất cho loại video đó không.

        Đây là chỗ gác cổng THẬT: lịch được chia sẵn lúc xếp hàng, nhưng hai
        mục workflow chạy song song có thể cùng xếp một video dài vào hôm nay,
        và người dùng cũng hoãn/đổi giờ bằng tay được. Hết suất thì việc bị dời
        sang ngày trống gần nhất chứ không bị bỏ.

        Bấm "Đăng ngay" là lệnh tay, đi trước hạn mức — người dùng đang nhìn
        vào màn hình và biết mình muốn gì.
        """
        if youtube_plan.job_forced(job):
            return True
        kind = youtube_plan.job_kind(job)
        quota = youtube_plan.quotas_of(self.cfg).get(kind, 0)
        if quota <= 0:
            return True
        profile = youtube_plan.job_profile(job)
        jobs = self.db.list_youtube_jobs()
        job_id = str(job.get("id") or "")
        posted = youtube_plan.usage(jobs, profile,
                                    states=youtube_plan.POSTED_STATES,
                                    exclude_id=job_id)
        today = dt.date.today()
        if posted.get((today.strftime("%Y-%m-%d"), kind), 0) < quota:
            return True

        booked = youtube_plan.usage(jobs, profile,
                                    states=youtube_plan.BOOKED_STATES,
                                    exclude_id=job_id)
        offset = youtube_plan.next_free_day(
            kind, used=booked, quota=quota, base_day=today, start_offset=1,
            max_days=int(getattr(self.cfg.youtube, "max_spread_days", 365) or 365))
        moved = youtube_plan.move_to_day(
            float(job.get("run_at") or now()), today + dt.timedelta(days=offset))
        self.db.update_youtube_job(job_id, run_at=moved)
        log.info("Kênh %s đã đủ %d %s hôm nay — dời '%s' sang %s",
                 profile or "?", quota,
                 "short" if kind == "short" else "video dài",
                 job.get("item_name") or job_id, describe_when(moved))
        self._emit(type="youtube_quota_deferred", job=job_id, profile=profile,
                   kind=kind, run_at=moved, quota=quota)
        return False

    def _pick_profile(self, wanted: str):
        """Profile đã chọn cho node, tra theo id trước rồi tới tên.

        KHÔNG có phương án dự phòng: profile quyết định video lên kênh nào, nên
        chọn đại một profile khác đồng nghĩa với đăng nhầm kênh. Không tìm thấy
        thì trả về None để lượt đăng dừng lại và báo lỗi.
        """
        target = str(wanted or "").strip().lower()
        if not target:
            return None
        profiles = self.db.list_profiles()
        for profile in profiles:
            if str(profile.id).lower() == target:
                return profile
        for profile in profiles:
            if (profile.name or "").strip().lower() == target:
                return profile
        return None

    async def run_job(self, job: dict) -> dict:
        params = json.loads(job.get("params_json") or "{}")
        job_id = job["id"]
        wanted = str(params.get("profile") or "").strip()
        profile = self._pick_profile(wanted)
        if profile is None:
            reason = (f"Không thấy profile {wanted!r} trong Quản lý Profile — "
                      "hãy chọn lại profile cho node Đăng YouTube."
                      if wanted else
                      "Node Đăng YouTube chưa chọn profile (kênh) để đăng.")
            self.db.update_youtube_job(job_id, status="failed", ended_at=now(),
                                       error=reason)
            self._emit(type="youtube_job_failed", job=job_id, error=reason,
                       will_retry=False)
            log.error("%s", reason)
            return {"error": reason}

        # Profile có thể đang được một MỤC KHÁC chạy dở dùng. Không chờ nó: bám
        # vào chính trình duyệt đang mở và làm việc trên MỘT TAB RIÊNG, đúng cách
        # các node song song trong một sơ đồ vẫn dùng chung một profile. Chỉ khi
        # không biết endpoint CDP của nó thì mới đành hoãn lại.
        acquired = False
        piggyback = ""
        if self.pm is not None:
            acquired = self.pm.acquire(profile.id)
            if not acquired:
                piggyback = self.open_profiles.cdp_url(profile.id)
                if not piggyback:
                    delay = max(30.0, float(self.poll_seconds))
                    self.db.update_youtube_job(
                        job_id, status="pending", run_at=now() + delay,
                        error=f"Profile {profile.name} đang bận và chưa rõ cổng "
                              "điều khiển, chờ lượt sau.")
                    self._emit(type="youtube_job_waiting", job=job_id,
                               profile=profile.name, retry_in=delay)
                    log.info("profile %s đang bận, không rõ CDP -> hoãn %.0f giây",
                             profile.name, delay)
                    return {"waiting": profile.name}
                log.info("profile %s đang bận -> mở thêm tab để đăng, "
                         "mục kia vẫn chạy bình thường", profile.name)

        self.db.update_youtube_job(job_id, status="running", started_at=now(),
                                   attempts=int(job.get("attempts") or 0) + 1)
        self._emit(type="youtube_job_start", job=job_id, item=job.get("item_name"),
                   video=job.get("video_path"), profile=profile.name)
        log.info("bắt đầu đăng '%s' bằng profile %s",
                 (job.get("video_path") or "")[-60:], profile.name)

        browser = None
        page = None
        driver = None
        leave_tab_open = False
        if piggyback:
            self.open_profiles.hold(profile.id)     # đừng đóng khi mục kia xong
        try:
            if piggyback:
                cdp = piggyback
            else:
                start = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: self.gpm.start(profile.id, skip_proxy_check="true"))
                cdp = cdp_url_from_start(start)
                self.open_profiles.remember(profile.id, cdp)
            for attempt in range(30):
                try:
                    if is_native_profile_id(profile.id):
                        browser = await self.hub.connect(cdp, profile.id)
                    else:
                        browser = await self.hub.connect(cdp)
                    break
                except Exception:  # noqa: BLE001
                    if attempt == 29:
                        raise
                    await asyncio.sleep(2)
            context = (browser.contexts[0] if browser.contexts
                       else await browser.new_context())
            from app.profile_backends import ProfileBackendClient
            if isinstance(self.gpm, ProfileBackendClient):
                await self.gpm.show_upload_browser(profile.id, browser)
            # Bám nhờ thì LUÔN mở tab mới: tab hiện có đang là chỗ làm việc của
            # mục kia, đụng vào là phá ngang họ.
            if piggyback:
                page = await context.new_page()
            else:
                page = context.pages[0] if context.pages else await context.new_page()

            # TẮT VPN TRƯỚC KHI GỬI VIDEO. Flow xoay IP qua Urban VPN lúc chờ
            # render, và cái IP nước ngoài đó còn nguyên khi tới giờ đăng. Đăng
            # bằng IP VPN là tự dựng cờ cho kênh, nên phải tắt ở đây — vẫn còn
            # trước "điểm không quay lại", hỏng thì hoãn lại chưa mất gì.
            if bool(params.get("vpn_off", True)):
                vpn = await turn_off_urban_vpn(context, profile.name)
                if vpn.status in VPN_STILL_ON:
                    raise YoutubeUploadError(
                        f"VPN của profile {profile.name} vẫn đang bật sau khi đã "
                        f"cố tắt ({vpn.error or vpn.status.value}) — dừng trước "
                        "khi gửi video để khỏi đăng bằng IP VPN.")

            driver = YoutubeDriver(
                page,
                human=bool(params.get("human_like", True)),
                step_delay=(float(params.get("step_delay_min") or 0.8),
                            float(params.get("step_delay_max") or 2.5)),
            )
            report = await driver.upload(
                video=job["video_path"],
                thumbnail=job.get("thumb_path") or "",
                description=job.get("description") or "",
                tags=[t for t in (job.get("tags") or "").split(",") if t.strip()],
                playlist_first=bool(params.get("playlist_first", True)),
                ai_altered=params.get("ai_altered"),
                end_screen=bool(params.get("end_screen", True)),
                visibility=str(params.get("visibility") or "public"),
                video_kind=str(params.get("video_kind") or "auto"),
                expect_short=short_shaped(job["video_path"]),
                short_hashtag=bool(params.get("short_hashtag", True)),
                checks_timeout=float(params.get("checks_timeout") or 3600.0),
                upload_timeout=float(params.get("upload_timeout") or 1800.0),
            )
            self.db.update_youtube_job(job_id, status="done", ended_at=now(),
                                       video_url=report.get("url") or "", error="")
            self._emit(type="youtube_job_done", job=job_id, url=report.get("url"),
                       item=job.get("item_name"))
            log.info("đăng xong: %s", report.get("url") or "(không lấy được link)")
            return report
        except Exception as exc:  # noqa: BLE001
            message = re.sub(r"\s+", " ", str(exc)).strip()[:300]
            attempts = int(job.get("attempts") or 0) + 1
            retries = int(params.get("max_attempts") or 3)
            # Người dùng xóa mục GIỮA CHỪNG: đóng trình duyệt làm lượt này lỗi,
            # nhưng đó là lỗi do chính họ hủy. Đừng hẹn thử lại — không còn việc.
            if not self.db.youtube_job_exists(job_id):
                self._emit(type="youtube_job_cancelled", job=job_id,
                           item=job.get("item_name"))
                log.info("lượt đăng bị hủy vì mục đã bị xóa: %s", message)
                return {"cancelled": True}
            # ĐÃ GỬI VIDEO rồi mới lỗi (hỏng ở mô tả/thumbnail/playlist/kiểm tra…):
            # YouTube đang giữ một bản nháp và có thể vẫn đang nhận nốt file.
            # Đăng lại từ đầu là ra HAI video y hệt trên kênh. Nên: dừng hẳn, và
            # để nguyên tab — đóng tab lúc video còn đang tải là giết nó giữa chừng.
            sent = bool(driver is not None and driver.video_sent)
            if sent:
                leave_tab_open = True
                message = (message[:200] + " | VIDEO ĐÃ GỬI LÊN YOUTUBE trước khi "
                           "lỗi -> KHÔNG tự đăng lại (tránh trùng video). Tab để "
                           "nguyên, vào Studio kiểm tra bản nháp rồi xử lý tay.")
            failed = sent or attempts >= retries or \
                isinstance(exc, YoutubeUploadError) and "không thấy file" in message.lower()
            self.db.update_youtube_job(
                job_id, status="failed" if failed else "pending",
                ended_at=now() if failed else None, error=message,
                run_at=job["run_at"] if failed else now() + 300)
            self._emit(type="youtube_job_failed", job=job_id, error=message,
                       will_retry=not failed, video_sent=sent)
            if sent:
                log.error("đăng thất bại SAU KHI đã gửi video: %s | dừng hẳn, "
                          "không đăng lại để khỏi trùng — tab vẫn mở trên profile %s",
                          message, profile.name)
            else:
                log.error("đăng thất bại (lần %d/%d): %s%s", attempts, retries, message,
                          "" if failed else " -> thử lại sau 5 phút")
            return {"error": message, "video_sent": sent}
        finally:
            if leave_tab_open:
                # Video đang nằm trong tay YouTube: có thể còn đang tải nốt, và
                # bản nháp thì chắc chắn đã có. Không đóng tab, cũng không đóng
                # trình duyệt (đóng profile là tab chết theo) — để nguyên hiện
                # trường cho người dùng vào Studio xử lý.
                log.warning("GIỮ NGUYÊN tab đăng dở trên profile %s — video có thể "
                            "còn đang tải lên. Trình duyệt sẽ không tự đóng; xong "
                            "việc thì tự đóng tay.", profile.name)
            else:
                if page is not None:
                    try:
                        await page.close()
                    except Exception:  # noqa: BLE001
                        pass
                if piggyback:
                    # Trình duyệt là của mục kia: trả cờ giữ chỗ, đóng đúng cái tab
                    # của mình, tuyệt đối không đóng profile.
                    self.open_profiles.unhold(profile.id)
                elif acquired or self.pm is None:
                    try:
                        await asyncio.get_event_loop().run_in_executor(
                            None, lambda: self.gpm.close_profile(profile.id))
                        self.open_profiles.forget(profile.id)
                    except Exception:  # noqa: BLE001
                        pass
            if piggyback and leave_tab_open:
                # Trả cờ giữ chỗ dù vẫn để tab mở: giữ mãi thì profile không bao
                # giờ đóng được nữa. Tab vẫn còn cho tới khi mục kia đóng máy.
                self.open_profiles.unhold(profile.id)
            if acquired:
                # Nhả khoá dù trình duyệt còn mở. Ôm khoá vĩnh viễn là chặn đứng
                # mọi việc sau của kênh này, hỏng còn nặng hơn cái đang chữa.
                self.pm.release(profile.id, success=True)
