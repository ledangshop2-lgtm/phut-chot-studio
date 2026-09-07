"""Lái một tab YouTube như một người xem thật: tìm — vuốt — chọn — xem — comment.

ĐÃ KIỂM CHỨNG TRỰC TIẾP 2026-08-15 bằng profile GPM "Flow 004" (giao diện tiếng
Việt), chạy thật một lượt tìm-kiếm/xem/dò-comment với từ khoá tiếng Nhật:

* Ô tìm kiếm: ``input#search`` — khớp 1 phần tử; gõ tay + Enter ra đúng trang
  ``/results?search_query=…``.
* Kết quả: ``ytd-video-renderer a#video-title`` — khớp 16 video.
* Trang xem: ``video`` chạy thật (``paused=false``), ``video.duration`` đọc được.
* Tên kênh: cả 6 selector thử đều trả đúng tên. NHƯNG đọc ngay sau khi trang
  vừa đổi thì còn dính dữ liệu của trang trước -> phải chờ nó khác đi (xem
  ``channel_name``).
* Ô comment: ``ytd-comments #placeholder-area`` / ``#simplebox-placeholder`` /
  ``ytd-comment-simplebox-renderer`` — mỗi cái khớp 1 phần tử trên video CÓ bật
  bình luận. Video khoá bình luận thì cả ba đều bằng 0 và ``#comments`` chỉ
  chứa ``ytd-message-renderer`` ("Tính năng bình luận đã bị tắt").
* Like: ``ytd-menu-renderer like-button-view-model button`` — khớp 2.
  Subscribe: ``ytd-subscribe-button-renderer button`` — khớp 2.

Đo được 2/3 video bốc ngẫu nhiên KHOÁ BÌNH LUẬN, nên đó là đường chạy thường
gặp chứ không phải ngoại lệ — phải nhận ra nó cho rẻ thay vì chờ hết timeout.

Mọi bước vẫn có nhiều phương án và không bước nào được phép làm hỏng cả phiên:
không comment được thì bỏ lượt comment, không thấy video thì tìm từ khoá khác.
"""
from __future__ import annotations

import asyncio
import random
import re

from app.core.logging_setup import get_logger

from . import page_context
from .human import Human, pick_watch_seconds

log = get_logger("nurture-driver")

HOME_URL = "https://www.youtube.com/"

# Kết quả tìm kiếm: mỗi video là một <ytd-video-renderer>; link tiêu đề là #video-title.
RESULT_LINKS = ("ytd-video-renderer a#video-title, "
                "ytd-compact-video-renderer a#video-title")
SEARCH_BOX = ("input#search, ytd-searchbox input#search, "
              "input[name=search_query], div#center input")

# Ô comment: YouTube dựng dần khi cuộn tới, nên phải cuộn xuống trước rồi mới hỏi.
COMMENT_PLACEHOLDER = ("ytd-comments #placeholder-area, "
                       "ytd-comment-simplebox-renderer #placeholder-area, "
                       "ytd-comments #simplebox-placeholder")
COMMENT_INPUT = "ytd-commentbox #contenteditable-root[contenteditable=true]"
COMMENT_SUBMIT = ("ytd-commentbox #submit-button button, "
                  "ytd-commentbox #submit-button")

# Nút "Bỏ qua quảng cáo". YouTube đổi tên class này nhiều lần và các bản cũ vẫn
# còn chạy song song, nên liệt kê hết thay vì cược vào một cái.
AD_SKIP = (".ytp-skip-ad-button, .ytp-ad-skip-button-modern, .ytp-ad-skip-button, "
           ".ytp-ad-skip-button-slot button, button.ytp-skip-ad-button")
# Banner quảng cáo đè lên khung hình — có nút X riêng, không phải nút Bỏ qua.
AD_OVERLAY_CLOSE = (".ytp-ad-overlay-close-button, "
                    ".ytp-ad-overlay-slot .ytp-ad-overlay-close-container")


def video_id_from_url(url: str) -> str:
    """Bóc id video khỏi mọi dạng link YouTube gặp trong lúc lướt."""
    text = str(url or "")
    match = re.search(r"[?&]v=([A-Za-z0-9_\-]{11})", text)
    if match:
        return match.group(1)
    match = re.search(r"(?:youtu\.be/|/shorts/|/embed/)([A-Za-z0-9_\-]{11})", text)
    return match.group(1) if match else ""


class NurtureDriver:
    def __init__(self, page, *, human: Human, hl: str = "en") -> None:
        self.page = page
        self.human = human
        self.hl = hl or "en"

    # -- mở trang -----------------------------------------------------------
    # Trên masthead của YouTube, đăng nhập rồi thì có nút avatar; chưa đăng
    # nhập thì chỗ đó là một liên kết tới trang đăng nhập của Google. Hai dấu
    # hiệu này loại trừ nhau nên đọc được trạng thái mà không cần đụng gì.
    SIGNED_IN_JS = """() => {
      if (document.querySelector('#avatar-btn, ytd-active-account-header-renderer, '
          + 'ytd-topbar-menu-button-renderer img#img')) return 'in';
      if (document.querySelector('a[href*="accounts.google.com/ServiceLogin"], '
          + 'a[href*="accounts.google.com/signin"], '
          + 'ytd-button-renderer a[href*="ServiceLogin"]')) return 'out';
      return 'unknown';
    }"""

    async def signed_in(self, *, tries: int = 6) -> bool | None:
        """Profile này còn đăng nhập YouTube không?

        ``True``/``False`` khi đọc được dấu hiệu rõ ràng, ``None`` khi không dám
        kết luận. Trả ``None`` chứ không trả ``False`` là có chủ ý: YouTube đổi
        giao diện thì bên gọi chỉ mất một cảnh báo, chứ không tự tắt sạch mọi
        kênh đang nuôi tốt.
        """
        for attempt in range(max(1, tries)):
            try:
                state = str(await self.page.evaluate(self.SIGNED_IN_JS) or "")
            except Exception:  # noqa: BLE001
                state = ""
            if state == "in":
                return True
            if state == "out":
                return False
            # Masthead dựng sau khi trang đã tải; chờ thêm một nhịp rồi hỏi lại.
            if attempt + 1 < tries:
                await self.page.wait_for_timeout(1200)
        log.warning("không đọc được trạng thái đăng nhập YouTube")
        return None

    async def open_home(self) -> None:
        """Vào trang chủ trước khi tìm.

        Nhảy thẳng vào ``/results?search_query=…`` cũng ra kết quả, nhưng không
        ai gõ URL đó cả — người ta mở YouTube, nhìn trang chủ một lúc rồi mới gõ
        vào ô tìm kiếm. Chuỗi referrer/điều hướng vì thế mới hợp lý.
        """
        await self.page.goto(f"{HOME_URL}?hl={self.hl}", wait_until="domcontentloaded",
                             timeout=90000)
        await self.page.wait_for_timeout(random.randint(1800, 4200))
        await self.human.wiggle()
        if random.random() < 0.55:               # liếc qua trang chủ một chút
            await self.human.scroll(random.randint(200, 700))
            await self.human.pause("ngó trang chủ")

    async def search(self, query: str) -> bool:
        """Gõ từ khoá vào ô tìm kiếm rồi Enter. False nếu không thấy ô đâu."""
        box = self.page.locator(SEARCH_BOX).first
        try:
            await box.wait_for(state="visible", timeout=20000)
        except Exception as exc:  # noqa: BLE001
            log.warning("không thấy ô tìm kiếm: %s", exc)
            return False

        await self.human.click(box, what="ô tìm kiếm")
        await self.human.pause("đặt con trỏ", scale=0.5)
        await self.human.type_text(query)
        # Gõ xong người ta còn liếc bảng gợi ý một nhịp rồi mới Enter.
        await self.page.wait_for_timeout(random.randint(500, 2200))
        await self.human.hesitate(0.2)
        await self.page.keyboard.press("Enter")
        try:
            await self.page.wait_for_selector(RESULT_LINKS, timeout=30000)
        except Exception:  # noqa: BLE001
            log.info("từ khoá %r không ra video nào", query[:40])
            return False
        await self.page.wait_for_timeout(random.randint(1200, 3000))
        log.info("đã tìm: %s", query[:60])
        return True

    # -- chọn video ---------------------------------------------------------
    async def pick_video(self, *, scroll_rounds: tuple[int, int] = (2, 7)) -> dict:
        """Vuốt lướt kết quả rồi bốc ĐẠI một video trong số đang nhìn thấy.

        Không lấy kết quả đầu tiên: một tài khoản lúc nào cũng bấm đúng video số
        1 là hành vi của script, không phải của người đang lướt. Vuốt trước rồi
        chọn trong khoảng đã lướt qua mới đúng cách người ta xem danh sách.
        """
        await self.human.browse_scroll(scroll_rounds)
        await self.human.wiggle()

        links = self.page.locator(RESULT_LINKS)
        count = await links.count()
        if not count:
            return {}

        # Ưu tiên nhẹ phần đầu danh sách (người thật vẫn hay chọn quanh top 10)
        # nhưng vẫn với tới tận cuối những gì đã cuộn qua.
        upper = min(count, random.randint(6, 24))
        index = min(int(random.triangular(0, upper, upper * 0.35)), count - 1)
        target = links.nth(index)

        info = {"index": index}
        try:
            info["title"] = (await target.get_attribute("title")) or \
                            (await target.inner_text())
            info["url"] = await target.get_attribute("href") or ""
        except Exception:  # noqa: BLE001
            info.setdefault("title", "")
            info.setdefault("url", "")
        info["video_id"] = video_id_from_url(info.get("url") or "")

        if not await self.human.click(target, what="mở video"):
            return {}
        try:
            await self.page.wait_for_selector("video", timeout=45000)
        except Exception as exc:  # noqa: BLE001
            log.warning("mở video nhưng không thấy trình phát: %s", exc)
            return {}
        await self.page.wait_for_timeout(random.randint(2000, 4500))

        # Sau khi vào trang, lấy lại id/tiêu đề từ chính URL — chuẩn hơn thuộc
        # tính href đọc được ở danh sách (link có thể là /shorts, có ?list=…).
        info["video_id"] = video_id_from_url(self.page.url) or info["video_id"]
        info["title"] = (await self.video_title()) or info.get("title") or ""
        info["channel"] = await self.channel_name(avoid=str(info.get("title") or ""))
        log.info("đang xem #%d: %s — %s", index, str(info["title"])[:60],
                 info["channel"][:30])
        return info

    async def video_title(self) -> str:
        return str(await self._text_of(
            "h1.ytd-watch-metadata yt-formatted-string, h1.title yt-formatted-string,"
            " ytd-watch-metadata h1"))[:200]

    async def channel_name(self, *, avoid: str = "") -> str:
        """Tên kênh. Chờ tới khi nó hết là dữ liệu của trang trước.

        Đo thật 2026-08-15: đọc ngay sau khi ``<video>`` xuất hiện thì lấy phải
        tên kênh của trang KẾT QUẢ (kiểu "Khoa học viễn tưởng • 2016"), trong
        khi chờ thêm vài giây rồi đọc lại thì ra đúng tên thật. Ghi nhầm tên
        kênh khiến prompt viết comment về sai kênh.
        """
        selector = ("ytd-channel-name#channel-name a, #owner #channel-name a,"
                    " ytd-video-owner-renderer #channel-name a")
        previous = ""
        for attempt in range(6):
            name = str(await self._text_of(selector))[:120].strip()
            # Ổn định (hai lần đọc giống nhau) và không phải mẩu của trang cũ.
            if name and name == previous and (not avoid or name not in avoid):
                return name
            previous = name
            if attempt < 5:
                await self.page.wait_for_timeout(1200)
        return previous

    async def _text_of(self, selector: str) -> str:
        try:
            return await self.page.evaluate(
                "sel => { const e = document.querySelector(sel);"
                " return e ? (e.innerText || e.textContent || '').trim() : ''; }",
                selector)
        except Exception:  # noqa: BLE001
            return ""

    async def duration(self) -> float:
        """Độ dài video thật, tính bằng giây (0 nếu chưa đọc được).

        Ưu tiên ``videoDetails.lengthSeconds`` chứ KHÔNG phải ``video.duration``:
        trong lúc quảng cáo chèn đang chạy, thẻ ``<video>`` là của QUẢNG CÁO nên
        ``duration`` trả về 15-30 giây. Lấy nhầm số đó thì một video 40 phút bị
        tính ra chỉ xem vài giây rồi thoát — hỏng hẳn ý nghĩa của việc nuôi.
        """
        try:
            value = await self.page.evaluate(
                "() => { try { const d = window.ytInitialPlayerResponse.videoDetails;"
                " return Number(d.lengthSeconds) || 0; } catch (e) { return 0; } }")
            if float(value or 0) > 0:
                return float(value)
        except Exception:  # noqa: BLE001
            pass
        if await self.ad_showing():
            return 0.0          # thà không biết còn hơn lấy độ dài quảng cáo
        try:
            value = await self.page.evaluate(
                "() => { const v = document.querySelector('video');"
                " return v && isFinite(v.duration) ? v.duration : 0; }")
            return float(value or 0)
        except Exception:  # noqa: BLE001
            return 0.0

    # -- quảng cáo ----------------------------------------------------------
    async def ad_showing(self) -> bool:
        """Trình phát đang chèn quảng cáo hay không (class ``ad-showing``)."""
        try:
            return bool(await self.page.evaluate(
                "() => { const p = document.querySelector('#movie_player');"
                " return !!(p && p.classList.contains('ad-showing')); }"))
        except Exception:  # noqa: BLE001
            return False

    # Nút Bỏ qua hay có bản sao ẩn (kích thước 0) nằm cạnh bản thật — đã vấp
    # đúng chuyện này với nút transcript. Lấy TOẠ ĐỘ của cái có kích thước thật
    # rồi rê chuột tới bấm: vừa trúng đúng nút, vừa là cú click chuột thật.
    _SKIP_RECT_JS = """(selector) => {
      for (const e of document.querySelectorAll(selector)) {
        const r = e.getBoundingClientRect();
        if (r.width > 8 && r.height > 8 && e.getAttribute('aria-hidden') !== 'true') {
          return {x: r.left, y: r.top, w: r.width, h: r.height};
        }
      }
      return null;
    }"""

    async def _click_rect(self, selector: str, what: str) -> bool:
        try:
            rect = await self.page.evaluate(self._SKIP_RECT_JS, selector)
        except Exception:  # noqa: BLE001
            return False
        if not rect:
            return False
        # Bấm lệch khỏi tâm một chút: cú click nào cũng rơi đúng tâm hình chữ
        # nhật là thứ người thật không làm được.
        x = rect["x"] + rect["w"] * random.uniform(0.25, 0.75)
        y = rect["y"] + rect["h"] * random.uniform(0.3, 0.7)
        await self.human.pause(what, scale=0.5)
        try:
            await self.page.mouse.move(x, y, steps=random.randint(6, 18))
            await self.page.wait_for_timeout(random.randint(70, 260))
            await self.page.mouse.click(x, y)
        except Exception as exc:  # noqa: BLE001
            log.debug("bấm %s lỗi: %s", what, exc)
            return False
        return True

    async def skip_ads(self, *, max_wait: float = 90.0) -> float:
        """Bỏ qua quảng cáo đang chèn; trả về số giây đã trôi vì nó.

        Nút "Bỏ qua" chỉ sáng sau vài giây — đo trên YouTube thật ngày
        2026-08-11 là 5.2 giây — và một lượt có thể có hai quảng cáo liên tiếp
        (pod "1/2"), nên phải bám tới khi trình phát hết ``ad-showing`` chứ
        không bấm một phát rồi thôi.

        Người thật bấm gần như ngay khi nút sáng, nhưng không phải đúng mili-giây
        đầu tiên; ``human.pause`` lo nhịp đó.
        """
        await self._close_overlay_ad()
        if not await self.ad_showing():
            return 0.0

        loop = asyncio.get_event_loop()
        start = loop.time()
        log.info("gặp quảng cáo -> chờ nút Bỏ qua")
        skipped = 0
        while loop.time() - start < max_wait:
            if not await self.ad_showing():
                break
            if await self._click_rect(AD_SKIP, "bấm Bỏ qua quảng cáo"):
                skipped += 1
                await self.page.wait_for_timeout(random.randint(600, 1600))
                continue
            # Chưa cho bỏ qua: ngồi chờ như mọi người xem khác.
            await self.page.wait_for_timeout(random.randint(700, 1500))
        spent = loop.time() - start
        log.info("hết quảng cáo sau %.0fs (bấm bỏ qua %d lần) — không tính vào "
                 "thời lượng xem", spent, skipped)
        await self._close_overlay_ad()
        return spent

    async def _close_overlay_ad(self) -> bool:
        """Đóng banner quảng cáo đè lên khung hình, nếu có."""
        return await self._click_rect(AD_OVERLAY_CLOSE, "đóng banner quảng cáo")

    async def ensure_playing(self) -> None:
        """Video phải THẬT SỰ chạy, không thì ngồi 8 phút trước một khung hình đứng.

        Autoplay bị chặn là chuyện thường (chính sách trình duyệt, hoặc tab vừa
        mở). Bấm vào khung hình một cái là cách người xem nào cũng làm.
        """
        try:
            paused = await self.page.evaluate(
                "() => { const v = document.querySelector('video');"
                " return v ? v.paused : true; }")
        except Exception:  # noqa: BLE001
            return
        if not paused:
            return
        await self.human.pause("bấm cho video chạy", scale=0.6)
        for selector in ("button.ytp-large-play-button", "video", ".html5-video-player"):
            if await self.human.click(self.page.locator(selector).first, what="play"):
                await self.page.wait_for_timeout(1500)
                break

    # -- xem ----------------------------------------------------------------
    async def watch(self, seconds: float, *, idle_scroll_chance: float = 0.35,
                    on_tick=None) -> float:
        """Ngồi xem ``seconds`` giây, thỉnh thoảng cựa quậy như người thật.

        Chia thành nhiều nhịp ngắn thay vì một cú sleep dài, để còn xen vào các
        hành vi vặt (vuốt xuống ngó comment rồi kéo lên lại, rê chuột làm hiện
        thanh điều khiển) và để dừng sớm được khi người dùng tắt vòng nuôi.
        """
        remaining = float(seconds)
        watched = 0.0
        while remaining > 0:
            # Quảng cáo chèn giữa chừng: bấm Bỏ qua ngay khi được, và KHÔNG trừ
            # quãng đó vào thời lượng xem — ngồi hết 30 giây quảng cáo rồi tính
            # là đã xem video thì lượt nuôi coi như mất trắng.
            if await self.skip_ads():
                continue
            slice_seconds = min(remaining, random.uniform(8.0, 26.0))
            await self.page.wait_for_timeout(int(slice_seconds * 1000))
            remaining -= slice_seconds
            watched += slice_seconds

            if on_tick is not None and on_tick(watched) is False:
                break
            if random.random() < idle_scroll_chance:
                # Kéo xuống ngó comment một tí rồi kéo về chỗ cũ.
                down = random.randint(300, 900)
                await self.human.scroll(down)
                await self.page.wait_for_timeout(random.randint(900, 4000))
                await self.human.scroll(-down)
            elif random.random() < 0.3:
                await self.human.wiggle()
        return watched

    # -- tương tác ----------------------------------------------------------
    async def like(self) -> bool:
        for selector in ("ytd-menu-renderer like-button-view-model button",
                         "#top-level-buttons-computed ytd-toggle-button-renderer:first-child button",
                         "button[aria-label*='like' i]"):
            button = self.page.locator(selector).first
            try:
                if not await button.count():
                    continue
                if (await button.get_attribute("aria-pressed")) == "true":
                    return False              # đã like sẵn, đừng bấm bỏ like
            except Exception:  # noqa: BLE001
                continue
            if await self.human.click(button, what="like"):
                log.info("đã like")
                return True
        return False

    async def subscribe(self) -> bool:
        button = self.page.locator(
            "ytd-subscribe-button-renderer button, #subscribe-button button").first
        try:
            if not await button.count():
                return False
            label = (await button.inner_text() or "").strip().lower()
        except Exception:  # noqa: BLE001
            return False
        if any(word in label for word in ("subscribed", "đã đăng ký", "구독중")):
            return False
        if await self.human.click(button, what="subscribe"):
            log.info("đã đăng ký kênh")
            return True
        return False

    async def post_comment(self, text: str) -> bool:
        """Cuộn xuống khu comment, gõ và gửi. False nếu không gửi được.

        Gõ từng ký tự chứ không dán: ô comment là contenteditable của YouTube,
        dán một phát cả câu vừa dễ hụt sự kiện input (nút Comment không sáng lên)
        vừa không giống ai đang gõ trên điện thoại.
        """
        content = str(text or "").strip()
        if not content:
            return False

        # Khu comment chỉ dựng khi cuộn tới; cuộn từ từ như đang đọc.
        for _ in range(random.randint(2, 4)):
            await self.human.scroll(random.randint(500, 1000))
            await self.page.wait_for_timeout(random.randint(700, 2100))

        # Đo thật: 2/3 video bốc ngẫu nhiên KHOÁ bình luận. Nhận ra bằng dấu
        # hiệu rõ ràng (#comments chỉ có ytd-message-renderer) thì thoát ngay,
        # thay vì đứng chờ hết 15 giây timeout ở mọi video như vậy.
        if await page_context.comments_disabled(self.page):
            log.info("video này khoá bình luận -> bỏ lượt comment")
            return False
        try:
            await self.page.wait_for_selector(COMMENT_PLACEHOLDER, timeout=15000)
        except Exception:  # noqa: BLE001
            log.info("không thấy ô nhập comment -> bỏ lượt bình luận")
            return False

        await self.human.hesitate(0.35)          # đọc vài comment rồi mới gõ
        if not await self.human.click(self.page.locator(COMMENT_PLACEHOLDER).first,
                                      what="ô comment"):
            return False
        box = self.page.locator(COMMENT_INPUT).first
        try:
            await box.wait_for(state="visible", timeout=10000)
        except Exception:  # noqa: BLE001
            log.info("ô nhập comment không mở ra -> bỏ lượt")
            return False

        await box.click()
        await self.human.pause("bắt đầu gõ comment", scale=0.7)
        await self.human.type_text(content)
        # Đọc lại một nhịp trước khi bấm gửi — cú bấm không rút lại được.
        await self.page.wait_for_timeout(random.randint(800, 3200))
        await self.human.hesitate(0.4)

        submit = self.page.locator(COMMENT_SUBMIT).first
        if not await self.human.click(submit, what="gửi comment"):
            log.warning("không bấm được nút gửi comment")
            return False
        await self.page.wait_for_timeout(random.randint(2000, 4000))
        log.info("đã comment: %s", content[:80])
        return True

    # -- một lượt xem trọn vẹn ---------------------------------------------
    async def watch_one(self, *, settings, comment_writer=None,
                        should_stop=None) -> dict:
        """Xem một video từ đầu tới cuối lượt, trả về báo cáo để ghi nhật ký.

        ``comment_writer(title, channel, context) -> str`` được gọi CHỈ KHI trúng
        xác suất 15%, và nó là chỗ duy nhất chạm tới Groq. Trả về "" thì bỏ lượt
        bình luận, ném lỗi cũng không được phép làm hỏng lượt xem.
        """
        info = await self.pick_video(scroll_rounds=settings.scroll_rounds)
        if not info:
            return {"ok": False, "reason": "không chọn được video"}

        await self.ensure_playing()
        # Quảng cáo pre-roll phải xử lý TRƯỚC khi đo độ dài: trong lúc nó chạy,
        # thẻ <video> là của quảng cáo (xem ``duration``).
        await self.skip_ads()
        duration = await self.duration()
        seconds = pick_watch_seconds(duration, settings.watch_percent,
                                     settings.watch_seconds_cap,
                                     getattr(settings, "watch_seconds", None))
        report = {"ok": True, "video_id": info.get("video_id", ""),
                  "title": info.get("title", ""), "channel": info.get("channel", ""),
                  "duration": duration, "planned": seconds,
                  "commented": False}

        # Phụ đề tải NGAY khi vừa bắt đầu xem: chờ tới lúc sắp comment mới tải
        # thì nếu video bị chặn giữa chừng là mất trắng ngữ cảnh.
        context: dict = {}
        will_comment = comment_writer is not None and random.random() < settings.comment_chance
        if will_comment:
            await asyncio.sleep(random.uniform(3.0, 9.0))
            context = await page_context.read(self.page,
                                              video_id=info.get("video_id", ""))
            report["context"] = (len(context.get("description") or ""),
                                 len(context.get("comments") or []))
            # videoDetails là nguồn chuẩn, hơn hẳn text bới từ DOM.
            info["title"] = context.get("title") or info["title"]
            info["channel"] = context.get("channel") or info["channel"]
            report["title"] = info["title"]
            report["channel"] = info["channel"]

        # Comment ở KHÚC GIỮA lượt xem, không phải vừa vào đã bình luận.
        before = seconds * random.uniform(0.35, 0.8) if will_comment else seconds
        await self.watch(before, idle_scroll_chance=settings.idle_scroll_chance,
                         on_tick=lambda _s: not (should_stop and should_stop()))

        if will_comment:
            try:
                text = await comment_writer(info.get("title", ""),
                                            info.get("channel", ""), context)
            except Exception as exc:  # noqa: BLE001
                log.warning("không viết được comment: %s", exc)
                text = ""
            if text:
                report["comment"] = text
                report["commented"] = await self.post_comment(text)
            await self.watch(max(0.0, seconds - before),
                             idle_scroll_chance=settings.idle_scroll_chance,
                             on_tick=lambda _s: not (should_stop and should_stop()))

        if random.random() < settings.like_chance:
            report["liked"] = await self.like()
        if random.random() < settings.subscribe_chance:
            report["subscribed"] = await self.subscribe()

        log.info("xong lượt xem: %.0fs/%.0fs%s", seconds, duration,
                 " + comment" if report["commented"] else "")
        return report


def clean_query(text: str) -> str:
    """Từ khoá đưa vào ô tìm kiếm: một dòng, không ký tự điều khiển."""
    return re.sub(r"\s+", " ", str(text or "")).strip()[:90]
