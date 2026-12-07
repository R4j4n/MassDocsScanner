"""Find a page lying on any surface that looks different from it, and measure its sharpness and content."""

from __future__ import annotations

import cv2
import numpy as np

DETECT_WIDTH = 720     # detection runs on a copy with its long side about this size
SHARPNESS_SIDE = 512   # sharpness is measured with the page's long side at this many pixels
SIGNATURE_SIZE = 48    # content signature is SIGNATURE_SIZE x SIGNATURE_SIZE

# Everything below is in pixels of the detection copy.
_KERNEL = np.ones((3, 3), np.uint8)
_CLOSE_KERNEL = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
_REFINE_REACH = 6          # the real edge is searched this far to each side of a rough outline
_REFINE_POINTS = 32        # per side
_REFINE_MIN_STEP = 3.0     # Lab change per pixel; weaker than this is not an edge
_BORDER_FRAC = 0.04        # this much of the frame rim is taken to show the bare surface
_EDGE_OFFSET = 5.0         # the two sides of an outline are compared this far from it
_MIN_EDGE_CONTRAST = 10.0  # Lab difference that counts as "page here, surface there"
_MIN_EDGE_SUPPORT = 0.6    # share of each side of the outline that must show that contrast
_MIN_FILL = 0.88           # a blob must fill this much of its quad (an L shape or a disc does not)
_MIN_CORNER_COS = 0.65     # corners between about 50 and 130 degrees
_SIGNATURE_MIN_STD = 0.02  # of log brightness; less detail than this counts as a blank page


def shrink(frame: np.ndarray) -> tuple[np.ndarray, int]:
    """Downscale the long side to about DETECT_WIDTH by a whole factor k (fast, and averages noise).

    Returns (small, k). A point p in `small` is at (p + 0.5) * k - 0.5 in `frame`.
    """
    h, w = frame.shape[:2]
    # Long side: a camera picture turned upright must not cost three times the work.
    k = max(1, round(max(w, h) / DETECT_WIDTH))
    if k == 1 or min(w, h) < k:
        return frame, 1
    # Crop to a multiple of k so the resize is an exact k x k block average.
    cropped = frame[: h // k * k, : w // k * k]
    return cv2.resize(cropped, (w // k, h // k), interpolation=cv2.INTER_AREA), k


def order_corners(pts: np.ndarray) -> np.ndarray:
    """Return the 4 points as float32 in TL, TR, BR, BL order."""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    center = pts.mean(axis=0)
    # With y pointing down, increasing angle walks the corners clockwise on screen.
    ring = pts[np.argsort(np.arctan2(pts[:, 1] - center[1], pts[:, 0] - center[0]))]
    top_left = int(np.argmin(ring.sum(axis=1)))
    return np.roll(ring, -top_left, axis=0)


def _surface_lab(small: np.ndarray) -> np.ndarray:
    """Lab copy with text and fine texture wiped, so mostly the page outline is left."""
    bgr = small if small.ndim == 3 else cv2.cvtColor(small, cv2.COLOR_GRAY2BGR)
    # Closing removes thin dark strokes (text, ruled lines); the median calms grain and noise
    # without softening the step between page and surface.
    bgr = cv2.medianBlur(cv2.morphologyEx(bgr, cv2.MORPH_CLOSE, _CLOSE_KERNEL), 5)
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)


def _edge_mask(lab: np.ndarray, low: int, high: int) -> np.ndarray:
    # Lightness and both color channels: white paper on light wood differs mostly in color.
    edges = cv2.Canny(np.ascontiguousarray(lab[:, :, 0]), low, high)
    for channel in (1, 2):
        edges |= cv2.Canny(np.ascontiguousarray(lab[:, :, channel]), low, high)
    # Dilation closes small gaps in the page outline.
    return cv2.dilate(edges, _KERNEL)


def _surface_mask(lab: np.ndarray) -> np.ndarray | None:
    """Everything that does not look like the surface seen along the rim of the frame."""
    height, width = lab.shape[:2]
    m = max(2, round(_BORDER_FRAC * min(height, width)))
    rim = np.concatenate([
        lab[:m].reshape(-1, 3), lab[-m:].reshape(-1, 3),
        lab[m:-m, :m].reshape(-1, 3), lab[m:-m, -m:].reshape(-1, 3),
    ])
    surface = np.median(rim, axis=0)
    distance = cv2.absdiff(lab, np.full_like(lab, surface.astype(np.uint8))).max(axis=2)
    level, _ = cv2.threshold(distance, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if level < _MIN_EDGE_CONTRAST:
        return None   # nothing stands out from the surface
    # Otsu splits a page with a dark header from its own light part. Whatever clearly
    # exceeds the surface's own variation (grain, uneven light) is not surface either.
    variation = float(np.percentile(np.abs(rim.astype(np.float32) - surface).max(axis=1), 95))
    level = min(level, max(1.5 * variation, 1.5 * _MIN_EDGE_CONTRAST))
    _, mask = cv2.threshold(distance, level, 255, cv2.THRESH_BINARY)
    return cv2.morphologyEx(mask, cv2.MORPH_OPEN, _KERNEL)


def _line_crossing(p1: np.ndarray, p2: np.ndarray, p3: np.ndarray, p4: np.ndarray) -> np.ndarray | None:
    d1, d2 = p2 - p1, p4 - p3
    cross = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(cross) < 1e-6:
        return None
    t = ((p3[0] - p1[0]) * d2[1] - (p3[1] - p1[1]) * d2[0]) / cross
    return p1 + t * d1


def _four_longest_sides(polygon: np.ndarray) -> np.ndarray | None:
    """Quad spanned by the polygon's 4 longest sides: restores a rounded, curled or covered corner."""
    n = len(polygon)
    if n == 4:
        return polygon
    lengths = np.linalg.norm(np.roll(polygon, -1, axis=0) - polygon, axis=1)
    sides = np.sort(np.argsort(lengths)[-4:])
    corners = []
    for i in range(4):
        a, b = sides[i], sides[(i + 1) % 4]
        corner = _line_crossing(polygon[a], polygon[(a + 1) % n], polygon[b], polygon[(b + 1) % n])
        if corner is None:
            return None
        corners.append(corner)
    return np.float32(corners)


def _fit_quad(contour: np.ndarray) -> np.ndarray | None:
    hull = cv2.convexHull(contour)
    polygon = cv2.approxPolyDP(hull, 0.01 * cv2.arcLength(hull, True), True).reshape(-1, 2).astype(np.float32)
    if not 4 <= len(polygon) <= 8:
        return None
    quad = _four_longest_sides(polygon)
    if quad is None or cv2.contourArea(contour) < _MIN_FILL * cv2.contourArea(quad):
        return None
    return quad


def _quads(binary: np.ndarray, min_area: float, mode: int) -> list[np.ndarray]:
    contours, _ = cv2.findContours(binary, mode, cv2.CHAIN_APPROX_SIMPLE)
    big = [(cv2.contourArea(c), i) for i, c in enumerate(contours)]
    big = sorted((item for item in big if item[0] >= min_area), reverse=True)[:6]
    quads = (_fit_quad(contours[i]) for _area, i in big)
    return [quad for quad in quads if quad is not None]


def _touches_frame_border(quad: np.ndarray, width: int, height: int) -> bool:
    # Two or more corners on the border: the frame itself, or a page cut off by it.
    margin = max(2.0, 0.01 * min(width, height))
    x, y = quad[:, 0], quad[:, 1]
    on_border = (x < margin) | (y < margin) | (x > width - 1 - margin) | (y > height - 1 - margin)
    return int(on_border.sum()) >= 2


def _corners_are_square_enough(quad: np.ndarray) -> bool:
    before = np.roll(quad, 1, axis=0) - quad
    after = np.roll(quad, -1, axis=0) - quad
    lengths = np.linalg.norm(before, axis=1) * np.linalg.norm(after, axis=1)
    if np.any(lengths < 1e-6):
        return False
    return bool(np.all(np.abs(np.sum(before * after, axis=1) / lengths) <= _MIN_CORNER_COS))


def _edge_support(lab: np.ndarray, quad: np.ndarray) -> float:
    """Share of the weakest side where the inside really looks different from the outside."""
    height, width = lab.shape[:2]
    center = quad.mean(axis=0)
    steps = np.linspace(0.1, 0.9, 24, dtype=np.float32)[:, None]   # corners left out: they may be rounded
    inner, outer = [], []
    for start, end in zip(quad, np.roll(quad, -1, axis=0)):
        side = end - start
        normal = np.float32([-side[1], side[0]]) / max(float(np.linalg.norm(side)), 1e-6)
        if np.dot(center - start, normal) < 0:
            normal = -normal
        points = start + steps * side
        inner.append(points + _EDGE_OFFSET * normal)
        outer.append(points - _EDGE_OFFSET * normal)

    def sample(points: list[np.ndarray]) -> np.ndarray:
        xy = np.rint(np.concatenate(points)).astype(np.intp)
        return lab[np.clip(xy[:, 1], 0, height - 1), np.clip(xy[:, 0], 0, width - 1)].astype(np.float32)

    contrast = np.linalg.norm(sample(inner) - sample(outer), axis=1)
    # Per side: three good sides must not carry a fourth that follows nothing.
    return float((contrast >= _MIN_EDGE_CONTRAST).reshape(4, -1).mean(axis=1).min())


def _is_page(quad: np.ndarray, lab: np.ndarray, min_area: float) -> bool:
    height, width = lab.shape[:2]
    return (
        cv2.contourArea(quad) >= min_area
        and cv2.isContourConvex(quad)
        and not _touches_frame_border(quad, width, height)
        and _corners_are_square_enough(quad)
        and _edge_support(lab, quad) >= _MIN_EDGE_SUPPORT
    )


def _refine(lab: np.ndarray, quad: np.ndarray) -> np.ndarray:
    """Move each side onto the strongest edge next to it, then cross the sides again.

    Sub-pixel (one detection pixel is several pixels of the full frame), and it does
    not care about the corners themselves, which may be rounded, curled or dog-eared.
    """
    picture = lab.astype(np.float32)
    steps = np.linspace(0.12, 0.88, _REFINE_POINTS, dtype=np.float32)[:, None]
    offsets = np.arange(-_REFINE_REACH, _REFINE_REACH + 1, dtype=np.float32)
    rows = np.arange(_REFINE_POINTS)
    lines = []
    for start, end in zip(quad, np.roll(quad, -1, axis=0)):
        side = end - start
        normal = np.float32([-side[1], side[0]]) / max(float(np.linalg.norm(side)), 1e-6)
        points = start + steps * side
        # Brightness/color profile across the side at every point along it.
        grid = points[:, None, :] + offsets[None, :, None] * normal
        profile = cv2.remap(picture, np.ascontiguousarray(grid[..., 0]), np.ascontiguousarray(grid[..., 1]),
                            cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        change = np.linalg.norm(np.diff(profile, axis=1), axis=2)
        peak = np.clip(change.argmax(axis=1), 1, change.shape[1] - 2)
        before, at, after = change[rows, peak - 1], change[rows, peak], change[rows, peak + 1]
        curve = before - 2 * at + after
        shift = np.where(curve < -1e-6, 0.5 * (before - after) / np.minimum(curve, -1e-6), 0.0)
        on_edge = points + (offsets[0] + peak + 0.5 + np.clip(shift, -0.5, 0.5))[:, None] * normal
        on_edge = on_edge[at >= _REFINE_MIN_STEP]
        if len(on_edge) < _REFINE_POINTS // 4:
            lines.append((start, end))   # no clear edge here: keep the rough side
            continue
        vx, vy, x0, y0 = cv2.fitLine(on_edge, cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
        lines.append((np.float32([x0, y0]), np.float32([x0 + vx, y0 + vy])))
    refined = quad.copy()
    for i in range(4):
        corner = _line_crossing(*lines[i - 1], *lines[i])   # corner i joins side i-1 and side i
        # Further than the search reach means a side latched onto something else.
        if corner is not None and np.linalg.norm(corner - quad[i]) <= 2 * _REFINE_REACH:
            refined[i] = corner
    return refined


def detect_page(
    frame_bgr: np.ndarray,
    min_area_frac: float = 0.15,
    canny_low: int = 50,
    canny_high: int = 150,
) -> np.ndarray | None:
    """Corners (TL, TR, BR, BL, float32, pixels of `frame_bgr`) of the page, or None.

    The page may be lighter or darker than the surface, or just a different color;
    it needs a little of the surface visible on every side.
    """
    small, k = shrink(frame_bgr)
    lab = _surface_lab(small)
    min_area = min_area_frac * lab.shape[0] * lab.shape[1]

    # Two independent views of the page: its outline (accurate), and everything that
    # differs from the surface around the rim (survives broken outlines and busy pages).
    found = _quads(_edge_mask(lab, canny_low, canny_high), min_area, cv2.RETR_LIST)
    mask = _surface_mask(lab)
    if mask is not None:
        found += _quads(mask, min_area, cv2.RETR_EXTERNAL)
    pages = [quad for quad in found if _is_page(quad, lab, min_area)]
    if not pages:
        # Last resort: the page is simply the lighter or the darker part of the picture.
        lightness = np.ascontiguousarray(lab[:, :, 0])
        _, light = cv2.threshold(lightness, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        for part in (light, cv2.bitwise_not(light)):
            found = _quads(cv2.morphologyEx(part, cv2.MORPH_OPEN, _KERNEL), min_area, cv2.RETR_EXTERNAL)
            pages += [quad for quad in found if _is_page(quad, lab, min_area)]
    if not pages:
        return None
    quad = max(pages, key=cv2.contourArea)
    return order_corners((_refine(lab, quad) + 0.5) * k - 0.5)


def _crop_to_corners(image: np.ndarray, corners: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    corners = np.asarray(corners, dtype=np.float32).reshape(-1, 2)
    x0, y0 = corners.min(axis=0)
    x1, y1 = corners.max(axis=0)
    # A little padding so the page edge is always fully inside, whatever the corner jitter.
    pad = 0.02 * max(x1 - x0, y1 - y0)
    left, top = max(0, int(x0 - pad)), max(0, int(y0 - pad))
    right, bottom = min(width, int(x1 + pad) + 1), min(height, int(y1 + pad) + 1)
    return image[top:bottom, left:right]


def _fit_long_side(gray: np.ndarray, side: int) -> np.ndarray:
    height, width = gray.shape
    k = max(height, width) // side
    if k >= 2 and min(height, width) >= k:
        # Whole-factor block average first: fast, and it does not alias.
        gray = cv2.resize(gray[: height // k * k, : width // k * k], (width // k, height // k),
                          interpolation=cv2.INTER_AREA)
        height, width = gray.shape
    scale = side / max(height, width)
    if scale < 1:
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        gray = cv2.resize(gray, size, interpolation=cv2.INTER_AREA)
    return gray


def sharpness(image: np.ndarray, corners: np.ndarray | None = None) -> float:
    """Variance of the Laplacian; higher is sharper.

    Measured on a grayscale copy of the image (of the page's bounding box when
    `corners` is given) downscaled so its long side is SHARPNESS_SIDE (512) px,
    so the same threshold works for any camera resolution and page distance.
    Smaller inputs are never upscaled.
    """
    if corners is not None:
        image = _crop_to_corners(image, corners)
    if image.size == 0:
        return 0.0
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = _fit_long_side(gray, SHARPNESS_SIDE)
    _, std = cv2.meanStdDev(cv2.Laplacian(gray, cv2.CV_32F))
    return float(std[0, 0] ** 2)


def content_signature(frame_bgr: np.ndarray, corners: np.ndarray) -> np.ndarray:
    """Small normalized grayscale thumbnail of the flattened page (float32)."""
    small, k = shrink(frame_bgr)
    src = (np.asarray(corners, dtype=np.float32).reshape(4, 2) + 0.5) / k - 0.5
    # Warp at 4x and average down (less aliasing). The outer 5% is left out:
    # the page/table edge is high contrast and moves with every bit of corner jitter.
    side = SIGNATURE_SIZE * 4
    lo, hi = -0.05 * side, 1.05 * side - 1
    dst = np.float32([[lo, lo], [hi, lo], [hi, hi], [lo, hi]])
    warped = cv2.warpPerspective(small, cv2.getPerspectiveTransform(src, dst), (side, side))
    gray = warped if warped.ndim == 2 else cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY)
    thumb = cv2.resize(gray, (SIGNATURE_SIZE, SIGNATURE_SIZE), interpolation=cv2.INTER_AREA)
    # Log brightness minus its local average: the shadow of the hand and phone moves
    # all the time, but it multiplies the brightness, so it (nearly) drops out here.
    detail = np.log(thumb.astype(np.float32) + 8.0)
    detail -= cv2.GaussianBlur(detail, (0, 0), SIGNATURE_SIZE / 24)
    detail -= detail.mean()
    # Unit length for a page with content; a blank page stays near zero instead of
    # having its noise and leftover shadow blown up.
    return detail / (max(float(detail.std()), _SIGNATURE_MIN_STD) * SIGNATURE_SIZE)


def signature_change(a: np.ndarray, b: np.ndarray) -> float:
    """0 = same content, 1 = unrelated (1 - correlation for two pages with content)."""
    return float(min(1.0, 0.5 * float(np.sum((a - b) ** 2))))
