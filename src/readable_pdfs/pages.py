"""Rasterize PDF pages at the exact size Claude will process them, so returned pixel boxes map 1:1."""

from __future__ import annotations

import math
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image

# High-resolution tier (Claude 4.7 and later).
MAX_EDGE = 2576
MAX_TOKENS = 4784


def resized_size(width: int, height: int, max_edge: int = MAX_EDGE, max_tokens: int = MAX_TOKENS) -> tuple[int, int]:
    """The size Claude resizes an image to (from the Claude vision-coordinates docs)."""
    def fits(w, h):
        return (math.ceil(w / 28) * 28 <= max_edge and math.ceil(h / 28) * 28 <= max_edge
                and math.ceil(w / 28) * math.ceil(h / 28) <= max_tokens)
    if fits(width, height):
        return width, height
    if height > width:
        h, w = resized_size(height, width, max_edge, max_tokens)
        return w, h
    aspect = width / height
    lo, hi = 1, width
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect), 1)):
            lo = mid
        else:
            hi = mid
    return lo, max(round(lo / aspect), 1)


def render_pages(pdf_path: Path, out_dir: Path, dpi: int = 220) -> list[dict]:
    """Render every page twice: a hi-res PNG for figure crops and a model-sized PNG for Claude.

    Returns one dict per page: {page, hires, model, model_size, text}.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf = pdfium.PdfDocument(str(pdf_path))
    pages = []
    for i in range(len(pdf)):
        page = pdf[i]
        img = page.render(scale=dpi / 72).to_pil().convert("RGB")
        hires = out_dir / f"page{i + 1:03d}.png"
        img.save(hires)
        w, h = resized_size(*img.size)
        model_img = img.resize((w, h), Image.LANCZOS)
        model_path = out_dir / f"page{i + 1:03d}.model.png"
        model_img.save(model_path)
        text = page.get_textpage().get_text_range() or ""
        pages.append({"page": i + 1, "hires": hires, "model": model_path,
                      "model_size": [w, h], "text": text.strip()})
    return pages


def crop_figure(hires_path: Path, model_size: list[int], bbox: list[float] | None, out_path: Path,
                pad: float = 0.005) -> Path:
    """Crop bbox (in model-image pixels) from the hi-res page. Falls back to the whole page if bbox is bad."""
    img = Image.open(hires_path)
    W, H = img.size
    mw, mh = model_size
    box = None
    if bbox and len(bbox) == 4:
        x0, y0, x1, y1 = bbox
        x0, x1 = sorted((max(0, min(x0, mw)), max(0, min(x1, mw))))
        y0, y1 = sorted((max(0, min(y0, mh)), max(0, min(y1, mh))))
        if (x1 - x0) > 0.05 * mw and (y1 - y0) > 0.03 * mh:
            sx, sy = W / mw, H / mh
            px, py = pad * W, pad * H
            box = (max(0, x0 * sx - px), max(0, y0 * sy - py), min(W, x1 * sx + px), min(H, y1 * sy + py))
    (img.crop(tuple(int(v) for v in box)) if box else img).save(out_path)
    return out_path
