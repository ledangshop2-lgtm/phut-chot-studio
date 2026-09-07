"""Màn hình từ xa: chụp nhanh + bơm chuột/bàn phím. Chỉ chạy trên Windows.

Hai việc, hai bài toán khác hẳn nhau:

CHỤP — bài toán băng thông và thời gian.
    Cách cũ (``PIL.ImageGrab`` rồi ``thumbnail``) kéo nguyên 3440x1440 pixel
    về Python xong mới thu nhỏ. Ở đây ``StretchBlt`` bảo GDI thu nhỏ NGAY
    trong lúc chép, nên chỉ có ~1 MB pixel đi qua ranh giới Python thay vì
    20 MB. Đo trên chính máy dựng tính năng này (Windows 11, màn chính
    3440x1440, màn phụ 1920x1080), chụp 1146 px rồi nén JPEG q62:

        cách cũ, cả desktop            83 ms/khung   → trần ~12 hình/giây
        StretchBlt, màn chính          49 ms/khung   → trần ~20 hình/giây
        StretchBlt, màn phụ 1080p      30 ms/khung   → trần ~33 hình/giây
        StretchBlt, cả hai màn         68 ms/khung   → trần ~15 hình/giây

    Nghĩa là màn càng rộng chụp càng chậm, và cái giá phải trả nằm ở CPU
    của chính máy đang chạy việc: 10 hình/giây trên màn 3440 px ăn khoảng
    nửa nhân. Đó là lý do mặc định để 10 chứ không phải 30.

BƠM PHÍM/CHUỘT — bài toán độ trễ và độ chính xác.
    ``SendInput`` là đường chính thức của Windows, nhanh cỡ micro-giây;
    phần khó là DPI và nhiều màn hình. Toạ độ tuyệt đối của SendInput
    KHÔNG phải pixel mà là 0..65535 trải trên toàn bộ desktop ảo, nên mọi
    phép quy đổi đều đi qua :func:`_normalise`. Sai chỗ này thì chuột lệch
    một khoảng đúng bằng vị trí màn phụ — kiểu lỗi rất khó đoán.

Cả tệp dùng ctypes trần, không thêm phụ thuộc nào ngoài Pillow (đã có sẵn
để nén JPEG). Máy không phải Windows thì :func:`available` trả về False và
lớp HTTP sẽ báo 503 tử tế thay vì nổ.
"""
from __future__ import annotations

import ctypes
import io
import sys
import threading
import time
from ctypes import wintypes
from typing import Any

WINDOWS = sys.platform == "win32"

if WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
else:  # pragma: no cover - dự án chỉ chạy trên Windows
    user32 = gdi32 = None


def available() -> bool:
    """Có bơm/chụp được không. Gọi trước khi mở luồng hình."""
    if not WINDOWS:
        return False
    try:
        import PIL.Image  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


# --------------------------------------------------------------------------
# DPI: phải khai báo TRƯỚC lần đo màn hình đầu tiên
# --------------------------------------------------------------------------
_dpi_done = False


def _ensure_dpi() -> None:
    """Nói với Windows là mình tự lo DPI.

    Không khai báo thì trên màn 150% Windows trả về kích thước ĐÃ CO
    (2293x960 thay vì 3440x1440) và bơm chuột sẽ lệch đúng theo tỉ lệ đó.
    Gọi nhiều lần vô hại: lần thứ hai trở đi Windows trả lỗi và mình bỏ qua.
    """
    global _dpi_done
    if _dpi_done or not WINDOWS:
        return
    _dpi_done = True
    try:  # Windows 10 1703 trở lên: mỗi màn một DPI
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:  # noqa: BLE001
        try:
            user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


SM_CXSCREEN, SM_CYSCREEN = 0, 1
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79


def virtual_desktop() -> tuple[int, int, int, int]:
    """(trái, trên, rộng, cao) của TOÀN BỘ desktop, kể cả màn phụ nằm âm."""
    _ensure_dpi()
    return (user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


_MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
    ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)


def monitors() -> list[dict[str, Any]]:
    """Danh sách màn hình. Phần tử 0 luôn là "toàn bộ desktop".

    Điện thoại chọn xem màn nào; mặc định là màn chính, vì kéo cả desktop
    ultrawide hai màn về một cái điện thoại thì chữ bé đến mức vô dụng.
    """
    _ensure_dpi()
    found: list[dict[str, Any]] = []

    def visit(handle, _hdc, _rect, _lparam):
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            box = info.rcMonitor
            found.append({
                "x": box.left, "y": box.top,
                "w": box.right - box.left, "h": box.bottom - box.top,
                "primary": bool(info.dwFlags & 1),
            })
        return True

    user32.EnumDisplayMonitors(None, None, _MONITORENUMPROC(visit), 0)
    found.sort(key=lambda m: (not m["primary"], m["x"], m["y"]))
    vx, vy, vw, vh = virtual_desktop()
    everything = {"x": vx, "y": vy, "w": vw, "h": vh, "primary": False}
    out = [dict(everything, id=0, label="Tất cả màn hình")]
    for index, mon in enumerate(found, start=1):
        out.append(dict(mon, id=index,
                        label=f"Màn {index}{' (chính)' if mon['primary'] else ''} · {mon['w']}×{mon['h']}"))
    # Một màn duy nhất thì "Tất cả" và "Màn 1" là một; bỏ bớt cho đỡ rối.
    if len(out) == 2:
        out = out[1:]
    return out


def monitor_box(monitor_id: int) -> tuple[int, int, int, int]:
    """Khung (x, y, w, h) theo pixel thật của màn được chọn."""
    found = monitors()
    for mon in found:
        if mon["id"] == monitor_id:
            return mon["x"], mon["y"], mon["w"], mon["h"]
    first = found[0]
    return first["x"], first["y"], first["w"], first["h"]


# --------------------------------------------------------------------------
# CHỤP
# --------------------------------------------------------------------------
SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
HALFTONE = 4
DIB_RGB_COLORS = 0


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class Grabber:
    """Máy chụp dùng lại được: giữ nguyên DC và bitmap giữa các khung.

    Dựng lại bộ đồ nghề GDI mỗi khung tốn khoảng 6–8 ms, mà ở nhịp 15
    hình/giây thì đó là một phần mười ngân sách. Một Grabber cho một luồng
    HTTP; GDI không thích bị dùng chung giữa các luồng nên ĐỪNG chia sẻ.
    """

    def __init__(self) -> None:
        _ensure_dpi()
        self._screen_dc = None
        self._mem_dc = None
        self._bitmap = None
        self._bits = None
        self._size: tuple[int, int] = (0, 0)
        self._closed = False

    # -- vòng đời ---------------------------------------------------------
    def _setup(self, width: int, height: int) -> None:
        if self._size == (width, height) and self._mem_dc:
            return
        self._release_surface()
        self._screen_dc = self._screen_dc or user32.GetDC(None)
        self._mem_dc = gdi32.CreateCompatibleDC(self._screen_dc)
        header = _BITMAPINFO()
        header.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        header.bmiHeader.biWidth = width
        # Âm = ảnh xuôi từ trên xuống. Để dương thì ảnh lộn ngược, và đó là
        # lỗi người ta hay "sửa" bằng cách lật lại bằng PIL — tốn thêm một
        # lượt sao chép cả khung hình cho mỗi lần chụp.
        header.bmiHeader.biHeight = -height
        header.bmiHeader.biPlanes = 1
        header.bmiHeader.biBitCount = 32
        header.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        self._bitmap = gdi32.CreateDIBSection(
            self._mem_dc, ctypes.byref(header), DIB_RGB_COLORS,
            ctypes.byref(bits), None, 0)
        if not self._bitmap:
            raise OSError("CreateDIBSection thất bại")
        gdi32.SelectObject(self._mem_dc, self._bitmap)
        gdi32.SetStretchBltMode(self._mem_dc, HALFTONE)
        self._bits = ctypes.cast(bits, ctypes.POINTER(ctypes.c_char * (width * height * 4)))
        self._size = (width, height)

    def _release_surface(self) -> None:
        if self._bitmap:
            gdi32.DeleteObject(self._bitmap)
            self._bitmap = None
        if self._mem_dc:
            gdi32.DeleteDC(self._mem_dc)
            self._mem_dc = None
        self._bits = None
        self._size = (0, 0)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._release_surface()
        if self._screen_dc:
            user32.ReleaseDC(None, self._screen_dc)
            self._screen_dc = None

    def __enter__(self) -> "Grabber":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    # -- chụp -------------------------------------------------------------
    def grab(self, width: int, monitor: int = 0):
        """Trả về ảnh PIL rộng đúng ``width`` pixel, giữ nguyên tỉ lệ."""
        from PIL import Image
        src_x, src_y, src_w, src_h = monitor_box(monitor)
        width = max(160, min(int(width), src_w))
        height = max(1, round(src_h * width / src_w))
        self._setup(width, height)
        ok = gdi32.StretchBlt(self._mem_dc, 0, 0, width, height,
                              self._screen_dc, src_x, src_y, src_w, src_h,
                              SRCCOPY | CAPTUREBLT)
        if not ok:
            raise OSError("StretchBlt thất bại — màn hình đang khoá?")
        raw = self._bits.contents.raw
        return Image.frombuffer("RGB", (width, height), raw, "raw", "BGRX", 0, 1)

    def jpeg(self, width: int, quality: int = 62, monitor: int = 0) -> bytes:
        frame = self.grab(width, monitor)
        buf = io.BytesIO()
        # optimize=False: bật lên đẹp hơn ~3% dung lượng nhưng đắt gấp rưỡi
        # thời gian nén — sai chỗ để tiết kiệm khi đang cố giữ 15 hình/giây.
        frame.save(buf, "JPEG", quality=int(quality), optimize=False, subsampling=2)
        return buf.getvalue()

    def digest(self) -> int:
        """Dấu vân tay của khung vừa chụp, để biết màn hình có đổi gì không.

        Băm 2 MB pixel mất ~0,7 ms, rẻ hơn nhiều so với nén JPEG (~15 ms)
        và gửi 50 KB qua mạng. Màn hình đứng yên — lúc máy đang chạy việc
        và người dùng chỉ liếc nhìn — là trường hợp phổ biến nhất.
        """
        return hash(self._bits.contents.raw) if self._bits else 0


class Stats:
    """Nhịp thật của luồng hình, để điện thoại biết mình đang xem ở tốc độ nào.

    Không mở thêm một đường API nào cho việc này: con số được gắn kèm vào
    phản hồi của mỗi lô sự kiện chuột/phím (``/api/input``) — thứ vốn đã
    đi về liên tục trong lúc điều khiển. Thêm một vòng poll chỉ để hỏi
    "đang bao nhiêu khung/giây" là tự bòn rút đúng cái mình đang đo.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.viewers = 0
        self._sent = 0
        self._skipped = 0
        self._cost = 0.0
        self._since = time.time()

    def frame(self, cost: float, sent: bool) -> None:
        with self._lock:
            self._cost += cost
            if sent:
                self._sent += 1
            else:
                self._skipped += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            span = max(0.001, time.time() - self._since)
            total = self._sent + self._skipped
            return {
                "fps": round(self._sent / span, 1),
                "grabs": round(total / span, 1),
                "ms": round(self._cost / total * 1000, 1) if total else 0.0,
                "viewers": self.viewers,
            }

    def reset(self) -> None:
        with self._lock:
            self._sent = self._skipped = 0
            self._cost = 0.0
            self._since = time.time()


STATS = Stats()


def frames(width: int = 1146, quality: int = 62, fps: int = 10, monitor: int = 1,
           stop=None, keepalive: float = 4.0):
    """Sinh khung hình JPEG theo nhịp, bỏ qua khung y hệt khung trước.

    Ba điều đáng nói về nhịp ở đây:

    • ``fps`` là TRẦN, không phải cam kết. Chụp màn 3440×1440 mất ~50 ms
      nên xin 30 hình/giây cũng chỉ ra ~20; xin 10 thì được đúng 10 và
      máy còn dư sức chạy việc thật. Mặc định để thấp là cố ý: máy này
      đang bận điều khiển trình duyệt, không phải máy để phát hình.
    • Khung không đổi thì KHÔNG gửi. Trình duyệt giữ nguyên ảnh cuối, nên
      màn hình đứng yên tốn đúng 0 byte đường truyền.
    • Nhưng cứ vài giây vẫn phải gửi một khung dù không đổi (``keepalive``),
      không thì proxy của tailscale thấy kết nối im lặng quá lâu và cắt.
    """
    interval = 1.0 / max(1, min(30, int(fps)))
    last_digest = None
    last_sent = 0.0
    with Grabber() as grabber:
        while not (stop and stop()):
            started = time.perf_counter()
            data = None
            try:
                frame = grabber.grab(width, monitor)
                digest = grabber.digest()
                now = time.time()
                if digest != last_digest or now - last_sent >= keepalive:
                    buf = io.BytesIO()
                    frame.save(buf, "JPEG", quality=int(quality),
                               optimize=False, subsampling=2)
                    data = buf.getvalue()
                    last_digest, last_sent = digest, now
            except OSError:
                # Màn hình khoá, đang đổi độ phân giải, hoặc phiên RDP vừa
                # ngắt: nghỉ một nhịp rồi thử lại thay vì giết cả luồng.
                time.sleep(0.5)
                continue
            cost = time.perf_counter() - started
            STATS.frame(cost, data is not None)
            yield data, round(cost, 4)
            slack = interval - (time.perf_counter() - started)
            if slack > 0:
                time.sleep(slack)


# --------------------------------------------------------------------------
# BƠM CHUỘT / BÀN PHÍM
# --------------------------------------------------------------------------
ULONG_PTR = ctypes.c_size_t
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

BUTTONS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

# Tên phím mà trang web gửi lên → mã phím ảo của Windows.
# Dùng đúng tên của DOM KeyboardEvent.key để bên JS khỏi phải dịch lần nữa.
KEYS = {
    "Backspace": 0x08, "Tab": 0x09, "Enter": 0x0D, "Shift": 0x10, "Control": 0x11,
    "Alt": 0x12, "Pause": 0x13, "CapsLock": 0x14, "Escape": 0x1B, " ": 0x20,
    "Space": 0x20, "PageUp": 0x21, "PageDown": 0x22, "End": 0x23, "Home": 0x24,
    "ArrowLeft": 0x25, "ArrowUp": 0x26, "ArrowRight": 0x27, "ArrowDown": 0x28,
    "PrintScreen": 0x2C, "Insert": 0x2D, "Delete": 0x2E,
    "Meta": 0x5B, "ContextMenu": 0x5D,
    "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73, "F5": 0x74, "F6": 0x75,
    "F7": 0x76, "F8": 0x77, "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
    "NumLock": 0x90, "ScrollLock": 0x91,
    "AudioVolumeMute": 0xAD, "AudioVolumeDown": 0xAE, "AudioVolumeUp": 0xAF,
    "MediaPlayPause": 0xB3, "MediaTrackNext": 0xB0, "MediaTrackPrevious": 0xB1,
}
# Phím "mở rộng": thiếu cờ này thì mũi tên và Home/End bị hiểu thành phím
# số trên bàn phím số, gõ vào ứng dụng nào cũng ra kết quả lạ.
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E, 0x5B, 0x5D, 0x90}
MODIFIERS = {"ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12,
             "meta": 0x5B, "win": 0x5B}


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def _send(items: list[_INPUT]) -> int:
    if not items:
        return 0
    array = (_INPUT * len(items))(*items)
    sent = user32.SendInput(len(items), ctypes.byref(array), ctypes.sizeof(_INPUT))
    if sent != len(items):
        raise OSError(f"SendInput chỉ nhận {sent}/{len(items)} sự kiện "
                      f"(mã {ctypes.get_last_error()}). Cửa sổ đang chạy quyền "
                      f"Administrator sẽ chặn — xem ghi chú UIPI ở cuối tệp.")
    return sent


def _mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> _INPUT:
    item = _INPUT()
    item.type = INPUT_MOUSE
    item.mi = _MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    return item


def _keyboard(vk: int, up: bool = False, scan: int = 0, unicode_char: bool = False) -> _INPUT:
    flags = KEYEVENTF_KEYUP if up else 0
    if unicode_char:
        flags |= KEYEVENTF_UNICODE
        vk = 0
    elif vk in EXTENDED:
        flags |= KEYEVENTF_EXTENDEDKEY
    item = _INPUT()
    item.type = INPUT_KEYBOARD
    item.ki = _KEYBDINPUT(vk, scan, flags, 0, 0)
    return item


def _normalise(x: int, y: int) -> tuple[int, int]:
    """Pixel thật → thang 0..65535 của toàn desktop ảo mà SendInput đòi."""
    vx, vy, vw, vh = virtual_desktop()
    nx = round((x - vx) * 65535 / max(1, vw - 1))
    ny = round((y - vy) * 65535 / max(1, vh - 1))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def cursor() -> tuple[int, int]:
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def move_absolute(x: int, y: int) -> None:
    nx, ny = _normalise(int(x), int(y))
    _send([_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)])


def move_relative(dx: float, dy: float) -> None:
    """Dịch chuột theo pixel.

    Cố tình KHÔNG dùng cờ MOVE tương đối của SendInput: cờ đó đi qua bộ
    tăng tốc chuột của Windows, nên cùng một cú vuốt trên điện thoại lại ra
    quãng đường khác nhau tuỳ tốc độ ngón tay — người dùng thấy "chuột lúc
    nhanh lúc chậm" mà không hiểu vì sao. Cộng tay vào vị trí hiện tại rồi
    đi tuyệt đối thì đoán trước được từng pixel.
    """
    x, y = cursor()
    move_absolute(round(x + dx), round(y + dy))


def button(name: str, down: bool) -> None:
    pair = BUTTONS.get(name or "left", BUTTONS["left"])
    _send([_mouse(pair[0] if down else pair[1])])


def wheel(dy: float = 0, dx: float = 0) -> None:
    items = []
    if dy:
        items.append(_mouse(MOUSEEVENTF_WHEEL, data=int(round(dy * 120))))
    if dx:
        items.append(_mouse(MOUSEEVENTF_HWHEEL, data=int(round(dx * 120))))
    _send(items)


def key(name: str, down: bool = True) -> None:
    vk = KEYS.get(name)
    if vk is None and len(name or "") == 1:
        # Chữ/số đơn lẻ: gõ thẳng bằng Unicode, khỏi phụ thuộc layout bàn phím.
        _send([_keyboard(0, up=not down, scan=ord(name), unicode_char=True)])
        return
    if vk is None:
        raise ValueError(f"Không biết phím {name!r}")
    _send([_keyboard(vk, up=not down)])


def _vk_of_char(char: str) -> tuple[int, bool] | None:
    """Chữ → (mã phím ảo, có cần Shift không) theo layout đang dùng.

    Tồn tại vì một lý do rất cụ thể: Ctrl+V KHÔNG chạy nếu gửi chữ "v"
    dạng Unicode. Sự kiện Unicode có mã phím ảo bằng 0, mà ứng dụng lại
    nhận ra tổ hợp phím qua ĐÚNG mã phím ảo đó — nên Windows bơm ra một
    chữ "v" trong lúc Ctrl đang giữ, và không có gì được dán cả. Gõ chữ
    thường thì Unicode vẫn là đường tốt nhất (không lệ thuộc layout, gõ
    được tiếng Việt); riêng tổ hợp thì phải đi bằng mã phím ảo.
    """
    if not WINDOWS or len(char) != 1:
        return None
    result = user32.VkKeyScanW(ctypes.c_wchar(char))
    if result == -1:
        return None
    return result & 0xFF, bool(result >> 8 & 1)


def chord(name: str, mods: list[str] | None = None) -> None:
    """Tổ hợp phím: Ctrl+C, Alt+Tab, Ctrl+Shift+Esc…

    Nhấn hết phím bổ trợ, gõ phím chính, rồi nhả NGƯỢC thứ tự. Nhả xuôi thì
    có lúc Windows thấy Ctrl còn giữ sau khi Alt+Tab đã đổi cửa sổ.
    """
    mods = [m.lower() for m in (mods or [])]
    codes = [MODIFIERS[m] for m in mods if m in MODIFIERS]
    vk = KEYS.get(name)
    shift_needed = False
    if vk is None and len(name or "") == 1:
        mapped = _vk_of_char(name)
        if mapped:
            vk, shift_needed = mapped
    if vk is None:
        # Layout hiện tại không có phím này (ví dụ chữ có dấu): gõ trơn,
        # bỏ phím bổ trợ — thà ra đúng chữ còn hơn ra một tổ hợp bừa.
        if len(name or "") == 1:
            key(name, True)
            key(name, False)
        return
    if shift_needed and 0x10 not in codes:
        codes = codes + [0x10]
    items: list[_INPUT] = [_keyboard(code) for code in codes]
    items.append(_keyboard(vk))
    items.append(_keyboard(vk, up=True))
    items.extend(_keyboard(code, up=True) for code in reversed(codes))
    _send(items)


def write_text(value: str) -> None:
    """Gõ một chuỗi bất kỳ, kể cả tiếng Việt có dấu và emoji.

    KEYEVENTF_UNICODE gửi thẳng ký tự nên không lệ thuộc bàn phím đang là
    US hay VN, cũng không bị bộ gõ tiếng Việt xen vào. Ký tự ngoài BMP
    (emoji) chiếm hai đơn vị UTF-16 và phải gửi đủ cả cặp.
    """
    items: list[_INPUT] = []
    for char in value[:4000]:
        units = char.encode("utf-16-le")
        for index in range(0, len(units), 2):
            code = int.from_bytes(units[index:index + 2], "little")
            items.append(_keyboard(0, scan=code, unicode_char=True))
            items.append(_keyboard(0, up=True, scan=code, unicode_char=True))
        if len(items) >= 400:      # gửi theo lô, tránh dựng mảng khổng lồ
            _send(items)
            items = []
    _send(items)


def apply(events: list[dict[str, Any]], monitor: int = 0) -> dict[str, Any]:
    """Thực thi một lô sự kiện do điện thoại gửi lên, đúng thứ tự.

    Điện thoại gộp các sự kiện trong khoảng 50 ms thành một lô rồi mới gửi:
    một lần đi về mạng cho cả cú vuốt thay vì sáu chục lần. Toạ độ ``x``/
    ``y`` là tỉ lệ 0..1 trên MÀN ĐANG XEM, không phải pixel — điện thoại
    không cần biết máy đang để độ phân giải nào.
    """
    mx, my, mw, mh = monitor_box(monitor)
    done = 0
    for event in events[:200]:
        kind = str(event.get("t") or "")
        if kind == "move":
            move_absolute(mx + float(event.get("x", 0)) * mw,
                          my + float(event.get("y", 0)) * mh)
        elif kind == "moveBy":
            move_relative(float(event.get("dx", 0)), float(event.get("dy", 0)))
        elif kind in ("down", "up"):
            button(str(event.get("b", "left")), kind == "down")
        elif kind == "click":
            name = str(event.get("b", "left"))
            for _ in range(max(1, min(3, int(event.get("n", 1))))):
                button(name, True)
                button(name, False)
        elif kind == "wheel":
            wheel(float(event.get("dy", 0)), float(event.get("dx", 0)))
        elif kind == "text":
            write_text(str(event.get("s", "")))
        elif kind == "key":
            chord(str(event.get("k", "")), event.get("mods") or [])
        elif kind == "keydown":
            key(str(event.get("k", "")), True)
        elif kind == "keyup":
            key(str(event.get("k", "")), False)
        else:
            continue
        done += 1
    x, y = cursor()
    return {"ok": True, "applied": done,
            "x": (x - mx) / max(1, mw), "y": (y - my) / max(1, mh)}


# --------------------------------------------------------------------------
# KHOÁ AN TOÀN
# --------------------------------------------------------------------------
def _say(message: str) -> None:
    """In một dòng ra console, và TUYỆT ĐỐI không được ném lỗi.

    Hàm này bị gọi từ trong lòng một request HTTP. Console cmd.exe mặc
    định là cp1252/cp437; khi stdout bị chuyển hướng ra tệp thì Python
    dùng đúng bảng mã đó, và ``print`` một câu tiếng Việt sẽ ném
    UnicodeEncodeError — biến một lần mở khoá thành công thành lỗi 500.
    Thà mất dấu tiếng Việt trong nhật ký còn hơn mất cả tính năng.
    """
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        try:
            print(message.encode("ascii", "replace").decode(), flush=True)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass


class Gate:
    """Công tắc "cho phép điều khiển", tự khoá lại sau một khoảng im lặng.

    ĐÂY KHÔNG PHẢI XÁC THỰC. Ranh giới thật vẫn là chỗ máy chủ chỉ bind
    127.0.0.1 và chỉ ra ngoài qua tailnet riêng. Cái này chống chuyện khác:
    điện thoại nằm trong túi quần, app đang mở, và ngón tay vô tình bấm
    lung tung vào máy đang chạy việc. Muốn điều khiển thì phải bấm mở khoá,
    và im lặng năm phút là tự khoá lại.
    """

    def __init__(self, idle_seconds: float = 300.0) -> None:
        self._lock = threading.Lock()
        self._until = 0.0
        self._idle = idle_seconds

    def unlock(self) -> float:
        with self._lock:
            self._until = time.time() + self._idle
            _say(f"[remote] Điều khiển chuột/bàn phím ĐÃ MỞ trong {int(self._idle)}s.")
            return self._until

    def lock(self) -> None:
        with self._lock:
            if self._until:
                _say("[remote] Điều khiển chuột/bàn phím đã khoá.")
            self._until = 0.0

    def touch(self) -> None:
        """Có hoạt động: đẩy hạn khoá lùi ra."""
        with self._lock:
            if self._until:
                self._until = time.time() + self._idle

    def open(self) -> bool:
        with self._lock:
            if self._until and time.time() > self._until:
                self._until = 0.0
                _say("[remote] Hết hạn — điều khiển tự khoá lại.")
            return bool(self._until)

    def remaining(self) -> int:
        with self._lock:
            return max(0, int(self._until - time.time())) if self._until else 0


GATE = Gate()


def benchmark(repeat: int = 10, monitor: int = 1) -> dict[str, float]:
    """Đo lại tốc độ chụp+nén trên máy đang chạy. Xem mốc ở đầu tệp.

    Chạy bằng ``python -m app.remote.screen`` mỗi khi đổi máy hoặc đổi
    cách chụp; đừng tin con số của máy khác. Mặc định đo màn chính, vì đó
    là màn người ta xem từ điện thoại chín trên mười lần.
    """
    out: dict[str, float] = {}
    with Grabber() as grabber:
        for width in (860, 1146, 1376):
            grabber.jpeg(width, 62, monitor)
            start = time.perf_counter()
            size = 0
            for _ in range(repeat):
                size = len(grabber.jpeg(width, 62, monitor))
            spent = (time.perf_counter() - start) / repeat
            out[f"{width}px"] = round(spent * 1000, 1)
            out[f"{width}px_kb"] = round(size / 1024, 1)
    return out


if __name__ == "__main__":  # pragma: no cover
    if not available():
        print("Máy này không chụp/bơm được (chỉ hỗ trợ Windows + Pillow).")
        raise SystemExit(1)
    print("Màn hình:", monitors())
    print("Đo tốc độ:", benchmark())

# ---------------------------------------------------------------------------
# GHI CHÚ UIPI — đọc khi thấy "bơm phím vào cửa sổ này không ăn"
#
# Windows chặn tiến trình quyền thấp gửi sự kiện vào cửa sổ của tiến trình
# quyền cao hơn (User Interface Privilege Isolation). Nghĩa là: máy chủ này
# chạy quyền thường thì KHÔNG bấm được vào Task Manager, UAC, hay bất cứ
# ứng dụng nào mở bằng "Run as administrator". SendInput vẫn báo thành công,
# chuột vẫn di chuyển, chỉ là cửa sổ kia lờ đi.
#
# Muốn điều khiển được cả những cửa sổ đó thì phải chạy chính máy chủ này
# bằng quyền Administrator — và lúc ấy bất cứ ai vào được trang web cũng
# điều khiển máy ở quyền Administrator. Đây là đánh đổi, không phải lỗi.
# ---------------------------------------------------------------------------
