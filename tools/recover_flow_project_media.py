"""Tải lại media còn nằm trong một project Flow sau khi app bị dừng.

Script chỉ đọc các thẻ video đang có trên project, ghép prompt với
``raw_prompts`` trong checkpoint rồi dùng đúng phiên đăng nhập của profile để
tải file về tên ``<số prompt>.mp4``. Nó không gửi prompt và không tốn quota.

Ví dụ::

    python -m tools.recover_flow_project_media \
      --cdp http://127.0.0.1:49538 \
      --project fe43cd66-7abc-4ccf-b3ec-085ce011ea0b \
      --checkpoint "E:/output/.checkpoint.json" \
      --output "E:/output"
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import re
from typing import Any

from app.automation.browser import BrowserHub
from app.automation.platforms import media_guard
from app.automation.platforms.flow_api import FlowApiDriver, _Job


_CARD_MEDIA_JS = """
() => [...document.querySelectorAll('video')].map(video => {
  let card = video;
  while (card && card !== document.body) {
    const text = card.innerText || '';
    if (text.includes('[Camera settings:') &&
        (text.includes('Tải xuống') || text.includes('Download'))) {
      const match = (video.currentSrc || video.src || '').match(/[?&]name=([^&]+)/);
      return {media: match ? decodeURIComponent(match[1]) : '', text};
    }
    card = card.parentElement;
  }
  return null;
}).filter(Boolean)
"""


def _raw_prompts(checkpoint_path: pathlib.Path) -> list[str]:
    payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    prompts = payload.get("raw_prompts") or []
    if not isinstance(prompts, list) or not all(isinstance(p, str) for p in prompts):
        raise RuntimeError("Checkpoint không có raw_prompts hợp lệ")
    return prompts


def _match_cards(cards: list[dict[str, Any]], prompts: list[str]) -> list[tuple[int, str, str]]:
    matched: list[tuple[int, str, str]] = []
    seen: set[int] = set()
    for card in cards:
        media_id = str(card.get("media") or "")
        text = str(card.get("text") or "")
        if not media_id:
            continue
        number = next((i for i, prompt in enumerate(prompts, 1)
                       if i not in seen and prompt in text), 0)
        if number:
            seen.add(number)
            matched.append((number, prompts[number - 1], media_id))
    return matched


async def recover(args: argparse.Namespace) -> int:
    checkpoint = pathlib.Path(args.checkpoint).resolve()
    output = pathlib.Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    prompts = _raw_prompts(checkpoint)

    hub = BrowserHub()
    try:
        browser = await hub.connect(args.cdp)
        pages = [page for context in browser.contexts for page in context.pages]
        page = next((page for page in pages if args.project in str(page.url or "")), None)
        if page is None:
            raise RuntimeError(
                f"Profile không mở project {args.project}; hãy mở project đó trên Flow")

        cards = await page.evaluate(_CARD_MEDIA_JS)
        matched = _match_cards(cards or [], prompts)
        if not matched:
            raise RuntimeError("Không ghép được video nào trong project với checkpoint")

        driver = FlowApiDriver(page, log=print)
        driver._min_media_bytes = media_guard.min_media_bytes(args.min_media_kb)
        saved = 0
        for number, prompt, media_id in sorted(matched):
            existing = next((path for path in output.glob(f"{number}.*")
                             if media_guard.is_usable_media(
                                 path, driver._min_media_bytes)), None)
            if existing is not None:
                print(f"#{number} đã có {existing.name}, bỏ qua")
                saved += 1
                continue
            job = _Job(number, prompt, {"name": media_id}, 1)
            path = await driver._download(
                job, job.entry, output, "RECOVER", video=True)
            if path:
                saved += 1
        print(f"Đã nhận diện {len(matched)} video; có {saved} file hợp lệ trong {output}")
        return 0 if saved == len(matched) else 2
    finally:
        await hub.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cdp", required=True, help="CDP URL của profile GPM đang mở")
    parser.add_argument("--project", required=True, help="Project ID trên Flow")
    parser.add_argument("--checkpoint", required=True, help="File .checkpoint.json của node")
    parser.add_argument("--output", required=True, help="Thư mục cần lưu media")
    parser.add_argument("--min-media-kb", type=int, default=100)
    args = parser.parse_args()
    try:
        return asyncio.run(recover(args))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        detail = re.sub(r"\s+", " ", str(exc)).strip()
        print(f"LỖI: {detail}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
