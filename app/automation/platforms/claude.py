"""Claude.ai async driver — same contract as the GPT driver, minus image output.

Everything here was verified live on a GPM profile (claude.ai, 2026-08-15) and
differs from ChatGPT on three points that matter:

* Completion is an ATTRIBUTE, not a button. The assistant turn carries
  ``data-is-streaming="true"`` while generating and flips it to ``"false"``
  when it is done, so there is no stop-button-appeared/disappeared dance
  (spec §16).
* Generated files are ARTIFACT CARDS (``div.group/artifact-block``), one per
  file, in creation order. Each card holds exactly two buttons: an invisible
  overlay that opens the file (its class contains ``inset-0``) and the download
  button. Both aria-labels are localised — this account renders Claude in
  French — so the driver picks the last non-overlay button instead of matching
  text, and never depends on the UI language.
* An upload is finished when its ``[data-testid="file-thumbnail"]`` card
  exists. Claude does NOT disable the send button while a file uploads, so the
  GPT trick of waiting for the button to re-enable would return immediately.

Claude does not generate images here: the node has no image mode at all, so no
``run_prompt_images`` is defined and the executor rejects an image-output
request for this platform before anything is sent.
"""
from __future__ import annotations

import asyncio
import pathlib
import re

from .base import PlatformDriver, new_chat_url

TEXT_FILE_RE = re.compile(r"\.(?:txt|md|markdown|csv|json|jsonl|tsv|xml|ya?ml|html?|srt)$",
                          re.IGNORECASE)

# One card per generated file. The `/` is legal inside an attribute-value
# selector, which is why this is written as [class*=…] instead of .group\/…
ARTIFACT_BLOCK_SELECTOR = 'div[class*="group/artifact-block"]'

SIGNALS_JS = r"""() => {
  const rows = Array.from(document.querySelectorAll('[data-testid="transcript-row"]'));
  // The assistant turn is the last row that carries the streaming attribute;
  // a user turn carries [data-testid="user-message"] instead.
  let turn = null;
  for (let i = rows.length - 1; i >= 0; i--) {
    if (rows[i].querySelector('[data-is-streaming]')) { turn = rows[i]; break; }
  }
  if (!turn) return {turns: rows.length, hasTurn: false, streaming: false,
                     len: 0, files: 0};
  const marker = turn.querySelector('[data-is-streaming]');
  // Scoped to the transcript on purpose: an open artifact panel renders its own
  // .font-claude-response holding just that file's text.
  const body = turn.querySelector('.font-claude-response');
  const text = (body ? body.innerText : turn.innerText) || '';
  return {
    turns: rows.length,
    hasTurn: true,
    streaming: marker.getAttribute('data-is-streaming') === 'true',
    len: text.length,
    files: turn.querySelectorAll('div[class*="group/artifact-block"]').length,
  };
}"""


class ClaudeDriver(PlatformDriver):
    platform = "claude"

    async def open(self, url: str | None = None) -> None:
        # /new every time: this also clears any attachment left in the composer
        # by a previous prompt, which would otherwise ride along with this one.
        await self.goto(new_chat_url(
            self.platform, url or self.pe.entry_url or "https://claude.ai/new"))

    # -- sending -----------------------------------------------------------

    # Đếm THẺ TỆP, mỗi tệp đúng một thẻ.
    #
    # Bản trước gộp cả ``[data-testid*="file"]`` vào danh sách, mà ô nhập của
    # Claude có sẵn ``input[data-testid="file-upload"]`` — chính cái input dùng
    # để upload. Đo ngày 07/09/2026 trên claude.ai/new: CHƯA đính kèm gì hàm đã
    # trả về 1. Vòng chờ so ``>= len(paths)``, nên với một tệp nó thoát ngay
    # vòng đầu, LẦN NÀO CŨNG THẾ — prompt bay đi trước khi Claude đọc xong tệp.
    #
    # ``file-thumbnail`` là thẻ thật (một DIV cho mỗi tệp); nút "Remove <tên>"
    # chỉ dùng làm đường lùi khi Claude đổi testid.
    _THUMBNAILS_JS = (
        '() => {'
        ' const n = sel => document.querySelectorAll(sel).length;'
        ' return n(\'[data-testid="file-thumbnail"]\')'
        '     || n(\'button[aria-label^="Remove " i], \''
        '        + \'button[aria-label^="Supprimer " i], button[aria-label^="Xóa " i]\');'
        '}'
    )

    async def _attach_files(self, attachments: list[str]) -> None:
        """Upload files into the composer and wait until Claude has read them.

        Verified live: ``set_input_files`` on the hidden ``[data-testid=
        "file-upload"]`` input makes Claude parse the file and render one
        ``file-thumbnail`` card per attachment (the card shows the page/line
        count once parsing is done). The send button stays enabled the whole
        time, so the card count — not the button state — is what says "ready".
        """
        paths = [str(p) for p in (attachments or []) if p and pathlib.Path(p).exists()]
        if not paths:
            return
        inp = await self.try_resolve("file_input")
        if inp is None:
            inp = self.page.locator('[data-testid="file-upload"]')
        await inp.set_input_files(paths)
        self.log.info("đang tải lên %d tệp đính kèm…", len(paths))
        loop = asyncio.get_event_loop()
        start = loop.time()
        seen = 0
        while loop.time() - start < 90:          # bounded: large files take longer
            try:
                seen = int(await self.page.evaluate(self._THUMBNAILS_JS))
            except Exception:  # noqa: BLE001
                seen = 0
            if seen >= len(paths):
                self.log.info("đã tải xong %d tệp đính kèm sau %.1fs",
                              len(paths), loop.time() - start)
                break
            await self.page.wait_for_timeout(500)
        else:
            # Gửi lúc này là gửi thiếu tệp, và Claude vẫn trả lời như thường —
            # nên phải để lại dấu vết thay vì im lặng.
            self.log.warning(
                "quá 90s mà chỉ thấy %d/%d thẻ tệp trong ô nhập; vẫn gửi prompt "
                "— kết quả có thể thiếu tệp", seen, len(paths))
        await self.page.wait_for_timeout(600)     # small settle before typing

    async def send_prompt(self, text: str, attachments: list[str] | None = None) -> None:
        # Attach first: the uploads must be parsed before the prompt is sent so
        # the files ride along with this message.
        if attachments:
            await self._attach_files(attachments)
        box = await self.wait_resolve("prompt_input", timeout=15.0)
        await self.fill_editor(box, text)
        await self.page.wait_for_timeout(300)
        send = await self.try_resolve("send_button")
        if send:
            try:
                await send.click(timeout=5000)
            except Exception:
                try:
                    await send.evaluate("el => el.click()")
                except Exception:
                    await box.press("Enter")
        else:
            # The send button has no data-testid and only a localised
            # aria-label; Enter is the language-independent path and is the one
            # verified live.
            await box.press("Enter")
        await self.page.wait_for_timeout(500)
        self.log.info("prompt sent (%d chars%s)", len(text),
                      f", {len(attachments)} tệp đính kèm" if attachments else "")

    # -- completion --------------------------------------------------------

    async def _wait_until_done(self, timeout: float = 900.0, stable: float = 1.5) -> None:
        """Wait until the last assistant turn stops streaming and settles."""
        loop = asyncio.get_event_loop()
        start = loop.time()
        saw_streaming = False
        last_key: tuple[int, int] = (-1, -1)
        stable_since = start
        while loop.time() - start < timeout:
            signals = await self.page.evaluate(SIGNALS_JS)
            if signals.get("streaming"):
                saw_streaming = True
            key = (int(signals.get("len") or 0), int(signals.get("files") or 0))
            if key != last_key:
                last_key = key
                stable_since = loop.time()
            stable_for = loop.time() - stable_since
            produced = key[0] > 0 or key[1] > 0
            settled = (signals.get("hasTurn") and not signals.get("streaming")
                       and produced)
            # A prompt answered from cache can finish before the first poll, so
            # never having seen `streaming` is not proof that nothing was sent —
            # it only means we must wait longer before trusting the silence.
            if settled and (stable_for > stable if saw_streaming
                            else stable_for > 3.0 and loop.time() - start > 6):
                return
            await self.page.wait_for_timeout(400)
        raise TimeoutError(f"Claude chưa hoàn tất sau {timeout:g} giây")

    async def wait_complete(self, timeout: float = 900.0, stable: float = 1.5) -> str:
        await self._wait_until_done(timeout=timeout, stable=stable)
        return await self.get_response()

    async def wait_complete_outputs(self, timeout: float = 900.0,
                                    stable: float = 1.5) -> list[str]:
        """Return every generated file of the last answer, in creation order.

        With no artifact at all this deliberately returns the one plain-text
        answer; the executor then checks it against the node's configured branch
        count, so a node wired for three files cannot silently accept one.
        """
        await self._wait_until_done(timeout=timeout, stable=stable)
        return await self.get_responses()

    # -- reading the answer ------------------------------------------------

    @staticmethod
    def _decode_text_file(data: bytes) -> str:
        """Decode a downloaded artifact, including UTF BOMs."""
        for encoding in ("utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"):
            try:
                text = data.decode(encoding).strip()
            except (UnicodeDecodeError, UnicodeError):
                continue
            if text and text.count("\x00") <= max(1, len(text) // 100):
                return text
        return data.decode("utf-8", errors="replace").strip()

    async def _download_block(self, block) -> tuple[str, str]:
        """Click one artifact card's download button and read the file.

        Returns ``(text, filename)``; ``("", "")`` when the download failed.
        The card holds exactly two buttons — the overlay that opens the file
        (its class contains ``inset-0``) and the download button — so the last
        non-overlay button is the download control in every UI language.
        """
        buttons = block.locator("button")
        target = None
        for index in range(await buttons.count()):
            candidate = buttons.nth(index)
            cls = await candidate.get_attribute("class") or ""
            if "inset-0" in cls:
                continue
            target = candidate
        if target is None:
            return "", ""
        for reveal in (block.scroll_into_view_if_needed, block.hover):
            try:
                await reveal(timeout=3000)
            except Exception:  # noqa: BLE001
                pass
        try:
            async with self.page.expect_download(timeout=20000) as download_info:
                try:
                    await target.click(timeout=3000)
                except Exception:
                    try:
                        await target.evaluate("el => el.click()")
                    except Exception:
                        await target.click(timeout=3000, force=True)
            download = await download_info.value
            path = await download.path()
            if not path:
                return "", download.suggested_filename or ""
            data = pathlib.Path(path).read_bytes()
            name = download.suggested_filename or ""
            try:
                await download.delete()
            except Exception:  # noqa: BLE001
                pass
            return self._decode_text_file(data), name
        except Exception as exc:  # noqa: BLE001
            self.log.debug("artifact download failed: %s", exc)
            return "", ""

    async def _artifact_texts(self) -> list[str]:
        """Download every generated file of the last answer, in DOM order.

        DOM order is creation order, which is the order the answer displays the
        files in — that is what maps them onto the node's output ports. A file
        whose download comes back empty is retried once on its own: one flaky
        download must not zero out the whole answer, because the executor would
        then reject the port-count mismatch and re-run the entire prompt.
        """
        loop = asyncio.get_event_loop()
        rows = self.page.locator('[data-testid="transcript-row"]')
        count = await rows.count()
        if not count:
            return []
        root = rows.nth(count - 1)
        blocks = root.locator(ARTIFACT_BLOCK_SELECTOR)
        results: list[str] = []
        for index in range(await blocks.count()):
            block = blocks.nth(index)
            started = loop.time()
            text, name = "", ""
            for _ in range(2):  # one retry per file (see docstring)
                text, name = await self._download_block(block)
                if text:
                    break
            if not text:
                self.log.warning("artifact #%d tải về rỗng sau 2 lần thử", index + 1)
                continue
            if name and not TEXT_FILE_RE.search(name):
                # The Claude node is text-only (no image generation), so a
                # non-text artifact is a prompt problem, not a driver problem —
                # keep it in order and let the caller see it.
                self.log.warning("artifact #%d (%s) không phải tệp văn bản",
                                 index + 1, name)
            results.append(text)
            self.log.info("downloaded Claude artifact #%d (%s, %d chars) in %.1fs",
                          len(results), name or "?", len(text), loop.time() - started)
        return results

    async def get_responses(self) -> list[str]:
        artifacts = await self._artifact_texts()
        if artifacts:
            return artifacts
        text = (await self.last_text("assistant_message")).strip()
        return [text] if text else []

    async def get_response(self) -> str:
        responses = await self.get_responses()
        return responses[0] if responses else ""

    # -- one-shot helpers --------------------------------------------------

    async def run_prompt(self, text: str, timeout: float = 900.0,
                         attachments: list[str] | None = None) -> str:
        await self.send_prompt(text, attachments=attachments)
        return await self.wait_complete(timeout=timeout)

    async def run_prompt_outputs(self, text: str, timeout: float = 900.0,
                                 attachments: list[str] | None = None) -> list[str]:
        """Send once (with any attachments), then return every generated file in
        displayed order."""
        await self.send_prompt(text, attachments=attachments)
        return await self.wait_complete_outputs(timeout=timeout)
