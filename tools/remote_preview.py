"""Server thử nghiệm để kiểm tra đường điều khiển từ xa TRƯỚC khi có server thật.

Nó không đụng gì tới app: không mở DB, không gọi GPM, không import ``app.*``.
Việc duy nhất của nó là nằm ở cổng 8765 và trả về một trang đủ để trả lời ba
câu hỏi, theo đúng thứ tự khó dần:

    1. Trình duyệt trên chính máy này vào được không?     http://127.0.0.1:8765
    2. iPhone trong cùng Wi-Fi vào được không?            http://<IP LAN>:8765
    3. iPhone dùng 4G, qua Tailscale, vào được không?     https://<máy>.<tailnet>.ts.net

Ba câu đó xanh hết là toàn bộ hạ tầng đã xong — Tailscale, chứng chỉ, firewall,
PWA trên màn hình chính. Lúc server thật chạy, không có bước nào ở trên phải
làm lại: chỉ là thứ nằm ở cổng 8765 đổi từ file này sang ``app.server``.

Chỉ dùng thư viện chuẩn, nên chạy được ngay cả khi chưa cài FastAPI.

Chạy::

    python -m tools.remote_preview
    python -m tools.remote_preview --port 8765 --host 0.0.0.0
"""
from __future__ import annotations

import argparse
import datetime
import json
import platform
import socket
import struct
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Cùng bảng màu với bản kế hoạch: nền xanh mực, chữ xanh nhạt.
BG = "#0C1526"
INK = "#DEE7F7"
ACCENT = "#84A9FF"
MUTED = "#8296B6"


def _lan_ip() -> str:
    """IP của máy trong mạng nội bộ (không gửi gói nào ra ngoài)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        return sock.getsockname()[0]
    except Exception:  # noqa: BLE001
        return "127.0.0.1"
    finally:
        sock.close()


def _tailscale_ip() -> str:
    """Địa chỉ 100.x của máy nếu Tailscale đang chạy, còn không thì rỗng."""
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = info[4][0]
            if addr.startswith("100."):
                return addr
    except Exception:  # noqa: BLE001
        pass
    return ""


def _png_icon(size: int = 180) -> bytes:
    """Icon home screen: hình vuông nền xanh mực, một khung sáng ở giữa.

    Tự vẽ bằng zlib + struct thay vì kéo thêm Pillow vào — file này cố ý không
    có phụ thuộc nào, để chạy được trước khi cài bất cứ thứ gì.
    """
    bg = (0x0C, 0x15, 0x26)
    fg = (0x84, 0xA9, 0xFF)
    pad, thick = size // 4, max(2, size // 30)
    rows = []
    for y in range(size):
        row = bytearray(b"\x00")
        for x in range(size):
            inside = pad <= x < size - pad and pad <= y < size - pad
            border = inside and (
                x < pad + thick or x >= size - pad - thick
                or y < pad + thick or y >= size - pad - thick)
            row += bytes(fg if border else bg)
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


MANIFEST = json.dumps({
    "name": "PHÚT CHÓT",
    "short_name": "PHÚT CHÓT",
    "start_url": "/",
    "display": "standalone",
    "background_color": BG,
    "theme_color": BG,
    "icons": [{"src": "/icon.png", "sizes": "180x180", "type": "image/png"}],
}, ensure_ascii=False).encode("utf-8")


PAGE = """<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="{bg}">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>PHÚT CHÓT — thử đường</title>
<link rel="manifest" href="/manifest.json">
<link rel="apple-touch-icon" href="/icon.png">
<style>
  *{{box-sizing:border-box}}
  body{{
    margin:0;background:{bg};color:{ink};
    font:16px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;
    padding:calc(env(safe-area-inset-top) + 2rem) 1.25rem
            calc(env(safe-area-inset-bottom) + 2rem);
    display:flex;justify-content:center;
  }}
  main{{width:100%;max-width:26rem;display:flex;flex-direction:column;gap:1.5rem}}
  .ok{{
    font:500 .72rem/1 ui-monospace,SFMono-Regular,Consolas,monospace;
    letter-spacing:.14em;text-transform:uppercase;color:{accent};
  }}
  h1{{font-size:1.55rem;line-height:1.2;margin:.35rem 0 0;letter-spacing:-.02em}}
  p{{margin:0;color:{muted};font-size:.94rem}}
  dl{{
    margin:0;border:1px solid #233252;border-radius:6px;overflow:hidden;
    background:#121E33;
  }}
  div.row{{
    display:flex;justify-content:space-between;gap:1rem;align-items:baseline;
    padding:.7rem .9rem;border-top:1px solid #233252;
  }}
  div.row:first-child{{border-top:0}}
  dt{{
    font:400 .68rem/1.4 ui-monospace,SFMono-Regular,Consolas,monospace;
    letter-spacing:.1em;text-transform:uppercase;color:{muted};white-space:nowrap;
  }}
  dd{{
    margin:0;font:500 .85rem/1.4 ui-monospace,SFMono-Regular,Consolas,monospace;
    text-align:right;overflow-wrap:anywhere;
  }}
  .next{{
    border-left:2px solid {accent};padding-left:.9rem;
    font-size:.9rem;color:{muted};
  }}
  .next b{{color:{ink};display:block;margin-bottom:.2rem;font-weight:600}}
</style>
</head>
<body>
<main>
  <div>
    <div class="ok">Đường đi thông</div>
    <h1>Điện thoại đã nói chuyện được với máy</h1>
  </div>
  <p>Đây là server thử nghiệm, chưa phải PHÚT CHÓT. Nó chứng minh mọi thứ giữa
     iPhone và máy đã đúng: mạng, chứng chỉ, cổng, icon.</p>
  <dl>
    <div class="row"><dt>Máy</dt><dd>{host}</dd></div>
    <div class="row"><dt>Hệ điều hành</dt><dd>{osname}</dd></div>
    <div class="row"><dt>IP nội bộ</dt><dd>{lan}</dd></div>
    <div class="row"><dt>IP Tailscale</dt><dd>{ts}</dd></div>
    <div class="row"><dt>Bạn vào bằng</dt><dd>{via}</dd></div>
    <div class="row"><dt>Giờ máy</dt><dd>{now}</dd></div>
  </dl>
  <div class="next">
    <b>Bước tiếp theo</b>
    Nút Chia sẻ của Safari → “Thêm vào MH chính”. Mở lại từ icon: không còn
    thanh địa chỉ nghĩa là PWA đã cài đúng.
  </div>
</main>
</body>
</html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "PhutChotPreview/1.0"

    def _send(self, body: bytes, ctype: str, code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/icon.png":
            self._send(_png_icon(), "image/png")
            return
        if path == "/manifest.json":
            self._send(MANIFEST, "application/manifest+json; charset=utf-8")
            return
        if path == "/api/ping":
            payload = json.dumps({
                "ok": True,
                "host": socket.gethostname(),
                "lan_ip": _lan_ip(),
                "tailscale_ip": _tailscale_ip() or None,
                "time": datetime.datetime.now().isoformat(timespec="seconds"),
            }, ensure_ascii=False).encode("utf-8")
            self._send(payload, "application/json; charset=utf-8")
            return
        if path == "/favicon.ico":
            self._send(b"", "image/x-icon", 404)
            return

        page = PAGE.format(
            bg=BG, ink=INK, accent=ACCENT, muted=MUTED,
            host=socket.gethostname(),
            osname=f"{platform.system()} {platform.release()}",
            lan=_lan_ip(),
            ts=_tailscale_ip() or "chưa có",
            via=self.headers.get("Host", "?"),
            now=datetime.datetime.now().strftime("%H:%M:%S · %d/%m/%Y"),
        )
        self._send(page.encode("utf-8"), "text/html; charset=utf-8")

    def log_message(self, fmt: str, *args) -> None:
        # Một dòng gọn cho mỗi lượt, để nhìn thấy điện thoại có tới nơi không.
        print(f"  {self.address_string()} → {fmt % args}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="0.0.0.0",
                    help="địa chỉ bind (mặc định 0.0.0.0 = mọi card mạng)")
    ap.add_argument("--port", type=int, default=8765, help="cổng (mặc định 8765)")
    args = ap.parse_args()

    lan, ts = _lan_ip(), _tailscale_ip()
    print()
    print("  PHÚT CHÓT — server thử đường")
    print("  " + "-" * 46)
    print(f"  Trên máy này   http://127.0.0.1:{args.port}")
    print(f"  Trong Wi-Fi    http://{lan}:{args.port}")
    if ts:
        print(f"  Tailscale      http://{ts}:{args.port}")
        print(f"                 (rồi 'tailscale serve --bg {args.port}' để có HTTPS)")
    else:
        print("  Tailscale      chưa chạy — xem phần 2 của hướng dẫn")
    print("  " + "-" * 46)
    print("  Ctrl+C để dừng.")
    print()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n  Đã dừng.")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
