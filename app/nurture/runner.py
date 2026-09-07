"""Vòng nền nuôi kênh — chạy SONG SONG với mọi workflow, không tranh việc.

Cùng kiểu với hàng đợi đăng YouTube (``app/engine/youtube_queue.py``): một task
asyncio nằm trên chính EngineLoop, chốc chốc quét xem kênh nào tới lượt thì mở
profile của kênh đó và chạy một phiên. Nhờ vậy nó không đi qua WorkflowExecutor,
không chiếm chỗ trong "Chạy tất cả", và bật/tắt lúc nào cũng được.

Một PHIÊN nuôi của một kênh:
    mở profile -> Groq nghĩ từ khoá (đúng tiếng của nước được gán)
    -> tìm -> vuốt -> bốc đại một video -> xem
    -> âm thầm tải phụ đề -> 15% thì nhờ Groq viết comment và gửi
    -> lặp vài video -> đóng profile -> nghỉ 45-180 phút -> tới lượt sau.

Nguyên tắc không được phá: **profile đang chạy workflow thì phần nuôi phải
nhường**. Nó chỉ bám nhờ thêm một tab (giống lượt đăng tới giờ) khi được bật, và
tuyệt đối không bao giờ đóng trình duyệt của mục đang chạy.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import time

from app.automation.browser import BrowserHub, cdp_url_from_start
from app.native_chrome import is_native_profile_id
from app.automation.open_profiles import OpenProfiles
from app.automation.urban_vpn import (
    VPN_IS_ON, VPN_STILL_ON, get_urban_vpn_ui_state, turn_off_urban_vpn,
)
from app.core.logging_setup import get_logger
from app.core.models import now

from .driver import NurtureDriver, clean_query
from .groq_client import GroqClient, GroqError
from .human import Human
from .languages import hl_of, hl_of_language, language_of
from .prompts import (
    generate_comment, generate_keywords, generate_keywords_batch,
)

log = get_logger("nurture")

# Số lần được phép "đóng rồi chờ" khi GPM còn báo profile đang mở. Những lần này
# không tính vào ``open_retries`` vì chúng chỉ là chờ Chrome cũ tắt hẳn.
STALE_PROFILE_WAITS = 3

# Bỏ một phiên vì IP đang sai thì hẹn lại sau chừng này phút. Ngắn thôi: chỉ cần
# chờ mẻ Flow kia xong là nuôi được bình thường.
VPN_DEFER_MINUTES = 12.0

# Nhiều kênh nuôi song song thì hỏi Groq MỘT lần cho cả nhóm, không phải mỗi kênh
# một lời gọi. Trần này giữ câu trả lời JSON đủ ngắn để không bị cắt giữa chừng —
# một lô quá to mà hỏng thì hỏng từ khoá của tất cả kênh trong lô.
MAX_KEYWORD_BATCH = 6

SIGNED_OUT_REASON = (
    "Profile chưa đăng nhập YouTube — phiên nuôi chỉ xem với tư cách khách nên "
    "không có tác dụng gì. Hãy đăng nhập lại profile rồi bật kênh này lên."
)


def _is_profile_in_use(exc: BaseException) -> bool:
    """GPM báo profile vẫn đang mở — Chrome cũ chưa tắt hẳn, không phải hỏng."""
    text = re.sub(r"[^a-z0-9]+", "", str(exc).lower())
    return "profileinuse" in text or "alreadyinuse" in text


class NurtureRunner:
    """Bật/tắt và điều phối các phiên nuôi kênh."""

    def __init__(self, db, gpm, pm, cfg, hub: BrowserHub | None = None,
                 progress=None, open_profiles: OpenProfiles | None = None) -> None:
        self.db = db
        self.gpm = gpm
        self.pm = pm
        self.cfg = cfg
        self.hub = hub or BrowserHub()
        self.progress = progress
        self.open_profiles = open_profiles or OpenProfiles()
        self.groq = GroqClient(cfg)
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._active: set[str] = set()          # channel_id đang chạy phiên

    # -- vòng đời -----------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="nurture-runner")
        log.info("vòng nuôi kênh đã bật (quét mỗi %.0fs)",
                 self.cfg.nurture.poll_seconds)
        self._emit(type="nurture_started")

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
        log.info("vòng nuôi kênh đã tắt")
        self._emit(type="nurture_stopped")

    def _emit(self, **event) -> None:
        if self.progress:
            try:
                self.progress(event)
            except Exception:  # noqa: BLE001
                pass

    def _stopping(self) -> bool:
        return self._stop.is_set()

    async def _loop(self) -> None:
        """Giữ pool luôn đủ N phiên: kênh nào xong là kênh kế tiếp lên thay ngay.

        Trước đây cả mẻ được ``gather`` chung nên một kênh xem xong vẫn phải chờ
        kênh chậm nhất của mẻ đó, chỗ trống bỏ không hàng chục phút.
        """
        running: dict[str, asyncio.Task] = {}
        stop_wait = asyncio.ensure_future(self._stop.wait())
        try:
            while not self._stop.is_set():
                # Nạp kho từ khoá TRƯỚC khi mở phiên: lúc này biết chính xác
                # nhóm kênh sắp chạy nên cả nhóm đi chung một lời gọi Groq. Để
                # trong phiên mới hỏi thì năm phiên chạy song song lại thành năm
                # lời gọi gần như cùng lúc — đúng thứ vừa bỏ đi.
                #
                # Chỉ nạp cho đúng nhóm sắp được mở: quét mỗi phút mà lượt nào
                # cũng hỏi Groq cho mọi kênh đang bật thì tốn quota cho những
                # kênh còn nghỉ hàng giờ nữa mới tới lượt.
                free = max(0, int(self.cfg.nurture.max_parallel_channels)
                           - len(running))
                upcoming = self.due_channels()[:free] if free else []
                if upcoming:
                    try:
                        await self.refill_keyword_pools(upcoming)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("nạp kho từ khoá theo lô chưa được: %s", exc)
                try:
                    self._fill_slots(running)
                except Exception as exc:  # noqa: BLE001
                    log.warning("vòng quét nuôi kênh lỗi: %s", exc)
                # Thức dậy ngay khi có chỗ trống, và vẫn quét định kỳ để bắt kênh
                # vừa tới lượt trong lúc pool chưa đầy.
                await asyncio.wait(
                    set(running.values()) | {stop_wait},
                    timeout=max(15.0, self.cfg.nurture.poll_seconds),
                    return_when=asyncio.FIRST_COMPLETED)
                self._reap(running)
        finally:
            stop_wait.cancel()
            for task in running.values():
                task.cancel()
            if running:
                await asyncio.gather(*running.values(), return_exceptions=True)
            self._active.clear()

    def _fill_slots(self, running: dict[str, asyncio.Task]) -> int:
        """Mở thêm phiên cho tới khi đủ số profile nuôi cùng lúc."""
        self._reap(running)
        free = max(0, int(self.cfg.nurture.max_parallel_channels) - len(running))
        if not free:
            return 0
        due = self.due_channels()[:free]
        for row in due:
            channel_id = row["id"]
            # Đánh dấu NGAY, không đợi task chạy: vòng quét kế tiếp có thể chen
            # vào trước khi task kịp khởi động và mở trùng đúng kênh đó.
            self._active.add(channel_id)
            running[channel_id] = asyncio.create_task(
                self.run_session(row), name=f"nurture-{channel_id}")
        if due:
            log.info("nuôi: đang chạy %d/%d profile", len(running),
                     int(self.cfg.nurture.max_parallel_channels))
        return len(due)

    def _reap(self, running: dict[str, asyncio.Task]) -> None:
        for channel_id, task in list(running.items()):
            if not task.done():
                continue
            running.pop(channel_id, None)
            self._active.discard(channel_id)
            if task.cancelled():
                continue
            error = task.exception()
            if error is not None:
                log.warning("phiên nuôi %s kết thúc bằng lỗi: %s", channel_id, error)

    # -- điều phối ----------------------------------------------------------
    def due_channels(self, at: float | None = None) -> list[dict]:
        """Kênh đang bật và đã qua giờ hẹn, kênh chưa từng chạy thì tới lượt ngay."""
        moment = now() if at is None else at
        rows = [row for row in self.db.list_nurture_channels(enabled_only=True)
                if not (row.get("next_run_at") or 0) or row["next_run_at"] <= moment]
        return [row for row in rows if row["id"] not in self._active]

    async def run_due_channels(self) -> int:
        """Chạy một mẻ tới lượt rồi chờ xong — dùng cho chạy thử/kiểm thử.

        Vòng nền thật dùng ``_fill_slots`` để pool không bao giờ hụt chỗ.
        """
        settings = self.cfg.nurture
        free_slots = max(0, int(settings.max_parallel_channels) - len(self._active))
        if not free_slots:
            return 0
        due = self.due_channels()[:free_slots]
        if not due:
            return 0
        try:
            await self.refill_keyword_pools(due)
        except Exception as exc:  # noqa: BLE001
            log.warning("nạp kho từ khoá theo lô chưa được: %s", exc)
        await asyncio.gather(*(self.run_session(row) for row in due),
                             return_exceptions=True)
        return len(due)

    def _reschedule(self, channel_id: str, *, error: str = "") -> float:
        low, high = self.cfg.nurture.rest_minutes
        minutes = random.uniform(min(low, high), max(low, high))
        if error:
            minutes = max(5.0, minutes * 0.25)     # lỗi thì thử lại sớm hơn
        moment = now() + minutes * 60
        self.db.update_nurture_channel(channel_id, next_run_at=moment,
                                       last_run_at=now(), last_error=error[:300])
        log.info("kênh %s nghỉ %.0f phút rồi chạy lượt sau", channel_id, minutes)
        return moment

    def _defer(self, channel_id: str, reason: str, *, minutes: float) -> None:
        """Hoãn kênh này một lát — không phải lỗi, chỉ là chưa tới lúc nuôi."""
        self.db.update_nurture_channel(
            channel_id, next_run_at=now() + minutes * 60, last_run_at=now(),
            last_error=reason[:300])

    def _mark_signed_out(self, channel_id: str, profile_name: str) -> None:
        """Kênh đã đăng xuất: ghi rõ lý do và TẮT nó đi.

        Không tắt thì cứ vài tiếng lại một phiên nữa mở profile, hỏi Groq lấy từ
        khoá, xem nửa tiếng — tất cả với tư cách khách. Bộ đếm vẫn tăng nên nhìn
        vào bảng lại tưởng mọi thứ đang chạy tốt.
        """
        fields = {"last_error": SIGNED_OUT_REASON, "last_run_at": now(),
                  "next_run_at": now() + 24 * 3600}
        if bool(getattr(self.cfg.nurture, "disable_when_signed_out", True)):
            fields["enabled"] = 0
        self.db.update_nurture_channel(channel_id, **fields)
        self.db.add_nurture_log(channel_id, "signed_out", detail=SIGNED_OUT_REASON)
        self._emit(type="nurture_signed_out", channel=channel_id,
                   profile=profile_name, error=SIGNED_OUT_REASON)
        log.error("kênh %s chưa đăng nhập -> tắt kênh, không đốt thêm phiên nào",
                  profile_name)

    async def _ip_is_wrong(self, profile, page, *, piggyback: bool) -> str:
        """Trả về lý do PHẢI bỏ phiên này vì IP, hoặc chuỗi rỗng nếu ổn.

        Hai đường khác nhau, và khác nhau có lý do:

        * profile của riêng mình -> tắt hẳn Urban VPN, đúng như lượt đăng
          YouTube vẫn làm trước khi gửi video;
        * đang bám nhờ trình duyệt của mục khác -> chỉ ĐỌC trạng thái. Mục kia
          có thể đang cố tình chạy trên IP nước ngoài (Flow xoay IP để gỡ nghẽn);
          tắt VPN lúc đó là phá ngang công việc của họ. VPN đang bật thì nhường,
          hẹn lượt sau.
        """
        if not bool(getattr(self.cfg.nurture, "vpn_off", True)):
            return ""
        try:
            context = page.context
        except Exception:  # noqa: BLE001
            return ""
        if piggyback:
            state = await get_urban_vpn_ui_state(context)
            if state and state[0] in VPN_IS_ON:
                return (f"mục khác đang chạy trên IP VPN ({state[1] or state[0]}) "
                        "-> nhường, không nuôi bằng IP đó")
            return ""
        try:
            result = await turn_off_urban_vpn(context, profile.name)
        except Exception as exc:  # noqa: BLE001
            detail = re.sub(r"\s+", " ", str(exc)).strip()[:120]
            return f"không tắt được Urban VPN: {detail}"
        if result.status in VPN_STILL_ON:
            return f"Urban VPN vẫn bật ({result.status.value}) -> không nuôi bằng IP VPN"
        return ""

    # -- một phiên ----------------------------------------------------------
    async def run_session(self, channel: dict) -> dict:
        channel_id = channel["id"]
        self._active.add(channel_id)
        name = channel.get("profile_name") or channel.get("profile_id") or "?"
        try:
            return await self._run_session_inner(channel)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            message = re.sub(r"\s+", " ", str(exc)).strip()[:300]
            log.error("phiên nuôi kênh %s lỗi: %s", name, message)
            self.db.add_nurture_log(channel_id, "error", detail=message)
            self._reschedule(channel_id, error=message)
            self._emit(type="nurture_error", channel=channel_id, profile=name,
                       error=message)
            return {"error": message}
        finally:
            self._active.discard(channel_id)

    async def _run_session_inner(self, channel: dict) -> dict:
        settings = self.cfg.nurture
        channel_id = channel["id"]
        profile = self._pick_profile(channel.get("profile_id") or
                                     channel.get("profile_name") or "")
        if profile is None:
            raise RuntimeError(
                f"Không thấy profile {channel.get('profile_name') or '?'!r} trong "
                "Quản lý Profile — hãy chọn lại profile cho kênh này.")

        country = channel.get("country") or "US"
        override = (channel.get("language") or "").strip()
        language = override or language_of(country)
        # Soi comment theo NGÔN NGỮ thật, không theo nước: kênh gán Hàn Quốc mà
        # khán giả Việt thì comment tiếng Việt là đúng, không phải lỗi.
        guard_hl = hl_of_language(override) if override else hl_of(country)
        topic = channel.get("topic") or ""

        # Mỗi tài khoản được nuôi trong một khoảng thời gian bốc ngẫu nhiên; số
        # video xem được là hệ quả của khoảng đó chứ không phải con số đặt trước.
        budget_s = random.uniform(*_pair_float(settings.session_minutes)) * 60.0
        deadline = time.monotonic() + budget_s
        queries = await self._keywords(channel, language, budget_s=budget_s)
        log.info("bắt đầu nuôi kênh %s (%s / %s) — nuôi %.0f phút",
                 profile.name, country, topic[:40], budget_s / 60.0)
        self._emit(type="nurture_session_start", channel=channel_id,
                   profile=profile.name, minutes=round(budget_s / 60.0, 1))

        def out_of_time() -> bool:
            return self._stopping() or time.monotonic() >= deadline

        acquired, piggyback = self._reserve(profile)
        browser = page = None
        watched = commented = 0
        try:
            page, browser = await self._ready_page(profile, piggyback,
                                                   hl=hl_of(country))
            blocked = await self._ip_is_wrong(profile, page, piggyback=bool(piggyback))
            if blocked:
                self.db.add_nurture_log(channel_id, "vpn_skip", detail=blocked)
                self._defer(channel_id, blocked, minutes=VPN_DEFER_MINUTES)
                self._emit(type="nurture_vpn_skip", channel=channel_id,
                           profile=profile.name, detail=blocked)
                log.warning("bỏ phiên nuôi %s: %s", profile.name, blocked)
                return {"skipped": blocked}

            human = Human(page, step_delay=settings.step_delay)
            driver = NurtureDriver(page, human=human, hl=hl_of(country))

            if bool(getattr(settings, "require_login", True)):
                state = await driver.signed_in()
                if state is False:
                    self._mark_signed_out(channel_id, profile.name)
                    return {"signed_out": True}
                if state is None:
                    log.warning("kênh %s: không rõ đã đăng nhập hay chưa -> "
                                "vẫn chạy phiên này", profile.name)

            index = 0
            while not out_of_time():
                if index:
                    # Giữa hai video có một quãng nghỉ thật: xem liền tù tì hàng
                    # chục video không nghỉ giây nào là nhịp của bot.
                    await asyncio.sleep(random.uniform(6.0, 40.0))
                    if out_of_time():
                        break
                    await driver.open_home()

                query = clean_query(queries[index % len(queries)])
                index += 1
                if not await driver.search(query):
                    self.db.add_nurture_log(channel_id, "search_empty", detail=query)
                    continue

                report = await driver.watch_one(
                    settings=settings,
                    comment_writer=self._comment_writer(language, guard_hl),
                    should_stop=out_of_time,
                )
                if not report.get("ok"):
                    self.db.add_nurture_log(channel_id, "skip",
                                            detail=str(report.get("reason") or ""))
                    continue

                watched += 1
                commented += 1 if report.get("commented") else 0
                self.db.add_nurture_log(
                    channel_id, "comment" if report.get("commented") else "watch",
                    video_id=report.get("video_id", ""), title=report.get("title", ""),
                    detail=(report.get("comment") or
                            f"xem {report.get('planned', 0):.0f}s"
                            f"/{report.get('duration', 0):.0f}s · "
                            f"{report.get('duration', 0):.0f}s"))
                self._emit(type="nurture_video", channel=channel_id,
                           profile=profile.name, title=report.get("title", ""),
                           commented=bool(report.get("commented")),
                           query=query)

            self.db.bump_nurture_counters(channel_id, videos=watched,
                                          comments=commented, sessions=1)
            self._reschedule(channel_id)
            log.info("xong phiên nuôi %s sau %.0f phút: xem %d video, comment %d",
                     profile.name, budget_s / 60.0, watched, commented)
            self._emit(type="nurture_session_done", channel=channel_id,
                       profile=profile.name, watched=watched, commented=commented)
            return {"watched": watched, "commented": commented}
        finally:
            if page is not None:
                try:
                    await page.close()
                except Exception:  # noqa: BLE001
                    pass
            self._release(profile, acquired=acquired, piggyback=bool(piggyback))

    # -- profile ------------------------------------------------------------
    def _pick_profile(self, wanted: str):
        """Tra profile theo id trước rồi tới tên. KHÔNG có phương án dự phòng:
        profile quyết định comment đứng tên kênh nào."""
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

    def _reserve(self, profile) -> tuple[bool, str]:
        """(đã khoá profile?, cdp bám nhờ). Bận mà không bám được thì hoãn lượt."""
        if self.pm is None:
            return False, ""
        if self.pm.acquire(profile.id):
            return True, ""
        if not self.cfg.nurture.piggyback_when_busy:
            raise RuntimeError(f"Profile {profile.name} đang bận — hoãn lượt nuôi.")
        piggyback = self.open_profiles.cdp_url(profile.id)
        if not piggyback:
            raise RuntimeError(
                f"Profile {profile.name} đang bận và chưa rõ cổng điều khiển — "
                "hoãn lượt nuôi.")
        self.open_profiles.hold(profile.id)     # đừng đóng khi mục kia xong
        log.info("profile %s đang bận -> nuôi kênh trên một tab riêng", profile.name)
        return False, piggyback

    def _release(self, profile, *, acquired: bool, piggyback: bool) -> None:
        if piggyback:
            # Trình duyệt là của mục kia: trả cờ giữ chỗ, tuyệt đối không đóng.
            self.open_profiles.unhold(profile.id)
        elif acquired or self.pm is None:
            # Hết giờ nuôi thì đóng HẲN profile, không để Chrome nằm lại chiếm
            # RAM và giữ chỗ của kênh kế tiếp.
            self._close_profile(profile)
        if acquired and self.pm is not None:
            self.pm.release(profile.id, success=True)

    async def _ready_page(self, profile, piggyback: str, *, hl: str):
        """Trả về một tab YouTube dùng được, mở lại hẳn profile nếu cần.

        Mở được profile chưa có nghĩa là dùng được: Chrome có thể lên nhưng
        không có context, tab trắng, hoặc YouTube không chịu tải. Những ca đó
        reload không cứu được — phải đóng hẳn profile rồi mở lại.
        """
        if piggyback:
            # Trình duyệt của mục khác: chỉ được mở thêm tab, không được đóng.
            browser = await self._connect(piggyback, profile.id)
            context = (browser.contexts[0] if browser.contexts
                       else await browser.new_context())
            page = await context.new_page()
            await NurtureDriver(page, human=Human(page, step_delay=self.cfg.nurture.step_delay),
                                hl=hl).open_home()
            return page, browser

        attempts = max(1, int(getattr(self.cfg.nurture, "open_retries", 5)))
        last_error: Exception | None = None
        attempt = 0
        stale_waits = 0
        while attempt < attempts:
            attempt += 1
            try:
                cdp = await self._start_profile(profile)
                browser = await self._connect(cdp, profile.id, tries=15)
                context = (browser.contexts[0] if browser.contexts
                           else await browser.new_context())
                page = context.pages[0] if context.pages else await context.new_page()
                await NurtureDriver(
                    page, human=Human(page, step_delay=self.cfg.nurture.step_delay),
                    hl=hl).open_home()
                if attempt > 1:
                    log.info("profile %s mở được ở lượt %d/%d",
                             profile.name, attempt, attempts)
                return page, browser
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                message = re.sub(r"\s+", " ", str(exc)).strip()[:180]
                self._close_profile(profile)

                # "ProfileInUse" nghĩa là Chrome cũ CHƯA tắt xong, không phải
                # profile hỏng: đóng lại rồi chờ lâu hơn, và KHÔNG tính vào 5
                # lượt mở lại — nếu tính thì cả 5 lượt bị đốt sạch trong mấy
                # giây chỉ vì GPM chưa kịp giải phóng.
                if _is_profile_in_use(exc) and stale_waits < STALE_PROFILE_WAITS:
                    stale_waits += 1
                    attempt -= 1
                    wait = 6.0 * stale_waits
                    log.info("profile %s: GPM báo còn đang mở -> đóng và chờ %.0fs "
                             "(lần %d/%d)", profile.name, wait, stale_waits,
                             STALE_PROFILE_WAITS)
                    await asyncio.sleep(wait)
                    continue

                log.warning("profile %s mở lỗi lượt %d/%d: %s",
                            profile.name, attempt, attempts, message)
                if attempt < attempts:
                    # Lùi dần: Chrome vừa bị giết cần thời gian nhả cổng debug,
                    # thử lại sau 2 giây thì lượt sau gần như chắc chắn hỏng nốt.
                    await asyncio.sleep(min(20.0, 3.0 * attempt) + random.uniform(0.0, 2.0))
        reason = re.sub(r"\s+", " ", str(last_error or "")).strip()[:160]
        raise RuntimeError(
            f"Profile {profile.name} mở lại {attempts} lượt vẫn không dùng được: {reason}")

    async def _start_profile(self, profile) -> str:
        start = await asyncio.get_event_loop().run_in_executor(
            None, lambda: self.gpm.start(profile.id, skip_proxy_check="true"))
        cdp = cdp_url_from_start(start)
        self.open_profiles.remember(profile.id, cdp)
        return cdp

    def _close_profile(self, profile) -> None:
        """Đóng HẲN profile (không phải đóng tab) và quên cổng điều khiển cũ."""
        try:
            self.gpm.close_profile(profile.id)
        except Exception as exc:  # noqa: BLE001
            log.debug("đóng profile %s bỏ qua: %s", profile.name, exc)
        self.open_profiles.forget(profile.id)

    async def _connect(self, cdp: str, profile_id: str = "", tries: int = 30):
        for attempt in range(tries):
            try:
                if is_native_profile_id(profile_id):
                    return await self.hub.connect(cdp, profile_id)
                return await self.hub.connect(cdp)
            except Exception:  # noqa: BLE001
                if attempt == tries - 1:
                    raise
                await asyncio.sleep(2)

    # -- Groq ---------------------------------------------------------------
    def _pool_of(self, channel: dict) -> list[str]:
        """Kho từ khoá còn lại của một kênh (hỏng dữ liệu thì coi như rỗng)."""
        try:
            stored = json.loads(channel.get("keywords_json") or "[]")
        except Exception:  # noqa: BLE001
            return []
        return [str(word) for word in stored if str(word or "").strip()]

    def _keyword_floor(self) -> int:
        """Kho dưới mức này thì phải nạp thêm trước khi phiên bắt đầu."""
        return max(4, int(self.cfg.nurture.keywords_per_batch))

    async def refill_keyword_pools(self, rows: list[dict] | None = None) -> int:
        """Nạp kho từ khoá cho NHIỀU kênh bằng một lời gọi Groq mỗi lô.

        Chạy trước khi mở phiên chứ không phải trong phiên. Kho nằm ở
        ``keywords_json`` nên phần nạp thừa không mất đi: phiên sau lấy tiếp,
        và kênh nào còn đủ từ khoá thì lượt này bỏ qua hẳn, không tốn lượt gọi.

        Trả về số kênh vừa được nạp thêm.
        """
        if rows is None:
            rows = [row for row in self.db.list_nurture_channels(enabled_only=True)]
        floor = self._keyword_floor()
        hungry = [row for row in rows if len(self._pool_of(row)) < floor]
        if not hungry:
            return 0
        # Đúng nhóm sắp chạy song song, không hơn: nạp cho cả trăm kênh trong
        # một lượt quét chỉ làm câu trả lời dài ra và dễ hỏng.
        limit = max(1, int(self.cfg.nurture.max_parallel_channels))
        hungry = hungry[:limit]

        count = max(4, int(self.cfg.nurture.keywords_per_batch))
        filled = 0
        for start in range(0, len(hungry), MAX_KEYWORD_BATCH):
            lot = hungry[start:start + MAX_KEYWORD_BATCH]
            payload = [{
                "id": row["id"],
                "topic": row.get("topic") or "",
                "country": row.get("country") or "US",
                "language": (row.get("language") or "").strip(),
            } for row in lot]
            try:
                fresh = await generate_keywords_batch(
                    self.groq, payload, count=count)
            except GroqError as exc:
                # Không hỏng phiên nào cả: kênh nào vào phiên mà vẫn thiếu thì
                # tự sinh lẻ như trước.
                log.info("lô từ khoá %d kênh chưa lấy được: %s", len(lot), exc)
                continue

            for row in lot:
                words = fresh.get(str(row["id"])) or []
                if not words:
                    continue
                pool = list(dict.fromkeys([*self._pool_of(row), *words]))
                self.db.update_nurture_channel(
                    row["id"],
                    keywords_json=json.dumps(pool, ensure_ascii=False))
                # Giữ bản trong bộ nhớ khớp với DB: hàng ``due`` đã được đọc ra
                # trước lượt nạp này, và phiên sắp mở dùng chính dict đó.
                row["keywords_json"] = json.dumps(pool, ensure_ascii=False)
                self.db.add_nurture_log(row["id"], "keywords",
                                        detail=" | ".join(words[:8]))
                filled += 1
            log.info("Groq sinh từ khoá cho %d kênh trong MỘT lượt gọi (%s)",
                     len(fresh), ", ".join(
                         str(row.get("profile_name") or row["id"])
                         for row in lot)[:160])
            self._emit(type="nurture_keywords_batch", channels=len(fresh),
                       requested=len(lot), per_channel=count)
        return filled

    async def _keywords(self, channel: dict, language: str,
                        *, budget_s: float = 0.0) -> list[str]:
        """Từ khoá cho phiên này. Nhớ lại lượt trước để đỡ tốn lượt gọi Groq.

        Kho từ khoá cạn thì mới sinh mẻ mới; sinh lại mỗi phiên vừa tốn quota
        vừa dễ ra trùng nhau vì cùng một prompt. Phiên dài thì cần nhiều từ khoá
        hơn — gõ đi gõ lại đúng 3 từ khoá suốt nửa tiếng là chân dung của bot.

        Đường sinh LẺ ở cuối hàm này là dự phòng: bình thường
        ``refill_keyword_pools`` đã nạp sẵn cho cả nhóm kênh sắp chạy bằng một
        lời gọi duy nhất, nên tới đây kho thường đã đủ. Nó chỉ chạy khi lô kia
        hỏng, hoặc khi phiên dài tới mức xài hết kho giữa chừng.
        """
        stored = self._pool_of(channel)
        if budget_s > 0:
            # Đổi từ khoá tìm kiếm khoảng 3 phút một lần.
            need = max(4, min(int(budget_s / 180.0) + 1,
                              int(self.cfg.nurture.keywords_per_batch)))
        else:
            need = random.randint(*_pair_int(self.cfg.nurture.videos_per_session))
        if len(stored) >= need:
            random.shuffle(stored)
            used, rest = stored[:need], stored[need:]
            self.db.update_nurture_channel(channel["id"],
                                           keywords_json=json.dumps(rest, ensure_ascii=False))
            return used

        fresh = await generate_keywords(
            self.groq, topic=channel.get("topic") or "", country=channel.get("country") or "US",
            language=language, count=int(self.cfg.nurture.keywords_per_batch))
        pool = list(dict.fromkeys([*stored, *fresh]))
        used, rest = pool[:need], pool[need:]
        self.db.update_nurture_channel(channel["id"],
                                       keywords_json=json.dumps(rest, ensure_ascii=False))
        self.db.add_nurture_log(channel["id"], "keywords",
                                detail=" | ".join(fresh[:8]))
        log.info("Groq sinh %d từ khoá bằng %s", len(fresh), language)
        return used or fresh

    def _comment_writer(self, language: str, hl: str):
        async def write(title: str, channel_name: str, context=None) -> str:
            try:
                return await generate_comment(self.groq, title=title,
                                              channel=channel_name,
                                              language=language, hl=hl,
                                              context=context)
            except GroqError as exc:
                # Bỏ lượt là ĐÚNG, không phải hỏng: comment sai tiếng hoặc rơi
                # vào khuôn máy móc mà vẫn đăng thì hại hơn là không đăng gì.
                log.info("bỏ lượt comment: %s", exc)
                return ""
        return write


def _pair_int(pair) -> tuple[int, int]:
    low, high = int(pair[0]), int(pair[1])
    return (min(low, high), max(low, high))


def _pair_float(pair) -> tuple[float, float]:
    low, high = float(pair[0]), float(pair[1])
    return (min(low, high), max(low, high))
