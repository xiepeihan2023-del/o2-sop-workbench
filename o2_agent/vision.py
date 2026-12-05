"""PP-OCRv4 text recognition and geometric evidence on the original page."""

from dataclasses import dataclass
from functools import cached_property, lru_cache
from hashlib import sha256
from itertools import combinations
from pathlib import Path
import sys
import unicodedata

VENDOR = Path(__file__).resolve().parent / ".vendor"
if VENDOR.is_dir():
    sys.path.insert(0, str(VENDOR))

import cv2
import numpy as np

MODEL = "PP-OCRv4-det+rec"


def normalize(text):
    return unicodedata.normalize("NFKC", text).strip() if isinstance(text, str) else ""


def digest(data):
    return sha256(data).hexdigest()


@lru_cache(maxsize=1)
def model_signature():
    import rapidocr_onnxruntime

    root = Path(rapidocr_onnxruntime.__file__).parent / "models"
    return {
        "name": MODEL,
        "weights": {p.name: digest(p.read_bytes()) for p in sorted(root.glob("*PP-OCRv4*.onnx"))},
        "device": "CPUExecutionProvider",
    }


@lru_cache(maxsize=1)
def ocr_engine():
    from rapidocr_onnxruntime import RapidOCR

    cv2.setNumThreads(1)
    return RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1, max_side_len=1600)


@dataclass(frozen=True)
class Box:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top

    @property
    def area(self):
        return self.width * self.height

    @property
    def center(self):
        return ((self.left + self.right) / 2, (self.top + self.bottom) / 2)

    def contains(self, point, padding=0):
        x, y = point
        return self.left - padding <= x <= self.right + padding and self.top - padding <= y <= self.bottom + padding

    def intersects(self, other):
        return (self.left < other.right and other.left < self.right
                and self.top < other.bottom and other.top < self.bottom)

    def join(self, other):
        return Box(min(self.left, other.left), min(self.top, other.top),
                   max(self.right, other.right), max(self.bottom, other.bottom))

    def crop(self, rgb):
        return rgb[self.top:self.bottom, self.left:self.right]

    def relative(self, width, height):
        return [max(0, self.left) / width, max(0, self.top) / height,
                min(width, self.right) / width, min(height, self.bottom) / height]


def contour_box(contour):
    x, y, w, h = cv2.boundingRect(contour)
    return Box(x, y, x + w, y + h)


@dataclass(frozen=True)
class Line:
    raw: str
    box: Box
    score: float

    @property
    def text(self):
        return normalize(self.raw)


@dataclass(frozen=True)
class Shape:
    kind: str
    box: Box
    filled: bool
    contour: np.ndarray
    blue: bool
    yellow: bool


def spans(mask, horizontal, length):
    kernel = (length, 1) if horizontal else (1, length)
    return cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones(kernel[::-1], dtype=np.uint8))


class ImageFacts:
    def __init__(self, bgr, calls):
        self.bgr = bgr
        self.gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        self.height, self.width = self.gray.shape
        self.whole = Box(0, 0, self.width, self.height)
        self.calls = calls
        self.lines = ()

    @cached_property
    def grid(self):
        mask = (self.gray < 218).astype(np.uint8)
        h = spans(mask, True, max(18, round(self.width * .028)))
        v = spans(mask, False, max(14, round(self.height * .025)))
        return h, v

    @cached_property
    def frames(self):
        h, v = self.grid
        contours, _ = cv2.findContours(h | v, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        rectangles = []
        for contour in contours:
            box = contour_box(contour)
            if box.width < self.width * .045 or box.height < self.height * .027:
                continue
            if cv2.contourArea(contour) < box.area * .87:
                continue
            rectangles.append(box)
        distinct = []
        for box in sorted(rectangles, key=lambda b: b.area):
            if not any(max(abs(a - b) for a, b in zip(
                    (box.left, box.top, box.right, box.bottom),
                    (old.left, old.top, old.right, old.bottom))) <= 7 for old in distinct):
                distinct.append(box)
        return tuple(distinct)

    @cached_property
    def covers(self):
        spread = self.bgr.max(axis=2).astype(np.int16) - self.bgr.min(axis=2)
        mask = ((self.gray >= 70) & (self.gray < 223) & (spread < 35)).astype(np.uint8)
        smooth = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 5), dtype=np.uint8))
        solid = cv2.morphologyEx(smooth, cv2.MORPH_OPEN, np.ones((8, 8), dtype=np.uint8))
        long_bands = spans(solid, True, max(15, int(self.width * .16)))
        boxes = []
        for segments in (solid, long_bands):
            n, _, stats, _ = cv2.connectedComponentsWithStats(segments)
            for x, y, w, h, area in stats[1:n]:
                if (w < self.width * .019 or h < self.height * .015
                        or w * h < self.whole.area * .00064 or area < w * h * .80):
                    continue
                b = Box(int(x), int(y), int(x + w), int(y + h))
                if not any(o.contains(b.center) and o.area >= b.area for o in boxes):
                    boxes.append(b)
        return tuple(boxes)

    @cached_property
    def boundary_cover(self):
        b = self.boundary
        if not b:
            return bool(self.covers)
        return any(c.intersects(b) and any(abs(edge - cross) <= 5 for edge, cross in
                   [(b.left, c.left), (b.right, c.right), (b.top, c.top), (b.bottom, c.bottom)])
                   for c in self.covers)

    @cached_property
    def boundary(self):
        outer = [b for b in self.frames if b.width >= .48 * self.width and b.height >= .36 * self.height]
        h, v = self.grid
        verticals = [contour_box(c) for c in cv2.findContours(v, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]]
        horizontal = [contour_box(c) for c in cv2.findContours(h, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]]
        verticals = [b for b in verticals if b.height >= self.height * .40 and b.width <= 12]
        for left, right in combinations(sorted(verticals, key=lambda b: b.left), 2):
            if (right.left - left.left < self.width * .50 or abs(left.top - right.top) > 4
                    or abs(left.bottom - right.bottom) > 4):
                continue
            bottom = next((b for b in horizontal if abs(b.left - left.left) <= 6
                           and abs(b.right - right.right) <= 6 and abs(b.bottom - left.bottom) <= 5), None)
            if not bottom or left.top <= 5:
                continue
            # Regions with a printed header may use a paper colour boundary for the top edge.
            x1, x2 = left.right + 4, right.left - 4
            top = left.top
            before = np.median(self.bgr[top - 4:top - 1, x1:x2], axis=(0, 1))
            after = np.median(self.bgr[top + 1:top + 4, x1:x2], axis=(0, 1))
            if max(abs(before - after)) >= 7:
                outer.append(Box(left.left, top, right.right, bottom.bottom))
        return max(outer, key=lambda b: b.area, default=None)

    def group(self, line):
        regions = [b for b in self.frames if not self.is_boundary(b) and b.contains(line.box.center)]
        return min(regions, key=lambda b: b.area, default=None)

    def is_boundary(self, box):
        outer = self.boundary
        return bool(outer and max(abs(a - b) for a, b in zip(
            (outer.left, outer.top, outer.right, outer.bottom),
            (box.left, box.top, box.right, box.bottom))) <= 8)

    def cover_for(self, line):
        box = line.box
        for cover in self.covers:
            if cover.intersects(box) or (box.top < cover.bottom and cover.top < box.bottom
                                         and 0 <= cover.left - box.right <= box.height * 2):
                return cover
        return None

    @cached_property
    def shapes(self):
        hsv = cv2.cvtColor(self.bgr, cv2.COLOR_BGR2HSV)
        mask = ((self.gray < 90) | ((hsv[:, :, 1] > 85) & (hsv[:, :, 2] > 75))).astype(np.uint8)
        contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        if hierarchy is None:
            return ()
        result = []
        for i, contour in enumerate(contours):
            child, parent = hierarchy[0][i][2:]
            if parent >= 0:
                continue
            box = contour_box(contour)
            if min(box.width, box.height) < min(self.width, self.height) * .013 or box.area > self.whole.area * .32:
                continue
            if not .25 <= box.width / box.height <= 4:
                continue
            if any(line.box.contains(box.center, padding=1) and box.area < line.box.area * .28
                   and not all(c in "★☆●○□■△▲O0口 " for c in line.text) for line in self.lines):
                continue
            area, perimeter = cv2.contourArea(contour), cv2.arcLength(contour, True)
            if area < box.area * .22 or perimeter == 0:
                continue
            vertices = len(cv2.approxPolyDP(contour, perimeter * .025, True))
            circ = 4 * np.pi * area / (perimeter * perimeter)
            if vertices == 3:
                kind = "triangle"
            elif vertices == 4 and area >= box.area * .78:
                kind = "square"
            elif 8 <= vertices <= 12 and .33 <= area / box.area <= .63:
                kind = "star"
            elif vertices >= 6 and circ >= .69:
                kind = "circle"
            else:
                continue
            fill = child < 0 or cv2.contourArea(contours[child]) < area * .18
            region = box.crop(hsv)
            colored = region[region[:, :, 1] > 85]
            hue = float(np.median(colored[:, 0])) if len(colored) else -1
            result.append(Shape(kind, box, fill, contour, 90 <= hue <= 135, 15 <= hue <= 40))
        return tuple(result)

    def link(self, body, tag):
        if body is None or tag is None or body.intersects(tag):
            return None
        def bridge(gray, boxes):
            low, high = sorted(boxes, key=lambda b: b.left)
            start, end = low.right + 2, high.left - 2
            if end - start < 7:
                return None
            y = min(low.top, high.top)
            strip = (gray[y:max(low.bottom, high.bottom), start:end] < 123).astype(np.uint8)
            count, labels, stats, _ = cv2.connectedComponentsWithStats(strip)
            tolerance = min(12, max(4, (end - start) * .10))
            for i, (x, top, w, h, _) in enumerate(stats[1:count], 1):
                if x > tolerance or x + w < end - start - tolerance:
                    continue
                segment = labels == i
                if np.median(np.sum(segment, axis=0)) > 15:
                    continue
                y1 = np.flatnonzero(segment[:, x]).mean() + y
                y2 = np.flatnonzero(segment[:, x + w - 1]).mean() + y
                if low.top - 7 <= y1 <= low.bottom + 7 and high.top - 7 <= y2 <= high.bottom + 7:
                    return Box(start + int(x), y + int(top), start + int(x+w), y + int(top+h))
            return None

        def transpose(box):
            return Box(box.top, box.left, box.bottom, box.right)

        found = bridge(self.gray, (body, tag))
        if found:
            return found
        vertical = bridge(self.gray.T, (transpose(body), transpose(tag)))
        return transpose(vertical) if vertical else None


def decode(data, mime, page_index):
    if mime == "application/pdf":
        import pymupdf

        with pymupdf.open(stream=data, filetype="pdf") as document:
            pixmap = document[page_index - 1].get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
            rgb = np.frombuffer(pixmap.samples, np.uint8).reshape(pixmap.height, pixmap.width, 3)
            return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    pixels = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if pixels is None:
        raise ValueError("unsupported_or_corrupt_image")
    return pixels


@lru_cache(maxsize=20)
def inspect(data, mime, page_index):
    visual = ImageFacts(decode(data, mime, page_index), 1)
    results, _ = ocr_engine()(visual.bgr, use_cls=False, text_score=.20)
    lines = []
    for quad, raw, score in results or ():
        xs, ys = zip(*quad)
        box = Box(max(0, int(min(xs))), max(0, int(min(ys))),
                  min(visual.width, int(max(xs)) + 1), min(visual.height, int(max(ys)) + 1))
        if box.area > 0 and normalize(raw):
            lines.append(Line(raw, box, float(score)))
    visual.lines = tuple(sorted(lines, key=lambda line: (line.box.top, line.box.left)))
    return visual
