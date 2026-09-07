"""Removal fallback for watermarks the upstream size catalog does not cover.

Gemini occasionally ships a render whose logo margin is not in the engine's
catalog (seen in the wild: a 48 px logo at margin 73 on a 1376x768 render). The
engine probes only catalogued positions, so it reports "no watermark detected"
even when the logo is obvious.

Rather than reimplement the reverse-alpha-blending maths — and inherit none of
the engine's gain search, validation and repair stages — this shifts the picture
so the logo lands exactly on a position the engine *does* probe, lets the real
engine do the removal, then shifts the cleaned pixels back. The shift is a plain
np.roll, so it is exactly invertible; only the pixels the engine actually changed
are copied back into the original image.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

import locator

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

# Keep the wrap-around seam this far away from the box the engine will analyse.
SEAM_CLEARANCE = 24


def _run_cli(node: str, cli: Path, backend: Path, src: Path, dst: Path) -> dict | None:
    proc = subprocess.run(
        [node, str(cli), "remove", str(src), "--output", str(dst),
         "--overwrite", "--json"],
        cwd=str(backend), capture_output=True, text=True,
        encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=300,
    )
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return None


def _rank_targets(cand: locator.Candidate, searched: list[dict],
                  width: int, height: int) -> list[tuple[int, int, dict]]:
    """Shifts that land `cand` on a probed position, safest ordering first."""
    out = []
    for t in searched:
        if t.get("logoSize") != cand.size:
            continue
        dx, dy = cand.x - t["x"], cand.y - t["y"]
        if dx == 0 and dy == 0:
            continue  # the engine already looked exactly here

        # np.roll puts the seam at width-dx when dx > 0 (i.e. on the right,
        # possibly across the box) and at -dx when dx < 0 (on the far left).
        seam_x = (width - dx) if dx > 0 else -dx
        seam_y = (height - dy) if dy > 0 else -dy
        clear_x = min(abs(seam_x - t["x"]), abs(seam_x - (t["x"] + cand.size)))
        clear_y = min(abs(seam_y - t["y"]), abs(seam_y - (t["y"] + cand.size)))
        if min(clear_x, clear_y) < SEAM_CLEARANCE:
            continue
        out.append((abs(dx) + abs(dy), (dx, dy), t))
    out.sort(key=lambda r: r[0])
    return [(d[0], d[1], t) for _, d, t in out]


def _attempt(node: str, cli: Path, backend: Path, original: np.ndarray,
             dx: int, dy: int, target: dict, dst: Path,
             tmp_in: Path, tmp_out: Path, strict: bool = False) -> dict | None:
    """Shift, let the engine work, shift back, patch only what it changed."""
    shifted = np.roll(original, shift=(-dy, -dx), axis=(0, 1))
    Image.fromarray(shifted).save(tmp_in)

    payload = _run_cli(node, cli, backend, tmp_in, tmp_out)
    meta = (payload or {}).get("meta") or {}
    if not meta.get("applied") or not tmp_out.exists():
        return None

    # The engine happily finds something at *its* catalogued spots. Only trust a
    # hit that landed where we aimed, otherwise it cleaned an unrelated patch.
    pos = meta.get("position") or {}
    if abs(pos.get("x", -10 ** 6) - target["x"]) > 4 or \
            abs(pos.get("y", -10 ** 6) - target["y"]) > 4:
        return None

    # A blind sweep will eventually talk the engine into "removing" ordinary
    # picture detail. Measured against known-clean ground truth, every such bad
    # accept had imperfections.detected set while a true removal did not, so
    # that flag is the gate: refuse rather than damage the image.
    if strict:
        imperfections = ((meta.get("qualitySignals") or {})
                         .get("imperfections") or {})
        if imperfections.get("detected"):
            return None

    cleaned = np.asarray(Image.open(tmp_out).convert("RGB"))
    if cleaned.shape != shifted.shape:
        return None
    restored = np.roll(cleaned, shift=(dy, dx), axis=(0, 1))

    changed = np.any(restored != original, axis=2)
    ys, xs = np.nonzero(changed)
    if len(xs) == 0:
        return None

    out = original.copy()
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    out[y0:y1, x0:x1] = restored[y0:y1, x0:x1]

    dst.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(out).save(dst)
    meta["shiftedBy"] = {"dx": -dx, "dy": -dy}
    meta["patchedRegion"] = {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}
    return meta


# Share of the logo's footprint a genuine removal repaints. Measured: a real hit
# covers ~44%, while the engine's false positives on flat artwork repaint a
# ~5% sliver of unrelated detail.
MIN_TEMPLATE_COVERAGE = 0.18


def looks_like_real_removal(src: Path, out: Path, position: dict) -> bool:
    """Did the engine repaint the logo, or just nibble at unrelated detail?

    On pale, flat artwork the engine will confidently "remove" a watermark that
    was never there — same applied/quality/confidence values as a true hit, so
    its own metadata cannot be used to tell them apart. What does separate them
    is *what* changed: a real removal repaints the logo's whole footprint.
    """
    size = position.get("width") or position.get("height")
    x, y = position.get("x"), position.get("y")
    if not size or x is None or y is None:
        return True  # nothing to check against; leave the result alone

    tpl = locator.load_templates().get(str(size))
    if tpl is None or tpl.shape[0] != size:
        return True

    try:
        before = np.asarray(Image.open(src).convert("RGB"), dtype=np.int16)
        after = np.asarray(Image.open(out).convert("RGB"), dtype=np.int16)
    except (OSError, ValueError):
        return True
    if before.shape != after.shape:
        return True

    height, width = before.shape[:2]
    if not (0 <= y and y + size <= height and 0 <= x and x + size <= width):
        return True

    changed = np.any(before[y:y + size, x:x + size] !=
                     after[y:y + size, x:x + size], axis=2)
    footprint = int((tpl > 0).sum())
    if footprint == 0:
        return True
    return changed.sum() / footprint >= MIN_TEMPLATE_COVERAGE


def _sweep_order(hints: list[int], lo: int, hi: int) -> list[int]:
    """Margins to try, nearest to the locator's guesses first."""
    margins = [m for m in range(lo, hi + 1) if m not in locator.KNOWN_MARGINS]
    if hints:
        margins.sort(key=lambda m: min(abs(m - h) for h in hints))
    return margins


def try_shifted_removal(node: str, cli: Path, backend: Path, src: Path,
                        dst: Path, searched: list[dict],
                        sweep_budget: int = 20) -> dict | None:
    """Returns engine meta (plus 'shiftedBy'/'foundAt') on success, else None.

    Two passes. First the confident matched-filter hits, which is instant and
    covers a logo sitting on anything textured. If the logo is faint — a pale
    illustration, where the blend barely changes the pixels — the filter cannot
    tell it from ordinary picture detail, so the second pass simply sweeps
    plausible margins and lets the engine's own validator be the judge. The
    engine refuses clean images, which is what makes the sweep safe.
    """
    original = np.asarray(Image.open(src).convert("RGB"))
    height, width = original.shape[:2]
    candidates = locator.novel_candidates(src, topk=4)

    with tempfile.TemporaryDirectory(prefix="gwr_shift_") as tmp:
        tmp_in, tmp_out = Path(tmp) / "shifted.png", Path(tmp) / "shifted_clean.png"

        # Pass 1 — trust the matched filter.
        for cand in candidates:
            if cand.score < 0.55:
                continue
            for dx, dy, target in _rank_targets(cand, searched, width, height):
                meta = _attempt(node, cli, backend, original, dx, dy, target,
                                dst, tmp_in, tmp_out)
                if meta:
                    meta["foundAt"] = {
                        "x": cand.x, "y": cand.y, "size": cand.size,
                        "score": round(cand.score, 3), "how": "đối sánh mẫu",
                        "marginRight": width - cand.x - cand.size,
                        "marginBottom": height - cand.y - cand.size,
                    }
                    return meta

        # Pass 2 — sweep margins, engine decides.
        if sweep_budget <= 0:
            return None
        hints = [width - c.x - c.size for c in candidates] + \
                [height - c.y - c.size for c in candidates]
        sizes = sorted({t["logoSize"] for t in searched} or {48})
        spent = 0
        for margin in _sweep_order(hints, 16, 128):
            for size in sizes:
                if spent >= sweep_budget:
                    return None
                x, y = width - margin - size, height - margin - size
                if x < 0 or y < 0:
                    continue
                probe = locator.Candidate(1.0, size, x, y, "sweep")
                ranked = _rank_targets(probe, searched, width, height)
                if not ranked:
                    continue
                dx, dy, target = ranked[0]
                spent += 1
                meta = _attempt(node, cli, backend, original, dx, dy, target,
                                dst, tmp_in, tmp_out, strict=True)
                if meta:
                    meta["foundAt"] = {
                        "x": x, "y": y, "size": size, "score": None,
                        "how": f"quét vét cạn ({spent} lượt thử)",
                        "marginRight": margin, "marginBottom": margin,
                    }
                    return meta
    return None
