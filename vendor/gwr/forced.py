"""Unconditional removal at a position you specify — no detection at all.

The engine refuses whenever its validator is unsure, which is the right default
but useless when you already know where the logo is and just want it gone. This
inverts Gemini's blend directly:

    watermarked = original * (1 - a) + 255 * a        (a = template alpha * gain)
    original    = (watermarked - 255 * a) / (1 - a)

Checked against the engine's own output on a render it handles natively, the two
agree to a mean error of 0.36 / 255 at the gain the engine picked, so the maths
here is the same maths — only the "should I?" question is skipped.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

import locator

# Template to use for each logo size offered in the UI.
VARIANT_FOR_SIZE = {36: "36-v2", 48: "48", 96: "96"}

GAIN_MIN, GAIN_MAX, GAIN_STEP = 0.10, 1.20, 0.01


def _unblend(box: np.ndarray, tpl: np.ndarray, gain: float) -> np.ndarray:
    a = (tpl * gain)[:, :, None]
    return np.clip((box - 255.0 * a) / (1.0 - a), 0.0, 255.0)


def _grad(a: np.ndarray) -> np.ndarray:
    return np.concatenate([np.diff(a, axis=1)[:-1, :].ravel(),
                           np.diff(a, axis=0)[:, :-1].ravel()])


def _corr(u: np.ndarray, v: np.ndarray) -> float:
    u, v = u - u.mean(), v - v.mean()
    n = float(np.sqrt((u * u).sum() * (v * v).sum()))
    return float((u * v).sum() / n) if n > 1e-9 else 0.0


def pick_gain(box: np.ndarray, tpl: np.ndarray) -> tuple[float, float]:
    """Strength that leaves the least logo-shaped edge structure behind.

    Correlating gradients rather than raw luminance matters: the picture under
    the logo has its own brightness that biases a luminance fit, while the edges
    of the logo are what actually remain when the strength is wrong. Against
    known ground truth this lands within 0.02 of the true value.
    """
    gt = _grad(tpl)
    best = (9e9, GAIN_MIN)
    for gain in np.arange(GAIN_MIN, GAIN_MAX + 1e-9, GAIN_STEP):
        residual = abs(_corr(_grad(_unblend(box, tpl, float(gain)).mean(2)), gt))
        if residual < best[0]:
            best = (residual, float(gain))
    return round(best[1], 2), best[0]


def apply_to_array(img: np.ndarray, margin_right: int, margin_bottom: int,
                   size: int, gain: float | None) -> tuple[np.ndarray, float, float]:
    """Un-blend in memory. Returns (result, gain used, leftover correlation)."""
    variant = VARIANT_FOR_SIZE.get(size)
    tpl = locator.load_templates().get(variant or "")
    if tpl is None or tpl.shape[0] != size:
        raise ValueError(f"Không có alpha template cho cỡ logo {size}px")

    height, width = img.shape[:2]
    x, y = width - margin_right - size, height - margin_bottom - size
    if x < 0 or y < 0 or x + size > width or y + size > height:
        raise ValueError(
            f"Vị trí lề {margin_right}/{margin_bottom} + logo {size}px "
            f"nằm ngoài ảnh {width}×{height}"
        )

    box = img[y:y + size, x:x + size]
    if gain is None:
        gain, residual = pick_gain(box, tpl)
    else:
        residual = abs(_corr(_grad(_unblend(box, tpl, gain).mean(2)), _grad(tpl)))

    out = img.copy()
    out[y:y + size, x:x + size] = _unblend(box, tpl, gain)
    return out, gain, residual


def remove_forced(src: Path, dst: Path, margin_right: int, margin_bottom: int,
                  size: int, gain: float | None = None) -> dict:
    """Un-blend the logo box unconditionally. Raises ValueError if it can't."""
    img = np.asarray(Image.open(src).convert("RGB"), dtype=np.float64)
    out, gain, residual = apply_to_array(img, margin_right, margin_bottom, size, gain)
    height, width = img.shape[:2]
    x, y = width - margin_right - size, height - margin_bottom - size
    changed = int(np.any(np.rint(out) != np.rint(img), axis=2).sum())

    dst.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.rint(out).astype(np.uint8)).save(dst)
    return {
        "applied": True, "forced": True,
        "position": {"x": x, "y": y, "width": size, "height": size},
        "alphaGain": gain, "residual": round(residual, 4),
        "changedPixels": changed, "variant": VARIANT_FOR_SIZE.get(size),
        "marginRight": margin_right, "marginBottom": margin_bottom,
    }
