"""Geometry checks shared by the recognizer and the final PDF audit."""

import re

import numpy as np


def sparse_line(text, quad):
    """Catch severe under-recognition, independent of line direction or script."""
    points = np.asarray(quad, dtype=float)
    width = np.linalg.norm(points[1] - points[0])
    height = np.linalg.norm(points[3] - points[0])
    ratio = width / max(height, 0.1)
    return ratio >= 8 and ratio > 2.5 * max(len("".join(text.split())), 1)


def suspect_prose_lines(lines, *, include_reversed=False, rotation=0):
    """Find OCR fragments between readable neighbors that agree on orientation."""
    candidates, neighbors = [], []
    for index, line in enumerate(lines):
        if line.get("origin") not in {"ocr", "existing_ocr"}:
            continue
        text, quad = line["text"], line.get("quad")
        if quad is None:
            continue
        words = re.findall(r"[^\W\d_]+", text)
        sparse = bool(words or "\N{REPLACEMENT CHARACTER}" in text) and sparse_line(
            text, quad
        )
        if sparse or include_reversed and len(words) >= 2:
            candidates.append((index, np.asarray(quad, dtype=float), sparse))
        if not sparse and sum(len(word) >= 3 for word in words) >= 3:
            neighbors.append(np.asarray(quad, dtype=float))
    if not candidates or len(neighbors) < 2:
        return {}

    boxes = np.asarray(neighbors)
    centers = boxes.mean(axis=1)
    directions = boxes[:, 1] - boxes[:, 0]
    directions /= np.maximum(np.linalg.norm(directions, axis=1), 0.01)[:, None]
    heights = np.linalg.norm(boxes[:, 3] - boxes[:, 0], axis=1)
    findings = {}
    for index, points, sparse in candidates:
        baseline = points[1] - points[0]
        width = np.linalg.norm(baseline)
        height = np.linalg.norm(points[3] - points[0])
        if height < 1 or width < 8 * height:
            continue
        along = baseline / width
        # Sideways labels are common on plates. The audit is for running text.
        if abs(along[1 if rotation % 180 else 0]) < 0.94:
            continue
        down = np.array([-along[1], along[0]])
        offset = (centers - points.mean(axis=0)) @ down
        alignment = directions @ along
        if not sparse and np.count_nonzero(alignment <= -0.98) < 2:
            continue
        projection = (boxes - points[0]) @ along
        overlap = np.minimum(projection.max(axis=1), width) - np.maximum(
            projection.min(axis=1), 0
        )
        nearby = (
            (np.abs(alignment) >= 0.98)
            & (overlap >= 0.7 * width)
            & (heights >= 0.55 * height)
            & (heights <= 1.8 * height)
            & (np.abs(offset) >= 0.55 * height)
            & (np.abs(offset) <= 2.45 * height)
        )
        above = np.flatnonzero(nearby & (offset < 0))
        below = np.flatnonzero(nearby & (offset > 0))
        if not len(above) or not len(below):
            continue
        first = alignment[above[np.argmax(offset[above])]]
        second = alignment[below[np.argmin(offset[below])]]
        if first * second > 0 and (sparse or first < 0):
            findings[index] = bool(first < 0)
    return findings
