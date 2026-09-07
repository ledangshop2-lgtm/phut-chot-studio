"""Khảo sát DOM của claude.ai (spec §15: verify trước khi code/sửa selector).

Script này KHÔNG gửi prompt và KHÔNG bấm nút nào — nó chỉ đọc DOM của tab
claude.ai đang mở rồi in ra mọi ứng viên selector mà driver dựa vào: ô nhập,
nút gửi, input tệp, thẻ đính kèm, lượt trả lời cuối, cờ ``data-is-streaming``
và từng thẻ artifact (file Claude tạo ra) kèm các nút bên trong nó.

Dùng khi Claude đổi giao diện và node Claude bắt đầu báo "không thấy element":

    python -m app.automation.survey_claude --profile "<tên profile GPM>"
    python -m app.automation.survey_claude --cdp http://127.0.0.1:9222

Kết quả in ra màn hình và ghi vào ``output/survey/claude_<timestamp>.json``.
Đối chiếu với ``data/elements/claude.json`` rồi sửa selector ở đó, đừng đoán.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import time

from app.automation.browser import BrowserHub, cdp_url_from_profile, main_page

# Dump thô, không giả định selector nào ngoài data-testid do Claude tự đặt.
SURVEY_JS = r"""() => {
  const all = sel => Array.from(document.querySelectorAll(sel));
  const brief = el => {
    const r = el.getBoundingClientRect();
    return {
      tag: el.tagName.toLowerCase(),
      id: el.id || '',
      testid: el.getAttribute('data-testid') || '',
      aria: el.getAttribute('aria-label') || '',
      role: el.getAttribute('role') || '',
      cls: (el.getAttribute('class') || '').slice(0, 140),
      text: (el.innerText || '').trim().slice(0, 60),
      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      shown: Math.round(r.width) + 'x' + Math.round(r.height),
    };
  };

  const rows = all('[data-testid="transcript-row"]');
  let turn = null;
  for (let i = rows.length - 1; i >= 0; i--) {
    if (rows[i].querySelector('[data-is-streaming]')) { turn = rows[i]; break; }
  }
  const marker = turn ? turn.querySelector('[data-is-streaming]') : null;
  const body = turn ? turn.querySelector('.font-claude-response') : null;
  const blocks = turn ? Array.from(
    turn.querySelectorAll('div[class*="group/artifact-block"]')) : [];

  const composer = document.querySelector('[data-testid="chat-input"]');
  const fieldset = composer ? composer.closest('fieldset') : null;

  return {
    url: location.href,
    lang: document.documentElement.lang || '',
    loggedIn: !!composer,
    loginWall: /\/(login|magic-link)/.test(location.pathname),
    testids: Array.from(new Set(all('[data-testid]')
      .map(e => e.getAttribute('data-testid')))),

    // --- composer ---------------------------------------------------------
    promptInput: composer ? brief(composer) : null,
    fileInputs: all('input[type="file"]').map(e => ({
      id: e.id || '', testid: e.getAttribute('data-testid') || '',
      multiple: e.multiple, accept: e.getAttribute('accept') || '',
    })),
    thumbnails: all('[data-testid="file-thumbnail"]').map(brief),
    // Nút gửi KHÔNG có data-testid, aria-label lại đổi theo ngôn ngữ tài khoản
    // -> liệt kê hết nút trong khung soạn để đối chiếu bằng mắt.
    composerButtons: fieldset
      ? Array.from(fieldset.querySelectorAll('button,[role="button"]')).map(brief)
      : [],

    // --- lượt trả lời cuối -------------------------------------------------
    transcriptRows: rows.length,
    hasAssistantTurn: !!turn,
    streaming: marker ? marker.getAttribute('data-is-streaming') : null,
    responseLength: body ? (body.innerText || '').length : 0,
    responseHead: body ? (body.innerText || '').slice(0, 200) : '',
    // .font-claude-response cũng xuất hiện trong panel artifact bên phải, nên
    // đếm cả hai chỗ để thấy ngay khi selector bị "lẫn" sang panel.
    responseNodesInPage: all('.font-claude-response').length,
    responseNodesInTranscript:
      all('[data-testid="transcript-list"] .font-claude-response').length,

    // --- artifact (file Claude tạo ra) -------------------------------------
    artifactCount: blocks.length,
    artifacts: blocks.map(b => ({
      text: (b.innerText || '').replace(/\n/g, ' | ').slice(0, 100),
      cls: (b.getAttribute('class') || '').slice(0, 120),
      buttons: Array.from(b.querySelectorAll('button,[role="button"]')).map(el => ({
        ...brief(el),
        // Nút phủ toàn thẻ (mở file) có class chứa inset-0; nút còn lại là tải về.
        overlay: /inset-0/.test(el.getAttribute('class') || ''),
      })),
    })),
  };
}"""


async def _find_claude_page(browser):
    """Tab claude.ai đang mở; nếu không có thì trả về tab chính (không điều hướng)."""
    for ctx in browser.contexts:
        for page in ctx.pages:
            try:
                if "claude.ai" in (page.url or ""):
                    return page
            except Exception:  # noqa: BLE001
                continue
    _ctx, page = await main_page(browser)
    return page


async def survey(cdp_url: str, goto: str = "") -> dict:
    hub = BrowserHub()
    try:
        browser = await hub.connect(cdp_url)
        page = await _find_claude_page(browser)
        if goto:
            await page.goto(goto, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(5000)
        url = page.url or ""
        if "claude.ai" not in url:
            return {"error": f"Tab hiện tại không phải Claude: {url!r}. "
                             "Chạy lại kèm --url https://claude.ai/new để mở sẵn."}
        return await page.evaluate(SURVEY_JS)
    finally:
        await hub.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--cdp", help="Endpoint CDP, ví dụ http://127.0.0.1:9222")
    group.add_argument("--profile", help="Tên/ID profile GPM sẽ mở để khảo sát")
    parser.add_argument("--url", default="",
                        help="Mở URL này trước khi khảo sát (vd một cuộc trò "
                             "chuyện đã có artifact). Chỉ điều hướng, không bấm gì.")
    args = parser.parse_args()

    cdp_url = args.cdp or cdp_url_from_profile(args.profile)
    data = asyncio.run(survey(cdp_url, goto=args.url))

    out_dir = pathlib.Path("output") / "survey"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"claude_{time.strftime('%Y%m%d_%H%M%S')}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    # Console Windows mặc định là cp1252 nên tiếng Việt sẽ ném UnicodeEncodeError.
    dump = json.dumps(data, ensure_ascii=False, indent=2)[:8000]
    try:
        print(dump)
    except UnicodeEncodeError:
        print(dump.encode("ascii", "backslashreplace").decode("ascii"))
    print(f"\n-> da luu: {path}")
    if not data.get("artifactCount"):
        print("\nLuot tra loi cuoi khong co artifact nao. Mo mot cuoc tro chuyen "
              "da co file do Claude tao roi chay lai kem --url <link chat do>.")


if __name__ == "__main__":
    main()
