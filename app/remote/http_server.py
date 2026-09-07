"""Small dependency-free HTTP/PWA server for the remote controller."""
from __future__ import annotations

import io
import json
import mimetypes
import pathlib
import struct
import threading
import traceback
import urllib.parse
import zlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import screen
from .controller import RemoteController, RemoteError, jsonable

STATIC_ROOT = pathlib.Path(__file__).with_name("static")


def _icon_png(size: int = 180) -> bytes:
    """Draw the PWA icon without adding another runtime dependency."""
    bg, card, accent, white = (8, 16, 31), (19, 35, 61), (109, 140, 255), (236, 243, 255)
    rows: list[bytes] = []
    for y in range(size):
        row = bytearray(b"\x00")
        for x in range(size):
            radius = size * 0.18
            in_card = size * .16 <= x < size * .84 and size * .18 <= y < size * .82
            # Rounded-card approximation plus a play mark and three progress bars.
            color = card if in_card else bg
            cx, cy = size * .38, size * .39
            if (x - cx) > 0 and abs(y - cy) < (x - cx) * .74 and x < size * .58:
                color = accent
            if size * .28 < x < size * .72:
                for yy, width in ((.60, .42), (.68, .32), (.76, .22)):
                    if abs(y - size * yy) < max(2, size * .018) and x < size * (.28 + width):
                        color = white if yy == .60 else accent
            # Soften the extreme card corners.
            if in_card:
                dx = max(size * .16 - x, 0, x - size * .84)
                dy = max(size * .18 - y, 0, y - size * .82)
                if dx * dx + dy * dy > radius * radius:
                    color = bg
            row.extend(color)
        rows.append(bytes(row))
    raw = b"".join(rows)
    signature = b"\x89PNG\r\n\x1a\n"

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return signature + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


class _Handler(BaseHTTPRequestHandler):
    server_version = "PhutChotRemote/1.0"
    # HTTP/1.1 để giữ kết nối dùng lại giữa các yêu cầu. Điều khiển chuột
    # gửi khoảng hai chục lô sự kiện mỗi giây; ở HTTP/1.0 thì mỗi lô là
    # một kết nối TCP mới, tức thêm trọn một vòng đi-về chỉ để bắt tay —
    # qua tailnet là cộng thêm 20-40 ms cho MỖI thao tác, đủ để cảm giác
    # "hơi trễ" thành "dính". Mọi phản hồi đều đi qua _headers()/_file()
    # và đều có Content-Length, nên giữ kết nối là an toàn; riêng luồng
    # hình MJPEG tự đặt Connection: close vì nó không có độ dài biết trước.
    protocol_version = "HTTP/1.1"
    # Đi kèm với giữ kết nối: kết nối nhàn rỗi quá lâu thì cắt. Không có
    # hạn này thì mỗi kết nối điện thoại từng mở sẽ giữ một luồng cho tới
    # hết đời tiến trình — mà máy chủ này chạy hàng tuần không tắt.
    timeout = 65
    controller: RemoteController

    def log_error(self, fmt: str, *args: Any) -> None:  # noqa: N802
        """Bỏ qua tiếng ồn của kết nối nhàn rỗi tự đóng."""
        try:
            text = fmt % args
        except Exception:  # noqa: BLE001
            text = fmt
        if "timed out" in text.lower():
            return
        self.log_message("%s", text)

    def log_request(self, code='-', size='-') -> None:
        if str(code).isdigit() and int(code) >= 400:
            self.controller.record({'type': 'http_error', 'status': int(code),
                                    'message': self.requestline})

    def log_message(self, fmt: str, *args: Any) -> None:
        self.controller.record({
            "type": "http", "client": self.client_address[0],
            "message": fmt % args,
        })

    def _headers(self, status: int, content_type: str, length: int) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'")
        self.send_header("Cache-Control", "no-store" if self.path.startswith("/api/") else "public, max-age=300")
        self.end_headers()

    def _bytes(self, data: bytes, content_type: str, status: int = 200) -> None:
        self._headers(status, content_type, len(data))
        self.wfile.write(data)

    def _json(self, payload: Any, status: int = 200) -> None:
        data = json.dumps(jsonable(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._bytes(data, "application/json; charset=utf-8", status)

    def _error(self, exc: Exception) -> None:
        if isinstance(exc, RemoteError):
            self._json({"ok": False, "error": str(exc)}, exc.status)
            return
        self.controller.record({"type": "server_error", "error": str(exc), "trace": traceback.format_exc()})
        self._json({"ok": False, "error": f"Lỗi máy chủ: {exc}"}, 500)

    def _body(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise RemoteError("Content-Length không hợp lệ.") from exc
        # Giữ kết nối (HTTP/1.1) thì phải ĐỌC HẾT thân yêu cầu trước khi trả
        # lời, kể cả lúc từ chối. Bỏ lại vài byte chưa đọc là yêu cầu kế
        # tiếp trên cùng kết nối sẽ bắt đầu từ giữa đống byte thừa đó.
        if length < 0:
            self.close_connection = True
            raise RemoteError("Content-Length không hợp lệ.")
        if length > 2_000_000:
            self.close_connection = True     # quá lớn: cắt luôn, khỏi đọc
            raise RemoteError("Dữ liệu gửi lên quá lớn.", 413)
        if not length:
            return {}
        if "application/json" not in self.headers.get("Content-Type", ""):
            self.rfile.read(length)
            raise RemoteError("API chỉ nhận application/json.", 415)
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RemoteError("JSON không hợp lệ.") from exc
        if not isinstance(value, dict):
            raise RemoteError("Nội dung JSON phải là một object.")
        return value

    def do_GET(self) -> None:  # noqa: N802
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            if path == "/api/health":
                self._json({"ok": True, "service": "PHÚT CHÓT", "version": 1})
            elif path == "/api/state":
                self._json(self.controller.state())
            elif path.startswith("/api/items/"):
                parts = [urllib.parse.unquote(part) for part in path.split("/") if part]
                if len(parts) == 5 and parts[:2] == ["api", "items"] and parts[3] == "nodes":
                    self._json(self.controller.node_detail(parts[2], parts[4]))
                elif len(parts) == 3 and parts[:2] == ["api", "items"]:
                    self._json(self.controller.item_detail(parts[2]))
                else:
                    raise RemoteError("API chi tiết không tồn tại.", 404)
            elif path == "/api/settings":
                self._json(self.controller.settings())
            elif path == "/api/nurture":
                self._json(self.controller.nurture_state())
            elif path == "/api/files":
                self._json(self.controller.browse(query.get('path', [''])[0]))
            elif path == "/api/voices":
                self._json(self.controller.voices())
            elif path == "/api/events":
                self._json({"ok": True, "events": self.controller.events(
                    int(query.get("after", [0])[0]), int(query.get("limit", [300])[0]))})
            elif path == "/api/templates":
                self._json({"ok": True, "templates": self.controller.templates()})
            elif path == "/api/logs":
                self._json({"ok": True, "text": self.controller.log_tail(int(query.get("lines", [250])[0]))})
            elif path == "/api/screenshot":
                self._screenshot()
            elif path == "/api/screen/info":
                self._json(self._screen_info())
            elif path == "/api/screen/stream":
                self._screen_stream(query)
            elif path == "/icon.png":
                self._bytes(_icon_png(), "image/png")
            elif path == "/manifest.json":
                manifest = {
                    "name": "PHÚT CHÓT", "short_name": "PHÚT CHÓT",
                    "description": "Điều khiển workflow PHÚT CHÓT",
                    "start_url": "/", "display": "standalone",
                    "background_color": "#08101f", "theme_color": "#08101f",
                    "icons": [{"src": "/icon.png", "sizes": "180x180", "type": "image/png"}],
                }
                data = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                self._bytes(data, "application/manifest+json; charset=utf-8")
            elif path.startswith("/api/"):
                raise RemoteError("API không tồn tại.", 404)
            else:
                self._static(path)
        except Exception as exc:  # noqa: BLE001
            self._error(exc)

    def do_POST(self) -> None:  # noqa: N802
        try:
            parsed = urllib.parse.urlparse(self.path)
            parts = [urllib.parse.unquote(p) for p in parsed.path.split("/") if p]
            body = self._body()
            if parts == ["api", "items"]:
                result = self.controller.create_item(body)
            elif len(parts) >= 3 and parts[:2] == ["api", "items"]:
                item_id = parts[2]
                action = parts[3] if len(parts) > 3 else "update"
                if action == "run":
                    result = self.controller.run_item(item_id, fresh=bool(body.get("fresh")))
                elif action == "mark-done":
                    result = self.controller.mark_done(item_id)
                elif action == "cancel":
                    result = self.controller.cancel_item(item_id)
                elif action == "duplicate":
                    result = self.controller.duplicate_item(item_id)
                elif action == "delete":
                    result = self.controller.delete_item(item_id)
                elif action == "update":
                    result = self.controller.update_item(item_id, body)
                else:
                    raise RemoteError("Hành động mục không hợp lệ.", 404)
            elif parts == ["api", "settings"]:
                result = self.controller.update_settings(body)
            elif parts == ["api", "nurture", "channels"]:
                result = self.controller.nurture_add(body)
            elif len(parts) == 5 and parts[:3] == ["api", "nurture", "channels"]:
                action = parts[4]
                if action == 'update':
                    result = self.controller.nurture_update(parts[3], body)
                elif action == 'delete':
                    result = self.controller.nurture_delete(parts[3])
                elif action == 'run-now':
                    result = self.controller.nurture_run_now(parts[3])
                else:
                    raise RemoteError('Hành động không tồn tại.', 404)
            elif parts == ["api", "rename", "preview"]:
                result = self.controller.rename_preview(body)
            elif parts == ["api", "rename", "apply"]:
                result = self.controller.rename_apply(body)
            elif parts == ["api", "items-order"]:
                result = self.controller.reorder_items(list(body.get("items") or []))
            elif parts == ["api", "run-all"]:
                result = self.controller.run_all(
                    list(body.get("items") or []) or None,
                    fresh=bool(body.get("fresh")),
                    skip_completed=bool(body.get("skip_completed", True)))
            elif parts == ["api", "stop-all"]:
                result = self.controller.stop_all()
            elif parts == ["api", "input"]:
                result = self._screen_input(body)
            elif parts == ["api", "screen", "unlock"]:
                screen.GATE.unlock()
                result = self._screen_info()
            elif parts == ["api", "screen", "lock"]:
                screen.GATE.lock()
                result = self._screen_info()
            elif parts == ["api", "profiles", "sync"]:
                result = self.controller.sync_profiles()
            elif len(parts) == 4 and parts[:2] == ["api", "profiles"] and parts[3] == "roles":
                result = self.controller.set_profile_roles(parts[2], list(body.get("roles") or []))
            elif len(parts) == 4 and parts[:2] == ["api", "queue"]:
                result = self.controller.queue_action(parts[2], parts[3], body)
            elif parts == ["api", "nurture"]:
                result = self.controller.set_nurture(bool(body.get("enabled")))
            else:
                raise RemoteError("API không tồn tại.", 404)
            self._json(result)
        except Exception as exc:  # noqa: BLE001
            self._error(exc)

    def _static(self, url_path: str) -> None:
        relative = "index.html" if url_path in ("", "/") else url_path.lstrip("/")
        target = (STATIC_ROOT / relative).resolve()
        if STATIC_ROOT.resolve() not in target.parents and target != STATIC_ROOT.resolve():
            raise RemoteError("Đường dẫn không hợp lệ.", 403)
        if not target.is_file():
            # Client-side navigation falls back to the app shell.
            if "." not in pathlib.PurePosixPath(relative).name:
                target = STATIC_ROOT / "index.html"
            else:
                raise RemoteError("Không tìm thấy tệp.", 404)
        kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if kind.startswith("text/") or kind in ("application/javascript", "application/json"):
            kind += "; charset=utf-8"
        self._bytes(target.read_bytes(), kind)

    def _screenshot(self) -> None:
        try:
            from PIL import ImageGrab
            image = ImageGrab.grab(all_screens=True)
            image.thumbnail((1440, 900))
            out = io.BytesIO()
            image.save(out, "JPEG", quality=76, optimize=True)
            self._bytes(out.getvalue(), "image/jpeg")
        except Exception as exc:  # noqa: BLE001
            raise RemoteError(f"Không chụp được màn hình: {exc}", 503) from exc

    # -- màn hình trực tiếp + điều khiển chuột/bàn phím --------------------
    # Ba đường: /api/screen/info (máy có gì), /api/screen/stream (luồng
    # hình), /api/input (một lô sự kiện). Xem app/remote/screen.py để biết
    # vì sao chụp bằng StretchBlt và vì sao có cái khoá an toàn.
    _STREAM_LIMIT = 2          # số luồng hình được xem cùng lúc
    _streams = 0
    _streams_lock = threading.Lock()

    def _screen_info(self) -> dict[str, Any]:
        if not screen.available():
            return {"ok": True, "available": False,
                    "reason": "Chỉ chạy được trên Windows có Pillow."}
        return {
            "ok": True, "available": True,
            "monitors": screen.monitors(),
            "unlocked": screen.GATE.open(),
            "unlock_seconds": screen.GATE.remaining(),
            "viewers": self._streams,
            "stats": screen.STATS.snapshot(),
        }

    def _screen_stream(self, query: dict[str, list[str]]) -> None:
        if not screen.available():
            raise RemoteError("Máy chủ không chụp được màn hình.", 503)

        def number(name: str, fallback: int, low: int, high: int) -> int:
            try:
                return max(low, min(high, int(query.get(name, [fallback])[0])))
            except (TypeError, ValueError):
                return fallback

        width = number("w", 1146, 320, 1920)
        quality = number("q", 62, 25, 92)
        fps = number("fps", 10, 1, 30)
        monitor = number("mon", 1, 0, 8)
        with type(self)._streams_lock:
            if type(self)._streams >= self._STREAM_LIMIT:
                raise RemoteError("Đang có quá nhiều màn hình mở cùng lúc.", 429)
            type(self)._streams += 1
            screen.STATS.viewers = type(self)._streams
            if type(self)._streams == 1:
                screen.STATS.reset()
        # Không đi qua _headers(): luồng này không có Content-Length, phải
        # tự viết đầu phản hồi và tự đóng kết nối lúc kết thúc.
        self.close_connection = True
        # Điện thoại mất sóng giữa chừng thì lệnh ghi sẽ treo cho tới khi
        # TCP tự bỏ cuộc — có thể vài phút, và trong lúc đó luồng này vẫn
        # chiếm một suất xem. Hết 20 giây không ghi nổi thì coi như máy
        # bên kia đi rồi.
        try:
            self.connection.settimeout(20)
        except OSError:
            pass
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=pcframe")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            for data, _cost in screen.frames(width, quality, fps, monitor):
                if data is None:
                    continue          # màn hình không đổi: giữ nguyên ảnh cũ
                self.wfile.write(b"--pcframe\r\nContent-Type: image/jpeg\r\n"
                                 b"Content-Length: " + str(len(data)).encode() + b"\r\n\r\n")
                self.wfile.write(data)
                self.wfile.write(b"\r\n")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass                      # điện thoại đóng trang: chuyện thường
        finally:
            with type(self)._streams_lock:
                type(self)._streams = max(0, type(self)._streams - 1)
                screen.STATS.viewers = type(self)._streams

    def _screen_input(self, body: dict[str, Any]) -> dict[str, Any]:
        if not screen.available():
            raise RemoteError("Máy chủ không bơm được chuột/bàn phím.", 503)
        if not screen.GATE.open():
            raise RemoteError("Điều khiển đang khoá — bấm Mở khoá trước.", 423)
        events = body.get("events")
        if not isinstance(events, list):
            raise RemoteError("Thiếu danh sách sự kiện.")
        try:
            monitor = int(body.get("mon", 1))
        except (TypeError, ValueError):
            monitor = 1
        screen.GATE.touch()
        result = screen.apply(events, monitor)
        result["stats"] = screen.STATS.snapshot()
        result["unlock_seconds"] = screen.GATE.remaining()
        return result


class RemoteHttpServer:
    def __init__(self, controller: RemoteController, host: str = "127.0.0.1", port: int = 8765) -> None:
        handler = type("PhutChotHandler", (_Handler,), {"controller": controller})
        self.httpd = ThreadingHTTPServer((host, int(port)), handler)
        self.httpd.daemon_threads = True
        self.host, self.port = self.httpd.server_address[:2]

    def serve_forever(self) -> None:
        self.httpd.serve_forever(poll_interval=.5)

    def shutdown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
