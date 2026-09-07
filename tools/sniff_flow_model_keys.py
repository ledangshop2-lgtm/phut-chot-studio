"""Lấy ``videoModelKey`` / ``imageModelName`` THẬT của từng model trong Flow.

Chế độ API của node Flow (``app/automation/platforms/flow_api.py``) phải gửi
đúng khoá model mà trang Flow dùng. Chỉ khoá của "Veo 3.1 - Lite" là đã biết
chắc; các khoá khác không được đoán — gửi sai thì Google trả 400 và prompt cháy
vô ích.

Script này không đoán: nó ngồi nghe đúng cái request mà trang Flow tự phát ra.

CÁCH RẺ HƠN, THỬ TRƯỚC
----------------------
Từ 22/08/2026 ta biết trang Flow tự tải sẵn cả danh mục model về khi mở một dự
án: ``GET labs.google/fx/api/trpc/flow.projectInitialData`` -> ``modelConfig``,
gồm ``videoModelFamilies``/``imageModelFamilies``; mỗi họ có ``displayName``
đúng bằng nhãn trong node và danh sách ``usages[].key``. Đọc nó KHÔNG tốn một
lần generate nào, và đó là bảng của server chứ không phải chuỗi mò trong bundle.
Bảng mặc định trong ``flow_api.py`` đã điền từ nguồn này.

Chỉ dùng script dưới đây khi cần xác minh khoá của một model bằng chính request
thật (mức tin cậy cao nhất), hoặc khi Google đổi cấu trúc ``projectInitialData``.
Lưu ý: mỗi lần bấm tạo trong Flow là tốn quota thật.

Cách dùng
---------
1. Mở profile Flow trong GPM (hoặc để script tự mở bằng ``--profile``).
2. Chạy::

       python -m tools.sniff_flow_model_keys --profile "Flow 001"
       python -m tools.sniff_flow_model_keys --cdp http://127.0.0.1:1234

3. Trong cửa sổ Chrome vừa mở: chọn model cần lấy khoá, gõ một prompt bất kỳ,
   bấm tạo. Script in ra khoá ngay khi request bay đi.
4. Lặp lại cho từng model. Bấm Ctrl+C để dừng.
5. Thêm ``--save "Veo 3.1 - Fast"`` để ghi thẳng khoá bắt được đầu tiên vào
   ``flow.model_keys`` của cấu hình, khỏi copy tay.

Script chỉ ĐỌC lưu lượng của chính trình duyệt bạn đang thao tác; nó không tự
gửi request nào tới Google.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys

from app.automation.browser import BrowserHub, cdp_url_from_start
from app.core.config import load_config, save_config
from app.gpm.client import GPMClient

GENERATE_URL_RE = re.compile(
    r"(batchAsyncGenerateVideo\w*|flowMedia:batchGenerateImages)", re.I)

# Console Windows mặc định là cp1252, không in nổi tiếng Việt có dấu — mọi dòng
# hướng dẫn ở dưới sẽ ném UnicodeEncodeError trước khi kịp giúp được ai.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _keys_in(payload: object) -> list[tuple[str, str]]:
    """Mọi cặp (tên trường, khoá model) nằm bất kỳ đâu trong payload."""
    found: list[tuple[str, str]] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("videoModelKey", "imageModelName", "upsamplerKey") \
                        and isinstance(value, str) and value:
                    found.append((key, value))
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    return found


async def sniff(cdp_url: str, *, save_as: str | None) -> int:
    hub = BrowserHub()
    browser = await hub.connect(cdp_url)
    seen: dict[str, str] = {}
    stop = asyncio.Event()

    def on_request(request) -> None:
        if not GENERATE_URL_RE.search(request.url or ""):
            return
        try:
            body = request.post_data
        except Exception:  # noqa: BLE001
            body = None
        if not body:
            return
        try:
            payload = json.loads(body)
        except ValueError:
            return
        for field, value in _keys_in(payload):
            if seen.get(field) == value:
                continue
            seen[field] = value
            print(f"\n>>> {field} = {value}")
            print(f"    (từ {request.url.split('/')[-1]})")
            if save_as:
                stop.set()

    for context in browser.contexts:
        context.on("request", on_request)
        for page in context.pages:
            page.on("request", on_request)
        context.on("page", lambda page: page.on("request", on_request))

    print("Đang nghe. Trong Chrome: chọn model cần lấy khoá -> gõ prompt -> bấm tạo.")
    print("Ctrl+C để dừng.\n")
    try:
        await stop.wait()
    except KeyboardInterrupt:
        pass

    if not seen:
        print("Không bắt được khoá nào. Bạn đã bấm tạo trong Flow chưa?")
        return 1

    if save_as:
        key = seen.get("videoModelKey") or seen.get("imageModelName") or ""
        cfg = load_config()
        if "videoModelKey" in seen:
            cfg.flow.model_keys[save_as] = key
        else:
            cfg.flow.image_model_keys[save_as] = key
        save_config(cfg)
        print(f"\nĐã ghi {save_as!r} -> {key} vào cấu hình.")
    return 0


def resolve_cdp(args: argparse.Namespace) -> str:
    if args.cdp:
        return args.cdp
    with GPMClient() as gpm:
        matches = [p for p in gpm.list_all_profiles()
                   if args.profile.lower() in str(p.name or "").lower()]
        if not matches:
            raise SystemExit(f"Không thấy profile khớp {args.profile!r}")
        if len(matches) > 1:
            names = ", ".join(str(p.name) for p in matches[:8])
            raise SystemExit(f"Tên {args.profile!r} khớp nhiều profile: {names}")
        print(f"Mở profile {matches[0].name}...")
        return cdp_url_from_start(gpm.start(matches[0].id))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--profile", help="Tên (hoặc một phần tên) profile GPM")
    group.add_argument("--cdp", help="CDP URL của Chrome đang mở sẵn")
    parser.add_argument(
        "--save", dest="save_as",
        help="Ghi khoá bắt được vào cấu hình cho đúng nhãn model này, "
             'ví dụ --save "Veo 3.1 - Fast"')
    args = parser.parse_args()
    return asyncio.run(sniff(resolve_cdp(args), save_as=args.save_as))


if __name__ == "__main__":
    sys.exit(main())
