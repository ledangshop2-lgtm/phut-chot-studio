"""ChatGPT async driver. Completion is signal-based (spec §16):
generating == stop-button present; done == stop gone + copy button + stable text.
"""
from __future__ import annotations

import asyncio
import pathlib
import re
import tempfile
import time
import uuid

from .base import PlatformDriver, new_chat_url


TEXT_FILE_RE = re.compile(r"\.(?:txt|md|csv|json|jsonl|tsv)(?:\b|$)", re.IGNORECASE)

# --- generated images ------------------------------------------------------
# Verified live on the Flow GPM profile, chatgpt.com (vi-VN), 2026-08-14:
# an image turn carries NO data-message-author-role at all (only the user turn
# does), so the turn root must be the conversation-turn section. The alt text is
# localised ("Ảnh đã tạo: …"), which is why the signed same-origin content URL —
# /backend-api/estuary/content?id=file_…&sig=… — is the primary test and alt is
# only a fallback.
GENERATED_IMAGE_SELECTOR = (
    'img[src*="/backend-api/estuary/content"], '
    'img[src*="oaiusercontent.com"], '
    'img[alt^="Ảnh đã tạo" i], '
    'img[alt^="Generated image" i]'
)

# Nút "Đã hiểu" trên hộp thoại "Quá nhiều yêu cầu" / "Too many requests" (rate limit / warning popup).
# Hộp thoại này che mờ toàn bộ màn hình khiến Playwright không thể gõ prompt hoặc không thể tải tệp/ảnh.
RATE_LIMIT_BUTTON_SELECTOR = (
    '[role="dialog"] button:has-text("Đã hiểu"), '
    '[role="alertdialog"] button:has-text("Đã hiểu"), '
    '[role="dialog"]:has-text("Quá nhiều yêu cầu") button, '
    '[role="alertdialog"]:has-text("Quá nhiều yêu cầu") button, '
    '[role="dialog"]:has-text("Too many requests") button, '
    '[role="alertdialog"]:has-text("Too many requests") button, '
    'button:has-text("Đã hiểu"), '
    '[role="button"]:has-text("Đã hiểu"), '
    '[role="dialog"] button:has-text("Got it"), '
    '[role="dialog"] button:has-text("Okay"), '
    'button:has-text("Got it")'
)

# One picture = one such container (created together with its placeholder).
IMAGE_BOX_SELECTOR = 'div[id^="image-"]'

IMAGE_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
}

# Verified during survey; kept here (platform-specific completion logic).
SIGNALS_JS = r"""() => {
  const q = s => document.querySelector(s);
  const a = document.querySelectorAll('[data-message-author-role="assistant"]');
  const last = a[a.length - 1] || null;
  const turn = last ? (last.closest('section') || last) : null;
  const text = turn ? (turn.innerText || '') : '';
  const file = !!(turn && Array.from(turn.querySelectorAll('a[href],button')).some(el => {
    const label = `${el.innerText || ''} ${el.getAttribute('aria-label') || ''} ${el.getAttribute('href') || ''}`;
    return /\.(txt|md|csv|json|jsonl|tsv)(\b|$)/i.test(label);
  }));
  return {
    stop: !!q('[data-testid="stop-button"]'),
    send: !!q('[data-testid="send-button"]'),
    count: a.length,
    len: text.length,
    copy: !!q('[data-testid="copy-turn-action-button"]'),
    file,
  };
}"""


IMAGE_STATE_JS = r"""(sel) => {
  // Turn root: conversation-turn sections. Generated images can sit outside the
  // data-message-author-role block, so the role is inferred when it is absent.
  const sections = Array.from(
    document.querySelectorAll('section[data-testid^="conversation-turn-"]'));
  const roleOf = t => {
    const rb = t.querySelector('[data-message-author-role]');
    if (rb) return rb.getAttribute('data-message-author-role') || '';
    return t.querySelector(sel) ? 'assistant' : '';
  };
  let turn = null;
  for (let i = sections.length - 1; i >= 0; i--) {
    if (roleOf(sections[i]).startsWith('assistant')) { turn = sections[i]; break; }
  }
  if (!turn) {   // older layout: fall back to the role block itself
    const a = document.querySelectorAll('[data-message-author-role="assistant"]');
    const last = a[a.length - 1] || null;
    turn = last ? (last.closest('section') || last) : null;
  }
  if (!turn) return {stop: !!document.querySelector('[data-testid="stop-button"]'),
                     found: false, count: 0, loaded: 0, pending: 0,
                     markers: 0, len: 0, srcs: []};

  let imgs = Array.from(turn.querySelectorAll(sel));
  if (!imgs.length) {
    // Endpoint renamed? Keep only big same-origin/OpenAI-hosted pictures so
    // avatars, icons and markdown images from other sites stay out.
    imgs = Array.from(turn.querySelectorAll('img')).filter(img => {
      let host = '';
      try { host = new URL(img.currentSrc || img.src, location.href).host; }
      catch (e) { return false; }
      const ours = host === location.host || /oaiusercontent\.com$/i.test(host);
      return ours && img.naturalWidth > 200;
    });
  }
  // Verified live (2026-08-14): ONE generated picture renders as THREE <img>
  // sharing one src — a scaled blur backdrop, the picture itself, and an
  // overlay — all inside div#image-<uuid>.group/imagegen-image. Counting the
  // raw <img> nodes would triple the port count, so collapse by URL.
  const text = turn.innerText || '';
  let loaded = 0, pending = 0;
  const srcs = [];
  const seen = new Set();
  for (const img of imgs) {
    const url = img.currentSrc || img.src || '';
    if (!url || seen.has(url)) continue;
    seen.add(url);
    srcs.push(url);
    // naturalWidth > 0 means the URL resolved to a real picture, which is all
    // we need: the bytes are fetched over HTTP, not read out of the element.
    // `complete` can still be false here while the browser finishes the fetch.
    if (img.naturalWidth > 0) loaded += 1; else pending += 1;
  }
  return {
    stop: !!document.querySelector('[data-testid="stop-button"]'),
    found: true,
    count: srcs.length,
    loaded, pending, srcs,
    // One container per picture, created with the placeholder before the image
    // arrives — the most direct "how many are still coming" signal.
    boxes: turn.querySelectorAll('div[id^="image-"]').length,
    // Some prompts number the pictures [image-1], [image-2]… as well.
    markers: (text.match(/\[image-\d+\]/g) || []).length,
    len: text.length,
  };
}"""


class GptDriver(PlatformDriver):
    platform = "gpt"

    async def dismiss_rate_limit_dialog(self) -> bool:
        """Đóng hộp thoại 'Quá nhiều yêu cầu' / 'Đã hiểu' nếu xuất hiện trên ChatGPT.

        Tránh tình trạng modal/backdrop che khuất ô nhập prompt hoặc che nút tải file/ảnh
        gây lỗi tiến trình.
        """
        locator_fn = getattr(self.page, "locator", None)
        if not callable(locator_fn):
            return False

        try:
            btn = self.page.locator(RATE_LIMIT_BUTTON_SELECTOR).first
            if await btn.count() > 0 and await btn.is_visible():
                self.log.info("Phát hiện hộp thoại 'Quá nhiều yêu cầu' / 'Đã hiểu', đang nhấn để đóng...")
                try:
                    await btn.click(timeout=2000)
                except Exception:
                    await btn.evaluate("el => el.click()")
                wait_fn = getattr(self.page, "wait_for_timeout", None)
                if callable(wait_fn):
                    await self.page.wait_for_timeout(400)
                return True
        except Exception as exc:  # noqa: BLE001
            self.log.debug("kiểm tra nút Đã hiểu qua locator không thành công: %s", exc)

        return False

    async def open(self, url: str | None = None) -> None:
        # Luôn vào trang chat mới: mỗi lượt open() là một đoạn chat riêng, nên
        # hai node GPT chạy song song (mỗi node một tab) không dùng chung đoạn.
        await self.goto(new_chat_url(
            self.platform,
            url or self.pe.entry_url or "https://chatgpt.com/"))
        await self.dismiss_rate_limit_dialog()

    # Tệp đính kèm đã tải xong chưa. Hai luật rút ra từ DOM thật của
    # chatgpt.com (đo ngày 07/09/2026, profile Flow):
    #
    # 1. Chỉ hỏi TRONG <form> của ô nhập, đừng hỏi cả trang. Bản trước đếm
    #    ``[data-testid*="file"]`` trên toàn document, mà ChatGPT có sẵn
    #    ``data-testid="accounts-profile-button"`` — chữ "pro-FILE" khớp luôn.
    #    Đo được: trang vừa mở, CHƯA đính kèm gì, hàm cũ đã trả TRUE. Nghĩa là
    #    vòng chờ 45 giây thoát ngay vòng đầu rồi gửi prompt sau 600ms, trong
    #    khi tệp mới đi được vài phần trăm — ChatGPT nhận câu hỏi KHÔNG kèm tệp
    #    và vẫn trả lời tỉnh bơ, nên lỗi không lộ ra ở đâu ngoài kết quả sai.
    # 2. Vòng tiến trình nằm ngay trong thẻ tệp và chỉ tắt đúng lúc tải xong:
    #    tệp 2 MB thì nó quay từ t+0,6s tới t+15,0s, và nút Gửi bật lên đúng
    #    giây đó. Vắng vòng quay + đủ số thẻ tệp = tải xong thật.
    #
    # Mỗi tệp sinh ra nhiều thẻ con cùng khớp một selector, nên đếm bằng NHIỀU
    # dấu hiệu "một-cái-cho-một-tệp" rồi lấy số lớn nhất: cái nào bị đổi tên thì
    # những cái còn lại vẫn đếm đúng.
    _ATTACH_READY_JS = r"""(expected) => {
        const input = document.querySelector(
            'input#upload-files[type="file"], input[type="file"]');
        const form = (input && input.closest('form'))
            || document.querySelector('form');
        if (!form) return {ready: false, tiles: 0, busy: 0, send: false};
        const n = sel => form.querySelectorAll(sel).length;
        const busy = n('[role="progressbar"], .animate-spin, circle[stroke-dasharray]');
        const tiles = Math.max(
            n('[class*="group/file-tile"]'),
            n('button[aria-label^="Xóa tệp" i]'),
            n('button[aria-label^="Remove file" i]'),
            n('[data-testid*="attachment" i]'));
        const b = document.querySelector(
            '[data-testid="send-button"], #composer-submit-button');
        const send = !!(b && !b.disabled
            && b.getAttribute("aria-disabled") !== "true");
        return {ready: busy === 0 && tiles >= expected, tiles, busy, send};
    }"""

    # Nền 45s cộng 20s cho mỗi MB (đo thật: 2 MB mất ~15s), trần 5 phút. Bản cũ
    # cắt cứng ở 45s cho mọi kích thước rồi gửi luôn mà không nói gì.
    _ATTACH_BUDGET_BASE_S = 45.0
    _ATTACH_BUDGET_PER_MB_S = 20.0
    _ATTACH_BUDGET_MAX_S = 300.0

    async def _attach_files(self, attachments: list[str]) -> None:
        """Upload files into the composer and wait until they finish processing."""
        paths = [str(p) for p in (attachments or []) if p and pathlib.Path(p).exists()]
        if not paths:
            return
        await self.dismiss_rate_limit_dialog()
        inp = await self.try_resolve("file_input")
        if inp is None:
            loc = self.page.locator('input#upload-files[type="file"], input[type="file"]')
            if await loc.count() > 0:
                inp = loc.first
            else:
                btn = await self.try_resolve("attach_button")
                if btn:
                    try:
                        await btn.click(timeout=3000)
                    except Exception:
                        try:
                            await btn.evaluate("el => el.click()")
                        except Exception:
                            pass
                    await self.page.wait_for_timeout(500)
                inp = self.page.locator('input#upload-files[type="file"], input[type="file"]').first

        await inp.set_input_files(paths)
        megabytes = 0.0
        for value in paths:
            try:
                megabytes += pathlib.Path(value).stat().st_size / 1_048_576
            except OSError:
                pass
        budget = min(self._ATTACH_BUDGET_MAX_S,
                     self._ATTACH_BUDGET_BASE_S
                     + self._ATTACH_BUDGET_PER_MB_S * megabytes)
        self.log.info("đang tải lên %d tệp đính kèm (%.1f MB, chờ tối đa %.0fs)…",
                      len(paths), megabytes, budget)
        start = time.time()
        state: dict = {}
        while time.time() - start < budget:
            await self.dismiss_rate_limit_dialog()
            try:
                state = await self.page.evaluate(
                    self._ATTACH_READY_JS, len(paths))
            except Exception:  # noqa: BLE001
                state = None
            if not isinstance(state, dict):
                # Trang trả về thứ không đọc được thì coi như CHƯA xong: thà
                # chờ hết giờ rồi kêu lên còn hơn gửi prompt thiếu tệp.
                state = {}
            if state.get("ready"):
                self.log.info("đã tải xong %d tệp đính kèm sau %.1fs",
                              len(paths), time.time() - start)
                break
            await self.page.wait_for_timeout(500)
        else:
            raise RuntimeError(
                f"GPT: quá {budget:.0f}s mà {len(paths)} tệp đính kèm chưa tải xong "
                f"(thấy {state.get('tiles', 0)} thẻ, {state.get('busy', 0)} vòng quay). "
                "Đã dừng gửi prompt để tránh kết quả thiếu tệp.")
        await self.page.wait_for_timeout(600)     # small settle before typing

    async def send_prompt(self, text: str, attachments: list[str] | None = None) -> None:
        # Attach first: uploads must finish before the prompt is sent so the
        # files ride along with this message.
        await self.dismiss_rate_limit_dialog()
        if attachments:
            await self._attach_files(attachments)
            await self.dismiss_rate_limit_dialog()
        try:
            box = await self.wait_resolve("prompt_input", timeout=15.0)
        except Exception:
            if await self.dismiss_rate_limit_dialog():
                box = await self.wait_resolve("prompt_input", timeout=15.0)
            else:
                raise
        try:
            await self.fill_editor(box, text)
        except Exception:
            if await self.dismiss_rate_limit_dialog():
                await self.fill_editor(box, text)
            else:
                raise
        await self.page.wait_for_timeout(300)
        await self.dismiss_rate_limit_dialog()
        send = await self.try_resolve("send_button")
        if send:
            try:
                await send.click(timeout=5000)
            except Exception:
                if await self.dismiss_rate_limit_dialog():
                    await send.click(timeout=5000)
                else:
                    try:
                        await send.evaluate("el => el.click()")
                    except Exception:
                        await self.page.keyboard.press("Enter")
        else:  # composer sometimes submits on Enter before the button paints
            await self.page.keyboard.press("Enter")
        await self.page.wait_for_timeout(500)
        self.log.info("prompt sent (%d chars%s)", len(text),
                      f", {len(attachments)} tệp đính kèm" if attachments else "")

    async def _wait_until_done(self, timeout: float = 900.0, stable: float = 1.5) -> None:
        """Wait until the last assistant turn is stable and any file cards exist."""
        loop = asyncio.get_event_loop()
        start = loop.time()
        saw_generating = False
        last_len = -1
        stable_since = start
        signals: dict = {}
        while loop.time() - start < timeout:
            await self.dismiss_rate_limit_dialog()
            signals = await self.page.evaluate(SIGNALS_JS)
            generating = signals["stop"]
            if generating:
                saw_generating = True
            if signals["len"] != last_len:
                last_len = signals["len"]
                stable_since = loop.time()
            stable_for = loop.time() - stable_since
            done = (saw_generating and not generating and signals["len"] > 0
                    and signals["copy"] and stable_for > stable)
            done_fb = (not saw_generating and signals["len"] > 0 and signals["copy"]
                       and stable_for > 3.0 and loop.time() - start > 6)
            done_file = (not generating and signals.get("file") and signals["len"] > 0
                         and stable_for > stable and loop.time() - start > 2)
            if done or done_fb or done_file:
                break
            await self.page.wait_for_timeout(400)
        else:
            raise TimeoutError(f"GPT chưa hoàn tất sau {timeout:g} giây")

        # Generated-file cards can paint just after the prose becomes stable.
        if signals.get("file"):
            await self.dismiss_rate_limit_dialog()
            try:
                await self.page.wait_for_selector(
                    'div[class*="artifact-row"] button[aria-label]',
                    timeout=10000, state="attached")
                await self.page.wait_for_timeout(500)
            except Exception:  # noqa: BLE001
                pass

    async def wait_complete(self, timeout: float = 900.0, stable: float = 1.5) -> str:
        await self._wait_until_done(timeout=timeout, stable=stable)
        return await self.get_response()

    async def wait_complete_outputs(self, timeout: float = 900.0,
                                    stable: float = 1.5) -> list[str]:
        """Return every generated text attachment in DOM order.

        When no attachment exists, this deliberately returns one plain-text
        response. The workflow executor then verifies the configured branch
        count, so a node configured for three files cannot silently receive only
        one response.
        """
        await self._wait_until_done(timeout=timeout, stable=stable)
        return await self.get_responses()

    @staticmethod
    def _decode_text_file(data: bytes) -> str:
        """Decode common ChatGPT-generated text files, including UTF BOMs."""
        for encoding in ("utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"):
            try:
                text = data.decode(encoding).strip()
            except (UnicodeDecodeError, UnicodeError):
                continue
            if text and text.count("\x00") <= max(1, len(text) // 100):
                return text
        return data.decode("utf-8", errors="replace").strip()

    async def _read_attachment_url(self, href: str) -> str:
        """Read a same-session file URL without navigating away from the chat."""
        if not href or not href.startswith(("http://", "https://")):
            return ""
        try:
            response = await self.page.context.request.get(href, timeout=15000)
            if not response.ok:
                return ""
            data = await response.body()
            text = self._decode_text_file(data)
            # Login/error pages are not attachment contents.
            head = text[:200].lower()
            if "<!doctype html" in head or "<html" in head:
                return ""
            return text
        except Exception as exc:  # noqa: BLE001
            self.log.debug("attachment URL read failed: %s", exc)
            return ""

    async def _download_attachment(self, locator, card=None) -> str:
        """Text-file variant of :meth:`_download_bytes`."""
        data = await self._download_bytes(locator, card=card)
        return self._decode_text_file(data) if data else ""

    async def _download_bytes(self, locator, card=None) -> bytes:
        """Click a file's download control, capture the download, read it.

        The per-file download button is hidden (``pointer-events-none``/opacity
        0) until its artifact row is hovered, so a normal Playwright click first
        burns its whole actionability timeout before falling back. For a single
        file that cost is invisible; across N files it made multi-file answers
        crawl (≈6 s wasted per below-the-fold file). We therefore scroll the row
        into view, hover to reveal the control, and lead with a direct JS
        dispatch — which fires the row's own download handler regardless of the
        fade-in state and is the path that already worked as the old fallback —
        keeping every file fast. A forced pointer click covers the rare case the
        handler is not wired to the element itself.
        """
        old_url = self.page.url
        await self.dismiss_rate_limit_dialog()
        if card is not None:
            for reveal in (card.scroll_into_view_if_needed, card.hover):
                try:
                    await reveal(timeout=3000)
                except Exception:  # noqa: BLE001
                    pass
        try:
            async with self.page.expect_download(timeout=15000) as download_info:
                try:
                    await locator.evaluate("el => el.click()")
                except Exception:  # noqa: BLE001
                    # Handler lives on a parent/pseudo-element: force a real
                    # pointer click, bypassing the pointer-events/opacity gate.
                    await self.dismiss_rate_limit_dialog()
                    await locator.click(timeout=4000, force=True)
            download = await download_info.value
            path = await download.path()
            if not path:
                return b""
            data = pathlib.Path(path).read_bytes()
            try:
                await download.delete()
            except Exception:  # noqa: BLE001
                pass
            return data
        except Exception as exc:  # noqa: BLE001
            self.log.debug("attachment click/download failed: %s", exc)
            # A file preview may have replaced the chat instead of downloading.
            if self.page.url != old_url:
                try:
                    await self.page.go_back(wait_until="domcontentloaded", timeout=15000)
                except Exception:  # noqa: BLE001
                    pass
            return b""

    async def _attached_texts(self) -> list[str]:
        """Download all text attachments from the last assistant turn, in order.

        Each generated file is one ``artifact-row`` (an ``open-file`` button
        whose aria-label is the filename, plus a hover-revealed download
        button). The same selector also matches the row's hover overlay, which
        carries no ``open-file`` button and is skipped. A file whose download
        comes back empty is retried once on its own — a single flaky file must
        not zero out the whole answer, because the executor then rejects the
        port-count mismatch and re-runs the entire prompt.
        """
        loop = asyncio.get_event_loop()
        await self.dismiss_rate_limit_dialog()
        messages = self.page.locator('[data-message-author-role="assistant"]')
        count = await messages.count()
        if not count:
            return []
        last = messages.nth(count - 1)
        turn = last.locator("xpath=ancestor::section[1]")
        root = turn if await turn.count() else last

        # Preferred path: current ChatGPT artifact rows. Iteration order is DOM
        # order, which is the same order the files are displayed in the answer.
        results: list[str] = []
        cards = root.locator('div[class*="artifact-row"]')
        for index in range(await cards.count()):
            await self.dismiss_rate_limit_dialog()
            card = cards.nth(index)
            try:
                opener = card.locator('button[class*="open-file"]').first
                if not await opener.count():
                    continue
                label = " ".join(filter(None, [
                    (await opener.inner_text()).strip(),
                    await opener.get_attribute("aria-label") or "",
                ]))
                if not TEXT_FILE_RE.search(label):
                    continue
                download_btn = card.locator(
                    'button[aria-label="Tải xuống tệp"], '
                    'button[aria-label*="Download"], '
                    'button[aria-label*="download"]'
                ).first
                if not await download_btn.count():
                    # Older layouts have no stable aria-label; the download
                    # control is normally the last non-opener button in the row.
                    download_btn = card.locator(
                        'button:not([class*="open-file"])').last
                started = loop.time()
                text = ""
                for _ in range(2):  # one retry per file (see docstring)
                    await self.dismiss_rate_limit_dialog()
                    text = await self._download_attachment(download_btn, card=card)
                    if text:
                        break
                if text:
                    results.append(text)
                    self.log.info("downloaded GPT artifact #%d (%d chars) in %.1fs",
                                  len(results), len(text), loop.time() - started)
                else:
                    self.log.warning("artifact '%s' tải về rỗng sau 2 lần thử",
                                     label[:40])
            except Exception as exc:  # noqa: BLE001
                self.log.debug("artifact card inspect failed: %s", exc)
        if results:
            return results

        # Older builds expose generated files as anchors. Read/download every
        # candidate in DOM order; stop using this path once any result was found
        # so the same artifact is never counted twice.
        candidates = []
        anchors = root.locator("a[href]")
        for index in range(await anchors.count()):
            anchor = anchors.nth(index)
            try:
                label = (await anchor.inner_text()).strip()
                raw_href = await anchor.get_attribute("href") or ""
                if not TEXT_FILE_RE.search(f"{label} {raw_href}"):
                    continue
                candidates.append(anchor)
                absolute_href = await anchor.evaluate("el => el.href")
                text = await self._read_attachment_url(absolute_href)
                if text:
                    results.append(text)
            except Exception as exc:  # noqa: BLE001
                self.log.debug("attachment candidate inspect failed: %s", exc)
        if not results:
            for anchor in candidates:
                await self.dismiss_rate_limit_dialog()
                text = await self._download_attachment(anchor)
                if text:
                    results.append(text)
        if results:
            return results

        # Last fallback: file cards rendered as buttons.
        buttons = root.locator("button")
        for index in range(await buttons.count()):
            button = buttons.nth(index)
            try:
                label = " ".join(filter(None, [
                    (await button.inner_text()).strip(),
                    await button.get_attribute("aria-label") or "",
                ]))
                if not TEXT_FILE_RE.search(label):
                    continue
                await self.dismiss_rate_limit_dialog()
                text = await self._download_attachment(button)
                if text:
                    results.append(text)
            except Exception as exc:  # noqa: BLE001
                self.log.debug("file button inspect failed: %s", exc)
        return results

    async def get_responses(self) -> list[str]:
        await self.dismiss_rate_limit_dialog()
        attached = await self._attached_texts()
        if attached:
            return attached
        await self.dismiss_rate_limit_dialog()
        text = (await self.last_text("assistant_message")).strip()
        return [text] if text else []

    async def get_response(self) -> str:
        responses = await self.get_responses()
        return responses[0] if responses else ""

    # -- generated images --------------------------------------------------

    async def _image_state(self) -> dict:
        return await self.page.evaluate(IMAGE_STATE_JS, GENERATED_IMAGE_SELECTOR)

    async def _wait_until_images_done(self, timeout: float = 900.0,
                                      stable: float = 8.0,
                                      stall: float = 45.0) -> list[str]:
        """Wait for every generated picture of the last turn and return its URLs.

        Images arrive tile by tile long after the prose stops changing, so a
        text-style "stop button gone + stable text" check finishes far too
        early. Settled means: not generating, every ``img`` actually decoded
        (``complete`` + ``naturalWidth > 0``), and the set of image URLs
        unchanged for ``stable`` seconds. When the answer printed more
        ``[image-N]`` markers than there are pictures, we keep waiting for the
        missing ones until ``stall`` seconds pass with nothing new.
        """
        loop = asyncio.get_event_loop()
        start = loop.time()
        saw_generating = False
        last_key: tuple[str, ...] = ()
        changed_at = start
        state: dict = {}
        while loop.time() - start < timeout:
            await self.dismiss_rate_limit_dialog()
            state = await self._image_state()
            if state.get("stop"):
                saw_generating = True
            key = tuple(state.get("srcs") or ())
            if key != last_key:
                last_key = key
                changed_at = loop.time()
            quiet = loop.time() - changed_at
            count = int(state.get("count") or 0)
            ready = (not state.get("stop") and count > 0
                     and int(state.get("pending") or 0) == 0)
            # More picture containers (or [image-N] markers) than pictures means
            # the rest are still on the way, even though what is in the DOM
            # right now has resolved.
            promised = max(int(state.get("boxes") or 0),
                           int(state.get("markers") or 0))
            incomplete = count < promised
            if ready and (quiet > stable if not incomplete else quiet > stall):
                break
            # Answer came back with no picture at all: let the normal text
            # completion decide, then report the miss to the caller.
            if (not state.get("stop") and saw_generating and count == 0
                    and quiet > stall):
                break
            await self.page.wait_for_timeout(500)
        else:
            raise TimeoutError(f"GPT chưa tạo xong ảnh sau {timeout:g} giây")

        urls = [str(url) for url in (state.get("srcs") or []) if str(url).strip()]
        if not urls:
            raise RuntimeError(
                "Câu trả lời của GPT không có ảnh nào tải về được. Hãy kiểm tra "
                "prompt có yêu cầu tạo ảnh không, hoặc chạy "
                "'python -m app.automation.survey_gpt_image' để kiểm tra lại DOM.")
        self.log.info("GPT đã tạo xong %d ảnh", len(urls))
        return urls

    @staticmethod
    def _image_suffix(content_type: str, url: str) -> str:
        mime = (content_type or "").split(";")[0].strip().lower()
        if mime in IMAGE_EXT_BY_MIME:
            return IMAGE_EXT_BY_MIME[mime]
        match = re.search(r"\.(png|jpe?g|webp|gif|avif)(?:\b|$)", url or "", re.I)
        if match:
            suffix = f".{match.group(1).lower()}"
            return ".jpg" if suffix == ".jpeg" else suffix
        return ".png"

    async def _fetch_image(self, url: str) -> tuple[bytes, str]:
        """Read one image over the page's authenticated session.

        The URL is same-origin and signed (``?id=…&ts=…&sig=…``), so it needs
        this context's cookies and expires — an outside HTTP client cannot read
        it, and a stale URL must be re-read from the DOM.
        """
        response = await self.page.context.request.get(url, timeout=60000)
        if not response.ok:
            raise RuntimeError(f"HTTP {response.status}")
        data = await response.body()
        if not data:
            raise RuntimeError("tệp rỗng")
        # APIResponse exposes headers as a plain dict (no all_headers()).
        headers = {str(k).lower(): v for k, v in (response.headers or {}).items()}
        return data, self._image_suffix(headers.get("content-type", ""), url)

    async def _download_image_button(self, index: int) -> tuple[bytes, str]:
        """Last resort: download the picture through its own UI controls.

        Survey (2026-08-14): the picture's hover overlay only offers Chỉnh sửa /
        Chia sẻ; downloading lives behind the turn's "Hành động khác" (…) menu,
        whose entries are not verified. Hence this runs only after the direct
        URL read has failed twice.
        """
        await self.dismiss_rate_limit_dialog()
        card = self.page.locator(IMAGE_BOX_SELECTOR).nth(index)
        if await card.count():
            try:
                await card.scroll_into_view_if_needed(timeout=3000)
                await card.hover(timeout=3000)
            except Exception:  # noqa: BLE001
                pass
        turn = self.page.locator('section[data-testid^="conversation-turn-"]').last
        more = turn.locator('button[aria-label="Hành động khác"], '
                            'button[aria-label*="More actions" i]').first
        if await more.count():
            try:
                await self.dismiss_rate_limit_dialog()
                try:
                    await more.click(timeout=3000)
                except Exception:
                    await more.evaluate("el => el.click()")
                await self.page.wait_for_timeout(400)
            except Exception:  # noqa: BLE001
                pass
        button = self.page.locator(
            '[role="menuitem"][aria-label*="Tải xuống" i], '
            '[role="menuitem"]:has-text("Tải xuống"), '
            '[role="menuitem"]:has-text("Download"), '
            'button[aria-label*="Tải xuống" i], button[aria-label*="Download" i], '
            'a[download]'
        ).first
        if not await button.count():
            await self.dismiss_rate_limit_dialog()
            raise RuntimeError("không thấy nút/menu tải ảnh")
        data = await self._download_bytes(button)
        if not data:
            raise RuntimeError("bấm nút tải ảnh nhưng không nhận được tệp")
        return data, ".png"

    async def _save_images(self, urls: list[str]) -> list[str]:
        """Download every generated image, in DOM order, to temp files."""
        await self.dismiss_rate_limit_dialog()
        out_dir = pathlib.Path(tempfile.gettempdir()) / "phutchot_gpt_images"
        out_dir.mkdir(parents=True, exist_ok=True)
        # Ảnh ở đây chỉ sống vài giây trước khi được chuyển vào thư mục lưu.
        # Cái nào còn sót là của lần chạy bị ngắt giữa chừng -> dọn luôn, đừng
        # để nó tích thành hàng GB.
        stale = time.time() - 3600
        for leftover in out_dir.glob("*"):
            try:
                if leftover.is_file() and leftover.stat().st_mtime < stale:
                    leftover.unlink()
            except OSError:
                pass
        batch = uuid.uuid4().hex[:8]
        saved: list[str] = []
        for index, url in enumerate(urls):
            data: bytes = b""
            suffix = ".png"
            for attempt in (1, 2):
                try:
                    data, suffix = await self._fetch_image(url)
                    break
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("tải ảnh #%d lần %d lỗi: %s",
                                     index + 1, attempt, exc)
                    # A signed URL can expire between the survey and the read;
                    # React re-signs it, so take the current one from the DOM.
                    fresh = await self._image_state()
                    fresh_urls = list(fresh.get("srcs") or [])
                    if index < len(fresh_urls) and fresh_urls[index] != url:
                        url = str(fresh_urls[index])
            if not data:
                try:
                    data, suffix = await self._download_image_button(index)
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeError(
                        f"Không tải được ảnh #{index + 1} do GPT tạo: {exc}") from exc
            path = out_dir / f"{batch}_{index + 1:02d}{suffix}"
            path.write_bytes(data)
            saved.append(str(path))
            self.log.info("đã tải ảnh #%d (%.1f KB) -> %s",
                          index + 1, len(data) / 1024, path.name)
        return saved

    async def wait_complete_images(self, timeout: float = 900.0,
                                   stable: float = 8.0) -> list[str]:
        urls = await self._wait_until_images_done(timeout=timeout, stable=stable)
        return await self._save_images(urls)

    async def run_prompt_images(self, text: str, timeout: float = 900.0,
                                attachments: list[str] | None = None) -> list[str]:
        """Send once, then return the local paths of every generated image."""
        await self.send_prompt(text, attachments=attachments)
        return await self.wait_complete_images(timeout=timeout)

    async def run_prompt(self, text: str, timeout: float = 900.0,
                         attachments: list[str] | None = None) -> str:
        await self.send_prompt(text, attachments=attachments)
        return await self.wait_complete(timeout=timeout)

    async def run_prompt_outputs(self, text: str, timeout: float = 900.0,
                                 attachments: list[str] | None = None) -> list[str]:
        """Send once (with any attachments), then return all .txt-like
        attachments in displayed order."""
        await self.send_prompt(text, attachments=attachments)
        return await self.wait_complete_outputs(timeout=timeout)
