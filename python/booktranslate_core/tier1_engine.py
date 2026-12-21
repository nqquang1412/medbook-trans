"""Dual-Mode Tier-1 Figure Localization Engine for MedBook Studio.

Supports both discriminated-union modes defined in ``tier1_spec.v1.schema.json``:
  1. ``source.type == "pdf_vector"`` (``coord_mode == "pdf_pt"``):
     - Non-destructive transparent vector redaction (``fill=False`` with
       ``PDF_REDACT_IMAGE_NONE`` and ``PDF_REDACT_LINE_ART_NONE``) when
       ``label["fill"] is None``, preserving 100% of vector line-art, borders,
       and arrows.
     - Background patch strategies: ``#rrggbb``, ``auto_vgrad``,
       ``auto_vgrad_dark``, ``shape_vgrad``, ``shape_vgrad_dark``, and
       ``shape_flat:#rrggbb``.
     - Rich HTML labels via ``html_vi`` (``page.insert_htmlbox``) and plain /
       multi-line / rotated labels via ``text_vi``.
     - Clipped render at ``target_dpi`` (default 300) with exact ``pdf_pt -> px``
       scale ``(x1 - x0) * dpi / 72``.
  2. ``source.type == "raster_png"`` (``coord_mode in ("px", "norm")``):
     - Strictly forbids ``fill=None`` (enforced by JSON Schema and runtime guard).
     - Background fill strategies: ``#rrggbb``, ``auto`` / ``sample`` (median
       border sampling resilient to adjacent dark anatomical outlines),
       ``auto_vgrad``, and ``none``.
     - Multi-strip ``redact_bboxes`` / ``redact_bbox`` with default ``pad=0.0``,
       rotation (``angle`` / ``dir``), and auto-shrink to fit ``max_width`` / box.

Medical Publishing Invariants (enforced in BOTH modes):
  - Strictly Windows TrueType Vietnamese fonts (``arial*.ttf`` / ``segoeui*.ttf``);
    ZERO Noto fallback (verified via ``doc.get_page_fonts()``).
  - Strictly 3-channel sRGB output PNG (``mode == "RGB"``, 0 alpha, 0 CMYK).
  - Never modifies source PDFs or source assets on disk.
"""

from __future__ import annotations

from collections import deque
from functools import lru_cache
import io
import json
import math
from pathlib import Path
from typing import Any

import jsonschema
import pymupdf
from PIL import Image

from booktranslate_core.models import SCHEMAS_DIR, TIER1_SPEC_SCHEMA

WINDOWS_FONTS_DIR = Path(r"C:\Windows\Fonts")

FONT_FAMILIES: dict[str, dict[tuple[bool, bool], tuple[str, str]]] = {
    "arial": {
        (False, False): (str(WINDOWS_FONTS_DIR / "arial.ttf"), "t1ar"),
        (True, False): (str(WINDOWS_FONTS_DIR / "arialbd.ttf"), "t1ab"),
        (False, True): (str(WINDOWS_FONTS_DIR / "ariali.ttf"), "t1ai"),
        (True, True): (str(WINDOWS_FONTS_DIR / "arialbi.ttf"), "t1abi"),
    },
    "segoe": {
        (False, False): (str(WINDOWS_FONTS_DIR / "segoeui.ttf"), "t1sr"),
        (True, False): (str(WINDOWS_FONTS_DIR / "segoeuib.ttf"), "t1sb"),
        (False, True): (str(WINDOWS_FONTS_DIR / "segoeuii.ttf"), "t1si"),
        (True, True): (str(WINDOWS_FONTS_DIR / "segoeuiz.ttf"), "t1sbi"),
    },
}

MIN_FONT_SIZE_PT = 4.0
DEFAULT_RASTER_PAGE_WIDTH_PT = 456.0


@lru_cache(maxsize=2)
def _get_tier1_validator() -> jsonschema.Draft202012Validator:
    schema_path = SCHEMAS_DIR / TIER1_SPEC_SCHEMA
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def validate_tier1_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Validates a Tier-1 figure spec against ``tier1_spec.v1.schema.json``."""
    _get_tier1_validator().validate(spec)
    return spec


def _hex_to_rgb01(hex_color: str) -> tuple[float, float, float]:
    s = hex_color.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return (1.0, 1.0, 1.0)
    return (
        int(s[0:2], 16) / 255.0,
        int(s[2:4], 16) / 255.0,
        int(s[4:6], 16) / 255.0,
    )


def _resolve_font(family: str | None, bold: bool, italic: bool) -> tuple[str, str]:
    fam_raw = str(family or "arial").strip().lower()
    fam_key = "segoe" if fam_raw in ("segoe", "segoeui", "segoe ui") else "arial"
    fontfile, fname = FONT_FAMILIES[fam_key][(bool(bold), bool(italic))]
    if Path(fontfile).is_file():
        return fontfile, fname
    fallback_file, fallback_name = FONT_FAMILIES["arial"][(False, False)]
    if not Path(fallback_file).is_file():
        raise FileNotFoundError(
            f"Required Windows TrueType font missing: {fontfile} (fallback {fallback_file})"
        )
    return fallback_file, fallback_name


def _build_htmlbox_css() -> str:
    sym_rule = ""
    if (WINDOWS_FONTS_DIR / "seguisym.ttf").is_file():
        sym_rule = (
            "@font-face { font-family: 'Tier1Sym'; src: url('seguisym.ttf'); "
            "font-weight: normal; font-style: normal; }\n"
            "@font-face { font-family: 'Tier1Sym'; src: url('seguisym.ttf'); "
            "font-weight: bold; font-style: normal; }\n"
        )
    return (
        "@font-face { font-family: 'Tier1Arial'; src: url('arial.ttf'); font-weight: normal; font-style: normal; }\n"
        "@font-face { font-family: 'Tier1Arial'; src: url('arialbd.ttf'); font-weight: bold; font-style: normal; }\n"
        "@font-face { font-family: 'Tier1Arial'; src: url('ariali.ttf'); font-weight: normal; font-style: italic; }\n"
        "@font-face { font-family: 'Tier1Arial'; src: url('arialbi.ttf'); font-weight: bold; font-style: italic; }\n"
        "@font-face { font-family: 'Tier1Segoe'; src: url('segoeui.ttf'); font-weight: normal; font-style: normal; }\n"
        "@font-face { font-family: 'Tier1Segoe'; src: url('segoeuib.ttf'); font-weight: bold; font-style: normal; }\n"
        "@font-face { font-family: 'Tier1Segoe'; src: url('segoeuii.ttf'); font-weight: normal; font-style: italic; }\n"
        "@font-face { font-family: 'Tier1Segoe'; src: url('segoeuiz.ttf'); font-weight: bold; font-style: italic; }\n"
        f"{sym_rule}"
        "* { box-sizing: border-box; margin: 0; padding: 0; }\n"
        "body, div, p, span, b, strong, i, em, ul, li { background: transparent; }\n"
        "p { margin: 0 0 1.4pt 0; }\n"
        "p:last-child { margin-bottom: 0; }\n"
        "ul { margin: 0; padding-left: 7.5pt; list-style-type: disc; }\n"
        "li { margin: 0 0 1.2pt 0; }\n"
        "li:last-child { margin-bottom: 0; }\n"
        "sub, sup { font-size: 72%; line-height: 0; }\n"
    )


def _resolve_angle_deg(angle: float | None, dir_val: Any) -> float:
    if angle is not None:
        return float(angle) % 360.0
    if dir_val is None:
        return 0.0
    if isinstance(dir_val, str):
        token = dir_val.strip().lower()
        if token in ("ltr", "horizontal"):
            return 0.0
        if token == "rtl":
            return 180.0
        if token in ("ttb", "vertical"):
            return 270.0
        if token == "btt":
            return 90.0
        return 0.0
    if isinstance(dir_val, (list, tuple)) and len(dir_val) == 2:
        dx, dy = float(dir_val[0]), float(dir_val[1])
        if abs(dx) < 1e-9 and abs(dy) < 1e-9:
            return 0.0
        return math.degrees(math.atan2(-dy, dx)) % 360.0
    return 0.0


def _rect_from_bbox4(bb: list[float] | tuple[float, ...]) -> pymupdf.Rect:
    x0, y0, x1, y1 = float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    return pymupdf.Rect(x0, y0, x1, y1)


def _expand_rect(r: pymupdf.Rect, pad: float) -> pymupdf.Rect:
    if pad == 0.0:
        return r
    return pymupdf.Rect(r.x0 - pad, r.y0 - pad, r.x1 + pad, r.y1 + pad)


def _label_redact_bboxes(label: dict[str, Any]) -> list[list[float]]:
    multi = label.get("redact_bboxes")
    if isinstance(multi, list) and len(multi) > 0:
        return [list(bb) for bb in multi]
    single = label.get("redact_bbox")
    if single is not None:
        return [list(single)]
    return [list(label["bbox"])]


def _count_noto_fonts(doc: pymupdf.Document, page_index: int) -> int:
    fonts = doc.get_page_fonts(page_index, full=True)
    return sum(
        1
        for f in fonts
        if "noto" in str(f[3]).lower() or "noto" in str(f[4]).lower()
    )


def _build_vgrad_patch_png(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    dark_bg: bool = False,
) -> tuple[pymupdf.Rect, bytes] | None:
    """Sample per-scanline vertical background gradient on a PDF page region."""
    clip_r = rect & page.rect
    if clip_r.is_empty or clip_r.width <= 1.0 or clip_r.height <= 1.0:
        return None
    pix = page.get_pixmap(clip=clip_r, dpi=200, colorspace=pymupdf.csRGB, alpha=False)
    w, h, n = pix.width, pix.height, pix.n
    if w < 2 or h < 2:
        return None
    raw = pix.samples
    stride = w * n

    row_rgbs: list[tuple[int, int, int]] = []
    for y in range(h):
        base = y * stride
        pixels = []
        for x in range(w):
            off = base + x * n
            rv, gv, bv = raw[off], raw[off + 1], raw[off + 2]
            lum = 299 * rv + 587 * gv + 114 * bv
            pixels.append((lum, rv, gv, bv))
        pixels.sort(key=lambda t: t[0])
        if dark_bg:
            lo, hi = int(w * 0.05), max(int(w * 0.05) + 1, int(w * 0.40))
        else:
            lo, hi = int(w * 0.60), max(int(w * 0.60) + 1, int(w * 0.95))
        sub = pixels[lo:hi]
        m = len(sub)
        row_rgbs.append(
            (
                sorted(p[1] for p in sub)[m // 2],
                sorted(p[2] for p in sub)[m // 2],
                sorted(p[3] for p in sub)[m // 2],
            )
        )

    med_rgbs: list[tuple[int, int, int]] = []
    for y in range(h):
        y0, y1 = max(0, y - 3), min(h, y + 4)
        win = row_rgbs[y0:y1]
        mw = len(win)
        med_rgbs.append(
            (
                sorted(p[0] for p in win)[mw // 2],
                sorted(p[1] for p in win)[mw // 2],
                sorted(p[2] for p in win)[mw // 2],
            )
        )

    smooth_rgbs: list[tuple[int, int, int]] = []
    for y in range(h):
        y0, y1 = max(0, y - 2), min(h, y + 3)
        win = med_rgbs[y0:y1]
        mw = len(win)
        smooth_rgbs.append(
            (
                int(round(sum(p[0] for p in win) / mw)),
                int(round(sum(p[1] for p in win) / mw)),
                int(round(sum(p[2] for p in win) / mw)),
            )
        )

    strip = Image.new("RGB", (1, h))
    strip.putdata(smooth_rgbs)
    buf = io.BytesIO()
    strip.save(buf, format="PNG")
    return clip_r, buf.getvalue()


def _build_shape_masked_patch_png(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    dark_bg: bool = False,
    flat_hex: str | None = None,
    inset_pt: float = 2.0,
) -> tuple[pymupdf.Rect, bytes] | None:
    """Build border-preserving shape-aware RGBA patch strictly inside a box.

    Samples an expanded window around ``clip_r`` so surrounding white background is
    visible even when ``redact_bbox`` coincides exactly with colored box borders or
    rounded corners, seeds flush sample boundaries into distance erosion, and crops
    the final RGBA patch back to ``clip_r`` for 1:1 alignment.
    """
    clip_r = rect & page.rect
    if clip_r.is_empty or clip_r.width <= 2.0 or clip_r.height <= 2.0:
        return None

    dpi = 250
    margin_pt = max(3.0, inset_pt + 1.0)
    sample_r = _expand_rect(clip_r, margin_pt) & page.rect
    if sample_r.is_empty or sample_r.width <= 2.0 or sample_r.height <= 2.0:
        return None

    pix = page.get_pixmap(clip=sample_r, dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    w, h, n = pix.width, pix.height, pix.n
    if w < 6 or h < 6:
        return None
    raw = pix.samples
    stride = w * n

    # 1. Exterior-traversable pixels: pure white background or neutral gray/black borders
    ext_cand = bytearray(w * h)
    for y in range(h):
        base = y * stride
        row_off = y * w
        for x in range(w):
            off = base + x * n
            rv, gv, bv = raw[off], raw[off + 1], raw[off + 2]
            mn = rv if rv < gv else gv
            if bv < mn:
                mn = bv
            mx = rv if rv > gv else gv
            if bv > mx:
                mx = bv
            if mn > 232 or (mx - mn) < 22:
                ext_cand[row_off + x] = 1

    # 2. 4-connected flood fill from outer perimeter
    ext = bytearray(w * h)
    q: deque[int] = deque()
    for x in range(w):
        if ext_cand[x]:
            ext[x] = 1
            q.append(x)
        bi = (h - 1) * w + x
        if ext_cand[bi]:
            ext[bi] = 1
            q.append(bi)
    for y in range(1, h - 1):
        li = y * w
        if ext_cand[li] and not ext[li]:
            ext[li] = 1
            q.append(li)
        ri = li + w - 1
        if ext_cand[ri] and not ext[ri]:
            ext[ri] = 1
            q.append(ri)

    while q:
        idx = q.popleft()
        x = idx % w
        y = idx // w
        if x > 0 and not ext[idx - 1] and ext_cand[idx - 1]:
            ext[idx - 1] = 1
            q.append(idx - 1)
        if x + 1 < w and not ext[idx + 1] and ext_cand[idx + 1]:
            ext[idx + 1] = 1
            q.append(idx + 1)
        if y > 0 and not ext[idx - w] and ext_cand[idx - w]:
            ext[idx - w] = 1
            q.append(idx - w)
        if y + 1 < h and not ext[idx + w] and ext_cand[idx + w]:
            ext[idx + w] = 1
            q.append(idx + w)

    # 3. Largest connected interior component
    vis = bytearray(w * h)
    best_comp: list[int] = []
    for i in range(w * h):
        if ext[i] or vis[i]:
            continue
        comp: list[int] = []
        vis[i] = 1
        cq: deque[int] = deque([i])
        while cq:
            ci = cq.popleft()
            comp.append(ci)
            cx = ci % w
            cy = ci // w
            if cx > 0 and not ext[ci - 1] and not vis[ci - 1]:
                vis[ci - 1] = 1
                cq.append(ci - 1)
            if cx + 1 < w and not ext[ci + 1] and not vis[ci + 1]:
                vis[ci + 1] = 1
                cq.append(ci + 1)
            if cy > 0 and not ext[ci - w] and not vis[ci - w]:
                vis[ci - w] = 1
                cq.append(ci - w)
            if cy + 1 < h and not ext[ci + w] and not vis[ci + w]:
                vis[ci + w] = 1
                cq.append(ci + w)
        if len(comp) > len(best_comp):
            best_comp = comp

    if len(best_comp) < 25:
        return None

    # 4. Manhattan distance erosion from exterior to protect borders/corners
    inside = bytearray(w * h)
    for ci in best_comp:
        inside[ci] = 1

    inset_px = max(1, int(round(inset_pt * dpi / 72.0)))
    dist = [-1] * (w * h)
    dq: deque[int] = deque()
    for i in range(w * h):
        if not inside[i]:
            dist[i] = 0
            dq.append(i)
    # Seed perimeter pixels of sample_r still marked inside (e.g. box flush against
    # page edge or touching another colored region) at dist=1 so inset_pt border
    # protection always applies even when exterior white pixels are absent.
    for x in range(w):
        for idx in (x, (h - 1) * w + x):
            if inside[idx] and dist[idx] < 0:
                dist[idx] = 1
                dq.append(idx)
    for y in range(1, h - 1):
        row_off = y * w
        for idx in (row_off, row_off + w - 1):
            if inside[idx] and dist[idx] < 0:
                dist[idx] = 1
                dq.append(idx)

    while dq:
        ci = dq.popleft()
        cd = dist[ci]
        if cd >= inset_px + 2:
            continue
        cx = ci % w
        cy = ci // w
        nd = cd + 1
        if cx > 0 and (dist[ci - 1] < 0 or dist[ci - 1] > nd):
            dist[ci - 1] = nd
            dq.append(ci - 1)
        if cx + 1 < w and (dist[ci + 1] < 0 or dist[ci + 1] > nd):
            dist[ci + 1] = nd
            dq.append(ci + 1)
        if cy > 0 and (dist[ci - w] < 0 or dist[ci - w] > nd):
            dist[ci - w] = nd
            dq.append(ci - w)
        if cy + 1 < h and (dist[ci + w] < 0 or dist[ci + w] > nd):
            dist[ci + w] = nd
            dq.append(ci + w)

    # 5. Per-scanline RGB interior sampling or flat hex
    if flat_hex:
        s = flat_hex.strip().lstrip("#")
        fr, fg, fb = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
        smooth_rgbs: list[tuple[int, int, int]] = [(fr, fg, fb)] * h
    else:
        row_rgbs: list[tuple[int, int, int] | None] = [None] * h
        for y in range(h):
            base = y * stride
            row_off = y * w
            pixels = []
            for x in range(w):
                d_cur = dist[row_off + x]
                if inside[row_off + x] and (d_cur < 0 or d_cur >= inset_px):
                    off = base + x * n
                    rv, gv, bv = raw[off], raw[off + 1], raw[off + 2]
                    lum = 299 * rv + 587 * gv + 114 * bv
                    pixels.append((lum, rv, gv, bv))
            if len(pixels) >= 4:
                pixels.sort(key=lambda t: t[0])
                pw = len(pixels)
                if dark_bg:
                    lo, hi = int(pw * 0.05), max(int(pw * 0.05) + 1, int(pw * 0.40))
                else:
                    lo, hi = int(pw * 0.60), max(int(pw * 0.60) + 1, int(pw * 0.95))
                sub = pixels[lo:hi]
                m = len(sub)
                row_rgbs[y] = (
                    sorted(p[1] for p in sub)[m // 2],
                    sorted(p[2] for p in sub)[m // 2],
                    sorted(p[3] for p in sub)[m // 2],
                )
        valid_ys = [y for y in range(h) if row_rgbs[y] is not None]
        if not valid_ys:
            return None
        first_v, last_v = valid_ys[0], valid_ys[-1]
        for y in range(0, first_v):
            row_rgbs[y] = row_rgbs[first_v]
        for y in range(last_v + 1, h):
            row_rgbs[y] = row_rgbs[last_v]
        for y in range(first_v + 1, last_v):
            if row_rgbs[y] is None:
                row_rgbs[y] = row_rgbs[y - 1]

        med_rgbs: list[tuple[int, int, int]] = []
        for y in range(h):
            y0, y1 = max(0, y - 3), min(h, y + 4)
            win = [row_rgbs[k] for k in range(y0, y1) if row_rgbs[k] is not None]
            mw = len(win)
            med_rgbs.append(
                (
                    sorted(p[0] for p in win)[mw // 2],
                    sorted(p[1] for p in win)[mw // 2],
                    sorted(p[2] for p in win)[mw // 2],
                )
            )
        smooth_rgbs = []
        for y in range(h):
            y0, y1 = max(0, y - 2), min(h, y + 3)
            win = med_rgbs[y0:y1]
            mw = len(win)
            smooth_rgbs.append(
                (
                    int(round(sum(p[0] for p in win) / mw)),
                    int(round(sum(p[1] for p in win) / mw)),
                    int(round(sum(p[2] for p in win) / mw)),
                )
            )

    # 6. Assemble RGBA patch (store smooth bg RGB on alpha=0 too to prevent fringe)
    rgba = bytearray(w * h * 4)
    for y in range(h):
        rc, gc, bc = smooth_rgbs[y]
        row_off = y * w
        for x in range(w):
            idx = row_off + x
            p4 = idx * 4
            rgba[p4] = rc
            rgba[p4 + 1] = gc
            rgba[p4 + 2] = bc
            if not inside[idx]:
                rgba[p4 + 3] = 0
                continue
            dval = dist[idx]
            if dval < 0 or dval >= inset_px:
                rgba[p4 + 3] = 255
            elif dval == inset_px - 1 and inset_px >= 2:
                rgba[p4 + 3] = 160
            else:
                rgba[p4 + 3] = 0

    im = Image.frombytes("RGBA", (w, h), bytes(rgba))
    # Crop from expanded sample_r pixel grid back to exact clip_r bounds
    cx0 = int(round((clip_r.x0 - sample_r.x0) / sample_r.width * w))
    cy0 = int(round((clip_r.y0 - sample_r.y0) / sample_r.height * h))
    cx1 = int(round((clip_r.x1 - sample_r.x0) / sample_r.width * w))
    cy1 = int(round((clip_r.y1 - sample_r.y0) / sample_r.height * h))
    cx0 = max(0, min(w - 1, cx0))
    cy0 = max(0, min(h - 1, cy0))
    cx1 = max(cx0 + 1, min(w, cx1))
    cy1 = max(cy0 + 1, min(h, cy1))
    im_cropped = im.crop((cx0, cy0, cx1, cy1))
    buf = io.BytesIO()
    im_cropped.save(buf, format="PNG")
    return clip_r, buf.getvalue()


def _sample_border_rgb01(
    im: Image.Image,
    box_px: tuple[int, int, int, int],
) -> tuple[float, float, float]:
    """Median border sampling resilient to dark anatomical lines touching one edge."""
    w, h = im.size
    x0 = max(0, min(w - 1, box_px[0]))
    y0 = max(0, min(h - 1, box_px[1]))
    x1 = max(x0 + 1, min(w, box_px[2]))
    y1 = max(y0 + 1, min(h, box_px[3]))
    samples: list[tuple[int, int, int]] = []
    for x in range(x0, x1, max(1, (x1 - x0) // 12)):
        for y in (max(0, y0 - 2), min(h - 1, y1 + 1)):
            px = im.getpixel((x, y))
            samples.append((px[0], px[1], px[2]))
    for y in range(y0, y1, max(1, (y1 - y0) // 8)):
        for x in (max(0, x0 - 2), min(w - 1, x1 + 1)):
            px = im.getpixel((x, y))
            samples.append((px[0], px[1], px[2]))
    if not samples:
        return (1.0, 1.0, 1.0)
    rs = sorted(p[0] for p in samples)
    gs = sorted(p[1] for p in samples)
    bs = sorted(p[2] for p in samples)
    m = len(samples) // 2
    return (rs[m] / 255.0, gs[m] / 255.0, bs[m] / 255.0)


def _raster_bbox_to_pt(
    raw_bb: list[float],
    img_w: int,
    img_h: int,
    page_w: float,
    page_h: float,
    coord_mode: str,
) -> pymupdf.Rect:
    r = _rect_from_bbox4(raw_bb)
    if coord_mode == "norm":
        return pymupdf.Rect(r.x0 * page_w, r.y0 * page_h, r.x1 * page_w, r.y1 * page_h)
    sx = page_w / max(1.0, float(img_w))
    sy = page_h / max(1.0, float(img_h))
    return pymupdf.Rect(r.x0 * sx, r.y0 * sy, r.x1 * sx, r.y1 * sy)


def _paint_raster_redact_rect(
    page: pymupdf.Page,
    im: Image.Image,
    r: pymupdf.Rect,
    fill_spec: str,
    img_w: int,
    img_h: int,
    scale_x: float,
    scale_y: float,
) -> None:
    fs = fill_spec.strip().lower()
    if fs == "none":
        return
    if fs.startswith("#"):
        page.draw_rect(r, color=None, fill=_hex_to_rgb01(fs), overlay=True)
        return
    if fs == "auto_vgrad":
        steps = max(4, min(24, int(max(4.0, r.height))))
        bx0 = int(r.x0 / scale_x)
        bx1 = int(r.x1 / scale_x)
        for si in range(steps):
            sy0 = r.y0 + (r.height * si / steps)
            sy1 = r.y0 + (r.height * (si + 1) / steps) + 0.3
            py = max(0, min(img_h - 1, int(((sy0 + sy1) / 2.0) / scale_y)))
            xs = [
                max(0, min(img_w - 1, bx0 - 3)),
                max(0, min(img_w - 1, bx0 - 2)),
                max(0, min(img_w - 1, bx1 + 2)),
                max(0, min(img_w - 1, bx1 + 3)),
            ]
            pts = [im.getpixel((sx_px, py)) for sx_px in xs]
            m = len(pts) // 2
            rgb = (
                sorted(p[0] for p in pts)[m] / 255.0,
                sorted(p[1] for p in pts)[m] / 255.0,
                sorted(p[2] for p in pts)[m] / 255.0,
            )
            page.draw_rect(
                pymupdf.Rect(r.x0, sy0, r.x1, sy1),
                color=None,
                fill=rgb,
                overlay=True,
            )
        return
    if fs in ("auto", "sample"):
        box_px = (
            int(r.x0 / scale_x),
            int(r.y0 / scale_y),
            int(r.x1 / scale_x),
            int(r.y1 / scale_y),
        )
        rgb = _sample_border_rgb01(im, box_px)
        page.draw_rect(r, color=None, fill=rgb, overlay=True)
        return


def _draw_text_label(
    page: pymupdf.Page,
    registered_fonts: set[str],
    box_r: pymupdf.Rect,
    text_vi: str,
    size_vi: float,
    family: str | None,
    bold: bool,
    italic: bool,
    color_hex: str,
    align: str,
    angle_deg: float,
    max_w_pt: float | None,
) -> bool:
    """Draws plain / multi-line / rotated Vietnamese label; returns True if overflowed."""
    if not text_vi.strip():
        return False

    fontfile, fname = _resolve_font(family, bold, italic)
    if fname not in registered_fonts:
        page.insert_font(fontname=fname, fontfile=fontfile)
        registered_fonts.add(fname)

    fobj = pymupdf.Font(fontfile=fontfile)
    color_rgb = _hex_to_rgb01(color_hex)
    lines = text_vi.split("\n")

    near_0 = angle_deg < 0.5 or angle_deg > 359.5
    near_90 = abs(angle_deg - 90.0) < 0.5
    near_180 = abs(angle_deg - 180.0) < 0.5
    near_270 = abs(angle_deg - 270.0) < 0.5
    is_vert = near_90 or near_270

    if max_w_pt is not None:
        fit_w = float(max_w_pt)
    else:
        fit_w = (box_r.height if is_vert else box_r.width) + 2.0
    fit_h = (box_r.width if is_vert else box_r.height) + 2.0

    eff_sz = max(MIN_FONT_SIZE_PT, float(size_vi))
    for _ in range(48):
        widest = max((fobj.text_length(ln, fontsize=eff_sz) for ln in lines), default=0.0)
        too_wide = widest > fit_w
        too_tall = len(lines) > 1 and (eff_sz * 1.18 * len(lines) > fit_h)
        if (not too_wide and not too_tall) or eff_sz <= MIN_FONT_SIZE_PT:
            break
        eff_sz = max(MIN_FONT_SIZE_PT, eff_sz - 0.25)

    widest = max((fobj.text_length(ln, fontsize=eff_sz) for ln in lines), default=0.0)
    overflowed = bool(
        widest > fit_w + 0.5
        or (len(lines) > 1 and eff_sz * 1.10 * len(lines) > fit_h + 1.0)
    )

    line_step = eff_sz * 1.18
    cx = (box_r.x0 + box_r.x1) / 2.0
    cy = (box_r.y0 + box_r.y1) / 2.0

    if near_0:
        total_h = line_step * len(lines)
        start_y = box_r.y0 + (box_r.height - total_h) / 2.0 + eff_sz * 0.84
        for li, ln_txt in enumerate(lines):
            tw = fobj.text_length(ln_txt, fontsize=eff_sz)
            if align in ("left", "justify"):
                tx = box_r.x0
            elif align == "right":
                tx = box_r.x1 - tw
            else:
                tx = cx - tw / 2.0
            ty = start_y + li * line_step
            page.insert_text(
                pymupdf.Point(tx, ty),
                ln_txt,
                fontsize=eff_sz,
                fontname=fname,
                color=color_rgb,
            )
    elif near_90:
        block_w = eff_sz + (len(lines) - 1) * line_step
        x_start = cx - block_w / 2.0 + eff_sz * 0.84
        for li, ln_txt in enumerate(lines):
            tw = fobj.text_length(ln_txt, fontsize=eff_sz)
            if align in ("left", "justify"):
                py = box_r.y1
            elif align == "right":
                py = box_r.y0 + tw
            else:
                py = cy + tw / 2.0
            page.insert_text(
                pymupdf.Point(x_start + li * line_step, py),
                ln_txt,
                fontsize=eff_sz,
                fontname=fname,
                color=color_rgb,
                rotate=90,
            )
    elif near_270:
        block_w = eff_sz + (len(lines) - 1) * line_step
        x_start = cx + block_w / 2.0 - eff_sz * 0.84
        for li, ln_txt in enumerate(lines):
            tw = fobj.text_length(ln_txt, fontsize=eff_sz)
            if align in ("left", "justify"):
                py = box_r.y0
            elif align == "right":
                py = box_r.y1 - tw
            else:
                py = cy - tw / 2.0
            page.insert_text(
                pymupdf.Point(x_start - li * line_step, py),
                ln_txt,
                fontsize=eff_sz,
                fontname=fname,
                color=color_rgb,
                rotate=270,
            )
    elif near_180:
        block_h = eff_sz + (len(lines) - 1) * line_step
        y_start = cy + block_h / 2.0 - eff_sz * 0.84
        for li, ln_txt in enumerate(lines):
            tw = fobj.text_length(ln_txt, fontsize=eff_sz)
            if align in ("left", "justify"):
                px = box_r.x1
            elif align == "right":
                px = box_r.x0 + tw
            else:
                px = cx + tw / 2.0
            page.insert_text(
                pymupdf.Point(px, y_start - li * line_step),
                ln_txt,
                fontsize=eff_sz,
                fontname=fname,
                color=color_rgb,
                rotate=180,
            )
    else:
        block_h = eff_sz + (len(lines) - 1) * line_step
        y_start = cy - block_h / 2.0 + eff_sz * 0.84
        pivot = pymupdf.Point(cx, cy)
        mat = pymupdf.Matrix(angle_deg)
        for li, ln_txt in enumerate(lines):
            tw = fobj.text_length(ln_txt, fontsize=eff_sz)
            px = cx - tw / 2.0
            page.insert_text(
                pymupdf.Point(px, y_start + li * line_step),
                ln_txt,
                fontsize=eff_sz,
                fontname=fname,
                color=color_rgb,
                morph=(pivot, mat),
            )

    return overflowed


def _draw_html_label(
    page: pymupdf.Page,
    box_r: pymupdf.Rect,
    html_vi: str,
    size_vi: float,
    family: str | None,
    bold: bool,
    italic: bool,
    color_hex: str,
    align: str,
    angle_deg: float,
    css: str,
    archive: pymupdf.Archive,
) -> bool:
    """Draws rich ``html_vi`` inside ``box_r`` using strictly Windows TTFs; returns True if overflowed."""
    if box_r.width < 2.0 or box_r.height < 2.0:
        return True

    fam_raw = str(family or "arial").strip().lower()
    if fam_raw in ("segoe", "segoeui", "segoe ui"):
        font_stack = "'Tier1Segoe', 'Tier1Arial', 'Tier1Sym'"
    else:
        font_stack = "'Tier1Arial', 'Tier1Segoe', 'Tier1Sym'"

    fw = "bold" if bold else "normal"
    fs = "italic" if italic else "normal"
    snippet = (
        f'<div style="font-family:{font_stack};font-size:{size_vi:.2f}pt;'
        f'font-weight:{fw};font-style:{fs};line-height:1.18;color:{color_hex};'
        f'text-align:{align};">{html_vi}</div>'
    )

    rot = 0
    if abs(angle_deg - 90.0) < 0.5:
        rot = 90
    elif abs(angle_deg - 180.0) < 0.5:
        rot = 180
    elif abs(angle_deg - 270.0) < 0.5:
        rot = 270

    spare, actual_scale = page.insert_htmlbox(
        box_r,
        snippet,
        css=css,
        archive=archive,
        scale_low=0.55,
        rotate=rot,
    )
    if spare < -0.5 or actual_scale <= 0.0:
        # Retry unrestricted so text still renders visibly, while reporting overflow
        page.insert_htmlbox(
            box_r,
            snippet,
            css=css,
            archive=archive,
            scale_low=0.0,
            rotate=rot,
        )
        return True
    return False


def _save_verified_rgb_png(
    pix: pymupdf.Pixmap,
    out_path: Path,
    target_dpi: int,
) -> tuple[int, int, str, int]:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pix.set_dpi(target_dpi, target_dpi)
    pix.save(str(out_path))

    with Image.open(out_path) as chk:
        if chk.mode != "RGB":
            chk.convert("RGB").save(
                out_path,
                format="PNG",
                dpi=(target_dpi, target_dpi),
            )
    with Image.open(out_path) as final_im:
        width_px, height_px = final_im.size
        final_mode = final_im.mode

    cmyk_count = 0 if final_mode == "RGB" else 1
    return int(width_px), int(height_px), final_mode, cmyk_count


def _render_pdf_vector(
    spec: dict[str, Any],
    out_path: Path,
    ws_root: Path,
) -> dict[str, Any]:
    source = spec["source"]
    raw_pdf = Path(source["pdf_path"])
    pdf_path = raw_pdf if raw_pdf.is_absolute() else (ws_root / raw_pdf)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Source vector PDF not found: {pdf_path}")

    page_1based = int(source["page_1based"])
    crop_rect = _rect_from_bbox4(source["crop_rect_pt"])
    if crop_rect.width <= 0.0 or crop_rect.height <= 0.0:
        raise ValueError(f"Invalid crop_rect_pt with non-positive area: {source['crop_rect_pt']}")

    target_dpi = int(spec.get("target_dpi", 300))
    labels: list[dict[str, Any]] = spec["labels"]

    doc = pymupdf.open(str(pdf_path))
    try:
        if page_1based < 1 or page_1based > len(doc):
            raise ValueError(
                f"page_1based={page_1based} out of range for {pdf_path} (pages={len(doc)})"
            )
        page_idx = page_1based - 1
        page = doc[page_idx]

        # Pass 1: Queue redactions and deferred patch ops
        auto_vgrad_ops: list[tuple[pymupdf.Rect, bool]] = []
        shape_mask_ops: list[tuple[pymupdf.Rect, bool, str | None, float]] = []

        for label in labels:
            pad = float(label.get("pad", 0.0))
            fill_spec = label["fill"]
            for raw_bb in _label_redact_bboxes(label):
                r = _expand_rect(_rect_from_bbox4(raw_bb), pad)
                if fill_spec is None:
                    page.add_redact_annot(r, fill=False)
                elif fill_spec in ("auto_vgrad", "auto_vgrad_dark"):
                    page.add_redact_annot(r, fill=False)
                    auto_vgrad_ops.append((r, fill_spec == "auto_vgrad_dark"))
                elif fill_spec in ("shape_vgrad", "shape_vgrad_dark") or (
                    isinstance(fill_spec, str) and fill_spec.startswith("shape_flat:")
                ):
                    page.add_redact_annot(r, fill=False)
                    if isinstance(fill_spec, str) and fill_spec.startswith("shape_flat:"):
                        fhex = fill_spec.split(":", 1)[1].strip()
                        shape_mask_ops.append((r, False, fhex, 1.6))
                    else:
                        shape_mask_ops.append(
                            (r, fill_spec == "shape_vgrad_dark", None, 2.1)
                        )
                else:
                    page.add_redact_annot(r, fill=_hex_to_rgb01(str(fill_spec)))

        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        )

        # Apply background-preserving vector/raster patches after vector text removal
        for r_vg, is_dark in auto_vgrad_ops:
            vg_patch = _build_vgrad_patch_png(page, r_vg, dark_bg=is_dark)
            if vg_patch is not None:
                clip_r, png_bytes = vg_patch
                page.insert_image(clip_r, stream=png_bytes, keep_proportion=False)

        for r_sm, is_dark, fhex, inset_pt in shape_mask_ops:
            sm_patch = _build_shape_masked_patch_png(
                page,
                r_sm,
                dark_bg=is_dark,
                flat_hex=fhex,
                inset_pt=inset_pt,
            )
            if sm_patch is not None:
                clip_r, png_bytes = sm_patch
                page.insert_image(clip_r, stream=png_bytes, keep_proportion=False)
            elif fhex:
                clipped_sm = r_sm & page.rect
                if (
                    not clipped_sm.is_empty
                    and clipped_sm.width > 0.5
                    and clipped_sm.height > 0.5
                ):
                    draw_r = (
                        pymupdf.Rect(
                            clipped_sm.x0 + inset_pt,
                            clipped_sm.y0 + inset_pt,
                            clipped_sm.x1 - inset_pt,
                            clipped_sm.y1 - inset_pt,
                        )
                        if (
                            clipped_sm.width > 2.0 * inset_pt + 2.0
                            and clipped_sm.height > 2.0 * inset_pt + 2.0
                        )
                        else clipped_sm
                    )
                    page.draw_rect(
                        draw_r,
                        color=None,
                        fill=_hex_to_rgb01(fhex),
                        overlay=True,
                    )
            else:
                fb_patch = _build_vgrad_patch_png(page, r_sm, dark_bg=is_dark)
                if fb_patch is not None:
                    clip_r, fb_bytes = fb_patch
                    page.insert_image(clip_r, stream=fb_bytes, keep_proportion=False)

        # Pass 2: Insert localized Vietnamese labels (HTML or plain text)
        registered_fonts: set[str] = set()
        overflow_labels: list[str] = []
        has_html = any((lbl.get("html_vi") or "").strip() for lbl in labels)
        html_css = _build_htmlbox_css() if has_html else ""
        archive = pymupdf.Archive(str(WINDOWS_FONTS_DIR)) if has_html else None

        for label in labels:
            label_id = str(label["id"])
            box_r = _rect_from_bbox4(label["bbox"])
            size_vi = float(label.get("size_vi", 8.0))
            family = label.get("family", "arial")
            bold = bool(label.get("bold", False))
            italic = bool(label.get("italic", False))
            color_hex = str(label.get("color", "#000000"))
            align = str(label.get("align", "center")).strip().lower()
            angle_deg = _resolve_angle_deg(label.get("angle"), label.get("dir"))
            max_w_raw = label.get("max_width")
            max_w_pt = float(max_w_raw) if max_w_raw is not None else None

            html_vi = (label.get("html_vi") or "").strip()
            if html_vi and archive is not None:
                ov = _draw_html_label(
                    page=page,
                    box_r=box_r,
                    html_vi=html_vi,
                    size_vi=size_vi,
                    family=family,
                    bold=bold,
                    italic=italic,
                    color_hex=color_hex,
                    align=align,
                    angle_deg=angle_deg,
                    css=html_css,
                    archive=archive,
                )
            else:
                ov = _draw_text_label(
                    page=page,
                    registered_fonts=registered_fonts,
                    box_r=box_r,
                    text_vi=str(label.get("text_vi", "") or ""),
                    size_vi=size_vi,
                    family=family,
                    bold=bold,
                    italic=italic,
                    color_hex=color_hex,
                    align=align,
                    angle_deg=angle_deg,
                    max_w_pt=max_w_pt,
                )
            if ov:
                overflow_labels.append(label_id)

        # Pass 3: Verify 0 Noto fonts and clip-render strictly 3-channel sRGB PNG
        noto_fonts_count = _count_noto_fonts(doc, page_idx)
        pix = page.get_pixmap(
            clip=crop_rect,
            dpi=target_dpi,
            colorspace=pymupdf.csRGB,
            alpha=False,
        )
        width_px, height_px, final_mode, cmyk_count = _save_verified_rgb_png(
            pix,
            out_path,
            target_dpi,
        )
    finally:
        doc.close()

    return {
        "out_png": str(out_path),
        "width_px": width_px,
        "height_px": height_px,
        "dpi": target_dpi,
        "mode": final_mode,
        "noto_fonts_count": noto_fonts_count,
        "overflow_labels": overflow_labels,
        "cmyk_count": cmyk_count,
    }


def _render_raster_png(
    spec: dict[str, Any],
    out_path: Path,
    ws_root: Path,
) -> dict[str, Any]:
    source = spec["source"]
    raw_asset = Path(source["asset_relpath"])
    asset_path = raw_asset if raw_asset.is_absolute() else (ws_root / raw_asset)
    if not asset_path.is_file():
        raise FileNotFoundError(f"Source raster asset not found: {asset_path}")

    coord_mode = str(spec["coord_mode"])
    target_dpi = int(spec.get("target_dpi", 300))
    labels: list[dict[str, Any]] = spec["labels"]

    # Defense-in-depth: raster_png strictly forbids fill=None
    for label in labels:
        if label.get("fill") is None:
            raise ValueError(
                f"raster_png mode forbids fill=None on label {label.get('id')!r}"
            )

    # Guarantee 3-channel sRGB input (strips alpha / converts CMYK cleanly)
    with Image.open(asset_path) as raw_im:
        im = raw_im.convert("RGB")
    img_w, img_h = im.size
    rgb_buf = io.BytesIO()
    im.save(rgb_buf, format="PNG")
    rgb_bytes = rgb_buf.getvalue()

    page_w = DEFAULT_RASTER_PAGE_WIDTH_PT
    page_h = page_w * (img_h / max(1.0, float(img_w)))
    scale_x = page_w / max(1.0, float(img_w))
    scale_y = page_h / max(1.0, float(img_h))

    doc = pymupdf.open()
    try:
        page = doc.new_page(width=page_w, height=page_h)
        page.insert_image(pymupdf.Rect(0, 0, page_w, page_h), stream=rgb_bytes)

        # Pass 1: Paint tight redact strips (default pad=0.0)
        for label in labels:
            pad = float(label.get("pad", 0.0))
            fill_spec = str(label["fill"])
            for raw_bb in _label_redact_bboxes(label):
                r = _raster_bbox_to_pt(raw_bb, img_w, img_h, page_w, page_h, coord_mode)
                r = _expand_rect(r, pad)
                _paint_raster_redact_rect(
                    page=page,
                    im=im,
                    r=r,
                    fill_spec=fill_spec,
                    img_w=img_w,
                    img_h=img_h,
                    scale_x=scale_x,
                    scale_y=scale_y,
                )

        # Pass 2: Draw Vietnamese labels using strictly Windows Arial / Segoe UI
        registered_fonts: set[str] = set()
        overflow_labels: list[str] = []

        for label in labels:
            label_id = str(label["id"])
            box_r = _raster_bbox_to_pt(
                list(label["bbox"]),
                img_w,
                img_h,
                page_w,
                page_h,
                coord_mode,
            )
            size_vi = float(label.get("size_vi", 8.0))
            family = label.get("family", "arial")
            bold = bool(label.get("bold", False))
            italic = bool(label.get("italic", False))
            color_hex = str(label.get("color", "#000000"))
            align = str(label.get("align", "center")).strip().lower()
            angle_deg = _resolve_angle_deg(label.get("angle"), label.get("dir"))

            max_w_raw = label.get("max_width")
            if max_w_raw is not None:
                if coord_mode == "norm":
                    max_w_pt: float | None = float(max_w_raw) * page_w
                else:
                    max_w_pt = float(max_w_raw) * scale_x
            else:
                max_w_pt = None

            ov = _draw_text_label(
                page=page,
                registered_fonts=registered_fonts,
                box_r=box_r,
                text_vi=str(label.get("text_vi", "") or ""),
                size_vi=size_vi,
                family=family,
                bold=bold,
                italic=italic,
                color_hex=color_hex,
                align=align,
                angle_deg=angle_deg,
                max_w_pt=max_w_pt,
            )
            if ov:
                overflow_labels.append(label_id)

        # Pass 3: Verify 0 Noto fonts and render strictly 3-channel sRGB PNG
        noto_fonts_count = _count_noto_fonts(doc, 0)
        pix = page.get_pixmap(
            dpi=target_dpi,
            colorspace=pymupdf.csRGB,
            alpha=False,
        )
        width_px, height_px, final_mode, cmyk_count = _save_verified_rgb_png(
            pix,
            out_path,
            target_dpi,
        )
    finally:
        doc.close()

    return {
        "out_png": str(out_path),
        "width_px": width_px,
        "height_px": height_px,
        "dpi": target_dpi,
        "mode": final_mode,
        "noto_fonts_count": noto_fonts_count,
        "overflow_labels": overflow_labels,
        "cmyk_count": cmyk_count,
    }


def render_tier1_figure(
    spec: dict[str, Any],
    out_png: Path | str,
    workspace_root: Path | str,
) -> dict[str, Any]:
    """Renders a Tier-1 localized figure from a validated ``tier1_spec.v1`` dict.

    Validates ``spec`` against ``studio/schemas/tier1_spec.v1.schema.json`` before
    dispatching to ``pdf_vector`` or ``raster_png``. Always produces a strictly
    3-channel sRGB PNG (``mode == "RGB"``, 0 alpha, 0 CMYK) with 0 Noto fonts.
    """
    validate_tier1_spec(spec)
    out_path = Path(out_png)
    ws_root = Path(workspace_root)
    source_type = spec["source"]["type"]

    if source_type == "pdf_vector":
        return _render_pdf_vector(spec, out_path, ws_root)
    if source_type == "raster_png":
        return _render_raster_png(spec, out_path, ws_root)
    raise ValueError(f"Unsupported Tier-1 source type: {source_type!r}")
