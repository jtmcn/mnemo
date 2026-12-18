"""Cut a figure into enlarged rows of music, one image per system."""

from io import BytesIO
from itertools import pairwise

import numpy as np
from numpy.typing import NDArray
from PIL import Image

SCALE = 3
MAX_EDGE = 1568
MAX_PIXELS = 40_000_000  # enlarged image for staff detection
LINE_RUN = 0.45
LINE_RUN_RETRY = 0.20
DARK = 140
JOIN = 0.9  # share of the gap a barline must span to join two staves


def _flat(im: Image.Image) -> Image.Image:
    """Greyscale or RGB without palette, CMYK or alpha, which PNG or the scan can't take."""
    if im.mode in ("P", "PA", "RGBa", "La", "LA", "RGBA"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, "white")
        im = Image.alpha_composite(bg, im)
    return im if im.mode in ("L", "RGB") else im.convert("RGB")


def _png(im: Image.Image) -> bytes:
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _capped(im: Image.Image) -> Image.Image:
    long_edge = max(im.size)
    if long_edge <= MAX_EDGE:
        return im
    k = MAX_EDGE / long_edge
    size = (max(1, round(im.width * k)), max(1, round(im.height * k)))
    return im.resize(size, Image.Resampling.LANCZOS)


def fit(data: bytes) -> bytes:
    """The original image as PNG, scaled down to the cap if larger."""
    return _png(_capped(_flat(Image.open(BytesIO(data)))))


def _longest_runs(dark: NDArray[np.bool_]) -> NDArray[np.int64]:
    run = np.zeros(dark.shape[0], dtype=np.int64)
    best = np.zeros_like(run)
    for x in range(dark.shape[1]):
        run = (run + 1) * dark[:, x]
        np.maximum(best, run, out=best)
    return best


def _staves(runs: NDArray[np.int64], width: int, frac: float, min_gap: float) -> list[list[float]]:
    lines: list[list[int]] = []
    for y in np.flatnonzero(runs > frac * width).tolist():
        if lines and y - lines[-1][-1] <= 3:
            lines[-1].append(y)
        else:
            lines.append([y])
    ys = [sum(g) / len(g) for g in lines]
    staves: list[list[float]] = []
    i = 0
    while i + 4 < len(ys):
        g = ys[i : i + 5]
        d = [b - a for a, b in pairwise(g)]
        m = sum(d) / 4
        if m > min_gap and all(abs(x - m) <= 0.15 * m + 1 for x in d):
            staves.append(g)
            i += 5
        else:
            i += 1
    return staves


def _joined(dark: NDArray[np.bool_], upper: list[float], lower: list[float]) -> bool:
    top, bottom = int(upper[-1]), int(lower[0])
    if bottom <= top:
        return False
    return bool((dark[top : bottom + 1].mean(axis=0) >= JOIN).any())


def _systems(dark: NDArray[np.bool_], staves: list[list[float]]) -> list[list[list[float]]]:
    systems = [[staves[0]]]
    for prev, cur in pairwise(staves):
        if _joined(dark, prev, cur):
            systems[-1].append(cur)
        else:
            systems.append([cur])
    # Unsure when system sizes differ: one staff per crop beats two systems in one.
    if len({len(s) for s in systems}) > 1:
        return [[s] for s in staves]
    return systems


def figure_rows(data: bytes) -> list[bytes]:
    """PNG bytes, one per system; one per staff if grouping is unsure; none without staves."""
    src = _flat(Image.open(BytesIO(data))).convert("L")
    # 3x unless that passes the pixel budget; never shrink, or thin staff lines fade.
    k = min(SCALE, max(1.0, (MAX_PIXELS / (src.width * src.height)) ** 0.5))
    size = (max(1, round(src.width * k)), max(1, round(src.height * k)))
    big = src.resize(size, Image.Resampling.LANCZOS)
    dark = np.asarray(big) < DARK
    runs = _longest_runs(dark)
    # Staff spacing over 8 px at 3x, whatever scale this image got.
    min_gap = 8 * k / SCALE
    staves = _staves(runs, big.width, LINE_RUN, min_gap)
    retry = _staves(runs, big.width, LINE_RUN_RETRY, min_gap)
    if len(retry) > len(staves):
        staves = retry
    if not staves:
        return []
    rows = []
    for system in _systems(dark, staves):
        half = (system[0][-1] - system[0][0]) / 8
        top = max(0, int(system[0][0] - 12 * half))
        bottom = min(big.height, int(system[-1][-1] + 9 * half) + 1)
        rows.append(_png(_capped(big.crop((0, top, big.width, bottom)))))
    return rows
