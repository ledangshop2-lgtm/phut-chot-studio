"""Khảo sát DOM ảnh do ChatGPT tạo ra (spec §15: verify trước khi code).

Script này KHÔNG gửi prompt và KHÔNG bấm nút nào — nó chỉ đọc DOM của lượt trả
lời cuối cùng trên tab ChatGPT đang mở và in ra mọi ứng viên selector: thẻ
``img``, container bao quanh, mọi ``data-testid``, mọi button + aria-label, và
trạng thái tải của từng ảnh.

Cách dùng (mở sẵn một cuộc trò chuyện ChatGPT đã có ảnh do model tạo):

    python -m app.automation.survey_gpt_image --profile "<tên profile GPM>"
    python -m app.automation.survey_gpt_image --cdp http://127.0.0.1:9222

Kết quả in ra màn hình và ghi vào ``output/survey/gpt_image_<timestamp>.json``.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import time

from app.automation.browser import BrowserHub, cdp_url_from_profile, main_page

# Dump thô, không giả định selector nào: lấy lượt assistant cuối rồi liệt kê
# TẤT CẢ ảnh/button/testid bên trong để người đọc tự đối chiếu.
SURVEY_JS = r"""() => {
  // Ảnh do ChatGPT tạo có thể nằm NGOÀI [data-message-author-role="assistant"]
  // (trong lượt có ảnh, chỉ lượt user mang attribute này), nên gốc phải là
  // section[data-testid^="conversation-turn-"] và role được suy ra khi thiếu.
  const GEN = 'img[src*="/backend-api/estuary/content"], '
            + 'img[src*="oaiusercontent.com"], img[alt^="Generated image" i]';
  const sections = Array.from(
    document.querySelectorAll('section[data-testid^="conversation-turn-"]'));
  const roleOf = t => {
    const rb = t.querySelector('[data-message-author-role]');
    if (rb) return rb.getAttribute('data-message-author-role') || '';
    return t.querySelector(GEN) ? 'assistant(suy ra)' : '';
  };
  let root = null;
  for (let i = sections.length - 1; i >= 0; i--) {
    if (roleOf(sections[i]).startsWith('assistant')) { root = sections[i]; break; }
  }
  const turns = document.querySelectorAll('[data-message-author-role="assistant"]');
  if (!root) {
    const last = turns[turns.length - 1] || null;
    root = last ? (last.closest('article') || last.closest('section') || last) : null;
  }
  if (!root) return {error: 'không thấy lượt trả lời nào của assistant',
                     conversationTurns: sections.length};

  const path = el => {
    const parts = [];
    for (let n = el; n && n.nodeType === 1 && parts.length < 6; n = n.parentElement) {
      let s = n.tagName.toLowerCase();
      if (n.id) s += '#' + n.id;
      const cls = (n.getAttribute('class') || '').trim().split(/\s+/).slice(0, 4);
      if (cls[0]) s += '.' + cls.join('.');
      const tid = n.getAttribute('data-testid');
      if (tid) s += `[data-testid="${tid}"]`;
      parts.unshift(s);
    }
    return parts.join(' > ');
  };

  const images = Array.from(root.querySelectorAll('img')).map(img => {
    const r = img.getBoundingClientRect();
    let host = '';
    try { host = new URL(img.currentSrc || img.src, location.href).host; } catch (e) {}
    return {
      src: (img.currentSrc || img.src || '').slice(0, 160),
      host,
      alt: img.getAttribute('alt') || '',
      class: img.getAttribute('class') || '',
      testid: img.getAttribute('data-testid') || '',
      complete: img.complete,
      naturalWidth: img.naturalWidth,
      naturalHeight: img.naturalHeight,
      shown: Math.round(r.width) + 'x' + Math.round(r.height),
      isGenerated: img.matches(GEN),
      inRoleBlock: !!img.closest('[data-message-author-role]'),
      parentPath: path(img.parentElement || img),
    };
  });

  const buttons = Array.from(root.querySelectorAll('button,a[href],[role="button"]'))
    .map(el => ({
      tag: el.tagName.toLowerCase(),
      aria: el.getAttribute('aria-label') || '',
      testid: el.getAttribute('data-testid') || '',
      text: (el.innerText || '').trim().slice(0, 60),
      href: (el.getAttribute('href') || '').slice(0, 120),
      class: (el.getAttribute('class') || '').slice(0, 120),
      visible: !!(el.getBoundingClientRect().width > 1),
    }))
    .filter(b => b.aria || b.testid || b.text || b.href);

  const testids = Array.from(new Set(
    Array.from(root.querySelectorAll('[data-testid]'))
      .map(el => el.getAttribute('data-testid'))));

  // Ứng viên container: mọi phần tử là tổ tiên gần nhất của một img, để biết
  // ChatGPT bọc ảnh sinh ra trong class/testid nào.
  const containers = Array.from(new Set(images.map(i => i.parentPath)));

  return {
    url: location.href,
    lang: document.documentElement.lang || '',
    conversationTurns: sections.length,
    turnTestid: root.getAttribute && root.getAttribute('data-testid'),
    roleAttrPresent: !!root.querySelector('[data-message-author-role]'),
    assistantRoleBlocks: turns.length,
    turnTextLength: (root.innerText || '').length,
    artifactRows: root.querySelectorAll('div[class*="artifact-row"]').length,
    imageCount: images.length,
    generatedImageCount: root.querySelectorAll(GEN).length,
    imageMarkers: ((root.innerText || '').match(/\[image-\d+\]/g) || []).length,
    streaming: !!document.querySelector('[data-testid="stop-button"]'),
    images, containers, buttons, testids,
  };
}"""

# Bản rút gọn để dán thẳng vào DevTools Console (F12) trên tab ChatGPT.
# Hãy DI CHUỘT LÊN ẢNH trước khi chạy: nút tải ảnh chỉ hiện khi hover.
QUICK_CHECK_JS = r"""(() => {
  const GEN = 'img[src*="/backend-api/estuary/content"], '
            + 'img[src*="oaiusercontent.com"], img[alt^="Generated image" i]';
  const secs = Array.from(
    document.querySelectorAll('section[data-testid^="conversation-turn-"]'));
  const root = [...secs].reverse().find(t => {
    const rb = t.querySelector('[data-message-author-role]');
    return rb ? rb.getAttribute('data-message-author-role') === 'assistant'
              : !!t.querySelector(GEN);
  });
  if (!root) return {count: 0, turns: secs.length};
  const imgs = Array.from(root.querySelectorAll(GEN));
  return {
    count: imgs.length,
    srcs: imgs.map(i => (i.currentSrc || i.src || '').slice(0, 140)),
    alts: imgs.map(i => i.getAttribute('alt') || ''),
    downloadable: imgs.map(i => i.complete && i.naturalWidth > 0),
    buttons: Array.from(root.querySelectorAll('button,a[download]'))
      .map(b => b.getAttribute('aria-label') || b.getAttribute('title') || '')
      .filter(Boolean),
  };
})()"""


async def _find_chatgpt_page(browser):
    """Tab ChatGPT đang mở; nếu không có thì trả về tab chính (không điều hướng)."""
    for ctx in browser.contexts:
        for page in ctx.pages:
            try:
                if "chatgpt.com" in (page.url or "") or "chat.openai.com" in (page.url or ""):
                    return page
            except Exception:  # noqa: BLE001
                continue
    _ctx, page = await main_page(browser)
    return page


# Danh sách hội thoại ở sidebar — để biết mở cuộc nào có ảnh.
SIDEBAR_JS = r"""() => {
  const links = Array.from(document.querySelectorAll('a[href^="/c/"]'));
  return {
    loggedIn: !!document.querySelector('#prompt-textarea, [data-testid="send-button"]'),
    loginWall: /\/auth\/(login|signup)/.test(location.pathname),
    conversations: links.slice(0, 40).map(a => ({
      title: (a.innerText || '').trim().slice(0, 80),
      url: a.href,
    })),
  };
}"""


async def survey(cdp_url: str, goto: str = "") -> dict:
    hub = BrowserHub()
    try:
        browser = await hub.connect(cdp_url)
        page = await _find_chatgpt_page(browser)
        if goto:
            await page.goto(goto, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(5000)
        url = page.url or ""
        if "chatgpt.com" not in url and "chat.openai.com" not in url:
            return {"error": f"Tab hiện tại không phải ChatGPT: {url!r}. "
                             "Chạy lại kèm --url https://chatgpt.com/ để mở sẵn."}
        data = await page.evaluate(SURVEY_JS)
        # Không thấy ảnh: kèm theo trạng thái đăng nhập + danh sách hội thoại
        # để chọn đúng cuộc trò chuyện có ảnh mà khảo sát lại.
        if not data.get("generatedImageCount"):
            data["page"] = await page.evaluate(SIDEBAR_JS)
            data["currentUrl"] = url
        return data
    finally:
        await hub.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--cdp", help="Endpoint CDP, ví dụ http://127.0.0.1:9222")
    group.add_argument("--profile", help="Tên/ID profile GPM sẽ mở để khảo sát")
    parser.add_argument("--url", default="",
                        help="Mở URL này trước khi khảo sát (vd một cuộc trò "
                             "chuyện có ảnh). Chỉ điều hướng, không bấm gì.")
    args = parser.parse_args()

    cdp_url = args.cdp or cdp_url_from_profile(args.profile)
    data = asyncio.run(survey(cdp_url, goto=args.url))

    out_dir = pathlib.Path("output") / "survey"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"gpt_image_{time.strftime('%Y%m%d_%H%M%S')}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    # Console Windows mặc định là cp1252 nên tiếng Việt sẽ ném UnicodeEncodeError.
    dump = json.dumps(data, ensure_ascii=False, indent=2)[:8000]
    try:
        print(dump)
    except UnicodeEncodeError:
        print(dump.encode("ascii", "backslashreplace").decode("ascii"))
    print(f"\n-> da luu: {path}")
    if not data.get("generatedImageCount"):
        print("\nKhong thay anh sinh ra. Mo DevTools (F12) tren tab ChatGPT, "
              "hover len anh roi dan doan nay vao Console:\n")
        print(QUICK_CHECK_JS)


if __name__ == "__main__":
    main()
