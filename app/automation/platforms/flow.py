"""Google Flow / Batch Media Master async automation.

Adapted from the standalone ``test(2)`` FlowWorker so it can run as a normal
WorkflowExecutor graph stage. One Flow node distributes its prompt list across
selected Flow profiles while prompt numbers stay global across the whole batch.
Flow profiles inside one Flow node are executed concurrently by the executor.
Each worker owns a disjoint global number range, so Batch Media Master downloads
``1.mp4``, ``2.mp4`` ... without collisions; a stalled profile reloads/retries only
its own still-missing assigned numbers while the other profiles keep running.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import random
import re
import time
from collections.abc import Callable
from typing import Any, Awaitable

from app.core import media_guard
from app.media import watermark

# Floor for the preparation deadline: normal setup takes ~1.5 minutes, so a
# smaller value would keep restarting a profile that is merely slow.
MIN_SETUP_TIMEOUT_S = 60.0

# Batch Media Master exposes exactly two fixed character slots ("Nhân vật 1/2"),
# so a node may collect more candidate images than Flow can actually load.
MAX_CHARACTERS = 2


class FlowSetupTimeout(RuntimeError):
    """Flow never became usable: no project/tool frame within the deadline.

    The setup steps retry forever by design (Google Flow re-renders constantly),
    so only a deadline can tell "still working" apart from "this Chrome/proxy is
    dead". The executor answers it by closing the whole profile and starting it
    again instead of reloading the page.
    """



class FlowBatchMediaDriver:
    """Drive Batch Media Master inside Google Flow for one already-open profile."""

    # ``innerText`` bắt trình duyệt tính lại layout cho TỪNG phần tử được hỏi.
    # Quét cả trang Flow (hàng nghìn phần tử) bằng innerText vì thế làm đứng tab
    # vài giây liền. Lọc thô bằng ``textContent`` trước — nó đọc thẳng từ cây
    # DOM, không đụng tới layout — rồi mới hỏi innerText của dăm ba phần tử sống
    # sót. Kết quả không đổi: innerText luôn là tập con của textContent, nên
    # phần tử nào chứa 'Batch Media Master' trong innerText thì chắc chắn cũng
    # chứa trong textContent.
    CARD_SCAN_JS = r"""() => {
        const seen = new Set();
        const out = [];
        const labels = [];
        document.querySelectorAll('*').forEach(el => {
            if (el.children.length > 6) return;
            const raw = el.textContent || '';
            if (raw.length > 4000 || !raw.includes('Batch Media Master')) return;
            const t = (el.innerText || '').trim();
            if (t.includes('Batch Media Master') && t.length < 400 && !seen.has(t)) {
                seen.add(t);
                out.push(el);
                labels.push(t.split('\n')[0].substring(0, 60));
            }
        });
        window.__bmmCards = out;
        return labels;
    }"""

    def __init__(
        self,
        page,
        *,
        tool_ids: dict[str, str] | None = None,
        persist_tool_ids: Callable[[dict[str, str]], None] | None = None,
        log: Callable[[str], None] | None = None,
        progress: Callable[[dict[str, Any]], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        stall_recovery: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        self.page = page
        self.tool_ids = tool_ids if tool_ids is not None else {}
        self.persist_tool_ids = persist_tool_ids
        self._log_cb = log
        self._progress_cb = progress
        self._cancelled_cb = cancelled
        self._stall_recovery_cb = stall_recovery
        self._last_target_url = ""
        # Profile label of the run currently using this driver. One driver drives
        # exactly one profile, so helpers that do not receive ``actual_name``
        # (navigation, page probes) can still tag their log lines correctly.
        self._name = "Flow"
        # Setup milestone shown when the preparation deadline expires.
        self._setup_step = "chuẩn bị Flow"
        # Human-like delay inserted before every user-facing Flow interaction.
        # Values are configured per run; defaults deliberately use millisecond
        # granularity so consecutive steps never have a fixed repeated pause.
        self._step_delay_min_s = 1.0
        self._step_delay_max_s = 2.0
        # Ảnh/video dưới ngưỡng này là hàng lỗi: xoá đi và coi như chưa tải.
        # Đặt lại theo cài đặt của node ở đầu mỗi lần ``run``.
        self._min_media_bytes = media_guard.min_media_bytes()
        # Chỉ bật ở lô ẢNH, và chỉ khi node bảo bật (xem ``run``).
        self._clean_watermark = False
        # Dự án Flow mà driver này đã mở xong. Lô kế tiếp của cùng profile nạp
        # thẳng vào đó thay vì đi lại từ đầu (điều hướng -> tạo dự án -> dò tool),
        # tiết kiệm khoảng một phút rưỡi mỗi lô.
        self._warm_project_id = ""
        self._warm_profile_id = ""
        # Hàng download gắn với ĐÚNG page này; chỉ móc listener một lần cho cả
        # vòng đời driver, nếu không mỗi lô ấm lại thêm một listener nữa.
        self._dl_queue: asyncio.Queue | None = None

    def _log(self, text: str) -> None:
        if self._log_cb:
            self._log_cb(text)

    def _progress(self, **payload: Any) -> None:
        if self._progress_cb:
            self._progress_cb(payload)

    async def _guarded(self, awaitable: Awaitable[Any], *, what: str,
                       timeout_s: float = 45.0, default: Any = None) -> Any:
        """Await a Playwright page/frame call with a hard timeout.

        Chrome can leave a tab alive but without a usable execution context —
        a failed proxy handshake (``ERR_INVALID_AUTH_CREDENTIALS``), a half
        loaded document, a renderer that never finishes.  ``query_selector`` /
        ``evaluate`` then wait forever with no timeout of their own, so the
        profile silently disappears from the log while the other profiles keep
        working.  Time the call out, say so, and let the caller recover.
        """
        try:
            return await asyncio.wait_for(awaitable, timeout=max(1.0, timeout_s))
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            self._log(
                f"[{self._name}] Trang không phản hồi khi {what} "
                f"(quá {timeout_s:g}s) -> thử phục hồi")
            return default

    async def _flow_step_delay(self, actual_name: str, step: str) -> float:
        """Sleep a random per-step delay using exact millisecond granularity.

        Every user-facing interaction on Google Flow calls this immediately
        before the action.  The default window is 1.000-2.000 seconds, but it
        can be overridden by Flow/node settings.  Technical polling/status reads
        are intentionally excluded because they are not user actions.
        """
        low = max(0.0, float(self._step_delay_min_s))
        high = max(0.0, float(self._step_delay_max_s))
        if high < low:
            low, high = high, low
        low_ms = max(0, int(round(low * 1000)))
        high_ms = max(low_ms, int(round(high * 1000)))
        delay_ms = random.randint(low_ms, high_ms) if high_ms else 0
        delay_s = delay_ms / 1000.0
        if delay_s <= 0:
            return 0.0
        if self._cancelled_cb and self._cancelled_cb():
            raise asyncio.CancelledError
        self._log(f"[{actual_name}] Random delay {delay_s:.3f}s -> {step}")
        await asyncio.sleep(delay_s)
        return delay_s

    @staticmethod
    def _normalize_url(url: str) -> str:
        """Return a plain http(s) URL even if a UI stored Markdown link text.

        Some copied settings can accidentally contain ``[https://...](https://...)``.
        Passing that literal string to Playwright makes navigation unreliable, so
        unwrap it before every Flow navigation.
        """
        value = str(url or "").strip().strip('\"\'')
        md = re.fullmatch(r"\[[^\]]*\]\((https?://[^)]+)\)", value, re.I)
        if md:
            value = md.group(1).strip()
        if value.startswith("<") and value.endswith(">"):
            value = value[1:-1].strip()
        return value

    @staticmethod
    def _is_browser_error_url(url: str) -> bool:
        value = str(url or "").lower()
        return value.startswith("chrome-error://") or value.startswith("about:neterror")

    async def _goto(self, url: str, timeout_s: float) -> None:
        """Navigate to Flow and recover forever from Chrome error-page redirects.

        GPM/Chrome can briefly redirect a failed request to
        ``chrome-error://chromewebdata/``.  That secondary navigation interrupts
        Playwright's ``page.goto``.  Treat it as a transient state: retry the real
        target instead of letting the whole profile fail.
        """
        target = self._normalize_url(url)
        if not re.match(r"^https?://", target, re.I):
            raise RuntimeError(f"Flow URL không hợp lệ: {url!r}")
        self._last_target_url = target
        timeout_ms = max(1_000, int(timeout_s * 1000))
        attempt = 0

        while True:
            if self._cancelled_cb and self._cancelled_cb():
                raise asyncio.CancelledError
            if self.page.is_closed():
                raise RuntimeError("Trang Flow đã bị đóng khi đang điều hướng")
            attempt += 1
            try:
                # Navigation is also a user-facing Flow step, so stagger it with
                # the same millisecond-randomized delay as clicks and form edits.
                await self._flow_step_delay(self._name, f"điều hướng {target}")
                # DOMContentLoaded is intentional. Flow keeps background network
                # requests alive, making networkidle unnecessarily fragile.
                await self.page.goto(target, wait_until="domcontentloaded", timeout=timeout_ms)
                await asyncio.sleep(0.6)
                if self._is_browser_error_url(self.page.url):
                    raise RuntimeError(f"Chrome mở trang lỗi: {self.page.url}")
                if attempt > 1:
                    self._log(
                        f"[{self._name}] Điều hướng Flow thành công sau {attempt} lần: {target}")
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                current = str(self.page.url or "")
                msg = re.sub(r"\s+", " ", str(exc)).strip()[:220]
                transient = (
                    self._is_browser_error_url(current)
                    or "chrome-error://chromewebdata" in msg.lower()
                    or "interrupted by another navigation" in msg.lower()
                    or "net::err_" in msg.lower()
                )
                if not transient and attempt == 1:
                    self._log(
                        f"[{self._name}] Flow goto lỗi, sẽ tự thử lại: "
                        f"{msg or 'navigation failed'}")
                else:
                    self._log(
                        f"[{self._name}] Flow goto lần {attempt} chưa được"
                        f" ({current or 'không có URL'}): {msg or 'navigation failed'} -> thử lại")
                # Let Chrome finish replacing its internal error document before
                # asking it to navigate again. No retry limit by design.
                await asyncio.sleep(min(5.0, 0.8 + attempt * 0.25))

    async def _wait_cookie_blocker_cycle(self, *, actual_name: str,
                                         max_wait_s: float = 8.0) -> bool:
        """Actively dismiss Google's cookie overlay and wait until it is gone.

        Google Labs can mount a consent subtree *after* the target control is
        already visible.  A normal Playwright click then waits/retries because
        that subtree intercepts pointer events.  The old implementation only
        waited and reloaded, which could recreate the same banner forever.

        This version first clicks the cookie banner itself (preferring
        ``Reject all`` / ``Từ chối tất cả`` and then the usual accept/close
        actions) with a DOM click, so the consent button is not affected by its
        own overlay/backdrop.  It searches every frame because Google can move
        consent UI between the top page and an embedded frame.

        Returns ``True`` once a blocker was seen and is now gone.  ``False``
        means no blocker was seen or it could not be dismissed in this cycle.
        """
        deadline = time.monotonic() + max(0.5, max_wait_s)
        saw_blocker = False
        logged_action = False
        blocker_js = r"""() => {
            const cookieRx = /(uses cookies from Google|Google uses cookies|use cookies to deliver|sử dụng cookie|cookie của Google)/i;
            const rejectRx = /^(reject all|reject|decline all|decline|từ chối tất cả|từ chối|không đồng ý)$/i;
            const acceptRx = /^(accept all|accept|i agree|agree|chấp nhận tất cả|chấp nhận|tôi đồng ý|đồng ý)$/i;
            const closeRx = /^(close|dismiss|got it|ok|okay|continue|đóng|bỏ qua|đã hiểu|tiếp tục)$/i;

            const visible = (el) => {
                if (!el || !el.isConnected) return false;
                const r = el.getBoundingClientRect();
                const st = getComputedStyle(el);
                return r.width > 2 && r.height > 2 && st.visibility !== 'hidden' &&
                       st.display !== 'none' && st.opacity !== '0';
            };
            const label = (el) => String(
                el.innerText || el.textContent || el.getAttribute('aria-label') ||
                el.getAttribute('title') || ''
            ).replace(/\s+/g, ' ').trim();
            const isAction = (el) => {
                const tag = String(el.tagName || '').toLowerCase();
                const role = String(el.getAttribute && el.getAttribute('role') || '').toLowerCase();
                return tag === 'button' || tag === 'a' || role === 'button';
            };

            const all = Array.from(document.querySelectorAll('body *'));
            const cookieNodes = all.filter((el) => {
                if (!visible(el)) return false;
                const t = label(el);
                return t && t.length <= 2500 && cookieRx.test(t);
            });
            if (!cookieNodes.length) return {blocked: false, clicked: false, action: ''};

            // Search from the smallest cookie-text node upward. This prevents a
            // generic page button with the same label from being clicked.
            cookieNodes.sort((a, b) => label(a).length - label(b).length);
            const actionRegexes = [rejectRx, acceptRx, closeRx];
            for (const node of cookieNodes) {
                let root = node;
                for (let depth = 0; root && depth < 10; depth++, root = root.parentElement) {
                    const candidates = [root, ...Array.from(root.querySelectorAll('button, a, [role="button"]'))]
                        .filter((el) => isAction(el) && visible(el));
                    for (const rx of actionRegexes) {
                        const button = candidates.find((el) => rx.test(label(el)));
                        if (button) {
                            const text = label(button) || 'cookie action';
                            button.click();
                            return {blocked: true, clicked: true, action: text};
                        }
                    }
                }
            }
            return {blocked: true, clicked: false, action: ''};
        }"""

        while time.monotonic() < deadline:
            if self._cancelled_cb and self._cancelled_cb():
                raise asyncio.CancelledError
            if self.page.is_closed():
                raise RuntimeError("Trang Flow đã bị đóng khi xử lý cookie overlay")

            any_blocked = False
            clicked_action = ""
            frames = list(getattr(self.page, "frames", []) or [])
            if not frames:
                frames = [self.page]

            # Playwright's role locators pierce open shadow DOM, so try them
            # before the JS fallback. Google changes the consent markup often,
            # but these visible button labels have remained stable across locales.
            action_patterns = (
                re.compile(r"^(reject all|reject|decline all|decline|từ chối tất cả|từ chối|không đồng ý)$", re.I),
                re.compile(r"^(accept all|accept|i agree|agree|chấp nhận tất cả|chấp nhận|tôi đồng ý|đồng ý)$", re.I),
                re.compile(r"^(close|dismiss|got it|ok|okay|continue|đóng|bỏ qua|đã hiểu|tiếp tục)$", re.I),
            )
            for frame in frames:
                for action_pattern in action_patterns:
                    try:
                        action = frame.get_by_role("button", name=action_pattern).first
                        if await action.count() and await action.is_visible():
                            text = (await action.inner_text()).strip() or "cookie action"
                            await self._flow_step_delay(actual_name, f"xử lý cookie: {text}")
                            await action.evaluate("el => { el.click(); return true; }")
                            clicked_action = text
                            any_blocked = True
                            saw_blocker = True
                            break
                    except Exception:
                        continue
                if clicked_action:
                    break

            if clicked_action:
                if not logged_action:
                    self._log(
                        f"[{actual_name}] Cookie đang chặn click -> tự bấm '{clicked_action}'")
                    logged_action = True
                await asyncio.sleep(0.6)
                continue

            for frame in frames:
                try:
                    # blocker_js may click the fallback consent action itself,
                    # therefore give that visible Flow interaction the same
                    # randomized human delay before executing it.
                    await self._flow_step_delay(actual_name, "xử lý cookie fallback")
                    result = await frame.evaluate(blocker_js)
                except Exception:
                    continue
                if isinstance(result, dict) and result.get("blocked"):
                    any_blocked = True
                    saw_blocker = True
                    if result.get("clicked"):
                        clicked_action = str(result.get("action") or "cookie action")
                        break

            if not any_blocked:
                if saw_blocker:
                    self._log(f"[{actual_name}] Lớp cookie đã được xử lý và biến mất")
                    return True
                return False

            if clicked_action:
                if not logged_action:
                    self._log(
                        f"[{actual_name}] Cookie đang chặn click -> tự bấm '{clicked_action}'")
                    logged_action = True
                # Give Google's consent UI time to unmount before re-checking.
                await asyncio.sleep(0.6)
                continue

            if not logged_action:
                self._log(
                    f"[{actual_name}] Phát hiện lớp cookie đang chặn click; "
                    "đang tìm nút Từ chối/Chấp nhận/Đóng")
                logged_action = True
            await asyncio.sleep(0.35)

        if saw_blocker:
            self._log(
                f"[{actual_name}] Cookie vẫn còn sau {max_wait_s:g}s; "
                "sẽ dùng DOM click cho nút Flow trước khi cân nhắc reload")
        return False

    async def _reload_current_page(self, *, actual_name: str, timeout_s: float,
                                   delay: float, reason: str = "") -> None:
        """Reload the current Flow page after a blocked/disappeared click.

        Google Labs occasionally shows a cookie/consent subtree that intercepts
        pointer events.  It can also re-render a control between Playwright's
        visibility check and the actual click.  In both cases the safest
        recovery for this workflow is to reload the current URL and locate the
        control again instead of hammering the stale element handle.
        """
        if self.page.is_closed():
            raise RuntimeError("Trang Flow đã bị đóng; không thể reload để thử lại")
        current_url = str(self.page.url or "")
        suffix = f" ({reason})" if reason else ""
        self._log(f"[{actual_name}] Click chưa được{suffix} -> reload trang rồi thử lại")
        timeout_ms = max(1_000, int(timeout_s * 1000))

        # Reload itself is a visible Flow action. Randomize it too, except when
        # _goto() is used below (that method applies its own random delay).
        # Never reload chrome-error://chromewebdata/. Re-open the most recent
        # real Flow target instead, otherwise the retry loop can get trapped on
        # Chrome's internal error document forever.
        if self._is_browser_error_url(current_url) or not re.match(r"^https?://", current_url, re.I):
            recovery_url = self._last_target_url
            if not recovery_url:
                raise RuntimeError("Không có URL Flow hợp lệ để phục hồi sau trang lỗi Chrome")
            self._log(
                f"[{actual_name}] Phát hiện {current_url or 'URL lỗi'} -> mở lại Flow trước khi bấm")
            await self._goto(recovery_url, timeout_s)
        else:
            try:
                await self._flow_step_delay(actual_name, "reload trang Flow")
                await self.page.reload(wait_until="domcontentloaded", timeout=timeout_ms)
                if self._is_browser_error_url(self.page.url):
                    raise RuntimeError(f"Reload rơi vào {self.page.url}")
            except Exception:
                await self._goto(current_url, timeout_s)
        await asyncio.sleep(max(0.5, delay))

    async def _click_reload_until_success(
        self,
        selector: str,
        *,
        actual_name: str,
        label: str,
        timeout_s: float,
        delay: float,
        success_url_pattern: str | None = None,
    ) -> bool:
        """Click a page control, reloading and retrying forever until it works.

        There is deliberately no retry-count limit: the user wants Flow to keep
        recovering from disappearing controls / pointer-event interception until
        the click succeeds.  Cancellation still stops the loop, and a genuinely
        closed browser page raises immediately so the executor can handle the
        dead profile instead of spinning forever.
        """
        attempt = 0
        click_timeout_ms = max(2_000, min(8_000, int(timeout_s * 1000)))
        wait_timeout_ms = max(2_000, min(10_000, int(timeout_s * 1000)))

        while True:
            if self._cancelled_cb and self._cancelled_cb():
                raise asyncio.CancelledError
            if self.page.is_closed():
                raise RuntimeError(
                    f"Trang Flow đã bị đóng khi đang bấm '{label}'")
            if success_url_pattern and re.search(success_url_pattern, self.page.url):
                return True

            attempt += 1
            try:
                locator = self.page.locator(selector).first
                await locator.wait_for(state="visible", timeout=wait_timeout_ms)
                await self._flow_step_delay(actual_name, f"bấm {label}")
                await locator.click(timeout=click_timeout_ms)
                await asyncio.sleep(max(0.2, delay))
                self._log(
                    f"[{actual_name}] Đã bấm '{label}'"
                    + (f" sau {attempt} lần" if attempt > 1 else ""))
                return True
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if success_url_pattern and re.search(success_url_pattern, self.page.url):
                    # The click may already have navigated and Playwright only
                    # failed because the old element vanished during navigation.
                    self._log(
                        f"[{actual_name}] '{label}' đã chuyển trang dù click báo lỗi; tiếp tục")
                    return True
                msg = re.sub(r"\s+", " ", str(exc)).strip()[:180]
                self._log(
                    f"[{actual_name}] '{label}' chưa bấm được lần {attempt}: {msg or 'element biến mất'}")
                if "intercepts pointer events" in msg.lower() or "cookie" in msg.lower():
                    cleared = await self._wait_cookie_blocker_cycle(
                        actual_name=actual_name, max_wait_s=8.0)
                    if cleared:
                        self._log(
                            f"[{actual_name}] Cookie đã đóng -> thử '{label}' lại ngay, không reload")
                        continue

                    # Last-resort click through the identified cookie overlay.
                    # ``locator.evaluate(el => el.click())`` bypasses pointer hit
                    # testing while still invoking the target element's normal
                    # DOM click handler.  This is safer than Playwright
                    # ``force=True`` because we only use it after positively
                    # identifying the Google cookie blocker.
                    try:
                        locator = self.page.locator(selector).first
                        await locator.wait_for(state="visible", timeout=wait_timeout_ms)
                        await self._flow_step_delay(actual_name, f"DOM click {label}")
                        await locator.evaluate("el => { el.click(); return true; }")
                        await asyncio.sleep(max(0.2, delay))
                        if success_url_pattern and not re.search(success_url_pattern, self.page.url):
                            # Some controls do not navigate; for those, reaching
                            # this point is the same success condition as the
                            # regular click path.
                            pass
                        self._log(
                            f"[{actual_name}] Cookie không tự đóng được -> DOM click '{label}' thành công")
                        return True
                    except asyncio.CancelledError:
                        raise
                    except Exception as dom_exc:
                        dom_msg = re.sub(r"\s+", " ", str(dom_exc)).strip()[:160]
                        self._log(
                            f"[{actual_name}] DOM click '{label}' chưa được: "
                            f"{dom_msg or 'element biến mất'} -> mới reload")

                await self._reload_current_page(
                    actual_name=actual_name, timeout_s=timeout_s, delay=delay,
                    reason=f"{label} bị chặn/biến mất")

    async def load_characters(self, frame, actual_name: str,
                              character_images: list[tuple[str, str]],
                              *, strict: bool = False) -> None:
        """Load up to two fixed character images, exactly like the standalone tool."""
        total = len(character_images)
        errors: list[str] = []
        for i, (image_path, char_name) in enumerate(character_images):
            try:
                basename = os.path.basename(image_path)
                self._log(
                    f"[{actual_name}] Nạp nhân vật {i + 1}/{total}: {char_name} ({basename})")

                add_btn = await frame.query_selector('button.border-dashed')
                if not add_btn:
                    add_btn = await frame.query_selector(
                        'button:has-text("THÊM NHÂN VẬT"), '
                        'button:has-text("Thêm nhân vật"), '
                        'button:has-text("NẠP NHÂN VẬT"), '
                        'button:has-text("Nạp nhân vật")')
                if not add_btn:
                    message = "Không tìm thấy nút thêm nhân vật"
                    self._log(f"[{actual_name}] {message}")
                    if strict:
                        raise RuntimeError(message)
                    continue
                await self._flow_step_delay(actual_name, f"bấm thêm nhân vật {i + 1}")
                try:
                    await add_btn.click(timeout=4000)
                except Exception:
                    try:
                        await add_btn.evaluate("el => el.click()")
                    except Exception:
                        await add_btn.click(timeout=4000, force=True)

                try:
                    # Không sleep mù trước bước này: wait_for_selector đã là
                    # đúng cái đồng hồ đó, và nó trả về ngay khi dialog hiện.
                    await self.page.wait_for_selector(
                        '[role="dialog"], [class*="dialog"]', timeout=10_000)
                except Exception:
                    message = "Dialog nhân vật không mở"
                    self._log(f"[{actual_name}] {message}")
                    if strict:
                        raise RuntimeError(message)
                    continue

                await self._flow_step_delay(actual_name, f"upload ảnh nhân vật {i + 1}")
                await self.page.set_input_files(
                    'input[type="file"][accept*="image"], input[type="file"]', image_path)
                try:
                    await self.page.wait_for_selector(
                        '[role="dialog"] img:not([src*="placeholder"]):not([src*="flower"]), '
                        '[class*="dialog"] img:not([src*="placeholder"]):not([src*="flower"])',
                        timeout=30_000,
                    )
                except Exception:
                    await asyncio.sleep(5)

                await self._flow_step_delay(actual_name, f"chọn ảnh nhân vật {i + 1}")
                await self.page.evaluate("""(filename) => {
                    const dialog = document.querySelector('[role="dialog"], [class*="dialog"]');
                    if (!dialog) return 'no dialog';
                    const items = dialog.querySelectorAll('*');
                    for (const el of items) {
                        const text = el.innerText?.trim() || '';
                        if (text === filename && el.children.length < 3) {
                            el.click(); return 'clicked';
                        }
                    }
                    const imgs = dialog.querySelectorAll(
                        'img:not([src*="placeholder"]):not([src*="flower"])');
                    if (imgs.length) { imgs[0].click(); return 'clicked image'; }
                    return 'nothing';
                }""", basename)

                try:
                    confirm_btn = await self.page.wait_for_selector(
                        'button:has-text("Xác nhận"), button:has-text("Confirm")', timeout=15_000)
                    if confirm_btn:
                        await self._flow_step_delay(actual_name, f"xác nhận ảnh nhân vật {i + 1}")
                        try:
                            await confirm_btn.click(timeout=4000)
                        except Exception:
                            try:
                                await confirm_btn.evaluate("el => el.click()")
                            except Exception:
                                await confirm_btn.click(timeout=4000, force=True)
                except Exception as exc:
                    self._log(f"[{actual_name}] Lỗi xác nhận ảnh: {str(exc)[:120]}")
                    if strict:
                        raise RuntimeError(f"Không xác nhận được ảnh nhân vật {i + 1}: {exc}") from exc
                try:
                    # Chờ dialog đóng hẳn rồi mới tìm ô tên, thay vì đợi cứng 3s.
                    await self.page.wait_for_selector(
                        '[role="dialog"], [class*="dialog"]',
                        state="detached", timeout=5_000)
                except Exception:
                    await asyncio.sleep(1)

                placeholder = f"Nhân vật {i + 1}"
                name_input = await frame.query_selector(
                    f'input[type="text"][placeholder="{placeholder}"]')
                if not name_input:
                    text_inputs = await frame.query_selector_all('input[type="text"]')
                    name_input = text_inputs[i] if len(text_inputs) > i else None
                if name_input:
                    await self._flow_step_delay(actual_name, f"nhập tên nhân vật {i + 1}")
                    await name_input.click(click_count=3)
                    await name_input.fill(char_name)
                    await name_input.press("Tab")
                    await asyncio.sleep(0.5)
                elif strict:
                    raise RuntimeError(f"Không tìm thấy ô tên nhân vật {i + 1}")
            except Exception as exc:
                message = f"Lỗi nạp nhân vật {i + 1}: {str(exc)[:180]}"
                self._log(f"[{actual_name}] {message}")
                errors.append(message)
        if strict and errors:
            raise RuntimeError("; ".join(errors))

    async def drain_downloads(self, queue: asyncio.Queue, saved: dict[int, str],
                              output_folder: pathlib.Path, actual_name: str) -> int:
        """Persist browser download events using the tool's global numeric name."""
        count = 0
        while not queue.empty():
            dl = queue.get_nowait()
            name = dl.suggested_filename
            match = re.match(r'^(\d+)\.([A-Za-z0-9]+)$', name or "")
            if not match:
                self._log(f"[{actual_name}] Bỏ qua file lạ: {name}")
                continue
            number = int(match.group(1))
            path = output_folder / name
            # Ghi vào tên tạm trước, xoá watermark, RỒI mới đổi sang tên số. Có
            # lúc nào đó một ``1.jpg`` còn nguyên dấu nằm trong thư mục là hỏng:
            # mọi bước "đã có file thì coi như xong" chỉ nhìn cái tên đó. Tên
            # tạm bắt đầu bằng dấu chấm nên không khớp ``<số>.<đuôi>``, vòng quét
            # media hỏng và bộ chạy tiếp đều không nhận nhầm nó là kết quả.
            staged = output_folder / f".{number}.dang-tai{path.suffix}"
            try:
                await dl.save_as(str(staged))
                if not staged.exists() or staged.stat().st_size <= 0:
                    raise RuntimeError("file rỗng sau download")
                # ``save_as`` chỉ trả về khi file đã ghi xong, nên cỡ đọc ở đây
                # là cỡ thật: một video/ảnh tí hon là hàng lỗi chứ không phải
                # file đang tải dở. Xoá luôn và KHÔNG ghi vào ``saved`` để số
                # này vẫn nằm trong danh sách thiếu và được chạy lại.
                if media_guard.is_undersized(staged, self._min_media_bytes):
                    note = media_guard.describe(staged, self._min_media_bytes)
                    saved.pop(number, None)
                    media_guard.drop_undersized(
                        [staged], min_bytes=self._min_media_bytes)
                    self._log(
                        f"[{actual_name}] #{number} HỎNG: {note} -> đã xoá, "
                        "coi như chưa tải và sẽ chạy lại")
                    continue
                unknown_size = None
                if self._clean_watermark:
                    staged, result = await asyncio.to_thread(
                        watermark.clean_file, staged)
                    path = output_folder / f"{number}{staged.suffix}"
                    unknown_size = None if result.found else result.size
                    self._log(f"[{actual_name}] #{number} watermark: {result.note}")
                os.replace(staged, path)
                if unknown_size is not None:
                    # Chưa biết ô watermark của khổ ảnh này; xoá bù ở cuối node.
                    watermark.defer(path, unknown_size)
                saved[number] = str(path)
                count += 1
                self._log(
                    f"[{actual_name}] #{number} -> {path.name} "
                    f"({path.stat().st_size} bytes)")
            except Exception as exc:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    pass
                self._log(f"[{actual_name}] Lỗi lưu {name}: {str(exc)[:150]}")
        return count

    def sweep_bad_media(self, saved: dict[int, str], output_folder: pathlib.Path,
                        expected: set[int], actual_name: str) -> list[int]:
        """Soi lại phần việc của profile này và quên mọi media không dùng được.

        Bắt hai trường hợp mà bước kiểm tra lúc tải không thấy được:

        * file đã nằm sẵn trong thư mục từ lần chạy trước (hoặc từ lần thử
          trước của chính profile này) nhưng dưới ngưỡng;
        * file bị vòng quét chung của node — hoặc người dùng — xoá đi.

        Chỉ đụng vào số thứ tự của profile này: nhiều profile cùng ghi vào một
        thư mục, nên quét cả thư mục sẽ xoá nhầm file profile khác đang tải.
        """
        min_bytes = self._min_media_bytes
        if min_bytes > 0:
            media_guard.sweep_numbered_media(
                output_folder, expected, min_bytes=min_bytes,
                log=lambda message: self._log(f"[{actual_name}] {message}"))
        lost = sorted(
            number for number, path in saved.items()
            if not media_guard.is_usable_media(path, min_bytes))
        for number in lost:
            saved.pop(number, None)
        if lost:
            self._log(
                f"[{actual_name}] {len(lost)} media hỏng/biến mất -> "
                f"coi như chưa tải, sẽ chạy lại: {lost[:12]}")
        return lost

    async def verify_tool_frame(self, delay: float, tries: int = 6,
                                actual_name: str = "Flow",
                                timeout_s: float = 60.0):
        tabs = await self._guarded(
            self.page.query_selector_all('button.flow_tab_slider_trigger'),
            what="dò tab Công cụ", timeout_s=max(20.0, timeout_s / 2), default=[])
        has_tools_tab = False
        for tab in tabs:
            try:
                if (await tab.inner_text()).strip() == "Công cụ":
                    has_tools_tab = True
                    break
            except Exception:
                continue
        if has_tools_tab:
            await self._click_reload_until_success(
                'button.flow_tab_slider_trigger:has-text("Công cụ")',
                actual_name=actual_name, label="tab Công cụ",
                timeout_s=timeout_s, delay=delay + 3)

        for _ in range(tries):
            for frame in self.page.frames:
                try:
                    body = await self._guarded(
                        frame.evaluate(
                            "() => document.body ? document.body.innerText.substring(0, 500) : ''"),
                        what="đọc nội dung khung Batch Media Master",
                        timeout_s=15.0, default="")
                    if "DANH SÁCH PROMPT" in body and "Nạp danh sách" in body:
                        return frame
                except Exception:
                    pass
            await asyncio.sleep(2)
        self._log(
            f"[{actual_name}] Chưa thấy khung Batch Media Master sau {tries} lượt dò")
        return None

    async def open_tool(self, profile_id: str, actual_name: str, project_id: str,
                        flow_base: str, delay: float, timeout_s: float,
                        reuse_tool_id: bool):
        known = self.tool_ids.get(profile_id) if reuse_tool_id else None
        if known:
            self._log(f"[{actual_name}] Mở tool đã ghi nhớ {known[:8]}...")
            try:
                await self._goto(
                    f"{flow_base}/project/{project_id}/tool/{known}", timeout_s)
                await asyncio.sleep(delay + 2)
                frame = await self.verify_tool_frame(
                    delay, actual_name=actual_name, timeout_s=timeout_s)
                if frame:
                    return frame
            except Exception:
                pass
            self._log(f"[{actual_name}] Tool ID cũ không dùng được, dò lại")

        tools_url = f"{flow_base}/project/{project_id}/tools"

        async def goto_my_tools() -> None:
            await self._goto(tools_url, timeout_s)
            await asyncio.sleep(delay)
            # Do not keep a stale ElementHandle here.  Google Labs can insert a
            # cookie/consent overlay after the element becomes visible.  If the
            # click is intercepted or the button is re-rendered, reload the page,
            # find it again and repeat until the click really succeeds.
            await self._click_reload_until_success(
                'button:has-text("Công cụ của tôi")',
                actual_name=actual_name, label="Công cụ của tôi",
                timeout_s=timeout_s, delay=delay + 2)

        await goto_my_tools()
        names = await self._guarded(
            self.page.evaluate(self.CARD_SCAN_JS),
            what="quét danh sách Batch Media Master",
            timeout_s=max(20.0, timeout_s / 2), default=None)
        if names is None:
            # Timed out rather than "loaded but empty": reopen the tools page once
            # instead of failing the whole profile on an unresponsive tab.
            await goto_my_tools()
            names = await self._guarded(
                self.page.evaluate(self.CARD_SCAN_JS),
                what="quét lại danh sách Batch Media Master",
                timeout_s=max(20.0, timeout_s / 2), default=None)
        if not names:
            raise RuntimeError("Không thấy công cụ Batch Media Master")
        self._log(f"[{actual_name}] Tìm thấy {len(names)} bản Batch Media Master")

        for idx in range(len(names)):
            navigated = False
            for climb in range(4):
                await self._guarded(
                    self.page.evaluate(self.CARD_SCAN_JS),
                    what="làm mới danh sách Batch Media Master", timeout_s=20.0)
                await self._flow_step_delay(actual_name, f"mở Batch Media Master #{idx + 1}")
                ok = await self.page.evaluate("""([i, c]) => {
                    const cards = window.__bmmCards || [];
                    let n = cards[i];
                    if (!n) return false;
                    for (let k = 0; k < c && n.parentElement; k++) n = n.parentElement;
                    n.click(); return true;
                }""", [idx, climb])
                if not ok:
                    break
                await asyncio.sleep(delay + 3)
                if "/tool" in self.page.url:
                    navigated = True
                    break
            if not navigated:
                await goto_my_tools()
                continue

            frame = await self.verify_tool_frame(
                delay, actual_name=actual_name, timeout_s=timeout_s)
            if frame:
                tool_id = self.page.url.rstrip("/").split("/")[-1].split("?")[0]
                self.tool_ids[profile_id] = tool_id
                if self.persist_tool_ids:
                    self.persist_tool_ids(dict(self.tool_ids))
                self._log(f"[{actual_name}] Đã ghi nhớ tool {tool_id[:8]}...")
                return frame
            await goto_my_tools()

        raise RuntimeError("Không mở được Batch Media Master")

    async def _configure_and_start_batch(
        self,
        frame,
        *,
        actual_name: str,
        prompts: list[tuple[int, str]],
        model: str,
        concurrency: int,
        character_images: list[tuple[str, str]] | None,
        strict_characters: bool = False,
    ) -> None:
        """Re-apply every Flow/Batch Media Master input needed for a batch.

        The same routine is used for the first pass and every stall recovery so
        a reload never relies on stale UI state: assigned prompts, character
        images/names, selected image/video model and concurrency are all entered
        again before pressing Start.

        Ô "delay trong tool" CỐ TÌNH không được điền: tool tự giữ giá trị đang
        có, và mỗi lần gõ lại chỉ thêm một thao tác vào đường đi ngắn nhất
        (nhập prompt -> Nạp danh sách -> Bắt đầu tạo).
        """
        if not prompts:
            return

        if character_images:
            await self.load_characters(
                frame, actual_name, character_images[:MAX_CHARACTERS],
                strict=strict_characters)

        textarea = await self._guarded(
            frame.query_selector('textarea'), what="tìm ô nhập prompt", timeout_s=30.0)
        if not textarea:
            raise RuntimeError("Không tìm thấy ô nhập prompt")
        numbers = [number for number, _ in prompts]
        prompt_text = "\n".join(f"{n}. {text}" for n, text in prompts)
        await self._flow_step_delay(actual_name, "nhập danh sách prompt")
        try:
            await textarea.fill(prompt_text)
        except Exception:
            await textarea.evaluate(
                "(el, val) => { el.value = val; el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true})); }",
                prompt_text,
            )
        await asyncio.sleep(1)

        load_btn = await frame.query_selector(
            'button:has-text("Nạp danh sách"), button:has-text("Load list")')
        if not load_btn:
            raise RuntimeError("Không tìm thấy nút 'Nạp danh sách'")
        await self._flow_step_delay(actual_name, "bấm Nạp danh sách")
        try:
            await load_btn.click(timeout=4000)
        except Exception:
            await load_btn.evaluate("el => el.click()")
        await asyncio.sleep(2)

        shown = await frame.evaluate(r"""() => {
            const nums = [];
            document.querySelectorAll('.excel-row').forEach(row => {
                const c = row.firstElementChild;
                if (c) {
                    const t = (c.innerText || '').trim();
                    if (/^\d+$/.test(t)) nums.push(parseInt(t));
                }
            });
            return nums;
        }""")
        if shown and sorted(shown) != sorted(numbers):
            raise RuntimeError(
                f"Bảng Flow hiển thị số {sorted(shown)} != số cần chạy {numbers}")

        model_found = False
        for card in await frame.query_selector_all('button.model-card'):
            text = (await card.inner_text()).strip()
            if model in text:
                await self._flow_step_delay(actual_name, f"chọn model {model}")
                try:
                    await card.click(timeout=4000)
                except Exception:
                    await card.evaluate("el => el.click()")
                await asyncio.sleep(1)
                model_found = True
                break
        if not model_found:
            raise RuntimeError(f"Không tìm thấy model Flow: {model}")

        try:
            number_inputs = await frame.query_selector_all('input[type="number"]')
            if number_inputs:
                await self._flow_step_delay(actual_name, f"nhập concurrency = {concurrency}")
                await number_inputs[0].click(click_count=3)
                await number_inputs[0].fill(str(concurrency))
                await asyncio.sleep(0.5)
        except Exception as exc:
            # Treat this as a hard configuration miss during recovery.  The
            # outer recovery loop will reload and re-enter everything instead of
            # silently running with unknown batch values.
            raise RuntimeError(f"Không nhập lại được batch config: {exc}") from exc

        start_btn = await frame.query_selector(
            'button:has-text("Bắt đầu tạo"), button:has-text("Start")')
        if not start_btn:
            raise RuntimeError("Không tìm thấy nút 'Bắt đầu tạo'")
        await self._flow_step_delay(actual_name, "bấm Bắt đầu tạo")
        try:
            await start_btn.click(timeout=4000)
        except Exception:
            await start_btn.evaluate("el => el.click()")
        await asyncio.sleep(3)

    async def rotate_ip_only(self, actual_name: str, *,
                             timeout_s: float = 180.0) -> bool:
        """Bậc 1: đổi IP mà KHÔNG đụng vào trang Flow đang chạy.

        ``rotate_after_stall`` mở tab tạm của riêng nó cho extension Urban VPN,
        không điều hướng trang Flow. Nhờ vậy batch đang render trong tool vẫn
        chạy tiếp: nếu nghẽn chỉ là do IP thì file bắt đầu về ngay và không có
        lần reload nào cả. Reload là bậc sau, chỉ dùng khi đổi IP không ăn thua.

        Trả về False khi không có đường xoay IP nào (chưa cài VPN, tắt cấu
        hình…), để bên gọi bỏ qua bậc này thay vì đứng chờ vô ích.
        """
        if self._stall_recovery_cb is None:
            return False
        try:
            # Extension Urban VPN cũng treo được như mọi trang khác. Không bọc
            # hạn giờ thì một lần đổi IP kẹt sẽ đóng băng cả vòng lặp driver,
            # và profile đứng im mãi mà không ai biết vì sao.
            result = await asyncio.wait_for(
                self._stall_recovery_cb(), timeout=max(1.0, timeout_s))
        except asyncio.TimeoutError:
            self._log(
                f"[{actual_name}] Đổi IP quá {timeout_s:g}s chưa xong "
                "-> bỏ qua bậc này, sang bậc kế tiếp")
            return False
        if result is None:
            return False
        status = getattr(getattr(result, "status", None), "value", None) or str(
            getattr(result, "status", "UNKNOWN"))
        target = getattr(result, "target_country", None)
        self._log(
            f"[{actual_name}] Đổi IP tại chỗ ({status}"
            + (f" -> {target}" if target else "")
            + "); GIỮ NGUYÊN trang đang chạy để batch render tiếp")
        if bool(getattr(result, "should_skip_profile", False)):
            raise RuntimeError(
                f"VPN recovery thất bại cho {actual_name}; failure_behavior=SKIP_PROFILE")
        return True

    def _page_gone(self) -> bool:
        """Page còn dùng được không (tab đã đóng / driver không có page)."""
        try:
            return self.page is None or bool(self.page.is_closed())
        except Exception:  # noqa: BLE001
            return True

    async def _probe_tool_frame(self, *, tries: int = 3, gap_s: float = 1.0):
        """Dò khung Batch Media Master NGAY trên page hiện tại.

        Không click tab, không reload, không điều hướng: chỉ đọc thử nội dung
        từng frame đang có. Dùng cho ca "tool vẫn đang mở sẵn" — lô prompt kế
        tiếp chỉ cần đúng cái khung đó để nhập lại danh sách.
        """
        if self._page_gone():
            return None
        for attempt in range(max(1, tries)):
            try:
                frames = list(self.page.frames)
            except Exception:  # noqa: BLE001
                return None
            for frame in frames:
                try:
                    body = await self._guarded(
                        frame.evaluate(
                            "() => document.body ? document.body.innerText.substring(0, 500) : ''"),
                        what="dò nhanh khung Batch Media Master",
                        timeout_s=10.0, default="")
                    if "DANH SÁCH PROMPT" in body and "Nạp danh sách" in body:
                        return frame
                except Exception:  # noqa: BLE001
                    continue
            if attempt + 1 < max(1, tries):
                await asyncio.sleep(gap_s)
        return None

    async def _reacquire_tool_frame(self, *, actual_name: str, project_id: str,
                                    flow_url: str, delay: float, nav_timeout: float):
        """Lấy lại khung Batch Media Master trên page đang mở, không mở profile lại.

        Dùng cho lô prompt kế tiếp của cùng một profile. Đổi lô KHÔNG cần reload
        trang: tool vẫn còn nguyên trên màn hình, chỉ việc nhập danh sách mới ->
        Nạp danh sách -> Bắt đầu tạo. Reload chỉ là đường lùi, dùng khi khung
        tool thật sự không còn đọc được nữa (trang đổi, iframe chết).
        """
        frame = await self._probe_tool_frame(
            tries=3, gap_s=max(0.5, min(2.0, delay)))
        if frame is not None:
            self._log(
                f"[{actual_name}] Tool vẫn đang mở -> nạp thẳng lô mới, không reload trang")
            return frame

        self._log(
            f"[{actual_name}] Không còn thấy khung tool trên trang -> reload rồi mở lại")
        await self._reload_current_page(
            actual_name=actual_name, timeout_s=nav_timeout, delay=delay,
            reason="nạp lô prompt tiếp theo")
        frame = await self.verify_tool_frame(
            delay, tries=3, actual_name=actual_name, timeout_s=nav_timeout)
        if not frame:
            frame = await self.open_tool(
                self._warm_profile_id, actual_name, project_id, flow_url,
                delay, nav_timeout, True)
        if not frame:
            raise RuntimeError("Không tìm lại được Batch Media Master frame")
        return frame

    async def _recover_missing_until_started(
        self,
        *,
        profile_id: str,
        actual_name: str,
        project_id: str,
        flow_url: str,
        delay: float,
        nav_timeout: float,
        missing_prompts: list[tuple[int, str]],
        model: str,
        concurrency: int,
        character_images: list[tuple[str, str]] | None,
    ):
        """Reload/rebuild Flow until the missing work is running again.

        Element disappearance is deliberately not terminal: mỗi lượt hỏng thì
        reload trang, lấy lại khung Batch Media Master, nạp lại ĐÚNG những
        prompt còn thiếu cùng toàn bộ cài đặt, rồi thử tiếp. Vòng lặp này không
        tự đếm lượt — bên gọi bọc nó trong một hạn giờ, hết hạn thì profile được
        đóng hẳn và mở lại chứ không quay mãi ở đây.

        Việc xoay IP KHÔNG nằm trong hàm này: nó là bậc trước, chạy khi trang
        còn nguyên vẹn (xem ``rotate_ip_only``).
        """
        attempt = 0
        while True:
            if self._cancelled_cb and self._cancelled_cb():
                raise asyncio.CancelledError
            attempt += 1
            try:
                await self._reload_current_page(
                    actual_name=actual_name,
                    timeout_s=nav_timeout,
                    delay=delay,
                    reason="quá lâu không có video mới")

                frame = await self.verify_tool_frame(
                    delay, tries=3, actual_name=actual_name, timeout_s=nav_timeout)
                if not frame:
                    # Re-open the remembered Batch Media Master tool.  open_tool
                    # may navigate, but it still uses the same explicit Flow page.
                    frame = await self.open_tool(
                        profile_id, actual_name, project_id, flow_url,
                        delay, nav_timeout, True)
                if not frame:
                    raise RuntimeError("Không tìm lại được Batch Media Master frame")

                await self._configure_and_start_batch(
                    frame,
                    actual_name=actual_name,
                    prompts=missing_prompts,
                    model=model,
                    concurrency=concurrency,
                    character_images=character_images,
                    strict_characters=True,
                )
                self._log(
                    f"[{actual_name}] Recovery thành công sau {attempt} lần; "
                    f"đã chạy lại {len(missing_prompts)} prompt còn thiếu: "
                    f"{[n for n, _ in missing_prompts]}")
                return frame
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                msg = re.sub(r"\s+", " ", str(exc)).strip()[:220]
                self._log(
                    f"[{actual_name}] Recovery chưa tìm/nhập được element lần {attempt}: "
                    f"{msg or 'element không tồn tại'} -> reload và thử lại")
                # No retry limit by design. _reload_current_page itself recovers
                # chrome-error:// pages through the last known real Flow URL.
                await asyncio.sleep(max(0.5, min(3.0, delay)))

    async def run(
        self,
        *,
        profile_id: str,
        profile_name: str,
        prompts: list[tuple[int, str]],
        output_folder: str | pathlib.Path,
        options: dict[str, Any],
        character_images: list[tuple[str, str]] | None = None,
        warm: bool = True,
    ) -> dict[int, str]:
        """Run one profile's assigned global prompt numbers and return files by #.

        ``warm`` cho phép lô thứ hai trở đi của cùng driver nạp thẳng vào dự án
        Flow đã mở, thay vì đi lại toàn bộ đường chuẩn bị. Nếu page/khung không
        còn dùng được thì tự rơi về đường mở nguội, nên bật mặc định là an toàn.
        """
        if not prompts:
            return {}
        actual_name = profile_name or profile_id[:8]
        self._name = actual_name
        output = pathlib.Path(output_folder)
        output.mkdir(parents=True, exist_ok=True)

        model = str(options.get("model") or "Veo 3.1 - Lite")
        concurrency = max(1, int(options.get("concurrency") or 5))
        delay = max(0.0, float(options.get("page_delay_seconds") or 2.0))
        step_min = max(0.0, float(options.get("random_step_delay_min_seconds", 1.0)))
        step_max = max(0.0, float(options.get("random_step_delay_max_seconds", 2.0)))
        if step_max < step_min:
            step_min, step_max = step_max, step_min
        self._step_delay_min_s = step_min
        self._step_delay_max_s = step_max
        check_interval = max(0.5, float(options.get("check_interval_seconds") or 5.0))
        grace_target = max(0.0, float(options.get("download_grace_seconds") or 15.0))
        making_images = model.startswith("Nano Banana")
        size_key = "min_image_kb" if making_images else "min_media_kb"
        self._min_media_bytes = media_guard.min_media_bytes(options.get(size_key))
        # Xoá watermark CHỈ ở lô ảnh. Clip Veo không mang watermark Gemini, và
        # alpha template ở đây là của logo ảnh.
        wants_clean = bool(options.get("remove_watermark", True))
        self._clean_watermark = (making_images and wants_clean
                                 and watermark.available())
        if making_images and wants_clean and not self._clean_watermark:
            self._log(f"[{actual_name}] KHÔNG xoá được watermark: thiếu alpha "
                      f"template trong {watermark.VENDOR_DIR}")
        sweep_every = max(0.0, float(options.get("media_sweep_seconds") or 0.0))
        # Stall watchdog is based ONLY on successfully downloaded numbered media.
        # Active/Finished/Failed counter movement does not reset this clock.
        stall_timeout = max(30.0, float(options.get("stall_timeout_seconds") or 120.0))
        # Batch còn job Active thì clip đang render thật, chỉ là chưa xong. Xoay
        # IP + reload lúc đó vứt luôn mọi clip dở, nên nới ngưỡng chờ thay vì
        # phá batch. Ngưỡng vẫn có trần cứng: stall_timeout * hệ số.
        busy_multiplier = max(1.0, float(options.get("stall_busy_multiplier") or 1.0))
        rotate_first = bool(options.get("stall_rotate_before_reload", True))
        max_recoveries = max(0, int(options.get("max_stall_recoveries") or 0))
        # Bao nhiêu job LỖI LIÊN TIẾP thì đổi IP. Đây là tín hiệu nhanh hơn hẳn
        # "im lặng bao lâu": Flow chặn IP là Failed nhảy hàng loạt ngay lập tức,
        # trong khi đồng hồ im lặng còn phải đợi hết vài phút.
        fail_streak_trigger = max(0, int(options.get("fail_streak_rotate") or 0))
        # Reload trang là biện pháp phá đi làm lại: nó vứt mọi clip đang render.
        # Mặc định TẮT — kẹt thì đổi IP, không đụng vào trang đang chạy.
        reload_enabled = bool(options.get("stall_reload_page", False))
        # Nạp lại danh sách vào ĐÚNG tool đang mở: không reload trang, không mở
        # lại profile. Đây là bậc xử lý ca "tool hiển thị đang chạy nhưng job
        # treo vĩnh viễn — không xong, cũng không báo lỗi": nạp danh sách mới
        # thay hàng đợi của tool, nên job treo bị bỏ và chạy lại từ đầu.
        requeue_in_place = bool(options.get("stall_requeue_in_place", True))
        vpn_timeout = max(10.0, float(
            options.get("stall_vpn_timeout_seconds") or 180.0))
        nav_timeout = max(5.0, float(options.get("navigation_timeout_seconds") or 60.0))
        flow_url = self._normalize_url(
            str(options.get("flow_url") or "https://labs.google/fx/vi/tools/flow")
        ).rstrip("/")
        create_new = bool(options.get("create_new_project", True))
        reuse_tool = bool(options.get("reuse_tool_id", True))

        numbers = [number for number, _ in prompts]
        self._log(
            f"[{actual_name}] Flow {model}: {len(prompts)} prompt #{numbers[0]}-#{numbers[-1]}")
        self._log(
            f"[{actual_name}] Random delay mọi thao tác Flow: "
            f"{self._step_delay_min_s:.3f}-{self._step_delay_max_s:.3f}s (độ phân giải 1ms)")
        async def prepare_batch():
            """Navigate -> project -> Batch Media Master frame.

            Every step here retries forever on purpose (Google Flow re-renders a
            lot), which is why the caller runs this under a deadline.
            """
            self._setup_step = "điều hướng Flow"
            await self._goto(flow_url, nav_timeout)
            await asyncio.sleep(delay)

            self._setup_step = "mở dự án Flow"
            if create_new:
                new_project_selector = (
                    'button:has-text("Dự án mới"), button:has-text("Tạo dự án"), '
                    'a:has-text("Dự án mới"), button:has(i:text("add_2")), '
                    'button:has(i:text("add"))')
                new_project = await self._guarded(
                    self.page.query_selector(new_project_selector),
                    what="dò nút 'Dự án mới'", timeout_s=max(20.0, nav_timeout / 2))
                if new_project:
                    await self._click_reload_until_success(
                        new_project_selector, actual_name=actual_name, label="Dự án mới",
                        timeout_s=nav_timeout, delay=delay + 2,
                        success_url_pattern=r"/project/[^/?#]+")
                else:
                    await self._click_reload_until_success(
                        'a[href*="/project/"]', actual_name=actual_name,
                        label="mở dự án Flow", timeout_s=nav_timeout, delay=delay + 2,
                        success_url_pattern=r"/project/[^/?#]+")
            elif "/project/" not in self.page.url:
                await self._click_reload_until_success(
                    'a[href*="/project/"]', actual_name=actual_name,
                    label="mở dự án Flow", timeout_s=nav_timeout, delay=delay + 2,
                    success_url_pattern=r"/project/[^/?#]+")

            project_match = re.search(r"/project/([^/?#]+)", self.page.url)
            if not project_match:
                raise RuntimeError("Không xác định được project_id của Flow")
            project = project_match.group(1)

            self._setup_step = "mở Batch Media Master"
            frame = await self.open_tool(
                profile_id, actual_name, project, flow_url,
                delay, nav_timeout, reuse_tool)
            return project, frame

        setup_timeout = max(
            MIN_SETUP_TIMEOUT_S, float(options.get("setup_timeout_seconds") or 300.0))
        setup_started = time.monotonic()
        self._warm_profile_id = profile_id
        reused_project = False
        if warm and self._warm_project_id and not self._page_gone():
            self._setup_step = "nạp lô prompt tiếp theo vào dự án đang mở"
            try:
                frame = await asyncio.wait_for(
                    self._reacquire_tool_frame(
                        actual_name=actual_name, project_id=self._warm_project_id,
                        flow_url=flow_url, delay=delay, nav_timeout=nav_timeout),
                    timeout=setup_timeout)
                project_id_local = self._warm_project_id
                reused_project = True
                self._log(
                    f"[{actual_name}] Dùng lại dự án Flow đang mở "
                    f"{project_id_local[:8]}… cho lô này ({time.monotonic() - setup_started:.0f}s)")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                why = re.sub(r"\s+", " ", str(exc)).strip()[:120]
                self._log(
                    f"[{actual_name}] Không dùng lại được dự án đang mở "
                    f"({why or 'lỗi không rõ'}) -> chuẩn bị lại từ đầu")
                self._warm_project_id = ""

        if not reused_project:
            try:
                project_id_local, frame = await asyncio.wait_for(
                    prepare_batch(), timeout=setup_timeout)
            except asyncio.TimeoutError:
                # The caller closes the whole GPM profile and starts it again; a
                # page reload cannot fix a Chrome/proxy that never becomes usable.
                raise FlowSetupTimeout(
                    f"Kẹt ở bước '{self._setup_step}' quá {setup_timeout:g}s "
                    "-> cần đóng hẳn profile và mở lại") from None
        project_id = project_id_local
        self._warm_project_id = project_id
        self._log(
            f"[{actual_name}] Đã sẵn sàng Batch Media Master sau "
            f"{time.monotonic() - setup_started:.0f}s")

        if self._dl_queue is None:
            self._dl_queue = asyncio.Queue()
            self.page.on(
                "download", lambda download: self._dl_queue.put_nowait(download))
        dl_queue = self._dl_queue
        saved: dict[int, str] = {}

        self._setup_step = "nạp prompt và bấm Bắt đầu tạo"
        try:
            await asyncio.wait_for(
                self._configure_and_start_batch(
                    frame,
                    actual_name=actual_name,
                    prompts=prompts,
                    model=model,
                    concurrency=concurrency,
                    character_images=character_images,
                ),
                timeout=setup_timeout,
            )
        except asyncio.TimeoutError:
            raise FlowSetupTimeout(
                f"Kẹt ở bước '{self._setup_step}' quá {setup_timeout:g}s "
                "-> cần đóng hẳn profile và mở lại") from None

        expected = set(numbers)
        prompt_by_number = dict(prompts)
        all_saved_since: float | None = None
        last_sweep_at = time.monotonic()
        last_video_download_at = time.monotonic()
        stall_extended = False      # đã báo "đang nới ngưỡng" cho lượt chờ này
        # Lần cuối tool tự khai là còn job đang chạy. Dùng mốc thời gian chứ
        # không dùng thẳng last_status: một trang chết làm evaluate lỗi, và
        # last_status khi đó vẫn giữ con số Active cũ -> sẽ hoãn recovery vĩnh viễn.
        last_active_at: float | None = None
        # Lần cuối driver TỰ TAY can thiệp (đổi IP, hoặc reload + nạp lại).
        # Mỗi lần can thiệp được cấp lại trọn một hạn chờ, nếu không thì vừa
        # xoay IP xong đã lập tức bị coi là quá hạn và reload luôn.
        last_action_at: float | None = None
        # Thang bậc phục hồi cho đợt kẹt hiện tại. Mỗi lần quá hạn thì làm bậc
        # kế tiếp; có file về là xoá sạch, đợt kẹt sau lại bắt đầu từ bậc đầu.
        stall_steps: list[str] = []
        if rotate_first:
            stall_steps.append("rotate")
        if requeue_in_place:
            stall_steps.append("requeue")
        if reload_enabled:
            stall_steps.append("reload")
        stall_step = 0
        # Bộ đếm của tool bắt đầu lại sau khi nạp danh sách mới, nhưng không rõ
        # nó reset về 0 hay cộng dồn tiếp. Thay vì đoán, đánh dấu để lượt đọc kế
        # tiếp lấy lại mốc từ chính con số đang hiển thị.
        resync_counters = False
        # Bộ đếm Finished/Failed của tool ở lượt kiểm tra trước, để tính ra
        # "vừa có thêm mấy job hỏng, mấy job xong" giữa hai lượt.
        prev_finished = 0
        prev_failed = 0
        fail_streak = 0             # job hỏng liên tiếp, chưa xen kẽ job nào xong
        last_status = {"active": 0, "finished": 0, "failed": 0}
        recovery_count = 0
        self._log(
            f"[{actual_name}] Watchdog: nếu còn thiếu file và {stall_timeout:g}s "
            "không có video/ảnh mới tải thành công -> xoay IP + reload + chạy lại phần thiếu"
            + (f" (còn job Active thì hoãn tới {stall_timeout * busy_multiplier:g}s)"
               if busy_multiplier > 1.0 else ""))
        if self._min_media_bytes > 0:
            self._log(
                f"[{actual_name}] Ảnh/video nhỏ hơn "
                f"{self._min_media_bytes / 1024:.0f} KB bị xoá và chạy lại"
                + (f"; soi lại thư mục mỗi {sweep_every:g}s"
                   if sweep_every > 0 else ""))

        # No absolute max-wait exit: this profile owns its assigned prompt range
        # until every expected numbered output exists or the user cancels it.
        while True:
            if self._cancelled_cb and self._cancelled_cb():
                raise asyncio.CancelledError
            await asyncio.sleep(check_interval)

            downloaded_now = await self.drain_downloads(
                dl_queue, saved, output, actual_name)
            now_mono = time.monotonic()
            if downloaded_now > 0:
                last_video_download_at = now_mono
                stall_extended = False
                # Có file về = đang khoẻ lại: xoá sạch bậc thang đã leo.
                last_action_at = None
                stall_step = 0
                recovery_count = 0
                fail_streak = 0
                self._log(
                    f"[{actual_name}] Có {downloaded_now} media mới tải về -> "
                    f"reset mốc watchdog {stall_timeout:g}s")

            try:
                status = await frame.evaluate(r"""() => {
                    const t = document.body.innerText;
                    const m = t.match(/Active:\s*(\d+)/);
                    if (!m) return null;
                    return {
                        active: parseInt(m[1]),
                        finished: parseInt((t.match(/Finished:\s*(\d+)/) || [0,0])[1]),
                        failed: parseInt((t.match(/Failed:\s*(\d+)/) || [0,0])[1])
                    };
                }""")
            except Exception:
                status = None

            if status is not None:
                last_status = status
                if int(status.get("active") or 0) > 0:
                    last_active_at = now_mono
                finished_now = int(status.get("finished") or 0)
                failed_now = int(status.get("failed") or 0)
                if resync_counters:
                    # Vừa nạp lại danh sách: lấy con số hiện tại làm mốc mới,
                    # đừng diễn giải phần chênh thành "vừa hỏng thêm một loạt".
                    resync_counters = False
                    fail_streak = 0
                elif finished_now < prev_finished or failed_now < prev_failed:
                    # Bộ đếm tụt = tool bắt đầu một mẻ mới; lấy lại mốc chứ
                    # đừng diễn giải phần chênh âm thành "vừa hỏng thêm".
                    fail_streak = 0
                else:
                    if finished_now > prev_finished:
                        # Có job chạy xong xen vào -> chuỗi hỏng đứt đoạn.
                        fail_streak = 0
                    fail_streak += failed_now - prev_failed
                prev_finished, prev_failed = finished_now, failed_now
                self._progress(
                    profile_id=profile_id, profile=actual_name,
                    active=status["active"], finished=status["finished"],
                    failed=status["failed"], saved=len(saved), total=len(prompts),
                )

            # Soi lại thư mục lưu ngay trong lúc chạy: một video 30 KB tải về
            # lúc 3h sáng được phát hiện ở lượt kiểm tra kế tiếp chứ không phải
            # đợi cả node xong mới biết.
            if sweep_every > 0 and now_mono - last_sweep_at >= sweep_every:
                last_sweep_at = now_mono
                if self.sweep_bad_media(saved, output, expected, actual_name):
                    all_saved_since = None

            missing_now = expected - set(saved)

            # Success is still based on real downloaded files, not UI counters.
            if not missing_now:
                if all_saved_since is None:
                    all_saved_since = now_mono
                    self._log(
                        f"[{actual_name}] Đã lưu đủ {len(saved)}/{len(prompts)}; "
                        f"chờ {grace_target:g}s để ổn định download cuối")
                if now_mono - all_saved_since >= grace_target:
                    break
                continue
            all_saved_since = None

            # -- BẬC 0: đủ N job hỏng liên tiếp -> đổi IP ngay ---------------
            # Không chờ hết đồng hồ im lặng: một loạt Failed nối nhau nghĩa là
            # Flow đang từ chối đúng cái IP này, mà biết sớm phút nào thì đỡ
            # cháy prompt phút ấy. Trang vẫn nguyên vẹn, batch render tiếp.
            if fail_streak_trigger and fail_streak >= fail_streak_trigger:
                streak = fail_streak
                fail_streak = 0          # đếm lại từ đầu cho lượt sau
                if max_recoveries and recovery_count >= max_recoveries:
                    raise FlowSetupTimeout(
                        f"{streak} job hỏng liên tiếp nhưng đã can thiệp "
                        f"{recovery_count} lần mà không tải được file nào "
                        "-> cần đóng hẳn profile và mở lại")
                self._log(
                    f"[{actual_name}] {streak} job hỏng liên tiếp "
                    f"(>= {fail_streak_trigger}) -> đổi IP, GIỮ NGUYÊN trang")
                if await self.rotate_ip_only(actual_name, timeout_s=vpn_timeout):
                    recovery_count += 1
                    last_action_at = now_mono
                    stall_step = max(stall_step, 1)   # bậc đổi IP coi như đã dùng
                    continue
                self._log(
                    f"[{actual_name}] Không đổi được IP (chưa cài Urban VPN?) "
                    "-> để đồng hồ im lặng xử lý")

            no_download_for = now_mono - last_video_download_at
            # Tool báo còn job đang chạy -> batch sống, chỉ là clip lâu. Cho nó
            # thêm thời gian thay vì đập đi làm lại. Active == 0 mà vẫn không có
            # file nào về thì đúng là batch chết, giữ nguyên ngưỡng gốc.
            # "Còn sống" = tool khai Active > 0 trong vài lượt kiểm tra gần đây.
            busy_window = max(30.0, check_interval * 3)
            batch_busy = (last_active_at is not None
                          and now_mono - last_active_at <= busy_window)
            active_now = int(last_status.get("active") or 0)
            deadline = stall_timeout * (busy_multiplier if batch_busy else 1.0)
            # Mỗi lần can thiệp cũng được cấp lại trọn một hạn chờ: vừa đổi IP
            # xong mà vẫn lấy mốc download cũ ra tính thì lập tức quá hạn và
            # reload ngay, tức là chưa kịp xem IP mới có ăn thua không.
            waited = now_mono - max(
                last_video_download_at, last_action_at or last_video_download_at)
            if waited < deadline:
                if batch_busy and waited >= stall_timeout and not stall_extended:
                    stall_extended = True
                    self._log(
                        f"[{actual_name}] {waited:.0f}s chưa có media mới "
                        f"nhưng tool còn {active_now} job đang chạy -> hoãn recovery "
                        f"tới {deadline:g}s thay vì phá batch")
                continue
            stall_extended = False

            missing_prompts = [
                (number, prompt_by_number[number])
                for number in sorted(missing_now)
                if number in prompt_by_number
            ]

            # -- THANG BẬC PHỤC HỒI ------------------------------------------
            # Mỗi lần quá hạn thì làm ĐÚNG MỘT bậc rồi cấp lại trọn một hạn chờ,
            # để bậc vừa làm có cơ hội chứng minh nó ăn thua. Danh sách bậc quay
            # vòng, nên nếu đổi IP + nạp lại đều không cứu được thì lần sau lại
            # đổi sang nước khác — cho tới khi chạm trần can thiệp.
            if not stall_steps:
                raise FlowSetupTimeout(
                    f"Kẹt {no_download_for:.0f}s, còn thiếu {len(missing_prompts)} "
                    "prompt và mọi bậc tự chữa đều bị tắt "
                    "-> cần đóng hẳn profile và mở lại")

            if max_recoveries and recovery_count >= max_recoveries:
                # Hết đường tự chữa. Trả profile về cho executor đóng hẳn và mở
                # lại — đây chính là cái trần mà vòng lặp cũ không hề có.
                raise FlowSetupTimeout(
                    f"Đã can thiệp {recovery_count} lần liên tiếp mà vẫn không "
                    f"tải được file nào (còn thiếu {len(missing_prompts)}) "
                    "-> cần đóng hẳn profile và mở lại")

            self._log(
                f"[{actual_name}] STALL: còn thiếu {len(missing_prompts)}/"
                f"{len(prompts)} prompt {sorted(missing_now)}; "
                f"{no_download_for:.0f}s không có media mới")

            performed: str | None = None
            for _ in range(len(stall_steps)):
                step = stall_steps[stall_step % len(stall_steps)]
                stall_step += 1

                if step == "rotate":
                    # Đổi IP, KHÔNG đụng vào trang: batch đang render chạy tiếp.
                    if await self.rotate_ip_only(actual_name, timeout_s=vpn_timeout):
                        performed = step
                        break
                    self._log(
                        f"[{actual_name}] Không đổi được IP -> thử bậc kế tiếp")
                    continue

                if step == "requeue":
                    # Nạp lại danh sách vào tool đang mở. Đây là bậc dành cho ca
                    # job treo: tool vẫn khai đang chạy nhưng không bao giờ xong
                    # và cũng không báo lỗi, nên đổi IP chẳng gỡ được gì. Danh
                    # sách mới thay hàng đợi cũ, job treo bị bỏ và chạy lại.
                    self._log(
                        f"[{actual_name}] Nạp lại {len(missing_prompts)} prompt "
                        "vào tool đang mở (không reload trang)")
                    try:
                        await asyncio.wait_for(
                            self._configure_and_start_batch(
                                frame,
                                actual_name=actual_name,
                                prompts=missing_prompts,
                                model=model,
                                concurrency=concurrency,
                                character_images=character_images,
                                strict_characters=True,
                            ),
                            timeout=setup_timeout,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        why = re.sub(r"\s+", " ", str(exc)).strip()[:160]
                        self._log(
                            f"[{actual_name}] Nạp lại tại chỗ không được "
                            f"({why or 'lỗi không rõ'}) -> thử bậc kế tiếp")
                        continue
                    resync_counters = True
                    performed = step
                    break

                # step == "reload": phá đi làm lại. Chỉ chạy khi người dùng bật
                # hẳn, vì nó vứt mọi clip đang render.
                self._log(
                    f"[{actual_name}] Reload trang và nạp lại "
                    f"{len(missing_prompts)} prompt còn thiếu")
                try:
                    frame = await asyncio.wait_for(
                        self._recover_missing_until_started(
                            profile_id=profile_id,
                            actual_name=actual_name,
                            project_id=project_id,
                            flow_url=flow_url,
                            delay=delay,
                            nav_timeout=nav_timeout,
                            missing_prompts=missing_prompts,
                            model=model,
                            concurrency=concurrency,
                            character_images=character_images,
                        ),
                        timeout=setup_timeout,
                    )
                except asyncio.TimeoutError:
                    raise FlowSetupTimeout(
                        f"Nạp lại phần thiếu quá {setup_timeout:g}s vẫn chưa chạy "
                        "-> cần đóng hẳn profile và mở lại") from None
                resync_counters = True
                last_active_at = None
                last_status = {"active": 0, "finished": 0, "failed": 0}
                performed = step
                break

            if performed is None:
                # Đi hết một vòng thang bậc mà không bậc nào làm được gì.
                raise FlowSetupTimeout(
                    f"Không bậc tự chữa nào thực hiện được (còn thiếu "
                    f"{len(missing_prompts)}) -> cần đóng hẳn profile và mở lại")

            recovery_count += 1

            # Cấp lại trọn một hạn chờ cho bậc vừa làm. Bộ đếm UI nhúc nhích vẫn
            # không tính; chỉ file tải về mới xoá được thang bậc.
            last_action_at = time.monotonic()
            self._log(
                f"[{actual_name}] Đã làm bậc '{performed}' (lần can thiệp thứ "
                f"{recovery_count}"
                + (f"/{max_recoveries}" if max_recoveries else "")
                + f"); chờ thêm {deadline:g}s xem có file về không")

        await self.drain_downloads(dl_queue, saved, output, actual_name)
        # Lượt soi cuối trước khi trả kết quả: không bao giờ báo "xong" cho một
        # số thứ tự mà file thật là hàng lỗi.
        self.sweep_bad_media(saved, output, expected, actual_name)
        if self._clean_watermark:
            await asyncio.to_thread(
                watermark.retry_deferred,
                lambda message: self._log(f"[{actual_name}] {message}"))
        missing = sorted(expected - set(saved))
        self._log(
            f"[{actual_name}] Flow xong: lưu {len(saved)}/{len(prompts)}, "
            f"recovery={recovery_count}, failed={last_status.get('failed', 0)}, "
            f"thiếu={missing or '0'}")
        return saved
