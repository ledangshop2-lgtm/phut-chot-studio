"""Find a Gemini watermark that sits outside the upstream size catalog.

The upstream engine only probes the handful of (logo size, margin) pairs Gemini
is known to use. When a render uses a margin that is not in that catalog the
detector never looks at the right pixels and reports "no watermark detected",
even though the logo is plainly visible.

This module locates the logo by matched filtering against the engine's own alpha
templates, so the caller can shift the image to put the logo on a catalogued
position, let the real engine do the removal, and paste the result back.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.signal import fftconvolve

ALPHA_DIR = Path(__file__).resolve().parent / "backend" / "alpha"

# Catalogued (logo size, margin) pairs the upstream engine already probes.
# A hit at one of these needs no shifting.
KNOWN_MARGINS = (32, 64, 96, 192)


@dataclass(frozen=True)
class Candidate:
    score: float
    size: int
    x: int
    y: int
    variant: str

    def margins(self, width: int, height: int) -> tuple[int, int]:
        return width - self.x - self.size, height - self.y - self.size


def load_templates() -> dict[str, np.ndarray]:
    """Alpha maps exported from the engine (see backend/dump_alpha.mjs)."""
    out: dict[str, np.ndarray] = {}
    for name, size in (("48", 48), ("96", 96), ("36-v2", 36), ("96-20260520", 96)):
        f = ALPHA_DIR / f"alpha_{name}.f32"
        if f.exists():
            out[name] = np.fromfile(f, dtype=np.float32).reshape(size, size)
    return out


# A flat area has no meaningful correlation: dividing by its ~zero variance
# manufactures scores near (or above) 1.0 out of rounding noise. White-paper
# illustrations are full of such areas, so both guards below are load-bearing.
MIN_LOCAL_STD = 2.0      # luminance levels
MIN_LOGO_CONTRAST = 3.0  # how much brighter the logo strokes must be


def _score(region: np.ndarray, tpl: np.ndarray) -> np.ndarray:
    """Matched-filter score of `tpl` at every position in `region`."""
    k = tpl.shape[0]
    n = k * k
    t = tpl - tpl.mean()
    tnorm = float(np.sqrt((t * t).sum()))
    shape = (region.shape[0] - k + 1, region.shape[1] - k + 1)
    if tnorm < 1e-9 or shape[0] <= 0 or shape[1] <= 0:
        return np.zeros(shape)

    ones = np.ones((k, k))
    num = fftconvolve(region, t[::-1, ::-1], mode="valid")   # correlation
    s1 = fftconvolve(region, ones, mode="valid")
    s2 = fftconvolve(region * region, ones, mode="valid")
    var = np.maximum(s2 - (s1 * s1) / n, 0.0)

    with np.errstate(divide="ignore", invalid="ignore"):
        ncc = np.where(var > 1e-9, num / (np.sqrt(var) * tnorm), 0.0)
    ncc = np.clip(np.nan_to_num(ncc), -1.0, 1.0)

    # A watermark is a *brightening* shaped like the logo, so the strokes must
    # actually sit above the surrounding pixels by a visible margin.
    stroke = (tpl > 0.30).astype(float)
    paper = (tpl < 0.05).astype(float)
    if stroke.sum() < 1 or paper.sum() < 1:
        return np.zeros(shape)
    stroke_mean = fftconvolve(region, stroke[::-1, ::-1], mode="valid") / stroke.sum()
    paper_mean = fftconvolve(region, paper[::-1, ::-1], mode="valid") / paper.sum()
    contrast = stroke_mean - paper_mean

    local_std = np.sqrt(var / n)
    ok = (local_std >= MIN_LOCAL_STD) & (contrast >= MIN_LOGO_CONTRAST)
    return np.where(ok, ncc, 0.0)


def locate(path: str | Path, span: int = 280, topk: int = 8) -> tuple[list[Candidate], int, int]:
    """Rank likely watermark boxes in the bottom-right corner, best first."""
    im = Image.open(path).convert("RGB")
    lum = np.asarray(im, dtype=np.float64).mean(2)
    height, width = lum.shape

    found: list[Candidate] = []
    for variant, tpl in load_templates().items():
        size = tpl.shape[0]
        if size + 4 > min(height, width):
            continue
        y0 = max(0, height - span - size)
        x0 = max(0, width - span - size)
        region = lum[y0:, x0:]
        scores = _score(region, tpl)
        # A white logo brightens what is under it, so only positive peaks matter.
        flat = scores.ravel()
        for idx in np.argsort(flat)[::-1][:60]:
            yy, xx = divmod(int(idx), scores.shape[1])
            found.append(Candidate(float(flat[idx]), size, x0 + xx, y0 + yy, variant))

    found.sort(key=lambda c: -c.score)
    picked: list[Candidate] = []
    for c in found:
        if any(p.size == c.size and abs(p.x - c.x) < c.size // 3
               and abs(p.y - c.y) < c.size // 3 for p in picked):
            continue
        picked.append(c)
        if len(picked) >= topk:
            break
    return picked, width, height


def novel_candidates(path: str | Path, topk: int = 8) -> list[Candidate]:
    """Candidates whose margins the upstream engine does *not* already probe."""
    picked, w, h = locate(path, topk=topk * 3)
    out = []
    for c in picked:
        mr, mb = c.margins(w, h)
        if mr in KNOWN_MARGINS and mb in KNOWN_MARGINS:
            continue  # engine already looked here and said no
        if mr < 0 or mb < 0:
            continue
        out.append(c)
        if len(out) >= topk:
            break
    return out


if __name__ == "__main__":
    import sys

    for f in sys.argv[1:]:
        picked, w, h = locate(f)
        print(f"\n=== {Path(f).name}  {w}x{h}")
        for c in picked:
            mr, mb = c.margins(w, h)
            print(f"  r={c.score:.3f} {c.variant:<12} size={c.size} "
                  f"at ({c.x},{c.y})  marginR={mr} marginB={mb}")
