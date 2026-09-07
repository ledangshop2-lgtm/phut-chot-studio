"""Gemini web driver with GPT-compatible text, file and image outputs.

The selectors and state transitions in this module were verified live on one
GPM profile (Gemini vi-VN, 2026-08-23). Gemini differs from ChatGPT in three
important ways:

* completion is scoped to the newest ``model-response`` and is confirmed by a
  ``.response-footer.complete`` footer plus ``aria-busy=false``;
* generated text files are ``generated-file`` chips. Opening a chip exposes
  the file body in Gemini's viewer, which is more reliable than its download
  control (the latter does not emit a normal browser download event);
* Gemini sometimes renders requested TXT outputs as visible ``Plaintext``
  code blocks instead of file chips. Those blocks must be filtered from its
  hidden Python/code-execution blocks and returned separately in DOM order;
* generated pictures use temporary ``blob:`` URLs. Their bytes must be read
  inside the page before the tab is closed.
"""
from __future__ import annotations

import asyncio
import base64
import pathlib
import re
import tempfile
import time
import uuid

from app.automation.element_store import ElementNotVerified, build_locator

from .base import PlatformDriver, new_chat_url


MODEL_RESPONSE_SELECTOR = "model-response"
GENERATED_FILE_SELECTOR = "generated-file"
GENERATED_IMAGE_SELECTOR = "generated-image single-image img.image"

IMAGE_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
}


# The count is compared with the value captured immediately before Send. That
# prevents a completed answer from an older conversation turn from satisfying
# the current wait loop.
SIGNALS_JS = r"""() => {
  const responses = Array.from(document.querySelectorAll('model-response'));
  const last = responses[responses.length - 1] || null;
  if (!last) return {count: 0, busy: false, complete: false, len: 0,
                     files: 0, images: 0};
  const body = last.querySelector(
    'message-content .markdown, message-content, structured-content-container');
  const text = (body ? body.innerText : last.innerText) || '';
  return {
    count: responses.length,
    busy: !!last.querySelector('[aria-busy="true"]'),
    complete: !!last.querySelector('.response-footer.complete'),
    len: text.trim().length,
    files: last.querySelectorAll('generated-file').length,
    images: last.querySelectorAll(
      'generated-image single-image img.image').length,
  };
}"""


IMAGE_STATE_JS = r"""() => {
  const responses = Array.from(document.querySelectorAll('model-response'));
  const last = responses[responses.length - 1] || null;
  if (!last) return {responses: 0, count: 0, loaded: 0, pending: 0, overlays: 0,
                     pendingOverlays: 0, busy: false, complete: false, srcs: []};
  const seen = new Set();
  const srcs = [];
  let loaded = 0, pending = 0;
  for (const img of last.querySelectorAll(
         'generated-image single-image img.image')) {
    const src = img.currentSrc || img.src || '';
    if (!src || seen.has(src)) continue;
    seen.add(src);
    srcs.push(src);
    if (img.complete && img.naturalWidth > 0) loaded += 1; else pending += 1;
  }
  const overlays = Array.from(
    last.querySelectorAll('[data-test-id="image-loading-overlay"]'));
  return {
    responses: responses.length,
    count: srcs.length,
    loaded,
    pending,
    overlays: overlays.length,
    pendingOverlays: overlays.filter(
      x => !x.classList.contains('done-generating')).length,
    busy: !!last.querySelector('[aria-busy="true"]'),
    complete: !!last.querySelector('.response-footer.complete'),
    srcs,
  };
}"""


_PREFIX = "Gemini đã nói"


class GeminiDriver(PlatformDriver):
    platform = "gemini"

    def __init__(self, page, store=None) -> None:
        super().__init__(page, store)
        self._response_baseline = 0

    async def open(self, url: str | None = None) -> None:
        # /app trơn = đoạn chat mới. Link có sẵn id đoạn chat bị cắt về /app,
        # nếu không thì mọi node Gemini đổ chung vào đúng đoạn đó.
        await self.goto(new_chat_url(
            self.platform,
            url or self.pe.entry_url or "https://gemini.google.com/app"),
            wait_ms=4000)
        await self._enable_extended_thinking()

    # -- chế độ trả lời ---------------------------------------------------

    async def _enable_extended_thinking(self) -> None:
        """Bật «Tư duy mở rộng» — việc ĐẦU TIÊN, trước đính kèm và prompt.

        Chế độ này gắn với cả luồng chat, mà executor mở trang mới cho từng
        prompt (executor.py gọi ``open()`` mỗi lượt), nên phải bật lại ở mỗi
        lần mở. Bật sau khi đã gửi thì đúng câu trả lời mình cần lại là câu
        chạy ở chế độ thường.
        """
        try:
            toggle = await self._open_menu_item("model_picker",
                                                "extended_thinking_toggle")
        except ElementNotVerified as exc:
            raise RuntimeError(
                "Gemini: không tìm thấy mục «Tư duy mở rộng» trong menu chọn "
                "chế độ. Dừng ở đây — chạy tiếp thì mọi câu trả lời đều ở chế "
                "độ thường."
            ) from exc
        if await self._thinking_is_on(toggle):
            # Đang bật sẵn thì chỉ đóng menu: bấm thêm phát nữa là tắt mất.
            await self.page.keyboard.press("Escape")
            self.log.info("Gemini: «Tư duy mở rộng» đã bật sẵn")
        else:
            await toggle.click()
            self.log.info("Gemini: đã bật «Tư duy mở rộng»")
        await self.page.wait_for_timeout(400)
        if not await self._picker_is_extended():
            raise RuntimeError(
                "Gemini: đã bấm «Tư duy mở rộng» nhưng nút chọn chế độ không "
                "chuyển sang «Mở rộng». Dừng trước khi đính kèm/gửi prompt."
            )

    async def _picker_is_extended(self) -> bool:
        """Nhãn nút mode là tín hiệu cuối cùng sau khi menu đã đóng."""
        picker = await self.try_resolve("model_picker")
        if picker is None:
            return False
        for reader in (lambda: picker.get_attribute("aria-label"),
                       lambda: picker.inner_text()):
            try:
                value = await reader()
            except Exception:  # noqa: BLE001
                continue
            if value and "mở rộng" in str(value).lower():
                return True
        return False

    async def _thinking_is_on(self, toggle) -> bool:
        """Trạng thái hiện tại của «Tư duy mở rộng».

        Ưu tiên ``aria-checked`` của chính mục menu. Mục nào không khai báo
        trạng thái thì đọc nhãn nút chọn chế độ: khi bật, nút hiện thêm chữ
        "Mở rộng" cạnh tên model ("Flash  Mở rộng").
        """
        try:
            checked = await toggle.get_attribute("aria-checked")
        except Exception:  # noqa: BLE001
            checked = None
        if checked in ("true", "false"):
            return checked == "true"
        # DOM thật trên GPM (2026-08-24) không có aria-checked. Khi bật,
        # chính gem-menu-item có class "selected" và một icon "Đã chọn".
        try:
            classes = await toggle.get_attribute("class") or ""
            if "selected" in classes.split():
                return True
            marker = toggle.locator(
                'gem-icon[aria-label="Đã chọn"], '
                'gem-icon[aria-label="Selected"]')
            if await marker.count() and await marker.first.is_visible():
                return True
        except Exception:  # noqa: BLE001
            pass
        return await self._picker_is_extended()

    # -- sending and attachments -----------------------------------------

    async def _attach_files(self, attachments: list[str]) -> None:
        """Upload local files through Gemini's dynamic file chooser.

        Gemini creates ``input[name=Filedata][type=file][multiple]`` only after
        the verified "Tải tệp lên" menu item is clicked, so a persistent hidden
        input selector cannot be used. The chooser itself is the stable API.
        """
        paths = [str(path) for path in (attachments or [])
                 if path and pathlib.Path(path).exists()]
        if not paths:
            return
        upload = await self._open_upload_menu()
        async with self.page.expect_file_chooser(
                timeout=15000) as chooser_info:
            try:
                await upload.click(timeout=3000)
            except Exception:
                try:
                    await upload.evaluate("el => el.click()")
                except Exception:
                    await upload.click(timeout=3000, force=True)
        chooser = await chooser_info.value
        await chooser.set_files(paths)
        # The definitive ready signal is the enabled Send button checked after
        # the prompt is filled; this is only a small UI settle.
        await self.page.wait_for_timeout(1000)
        self.log.info("đang tải lên %d tệp đính kèm Gemini…", len(paths))

    async def _open_menu_item(self, button: str, item: str):
        """Bấm nút mở menu rồi trả về một mục bên trong nó.

        Mọi menu của Gemini là overlay CDK: node của nó chỉ vào DOM SAU cú
        click, và chậm hẳn khi node chạy trong tab nền (mỗi node một tab
        riêng, không tab nào được đưa lên trước). resolve() chỉ hỏi DOM một
        lần, nên hỏi ngay sau click là trượt sạch mọi selector — đúng vết
        "0 matches" trong log. Hỏi lại tới khi menu hiện; vẫn không thấy thì
        đóng rồi bấm lại một lần, phòng khi cú click đầu rơi đúng lúc menu
        đang đóng dở và chỉ toggle nó tắt đi.
        """
        try:
            opener = await self.wait_resolve(button, timeout=8.0)
        except Exception:
            opener = await self.resolve(button)
        try:
            await opener.click(timeout=3000)
        except Exception:
            await opener.evaluate("el => el.click()")
        try:
            return await self.wait_resolve(item, timeout=8.0)
        except ElementNotVerified:
            self.log.warning("menu %r của Gemini chưa hiện sau 8 giây — "
                             "đóng và bấm lại", button)
        await self.page.keyboard.press("Escape")
        await self.page.wait_for_timeout(400)
        try:
            opener = await self.wait_resolve(button, timeout=8.0)
        except Exception:
            opener = await self.resolve(button)
        try:
            await opener.click(timeout=3000)
        except Exception:
            await opener.evaluate("el => el.click()")
        return await self.wait_resolve(item, timeout=8.0)

    async def _open_upload_menu(self):
        return await self._open_menu_item("attach_tools_button",
                                          "local_file_upload")

    async def _wait_send_ready(self, timeout: float = 90.0):
        loop = asyncio.get_event_loop()
        start = loop.time()
        while loop.time() - start < timeout:
            send = await self.try_resolve("send_button")
            if send is not None:
                try:
                    disabled = (not await send.is_enabled()
                                or await send.get_attribute(
                                    "aria-disabled") == "true")
                except Exception:  # noqa: BLE001
                    disabled = False
                if not disabled:
                    return send
            await self.page.wait_for_timeout(300)
        raise TimeoutError(
            f"Gemini chưa tải xong tệp/không bật nút Gửi sau "
            f"{timeout:g} giây")

    async def send_prompt(self, text: str,
                          attachments: list[str] | None = None) -> None:
        # Only a response whose count exceeds this baseline may complete the
        # current task.
        try:
            self._response_baseline = await self.page.locator(
                MODEL_RESPONSE_SELECTOR).count()
        except Exception:  # noqa: BLE001
            self._response_baseline = 0
        if attachments:
            await self._attach_files(attachments)
        box = await self.wait_resolve("prompt_input", timeout=15.0)
        await self.fill_editor(box, text)
        await self.page.wait_for_timeout(300)
        try:
            send = await self._wait_send_ready(timeout=60.0 if attachments else 15.0)
            try:
                await send.click(timeout=5000)
            except Exception:
                try:
                    await send.evaluate("el => el.click()")
                except Exception:
                    await self.page.keyboard.press("Enter")
        except Exception:
            try:
                await box.press("Enter")
            except Exception:
                await self.page.keyboard.press("Enter")
        await self.page.wait_for_timeout(500)
        self.log.info("prompt sent (%d chars%s)", len(text),
                      f", {len(attachments)} tệp đính kèm"
                      if attachments else "")

    # -- completion -------------------------------------------------------

    async def _wait_until_done(self, timeout: float = 900.0,
                               stable: float = 1.5) -> None:
        loop = asyncio.get_event_loop()
        start = loop.time()
        last_key: tuple[int, int, int] = (-1, -1, -1)
        stable_since = start
        while loop.time() - start < timeout:
            signals = await self.page.evaluate(SIGNALS_JS)
            key = (int(signals.get("len") or 0),
                   int(signals.get("files") or 0),
                   int(signals.get("images") or 0))
            if key != last_key:
                last_key = key
                stable_since = loop.time()
            produced = any(key)
            is_new = int(signals.get("count") or 0) > self._response_baseline
            settled = (is_new and signals.get("complete")
                       and not signals.get("busy") and produced)
            if settled and loop.time() - stable_since > stable:
                return
            await self.page.wait_for_timeout(400)
        raise TimeoutError(f"Gemini chưa hoàn tất sau {timeout:g} giây")

    async def wait_complete(self, timeout: float = 900.0,
                            stable: float = 1.5) -> str:
        await self._wait_until_done(timeout=timeout, stable=stable)
        return await self.get_response()

    async def wait_complete_outputs(self, timeout: float = 900.0,
                                    stable: float = 1.5,
                                    expected_outputs: int = 1) -> list[str]:
        # File chips are painted after the prose/code result. A longer stable
        # window keeps us from reading the turn in the short gap between the
        # complete footer and the generated-file elements appearing.
        await self._wait_until_done(timeout=timeout, stable=max(stable, 4.0))
        await self.page.wait_for_timeout(500)
        return await self.get_responses(expected_outputs=expected_outputs)

    # -- generated text files --------------------------------------------

    @staticmethod
    def _clean_viewer_text(text: str, filename: str = "") -> str:
        """Remove the viewer's trailing filename while preserving file text."""
        value = (text or "").strip()
        name = (filename or "").strip()
        if not name:
            return value
        lines = value.splitlines()
        if lines and lines[-1].strip() == name:
            return "\n".join(lines[:-1]).strip()
        # ``inner_text`` can flatten a one-line file and its footer to one line.
        if value.endswith(name):
            return value[:-len(name)].rstrip()
        return value

    async def _artifact_texts(self, expected_outputs: int = 1) -> list[str]:
        responses = self.page.locator(MODEL_RESPONSE_SELECTOR)
        if not await responses.count():
            return []
        root = responses.last
        cards = root.locator(GENERATED_FILE_SELECTOR)
        global_cards = self.page.locator(GENERATED_FILE_SELECTOR)
        # Angular mounts generated-file immediately after the response footer.
        # In the live UI the first locator count can be 0 while a plain-text
        # read performed a few milliseconds later already includes the chips.
        # Give that late mount a short, bounded grace; ordinary prose pays at
        # most two seconds and artifact prompts no longer fall through as one
        # giant combined answer.
        loop = asyncio.get_event_loop()
        minimum = max(0, int(expected_outputs or 0))
        # The executor tells us the configured branch count. For a real
        # multi-output node, wait for that many chips because Gemini can finish
        # prose several seconds before its code sandbox publishes the files.
        # Single-output prose keeps the short grace and is not delayed by 30s.
        deadline = loop.time() + (30.0 if minimum > 1 else 2.0)
        card_count = await cards.count()
        while card_count < minimum and loop.time() < deadline:
            await self.page.wait_for_timeout(200)
            card_count = await cards.count()
            if card_count < minimum and await global_cards.count():
                # Some Angular builds project the chips beside model-response
                # even though their rendered text is included in its innerText.
                cards = global_cards
                card_count = await cards.count()
        if card_count:
            await self.page.wait_for_timeout(300)  # collect sibling chips
            card_count = await cards.count()
        results: list[str] = []
        for index in range(card_count):
            card = cards.nth(index)
            filename = ""
            try:
                name_node = card.locator(
                    '[data-test-id="file-name"]').first
                filename = (await name_node.get_attribute("title") or "").strip()
            except Exception:  # noqa: BLE001
                pass
            try:
                opener = card.locator(
                    'button[data-test-id="open-button"]').first
                try:
                    await opener.click(timeout=3000)
                except Exception:
                    try:
                        await opener.evaluate("el => el.click()")
                    except Exception:
                        await opener.click(timeout=3000, force=True)
                dialog = self.page.locator(
                    '[role="dialog"][aria-label*="người xem" i], '
                    '[role="dialog"][aria-label*="viewer" i], '
                    '[role="dialog"]').last
                await dialog.wait_for(state="visible", timeout=10000)
                # The dialog shell appears first; its file body is filled by a
                # separate viewer request. Reading immediately returns only the
                # filename (or an empty string), so wait for actual content.
                text = ""
                viewer_deadline = loop.time() + 10.0
                while loop.time() < viewer_deadline:
                    text = self._clean_viewer_text(
                        await dialog.inner_text(), filename)
                    if text:
                        break
                    await self.page.wait_for_timeout(200)
                close = dialog.locator(
                    '[role="button"][aria-label="Đóng"], '
                    '[role="button"][aria-label="Close"], '
                    'button[aria-label="Đóng"], '
                    'button[aria-label="Close"], '
                    'button[aria-label*="Đóng" i], '
                    'button[aria-label*="Close" i]').first
                if await close.count():
                    try:
                        await close.click(timeout=3000)
                    except Exception:
                        try:
                            await close.evaluate("el => el.click()")
                        except Exception:
                            await self.page.keyboard.press("Escape")
                else:
                    await self.page.keyboard.press("Escape")
                if text:
                    results.append(text)
                    self.log.info(
                        "đã đọc artifact Gemini #%d (%s, %d chars)",
                        len(results), filename or "?", len(text))
            except Exception as exc:  # noqa: BLE001
                self.log.warning("không đọc được artifact Gemini #%d: %s",
                                 index + 1, exc)
                try:
                    await self.page.keyboard.press("Escape")
                except Exception:  # noqa: BLE001
                    pass
        return results

    async def _plaintext_code_outputs(self) -> list[str]:
        """Return visible TXT-like ``Plaintext`` blocks from the newest turn.

        Gemini's code sandbox also mounts many hidden ``code-block`` elements
        labelled Python.  The verified element selector scopes to the newest
        model-response, requires the header label ``Plaintext``, and selects
        only ``data-test-id=code-content`` so neither the header nor download
        controls leak into the output.
        """
        spec = self.spec("plaintext_code_output")
        for selector in spec.selectors:
            blocks = build_locator(self.page, selector)
            try:
                count = await blocks.count()
            except Exception:  # noqa: BLE001
                continue
            if not count:
                continue
            outputs: list[str] = []
            for index in range(count):
                block = blocks.nth(index)
                try:
                    if spec.require_visible and not await block.is_visible():
                        continue
                    text = (await block.text_content() or "").strip()
                except Exception:  # noqa: BLE001
                    continue
                if text:
                    outputs.append(text)
            if outputs:
                return outputs
        return []

    async def _plain_response_text(self) -> str:
        text = await self.last_text("response_container")
        if text.startswith(_PREFIX):
            text = text[len(_PREFIX):].lstrip("\n").strip()
        return text.strip()

    async def get_responses(self, expected_outputs: int = 1) -> list[str]:
        # This alternate TXT format is already fully mounted when the answer
        # footer completes. Read it first so a 3-output node does not waste the
        # 30-second generated-file grace waiting for chips that will never come.
        plaintext = await self._plaintext_code_outputs()
        minimum = max(1, int(expected_outputs or 1))
        if len(plaintext) >= minimum:
            return plaintext
        artifacts = await self._artifact_texts(
            expected_outputs=expected_outputs)
        if artifacts:
            return artifacts
        # Blocks can mount a little after prose; check again after the artifact
        # grace before falling back to one giant combined response string.
        plaintext = await self._plaintext_code_outputs()
        if plaintext:
            return plaintext
        text = await self._plain_response_text()
        return [text] if text else []

    async def get_response(self) -> str:
        responses = await self.get_responses()
        return responses[0] if responses else ""

    # -- generated images -------------------------------------------------

    async def _enable_image_tool(self) -> None:
        toggle = await self._open_menu_item("attach_tools_button",
                                            "image_tool_toggle")
        checked = await toggle.get_attribute("aria-checked")
        if checked != "true":
            await toggle.click()
        else:
            # Close the menu without turning an already-selected tool off.
            await self.page.keyboard.press("Escape")
        await self.page.wait_for_timeout(400)

    async def _image_state(self) -> dict:
        return await self.page.evaluate(IMAGE_STATE_JS)

    async def _wait_until_images_done(self, timeout: float = 900.0,
                                      stable: float = 4.0,
                                      stall: float = 45.0) -> list[str]:
        loop = asyncio.get_event_loop()
        start = loop.time()
        last_key: tuple[str, ...] = ()
        changed_at = start
        state: dict = {}
        while loop.time() - start < timeout:
            state = await self._image_state()
            key = tuple(str(url) for url in (state.get("srcs") or ()))
            if key != last_key:
                last_key = key
                changed_at = loop.time()
            is_new = int(state.get("responses") or 0) > self._response_baseline
            ready = (is_new and bool(key) and state.get("complete")
                     and not state.get("busy")
                     and int(state.get("pending") or 0) == 0
                     and int(state.get("pendingOverlays") or 0) == 0)
            if ready and loop.time() - changed_at > stable:
                return list(key)
            # A completed text-only answer means Gemini rejected/failed the
            # image request. Give late image elements a short grace period.
            if (is_new and state.get("complete")
                    and not state.get("busy") and not key
                    and loop.time() - changed_at > stall):
                break
            await self.page.wait_for_timeout(500)
        if loop.time() - start >= timeout:
            raise TimeoutError(
                f"Gemini chưa tạo xong ảnh sau {timeout:g} giây")
        raise RuntimeError(
            "Câu trả lời của Gemini không có ảnh nào tải về được. Hãy kiểm tra "
            "quota hoặc prompt tạo ảnh.")

    @staticmethod
    def _image_suffix(content_type: str, url: str = "") -> str:
        mime = (content_type or "").split(";")[0].strip().lower()
        if mime in IMAGE_EXT_BY_MIME:
            return IMAGE_EXT_BY_MIME[mime]
        match = re.search(r"\.(png|jpe?g|webp|gif|avif)(?:\b|$)",
                          url or "", re.I)
        if match:
            suffix = f".{match.group(1).lower()}"
            return ".jpg" if suffix == ".jpeg" else suffix
        return ".png"

    async def _fetch_blob_image(self, url: str) -> tuple[bytes, str]:
        """Read a Gemini ``blob:`` image while its owning page still exists."""
        payload = await self.page.evaluate(
            r"""async src => {
              const response = await fetch(src);
              if (!response.ok) throw new Error(`HTTP ${response.status}`);
              const blob = await response.blob();
              const bytes = new Uint8Array(await blob.arrayBuffer());
              let binary = '';
              const chunk = 0x8000;
              for (let i = 0; i < bytes.length; i += chunk) {
                binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
              }
              return {data: btoa(binary), type: blob.type || ''};
            }""",
            url,
        )
        data = base64.b64decode(str(payload.get("data") or ""))
        if not data:
            raise RuntimeError("ảnh blob rỗng")
        return data, self._image_suffix(
            str(payload.get("type") or ""), url)

    async def _download_image_button(self, index: int) -> tuple[bytes, str]:
        images = self.page.locator(MODEL_RESPONSE_SELECTOR).last.locator(
            "generated-image")
        card = images.nth(index)
        try:
            await card.scroll_into_view_if_needed(timeout=3000)
            await card.hover(timeout=3000)
        except Exception:  # noqa: BLE001
            pass
        button = card.locator(
            'download-generated-image-button button, '
            '[data-test-id="download-generated-image-button"] button').first
        async with self.page.expect_download(timeout=20000) as info:
            try:
                await button.click(timeout=3000)
            except Exception:
                try:
                    await button.evaluate("el => el.click()")
                except Exception:
                    await button.click(timeout=3000, force=True)
        download = await info.value
        path = await download.path()
        if not path:
            return b"", ".png"
        data = pathlib.Path(path).read_bytes()
        suffix = self._image_suffix(
            "", download.suggested_filename or "")
        try:
            await download.delete()
        except Exception:  # noqa: BLE001
            pass
        return data, suffix

    async def _save_images(self, urls: list[str]) -> list[str]:
        out_dir = pathlib.Path(tempfile.gettempdir()) / "phutchot_gemini_images"
        out_dir.mkdir(parents=True, exist_ok=True)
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
            data = b""
            suffix = ".png"
            try:
                data, suffix = await self._fetch_blob_image(url)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("đọc blob ảnh Gemini #%d lỗi: %s",
                                 index + 1, exc)
            if not data:
                data, suffix = await self._download_image_button(index)
            if not data:
                raise RuntimeError(
                    f"Không tải được ảnh #{index + 1} do Gemini tạo")
            path = out_dir / f"{batch}_{index + 1:02d}{suffix}"
            path.write_bytes(data)
            saved.append(str(path))
            self.log.info("đã tải ảnh Gemini #%d (%.1f KB) -> %s",
                          index + 1, len(data) / 1024, path.name)
        return saved

    async def wait_complete_images(self, timeout: float = 900.0,
                                   stable: float = 4.0) -> list[str]:
        urls = await self._wait_until_images_done(
            timeout=timeout, stable=stable)
        return await self._save_images(urls)

    # -- one-shot public API ---------------------------------------------

    async def run_prompt(self, text: str, timeout: float = 900.0,
                         attachments: list[str] | None = None) -> str:
        await self.send_prompt(text, attachments=attachments)
        return await self.wait_complete(timeout=timeout)

    async def run_prompt_outputs(self, text: str, timeout: float = 900.0,
                                 attachments: list[str] | None = None,
                                 expected_outputs: int = 1,
                                 ) -> list[str]:
        await self.send_prompt(text, attachments=attachments)
        return await self.wait_complete_outputs(
            timeout=timeout, expected_outputs=expected_outputs)

    async def run_prompt_images(self, text: str, timeout: float = 900.0,
                                attachments: list[str] | None = None
                                ) -> list[str]:
        await self._enable_image_tool()
        await self.send_prompt(text, attachments=attachments)
        return await self.wait_complete_images(timeout=timeout)
