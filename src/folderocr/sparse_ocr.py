"""Recover isolated headings that full-page OCR failed to detect."""

import math

import cv2
import numpy as np
import pymupdf as fitz

from .ocr_quality import sparse_line
from .pdf import affine
from .resources import ResourcePressure, page_memory_mb, require_memory


def heading_region(image, dpi):
    """Find a compact horizontal band of connected, glyph-sized ink."""
    height, width = image.shape[:2]
    reduction = min(1.0, 150 / dpi)
    if min(height, width) * reduction < 16:
        return None
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(
        gray, None, fx=reduction, fy=reduction, interpolation=cv2.INTER_AREA
    )
    h, w = gray.shape
    margin_x, margin_y = round(w * 0.10), round(h * 0.12)
    interior = gray[margin_y : h - margin_y, margin_x : w - margin_x]
    # Require locally dark ink so paper tint and light show-through have less weight.
    background = float(np.median(interior))
    ink = np.uint8(interior < min(165, background - 65))
    _, _, components, _ = cv2.connectedComponentsWithStats(ink)
    dots_per_point = dpi * reduction / 72
    glyphs = [
        (x, y, x + gw, y + gh)
        for x, y, gw, gh, area in components[1:]
        if 1.5 * dots_per_point <= gh <= 20 * dots_per_point
        and 0.8 * dots_per_point <= gw <= 24 * dots_per_point
        and area >= 4
    ]
    if len(glyphs) < 4:
        return None
    x0, y0 = np.min(glyphs, axis=0)[:2]
    x1, y1 = np.max(glyphs, axis=0)[2:]
    if not (x1 - x0 >= 2.5 * (y1 - y0) and y1 - y0 <= h * 0.10):
        return None
    pad = round(24 * dots_per_point)
    return (
        max(0, math.floor((x0 + margin_x - pad) * width / w)),
        max(0, math.floor((y0 + margin_y - pad) * height / h)),
        min(width, math.ceil((x1 + margin_x + pad) * width / w)),
        min(height, math.ceil((y1 + margin_y + pad) * height / h)),
    )


def recognize_heading(engine, image, confidence):
    lines = []
    height, width = image.shape[:2]
    for line in engine.recognize(image):
        quad = np.asarray(line["quad"])
        dx, dy = quad[1] - quad[0]
        if (
            line["confidence"] >= max(0.90, confidence)
            and not line.get("warning")
            and np.isfinite(quad).all()
            and abs(dx) > 3 * abs(dy)
            and (quad >= 0).all()
            and (quad <= [width, height]).all()
            and not sparse_line(line["text"], quad)
        ):
            lines.append(line)
    # Require a word. An adjacent section number may be in its own box.
    if not any(sum(c.isalpha() for c in line["text"]) >= 3 for line in lines):
        return []
    return lines


def retry_dpi(page, region, dpi):
    """Use a higher render resolution only if a scan supplies that detail."""
    source_region = region * page.derotation_matrix
    for image in page.get_image_info():
        overlap = (fitz.Rect(image["bbox"]) & source_region).get_area()
        if overlap < source_region.get_area() * 0.8:
            continue
        a, b, c, d, _, _ = image["transform"]
        width, height = math.hypot(a, b), math.hypot(c, d)
        if width and height:
            native = min(image["width"] * 72 / width, image["height"] * 72 / height)
            if min(600, native) >= dpi * 1.15:
                return min(600, int(native))
    return None


def retry_sparse_page(page, image, inverse, profile, resources, engine):
    box = heading_region(image, profile.ocr_dpi)
    if box is None:
        return [], inverse
    x0, y0, x1, y1 = box
    crop = image[y0:y1, x0:x1].copy()
    lines = recognize_heading(engine, crop, profile.confidence)
    if lines:
        return lines, inverse @ np.array([[1, 0, x0], [0, 1, y0], [0, 0, 1]])

    corners = np.asarray(affine([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], inverse))
    region = fitz.Rect(*corners.min(axis=0), *corners.max(axis=0)) & page.rect
    dpi = retry_dpi(page, region, profile.ocr_dpi)
    if dpi is None:
        return [], inverse
    try:
        require_memory(page_memory_mb(region.width, region.height, dpi), resources)
    except ResourcePressure:
        return [], inverse
    pix = page.get_pixmap(dpi=dpi, clip=region, colorspace=fitz.csRGB, alpha=False)
    crop = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    lines = recognize_heading(engine, crop[:, :, ::-1].copy(), profile.confidence)
    scale = 72 / dpi
    return lines, np.array(
        [[scale, 0, pix.x * scale], [0, scale, pix.y * scale], [0, 0, 1]]
    )
