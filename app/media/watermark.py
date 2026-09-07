"""Xoá watermark Gemini khỏi ảnh Flow TRƯỚC khi nó được ghi thành 1, 2, 3…

Toàn bộ phần "biết watermark trông thế nào" nằm ở bộ công cụ trong
``vendor/gwr`` (bản đầy đủ của Gemini Watermark Remover: engine Node chính chủ,
alpha template trích ra từ engine, phần ép xoá và phần quét sâu). File này chỉ
làm hai việc mà bộ đó không làm: chạy được trong tiến trình của app (không GUI,
không hỏi lại), và tự tìm ĐÚNG vị trí logo trên ảnh Flow.

Vì sao phải tự tìm vị trí: danh mục khổ chuẩn của engine ghi ảnh 1376×768 có
logo 48px ở lề 32px. Ảnh Flow thật (đo trên 248 ảnh tải về ngày 27/08/2026) đặt
logo 48px ở lề **73px**. Cho engine chạy theo danh mục thì nó "xoá" đúng một ô
trống ở lề 32 và để lại vệt tối hình ngôi sao — tệ hơn là không làm gì. Nên
đường chạy mặc định ở đây là: dò ô thật bằng đối sánh mẫu, đo độ đậm alpha tại
đúng ô đó, rồi giải ngược phép trộn alpha bằng chính công thức của bộ gốc
(``vendor/gwr/forced.py``).

Ảnh nào góc dưới–phải là nền trắng tinh thì watermark vốn không để lại thông tin
nào (trộn trắng lên trắng vẫn ra trắng) nên không dò được — và cũng không có gì
để xoá. Những ảnh đó vẫn được giải ngược tại bố cục ĐÃ HỌC từ các ảnh cùng khổ
trong chính lô đó, nên không tấm nào bị bỏ sót.
"""
from __future__ import annotations

import importlib.util
import io
import json
import pathlib
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from PIL import Image, JpegImagePlugin
from scipy.ndimage import maximum_filter, median_filter

from app.core.config import PROJECT_ROOT

VENDOR_DIR = PROJECT_ROOT / "vendor" / "gwr"
BACKEND_DIR = VENDOR_DIR / "backend"
CLI_PATH = (BACKEND_DIR / "node_modules" / "@pilio" / "gemini-watermark-remover"
            / "bin" / "gwr.mjs")
LAYOUT_MEMORY_PATH = PROJECT_ROOT / "data" / "watermark_layouts.json"

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".tif", ".tiff",
                  ".bmp"}

LogFn = Callable[[str], None]


# ── nạp bộ gốc trong vendor/gwr ────────────────────────────────────────
# Nạp theo ĐƯỜNG DẪN chứ không thêm vendor/gwr vào sys.path: thư mục đó có
# ``app.py`` (cửa sổ PyQt của bộ gốc), mà app này lại có gói ``app``. Để nó lên
# sys.path là một ngày nào đó ``import app`` trúng nhầm file kia.
_VENDOR_LOCK = threading.Lock()
_vendor: dict[str, object] = {}


def _load_vendor(name: str):
    """Nạp một module của bộ gốc và đăng ký đúng tên nó trong ``sys.modules``.

    ``fallback.py``/``forced.py`` gọi ``import locator``, nên tên phẳng phải có
    thật trong ``sys.modules`` trước khi nạp hai file đó.
    """
    module = sys.modules.get(name)
    if module is not None and getattr(module, "__file__", "") \
            and pathlib.Path(module.__file__).parent == VENDOR_DIR:
        return module
    spec = importlib.util.spec_from_file_location(name, VENDOR_DIR / f"{name}.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"Không nạp được {name}.py trong {VENDOR_DIR}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def vendor(name: str):
    """``locator`` | ``forced`` | ``fallback`` của bộ gốc, nạp một lần."""
    with _VENDOR_LOCK:
        if name not in _vendor:
            if name in ("forced", "fallback"):
                _load_vendor("locator")
            _vendor[name] = _load_vendor(name)
        return _vendor[name]


def templates() -> dict[str, np.ndarray]:
    """Alpha template của engine: ``{tên biến thể: ma trận alpha}``."""
    with _VENDOR_LOCK:
        cached = _vendor.get("_templates")
    if cached is None:
        cached = vendor("locator").load_templates()
        with _VENDOR_LOCK:
            _vendor["_templates"] = cached
    return cached


def available() -> bool:
    """Có đủ alpha template để xoá không (thiếu = bộ vendor bị cắt xén)."""
    try:
        return bool(templates())
    except Exception:  # noqa: BLE001
        return False


# ── bố cục logo ───────────────────────────────────────────────────────
@dataclass(frozen=True)
class Layout:
    """Một ô watermark: biến thể template, lề (phải = dưới) và độ đậm alpha."""

    variant: str
    margin: int
    gain: float

    @property
    def size(self) -> int:
        return templates()[self.variant].shape[0]

    def origin(self, width: int, height: int) -> tuple[int, int]:
        size = self.size
        return width - self.margin - size, height - self.margin - size


# Đo trên 248 ảnh Flow tải về ngày 27/08/2026 (model Nano Banana, khổ 16:9 1k):
# 16 ảnh có góc đủ mịn để đo chắc chắn đều cho logo 48px ở lề 73, độ đậm alpha
# 0.53–0.62. Danh mục của engine gốc KHÔNG có lề 73 — đây là thứ phải tự biết.
SEED_LAYOUTS: dict[tuple[int, int], Layout] = {
    (1376, 768): Layout("48", 73, 0.55),
    (768, 1376): Layout("48", 73, 0.55),
}

# Lề Gemini luôn bằng nhau hai bên, nên chỉ quét các lề vuông — bỏ được gần hết
# báo nhầm so với quét cả mặt phẳng (x, y).
SCAN_MARGIN_MIN, SCAN_MARGIN_MAX = 12, 200
# Độ đậm ngoài khoảng này thì đó không phải watermark mà là chi tiết của tranh.
# Trần cũng là trần lúc XOÁ: nó vượt 1.0 vì alpha template không phải lúc nào
# cũng khớp đúng bản Gemini đang dùng, và khi lệch thì độ đậm bù lại phải cao
# hơn 1 mới xoá hết (đo trên ``samples/20260729-issue118.png``: kẹp ở 1.0 để
# lại vệt ngôi sao thấy rõ, 1.10 thì gần như phẳng).
GAIN_MIN, GAIN_MAX = 0.20, 1.10
# Ngưỡng đối sánh. Trên dữ liệu đo: ô thật cho 0.65–0.95, đỉnh nhiễu ~0.5.
SCORE_APPLY = 0.62     # đủ chắc để xoá tại ô vừa dò ra
SCORE_LEARN = 0.80     # đủ chắc để nhớ bố cục này cho mọi ảnh cùng khổ
SCORE_REFINE = 0.45    # đủ chắc để lấy độ đậm đo được thay cho độ đậm đã nhớ
# |chi tiết| lớn hơn ngần này là nét vẽ của tranh, không phải watermark.
EDGE_LEVELS = 22.0

# Độ khớp còn sót phải giảm ít nhất ngần này thì mới tin con số đo lại. Góc
# trắng tinh cho residual 0 ở mọi độ đậm — không có ngưỡng này thì nó "đo" ra
# 0.10 rồi ghi đè con số đúng đã học được.
REFINE_MIN_DROP = 0.02


@dataclass(frozen=True)
class Hit:
    layout: Layout
    score: float


# ── nền mịn và phép đo ────────────────────────────────────────────────
def _background(region: np.ndarray, logo_size: int) -> np.ndarray:
    """Nền của ``region`` sau khi bước qua mọi vệt cỡ logo.

    Median cửa sổ ~1.25 lần cỡ logo là thứ cần, nhưng chạy thẳng ở cỡ thật mất
    một giây mỗi ảnh. Thu nhỏ ảnh rồi median cửa sổ 15 cho ra CÙNG con số (đo
    lại trên 10 ảnh có watermark rõ: lệch ≤0.01 độ đậm) và nhanh hơn 40 lần.
    """
    shrink = max(1, round(logo_size / 11.5))
    height, width = region.shape
    small = np.asarray(
        Image.fromarray(region).resize(
            (max(4, width // shrink), max(4, height // shrink)), Image.BOX),
        dtype=np.float64)
    small = median_filter(small, size=15, mode="nearest")
    return np.asarray(
        Image.fromarray(small).resize((width, height), Image.BILINEAR),
        dtype=np.float64)


def _measure(box: np.ndarray, base: np.ndarray,
             tpl: np.ndarray) -> tuple[float, float] | None:
    """(độ khớp, độ đậm alpha) của template tại một ô, hoặc None nếu đo không nổi.

    Watermark là một lần LÀM SÁNG theo hình template, mức sáng tỉ lệ với khoảng
    cách tới trắng: ``thêm = alpha × (255 − nền)``. Nên thứ đem đối sánh với
    phần dôi ra so với nền là ``template × (255 − nền)``, không phải template
    trần — chỗ nền đã gần trắng thì watermark gần như không đổi được gì.
    """
    detail = box - base
    # Bỏ nét vẽ của tranh ra khỏi phép đo, nhưng KHÔNG bỏ nhầm chính watermark.
    # Trần của một pixel watermark là ``alpha_max × template × (255 − nền)``:
    # trên nền tối trần đó lên tới 40 mức sáng, nên một ngưỡng cố định sẽ che
    # đúng phần đậm nhất của logo và phép đo quay ra âm.
    ceiling = tpl * GAIN_MAX * (255.0 - base) + EDGE_LEVELS
    stray = (detail > ceiling) | (detail < -EDGE_LEVELS)
    mask = ~maximum_filter(stray, size=5)
    if mask.mean() < 0.35:
        return None
    predicted = (tpl * (255.0 - base))[mask]
    observed = detail[mask]
    p = predicted - predicted.mean()
    o = observed - observed.mean()
    pp = float((p * p).sum())
    oo = float((o * o).sum())
    if pp < 1e-3 or oo < 1e-3:
        return None
    score = float((p * o).sum() / np.sqrt(pp * oo))
    gain = float((predicted * observed).sum() / float((predicted * predicted).sum()))
    return score, gain


def _framed(tpl: np.ndarray, x: int, y: int, width: int,
            height: int) -> tuple[np.ndarray, int, int, int, int]:
    """Template đặt vào một khung RỘNG HƠN nó, kèm toạ độ khung.

    Đo gói gọn trong đúng ô logo thì một template nhỏ nằm lọt trong một logo to
    khớp gần như hoàn hảo — mẫu 36px đặt giữa ngôi sao 48px cho 0.998, và cái ô
    chọn ra sẽ lệch. Cái vành trống quanh logo là thứ phân biệt: ở đó mô hình
    nói "không có gì", nên template sai cỡ để lại vệt sáng không giải thích nổi.
    """
    size = tpl.shape[0]
    pad = max(8, size // 4)
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(width, x + size + pad), min(height, y + size + pad)
    frame = np.zeros((y1 - y0, x1 - x0))
    frame[y - y0:y - y0 + size, x - x0:x - x0 + size] = tpl
    return frame, x0, y0, x1, y1


def measure_at(lum: np.ndarray, layout: Layout) -> tuple[float, float] | None:
    """Đo một bố cục cụ thể trên ảnh (đã đổi sang độ sáng)."""
    tpl = templates().get(layout.variant)
    if tpl is None:
        return None
    size = tpl.shape[0]
    height, width = lum.shape
    x, y = layout.origin(width, height)
    if x < 0 or y < 0:
        return None
    frame, x0, y0, x1, y1 = _framed(tpl, x, y, width, height)
    pad = size
    by0, bx0 = max(0, y0 - pad), max(0, x0 - pad)
    by1, bx1 = min(height, y1 + pad), min(width, x1 + pad)
    base = _background(lum[by0:by1, bx0:bx1], size)[y0 - by0:y1 - by0,
                                                    x0 - bx0:x1 - bx0]
    return _measure(lum[y0:y1, x0:x1], base, frame)


def scan(lum: np.ndarray) -> Hit | None:
    """Ô khớp template nhất ở góc dưới–phải, hoặc None nếu không ô nào đáng tin."""
    height, width = lum.shape
    best: Hit | None = None
    for variant, tpl in templates().items():
        size = tpl.shape[0]
        limit = min(SCAN_MARGIN_MAX, min(height, width) - size)
        if limit < SCAN_MARGIN_MIN:
            continue
        # Vành quanh ô cũng được đo, nên vùng nền phải rộng hơn ô ngoài cùng —
        # và rộng thêm một quãng nữa: mép của vùng nền là chỗ median phải đoán
        # (``mode="nearest"``), đoán sai thì ô sát mép nào cũng "khớp" oan. Đo
        # thật: không có quãng đệm này, lề 200 trúng nhầm trên 26/248 ảnh.
        span = limit + 2 * size + max(8, size // 4)
        y0, x0 = max(0, height - span), max(0, width - span)
        base = _background(lum[y0:, x0:], size)
        for margin in range(SCAN_MARGIN_MIN, limit + 1):
            x, y = width - margin - size, height - margin - size
            frame, fx0, fy0, fx1, fy1 = _framed(tpl, x, y, width, height)
            measured = _measure(lum[fy0:fy1, fx0:fx1],
                                base[fy0 - y0:fy1 - y0, fx0 - x0:fx1 - x0],
                                frame)
            if measured is None:
                continue
            score, gain = measured
            if not (GAIN_MIN <= gain <= GAIN_MAX):
                continue
            if best is None or score > best.score:
                best = Hit(Layout(variant, margin, gain), score)
    return best


# ── bố cục đã học ─────────────────────────────────────────────────────
class LayoutMemory:
    """Nhớ bố cục logo của từng khổ ảnh, dùng lại cho ảnh không dò được.

    Trong một lô Flow, phần lớn ảnh là tranh nền trắng: watermark trắng trộn lên
    nền trắng không để lại dấu vết nào để dò. Nhưng mọi ảnh cùng khổ trong cùng
    lô đều được đóng dấu ở CÙNG một ô, nên chỉ cần vài tấm có nền màu là biết ô
    đó nằm đâu, và cả lô được xử lý theo.
    """

    def __init__(self, path: pathlib.Path = LAYOUT_MEMORY_PATH) -> None:
        self._path = pathlib.Path(path)
        self._lock = threading.Lock()
        self._layouts: dict[tuple[int, int], Layout] = dict(SEED_LAYOUTS)
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for key, value in (raw or {}).items():
            try:
                width, height = (int(part) for part in str(key).split("x"))
                self._layouts[(width, height)] = Layout(
                    str(value["variant"]), int(value["margin"]),
                    float(value["gain"]))
            except (KeyError, TypeError, ValueError):
                continue

    def get(self, width: int, height: int) -> Layout | None:
        with self._lock:
            self._load()
            return self._layouts.get((width, height))

    def remember(self, width: int, height: int, layout: Layout) -> bool:
        """Ghi nhớ bố cục; trả về True nếu đây là thay đổi thật."""
        with self._lock:
            self._load()
            current = self._layouts.get((width, height))
            if current is not None and current.variant == layout.variant \
                    and current.margin == layout.margin:
                # Cùng ô thì độ đậm cứ trung bình lại, khỏi nhảy theo từng ảnh.
                layout = Layout(layout.variant, layout.margin,
                                round((current.gain + layout.gain) / 2, 3))
                if abs(layout.gain - current.gain) < 0.005:
                    return False
            self._layouts[(width, height)] = layout
            payload = {f"{w}x{h}": {"variant": item.variant,
                                    "margin": item.margin,
                                    "gain": round(item.gain, 3)}
                       for (w, h), item in sorted(self._layouts.items())}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError:
            pass
        return True


MEMORY = LayoutMemory()


# ── xoá ───────────────────────────────────────────────────────────────
def _unblend(rgb: np.ndarray, layout: Layout, gain: float) -> np.ndarray:
    """Giải ngược phép trộn alpha tại ô, bằng đúng công thức của bộ gốc."""
    tpl = templates()[layout.variant]
    size = tpl.shape[0]
    height, width = rgb.shape[:2]
    x, y = layout.origin(width, height)
    out = rgb.copy()
    out[y:y + size, x:x + size] = vendor("forced")._unblend(
        rgb[y:y + size, x:x + size], tpl, float(gain))
    return out


def _leftover(box: np.ndarray, tpl: np.ndarray, gain: float) -> float:
    """Còn bao nhiêu nét hình logo trong ô sau khi xoá với độ đậm ``gain``."""
    forced = vendor("forced")
    undone = forced._unblend(box, tpl, float(gain)).mean(2)
    return abs(forced._corr(forced._grad(undone), forced._grad(tpl)))


def refine_gain(rgb: np.ndarray, layout: Layout) -> float | None:
    """Đo lại độ đậm ngay tại ô sắp xoá, hoặc None nếu đo không đáng tin.

    Vì sao cần bước này dù ``plan`` đã kèm một con số: con số đó là bình phương
    tối thiểu trên chính độ sáng, mà độ sáng của bức tranh nằm dưới logo kéo
    phép khớp lệch đi. Đo lại trên ẢNH GHÉP có α biết trước: nền tranh phẳng thì
    hai cách bằng nhau (±0.02), nhưng nền là ảnh chụp thì cách cũ đo 0.31 khi α
    thật là 0.55, và đo không nổi khi α = 1.0 — tức là xoá non 25–40%, logo mờ
    đi chứ không mất.

    Thước ở đây là thước của bộ gốc (``forced.pick_gain``): chọn độ đậm để lại
    ít nét hình logo nhất, đo bằng gradient nên không dính độ sáng của tranh.
    Nó chỉ đúng khi ĐÃ biết ô nằm đâu — quét cả góc bằng nó thì chỗ nào cũng
    "không còn nét" ở một độ đậm nhỏ nào đó, nên đây là bước tinh chỉnh, không
    phải bước dò.
    """
    tpl = templates().get(layout.variant)
    if tpl is None:
        return None
    size = tpl.shape[0]
    height, width = rgb.shape[:2]
    x, y = layout.origin(width, height)
    if x < 0 or y < 0 or x + size > width or y + size > height:
        return None
    box = rgb[y:y + size, x:x + size]
    try:
        gain, residual = vendor("forced").pick_gain(box, tpl)
        # Dưới sàn nghĩa là "ở đây gần như không có gì" — đo được thế thì đừng
        # tin, giữ con số cũ. Trên trần thì ngược lại: chắc chắn phải xoá đậm,
        # chỉ là đậm tới đâu thì thước hết tầm — kẹp vào trần vẫn hơn hẳn quay
        # về con số cũ vốn đo hụt.
        if gain < GAIN_MIN:
            return None
        if residual > _leftover(box, tpl, layout.gain) - REFINE_MIN_DROP:
            return None
    except Exception:  # noqa: BLE001
        return None
    return float(min(gain, GAIN_MAX))


# Bao nhiêu ảnh cùng khổ phải chỉ vào CÙNG một ô thì mới tin đó là ô thật.
#
# Một ô đơn lẻ, dù khớp tới 0.9, vẫn có thể là chi tiết của tranh: đo trên 248
# ảnh Flow thật, ô đúng (lề 73) trúng 16 lần, còn bảy chỗ khác mỗi chỗ trúng
# một lần với điểm tương đương. Cái phân biệt chúng không phải điểm số mà là
# SỰ LẶP LẠI — Gemini đóng dấu mọi ảnh cùng khổ ở đúng một chỗ.
VOTES_TO_LEARN = 3
_VOTES: dict[tuple[int, int], dict[tuple[str, int], list[float]]] = {}
_VOTES_LOCK = threading.Lock()


def _vote(width: int, height: int, hit: Hit,
          known: Layout | None) -> Layout | None:
    """Ghi một phiếu cho ô vừa dò ra; trả về ô đã đủ phiếu để tin, nếu có.

    Ô đang dùng được cộng sẵn một khoản phiếu, và ô dẫn đầu phải hơn ô đứng nhì
    gấp đôi. Không có hai điều đó thì vài lần trúng oan rải rác cũng đủ lật bố
    cục đúng, rồi lật lại — mỗi lần lật là một nhúm ảnh bị xoá nhầm chỗ.
    """
    key = (hit.layout.variant, hit.layout.margin)
    known_key = None if known is None else (known.variant, known.margin)

    def weight(item) -> float:
        return item[1][0] + (VOTES_TO_LEARN if item[0] == known_key else 0.0)

    with _VOTES_LOCK:
        box = _VOTES.setdefault((width, height), {})
        tally = box.setdefault(key, [0.0, 0.0])
        tally[0] += 1.0
        tally[1] += hit.layout.gain
        ranked = sorted(box.items(), key=weight, reverse=True)
    (variant, margin), best = ranked[0]
    if weight(ranked[0]) < VOTES_TO_LEARN:
        return None
    if len(ranked) > 1 and weight(ranked[0]) < 2.0 * weight(ranked[1]):
        return None
    return Layout(variant, margin, best[1] / best[0])


def plan(lum: np.ndarray) -> tuple[Layout | None, str]:
    """Chọn ô sẽ xoá cho ảnh này; trả về (bố cục, lý do đọc được).

    Thứ tự: đo lại ô đã biết của khổ này → ô mà nhiều ảnh cùng khổ cùng chỉ vào
    → chịu (ảnh được xếp lại để xoá bù ở cuối node).
    """
    height, width = lum.shape
    known = MEMORY.get(width, height)
    known_score = 0.0
    if known is not None:
        measured = measure_at(lum, known)
        if measured is not None:
            known_score, gain = measured
            if known_score >= SCORE_REFINE and GAIN_MIN <= gain <= GAIN_MAX:
                known = Layout(known.variant, known.margin, gain)
                if known_score >= SCORE_LEARN:
                    # Ô đã biết đo lại rõ mồn một: quét cả góc ảnh chỉ để tìm ra
                    # đúng nó lần nữa là phí, mà quét là phần tốn thời gian nhất.
                    # Độ đậm đo được góp vào trung bình, để những ảnh nền trắng
                    # (không đo nổi) dùng con số càng ngày càng đúng.
                    MEMORY.remember(width, height, known)
                    return known, (f"logo {known.size}px ở lề {known.margin}px, "
                                   f"đo lại được (khớp {known_score:.2f}, "
                                   f"α {known.gain:.2f})")

    hit = scan(lum)
    agreed = None
    if hit is not None and hit.score >= SCORE_APPLY:
        agreed = _vote(width, height, hit, known)
    if agreed is not None:
        MEMORY.remember(width, height, agreed)
        return agreed, (f"{VOTES_TO_LEARN} ảnh cùng khổ cùng chỉ vào logo "
                        f"{agreed.size}px ở lề {agreed.margin}px "
                        f"(α {agreed.gain:.2f})")
    if known is not None:
        how = ("đo lại được" if known_score >= SCORE_REFINE
               else "theo bố cục đã học")
        return known, (f"logo {known.size}px ở lề {known.margin}px, {how} "
                       f"(α {known.gain:.2f})")
    if hit is not None:
        return None, (f"mới một ảnh chỉ vào logo {hit.layout.size}px ở lề "
                      f"{hit.layout.margin}px — chờ ảnh cùng khổ xác nhận")
    return None, "không dò ra ô watermark nào"


def clean_array(rgb: np.ndarray) -> tuple[np.ndarray | None, str]:
    """Xoá watermark trên một ảnh RGB float; trả về (ảnh mới hoặc None, ghi chú)."""
    layout, why = plan(rgb.mean(2))
    if layout is None:
        return None, why
    gain = float(min(max(layout.gain, GAIN_MIN), GAIN_MAX))
    measured = refine_gain(rgb, layout)
    if measured is not None:
        gain = measured
        why = f"{why}, α đo tại ô: {gain:.2f}"
        # Con số này đúng hơn con số đã học, và những ảnh nền trắng cùng khổ
        # (không tự đo được gì) sẽ dùng lại nó.
        height, width = rgb.shape[:2]
        MEMORY.remember(width, height,
                        Layout(layout.variant, layout.margin, gain))
    return _unblend(rgb, layout, gain), why


def _encode(image: Image.Image, source: Image.Image,
            suffix: str) -> tuple[bytes, str]:
    """Ghi lại đúng định dạng cũ. Không ghi nổi thì đổi sang PNG và nói rõ.

    Giữ nguyên đuôi file là điều đáng làm: mọi bước sau (node Sửa video, node
    YouTube, vòng quét media hỏng) chỉ nhìn ``<số>.<đuôi>``. Đổi sang PNG khi
    bất đắc dĩ thì bên gọi phải biết để đặt tên file cho khớp — nên đuôi được
    trả về chứ không giả định.
    """
    buffer = io.BytesIO()
    fmt = (source.format or "").upper()
    try:
        if fmt in ("JPEG", "JPG"):
            # Dùng lại đúng bảng lượng tử + kiểu lấy mẫu màu của file gốc: chỗ
            # không đụng tới mã hoá lại ra gần như byte cũ và file giữ nguyên cỡ.
            # KHÔNG kèm ``quality`` ở đây — Pillow lấy nó nhân lại vào bảng
            # lượng tử, và file phình gấp đôi.
            options: dict = {"subsampling": JpegImagePlugin.get_sampling(source)}
            if source.quantization:
                options["qtables"] = source.quantization
            else:
                options["quality"] = 95
            image.save(buffer, format="JPEG", **options)
        elif fmt:
            image.save(buffer, format=fmt)
        else:
            raise ValueError("không rõ định dạng gốc")
        return buffer.getvalue(), suffix
    except Exception:  # noqa: BLE001
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue(), ".png"


@dataclass(frozen=True)
class Result:
    """Kết quả một lượt xoá.

    ``found`` = có biết ô watermark nằm đâu hay không. Đây là thứ bên gọi cần
    để quyết định có xếp ảnh vào hàng chờ xử lý lại hay không — chứ không phải
    ``changed``: một ảnh nền trắng tinh biết thừa ô nằm đâu mà vẫn đổi 0 pixel,
    và nó đã xong hẳn.
    """

    data: bytes
    suffix: str
    note: str
    found: bool
    changed: int = 0
    size: tuple[int, int] | None = None


def clean_bytes(raw: bytes, suffix: str) -> Result:
    """Xoá watermark ngay trên nội dung vừa tải, TRƯỚC khi ghi thành ``<số>``.

    Không đổi được gì thì ``data`` chính là ``raw`` ban đầu — không mã hoá lại,
    không mất thêm một đời JPEG nào.
    """
    if suffix.lower() not in IMAGE_SUFFIXES:
        return Result(raw, suffix, "không phải ảnh", True)
    try:
        source = Image.open(io.BytesIO(raw))
        source.load()
    except Exception as exc:  # noqa: BLE001
        return Result(raw, suffix, f"không mở được ảnh: {str(exc)[:80]}", True)
    rgb = np.asarray(source.convert("RGB"), dtype=np.float64)
    shape = (rgb.shape[1], rgb.shape[0])
    try:
        cleaned, why = clean_array(rgb)
    except Exception as exc:  # noqa: BLE001
        return Result(raw, suffix, f"lỗi khi xoá: {str(exc)[:120]}", False,
                      size=shape)
    if cleaned is None:
        return Result(raw, suffix, why, False, size=shape)
    changed = int(np.any(np.rint(cleaned) != np.rint(rgb), axis=2).sum())
    if changed == 0:
        return Result(raw, suffix,
                      f"{why} — vùng đó vốn trắng tinh, không có gì để xoá",
                      True, size=shape)
    image = Image.fromarray(np.rint(cleaned).astype(np.uint8))
    payload, out_suffix = _encode(image, source, suffix)
    return Result(payload, out_suffix, f"{why} — đổi {changed} pixel", True,
                  changed, size=shape)


def clean_file(path: pathlib.Path) -> tuple[pathlib.Path, Result]:
    """Xoá watermark tại chỗ; trả về (đường dẫn sau khi xử lý, kết quả)."""
    path = pathlib.Path(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return path, Result(b"", path.suffix, f"không đọc được file: {exc}", True)
    result = clean_bytes(raw, path.suffix)
    if result.data is raw:
        return path, result
    target = path if result.suffix == path.suffix else path.with_suffix(result.suffix)
    try:
        target.write_bytes(result.data)
        if target != path:
            path.unlink(missing_ok=True)
    except OSError as exc:
        return path, Result(raw, path.suffix,
                            f"không ghi lại được file: {exc}", True)
    return target, result


# ── ảnh chưa biết xoá ở đâu, để lại xử lý sau ─────────────────────────
# Vài tấm đầu của một khổ ảnh lạ có thể rơi vào đúng ca "nền trắng tinh, không
# dò được" TRƯỚC KHI có tấm nào đủ rõ để học ra bố cục. Giữ tên chúng lại, tới
# lúc biết bố cục thì quay lại xoá — nếu không, đúng mấy tấm đó là mấy tấm duy
# nhất trong cả lô còn nguyên watermark.
_DEFERRED: dict[tuple[int, int], list[pathlib.Path]] = {}
_DEFERRED_LOCK = threading.Lock()


def defer(path: pathlib.Path, size: tuple[int, int] | None) -> None:
    if size is None:
        return
    with _DEFERRED_LOCK:
        _DEFERRED.setdefault(size, []).append(pathlib.Path(path))


# Bao nhiêu ảnh được đem cho engine Node soi khi cả lô không dạy ra bố cục nào.
# Mỗi lượt là một tiến trình Node vài giây, và chỉ cần MỘT lượt trúng là biết ô
# nằm đâu — phần còn lại đi đường trong tiến trình.
DEEP_PROBE_LIMIT = 6


def retry_deferred(log: LogFn | None = None, *, deep: bool = True) -> int:
    """Xoá lại những ảnh từng bỏ qua. Trả về số ảnh xử lý xong.

    Khổ ảnh nào tới cuối node vẫn chưa dạy ra được bố cục thì mang vài tấm cho
    engine Node chính chủ soi. Engine biết danh mục khổ chuẩn của Gemini — thứ
    mà đường đối sánh mẫu ở trên không cần tới. Trúng một tấm là suy ra được ô
    và độ đậm, ghi nhớ, rồi cả nhóm còn lại đi đường nhanh.
    """
    with _DEFERRED_LOCK:
        pending = dict(_DEFERRED)
        _DEFERRED.clear()
    done = 0
    for size, paths in pending.items():
        handled: set[pathlib.Path] = set()
        if MEMORY.get(*size) is None and deep and engine_available():
            handled = _probe_with_engine(size, paths, log)
            done += len(handled)
        rest = [path for path in paths if path not in handled]
        if MEMORY.get(*size) is None:
            for path in rest:
                defer(path, size)
            if rest and log:
                log(f"Còn {len(rest)} ảnh {size[0]}×{size[1]} chưa dò ra ô "
                    "watermark — giữ nguyên ảnh gốc")
            continue
        for path in rest:
            if not path.exists():
                continue
            _, result = clean_file(path)
            if not result.found:
                defer(path, size)
                continue
            done += 1
            if log:
                log(f"Xoá watermark bù cho {path.name}: {result.note}")
    return done


def _probe_with_engine(size: tuple[int, int], paths: list[pathlib.Path],
                       log: LogFn | None) -> set[pathlib.Path]:
    """Cho engine Node soi vài tấm cho tới khi suy ra được bố cục của khổ này.

    Trả về những tấm engine ĐÃ xoá xong — bên gọi phải bỏ chúng ra, xoá lần nữa
    bằng đường trong tiến trình là giải ngược hai lần trên cùng một ô.
    """
    handled: set[pathlib.Path] = set()
    for path in paths[:DEEP_PROBE_LIMIT]:
        if not path.exists():
            continue
        layout, note = clean_with_engine(path)
        if note is None:
            continue
        handled.add(path)
        if log:
            log(f"{path.name}: {note}")
        if layout is not None:
            MEMORY.remember(size[0], size[1], layout)
            if log:
                log(f"Học được ô watermark của khổ {size[0]}×{size[1]}: logo "
                    f"{layout.size}px ở lề {layout.margin}px (α {layout.gain:.2f})")
            break
    return handled


# ── đường dự phòng: engine Node chính chủ + quét sâu của bộ gốc ────────
def _node() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    for guess in (r"C:\Program Files\nodejs\node.exe",
                  r"C:\Program Files (x86)\nodejs\node.exe"):
        if pathlib.Path(guess).exists():
            return guess
    return None


def engine_available() -> bool:
    return CLI_PATH.exists() and _node() is not None


ENGINE_VARIANTS = {36: "36-v2", 48: "48", 96: "96"}


def _layout_from(width: int, height: int, position: dict,
                 config: dict | None, gain: float) -> Layout | None:
    """Suy ra bố cục từ ô mà engine vừa xoá, để dùng cho ảnh cùng khổ."""
    size = position.get("width") or position.get("height")
    x, y = position.get("x"), position.get("y")
    if not size or x is None or y is None:
        return None
    variant = ENGINE_VARIANTS.get(int(size))
    if int(size) == 96 and (config or {}).get("alphaVariant") == "20260520":
        variant = "96-20260520"
    if variant not in templates():
        return None
    margin_right = width - int(x) - int(size)
    margin_bottom = height - int(y) - int(size)
    if margin_right != margin_bottom or margin_right < 0:
        # Bố cục ghi nhớ chỉ nói được lề vuông; ô lệch thì dùng một lần rồi thôi.
        return None
    return Layout(variant, margin_right, float(min(max(gain, GAIN_MIN), GAIN_MAX)))


def clean_with_engine(path: pathlib.Path) -> tuple[Layout | None, str | None]:
    """Chạy engine Node chính chủ rồi tới quét sâu của bộ gốc, tại chỗ.

    Chỉ dùng cho khổ ảnh mà đường trong tiến trình bó tay — engine đi theo danh
    mục khổ chuẩn của Gemini, thứ mà ảnh Flow 1376×768 không tuân theo. Kết quả
    của engine chỉ được nhận khi ``looks_like_real_removal`` xác nhận nó sơn lại
    gần trọn hình logo, đúng như bộ gốc vẫn kiểm.

    Trả về ``(bố cục suy ra được, ghi chú)``. Ghi chú None nghĩa là không xoá
    được gì và file giữ nguyên.
    """
    node = _node()
    if node is None or not CLI_PATH.exists():
        return None, None
    path = pathlib.Path(path)
    try:
        with Image.open(path) as probe:
            width, height = probe.size
    except Exception:  # noqa: BLE001
        return None, None
    out = path.with_name(f".{path.stem}.gwr{path.suffix}")
    creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [node, str(CLI_PATH), "remove", str(path), "--output", str(out),
             "--overwrite", "--json"],
            cwd=str(BACKEND_DIR), capture_output=True, text=True,
            encoding="utf-8", errors="replace", creationflags=creation,
            timeout=300)
    except (OSError, subprocess.SubprocessError):
        return None, None
    payload = None
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                payload = json.loads(line)
                break
            except ValueError:
                continue
    meta = (payload or {}).get("meta") or {}
    helper = vendor("fallback")
    try:
        position = meta.get("position") or {}
        if meta.get("applied") and not meta.get("skipReason") and out.exists() \
                and helper.looks_like_real_removal(path, out, position):
            out.replace(path)
            gain = float(meta.get("alphaGain") or 1.0)
            return (_layout_from(width, height, position, meta.get("config"),
                                 gain),
                    f"engine gốc xoá tại ({position.get('x')},"
                    f"{position.get('y')}) cỡ {position.get('width')}px")
        out.unlink(missing_ok=True)
        rescued = helper.try_shifted_removal(
            node, CLI_PATH, BACKEND_DIR, path, out, _searched(node, path))
        if rescued and out.exists():
            out.replace(path)
            found = rescued.get("foundAt") or {}
            return (_layout_from(width, height, {
                        "x": found.get("x"), "y": found.get("y"),
                        "width": found.get("size"),
                    }, rescued.get("config"),
                        float(rescued.get("alphaGain") or 1.0)),
                    f"quét sâu xoá logo {found.get('size')}px ở lề "
                    f"{found.get('marginRight')}px")
    except Exception:  # noqa: BLE001
        pass
    finally:
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
    return None, None


def _searched(node: str, path: pathlib.Path) -> list[dict]:
    """Các ô mà engine gốc có dò cho khổ ảnh này (``backend/inspect.mjs``)."""
    script = BACKEND_DIR / "inspect.mjs"
    if not script.exists():
        return []
    try:
        proc = subprocess.run(
            [node, str(script), str(path.resolve())], cwd=str(BACKEND_DIR),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=30)
        return json.loads((proc.stdout or "").strip() or "{}").get("searched") or []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
