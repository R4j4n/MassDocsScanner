"""Turn a captured frame into a clean scan: flatten, rotate, resize, color mode, JPEG."""

from __future__ import annotations

import cv2
import numpy as np

from .detection import order_corners
from .models import ColorMode

# Cut this share of the long side off every edge of a flattened page: the paper's
# edge is a soft, slightly shadowed transition that would show as a dark rim.
EDGE_TRIM_FRAC = 0.003

_BACKGROUND_SIDE = 600   # the lighting is estimated on a copy with this long side
_BACKGROUND_FLOOR = 64   # darker than this is not paper (the table in a whole-frame capture)
_MAX_LOCAL_DROP = 0.7    # paper is never darker than this share of the brightest paper nearby
_WHITE_POINT = 235       # flattened paper at or above this becomes pure white
_MAX_BLACK_POINT = 110   # limits the contrast stretch, so a blank page stays blank
_ROTATE_CODES = {
    90: cv2.ROTATE_90_CLOCKWISE,
    180: cv2.ROTATE_180,
    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
}


def warp_page(frame_bgr: np.ndarray, corners: np.ndarray) -> np.ndarray:
    """Flatten the page; the output size follows the page's longer edges in the frame."""
    src = order_corners(corners)
    tl, tr, br, bl = src
    width = max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))
    height = max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))
    trim = EDGE_TRIM_FRAC * max(width, height)
    out_w = max(1, round(width - 2 * trim))
    out_h = max(1, round(height - 2 * trim))
    # Corners are points on the page outline, so they map to the outer edge of the
    # border pixels (-0.5), pushed out by the trim.
    lo, right, bottom = -0.5 - trim, out_w - 0.5 + trim, out_h - 0.5 + trim
    dst = np.float32([[lo, lo], [right, lo], [right, bottom], [lo, bottom]])
    matrix = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(frame_bgr, matrix, (out_w, out_h), flags=cv2.INTER_CUBIC,
                               borderMode=cv2.BORDER_REPLICATE)


def _to_gray(img: np.ndarray) -> np.ndarray:
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def _stretch_levels(gray: np.ndarray) -> np.ndarray:
    """Darkest ink to black, paper to white."""
    hist = cv2.calcHist([gray], [0], None, [256], [0, 256]).ravel()
    darkest = int(np.searchsorted(np.cumsum(hist), 0.005 * gray.size))
    black = min(darkest, _MAX_BLACK_POINT)
    levels = (np.arange(256, dtype=np.float32) - black) * (255.0 / (_WHITE_POINT - black))
    return cv2.LUT(gray, np.clip(levels, 0, 255).astype(np.uint8))


def remove_shadows_gray(img_bgr: np.ndarray) -> np.ndarray:
    """Grayscale with even lighting: near-white paper, dark ink. Single channel."""
    gray = _to_gray(img_bgr)
    height, width = gray.shape
    scale = _BACKGROUND_SIDE / max(height, width)
    small = gray
    if scale < 1:
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        small = cv2.resize(gray, size, interpolation=cv2.INTER_AREA)
    # Dilation wipes out the ink and the median smooths the rest: what is left is
    # the bare paper under its lighting. Done small, where it is fast and strokes are thin.
    background = cv2.medianBlur(cv2.dilate(small, np.ones((9, 9), np.uint8)), 21)
    # Lighting changes slowly, so "paper" much darker than paper nearby is really a
    # large solid dark area (logo, photo): do not brighten it.
    reach = max(3, max(small.shape) // 8) | 1
    nearby = cv2.dilate(background, np.ones((reach, reach), np.uint8))
    background = cv2.max(background, cv2.convertScaleAbs(nearby, alpha=_MAX_LOCAL_DROP))
    background = cv2.resize(background, (width, height), interpolation=cv2.INTER_LINEAR)
    background = np.maximum(background, _BACKGROUND_FLOOR)
    # Dividing (rather than subtracting) keeps ink equally dark inside a shadow.
    return _stretch_levels(cv2.divide(gray, background, scale=255))


def to_bw(img_bgr: np.ndarray) -> np.ndarray:
    """Black and white document. Single channel, values 0 and 255."""
    # Thresholding the shadow-free image: blank paper is flat white there, so it cannot speckle.
    flat = cv2.GaussianBlur(remove_shadows_gray(img_bgr), (3, 3), 0)
    block = max(15, max(flat.shape) // 50) | 1
    bw = cv2.adaptiveThreshold(flat, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 12)
    # Adaptive thresholding hollows out solid ink wider than its block; fill it back in.
    bw[flat < 96] = 0
    return bw


def apply_color_mode(img_bgr: np.ndarray, mode: ColorMode) -> np.ndarray:
    mode = ColorMode(mode)
    if mode is ColorMode.GRAY:
        return remove_shadows_gray(img_bgr)
    if mode is ColorMode.BW:
        return to_bw(img_bgr)
    return img_bgr


def rotate(img: np.ndarray, degrees: int) -> np.ndarray:
    """Rotate clockwise by 0, 90, 180 or 270 degrees."""
    degrees %= 360
    if degrees == 0:
        return img
    if degrees not in _ROTATE_CODES:
        raise ValueError(f"rotation must be a multiple of 90, got {degrees}")
    return cv2.rotate(img, _ROTATE_CODES[degrees])


def limit_long_side(img: np.ndarray, max_side: int) -> np.ndarray:
    """Shrink so the longer side is at most `max_side`; never enlarges."""
    height, width = img.shape[:2]
    scale = max_side / max(height, width)
    if scale >= 1:
        return img
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return cv2.resize(img, size, interpolation=cv2.INTER_AREA)


def process_page(
    frame_bgr: np.ndarray,
    corners: np.ndarray | None,
    color_mode: ColorMode,
    rotation: int = 0,
    auto_portrait: bool = True,
    max_long_side: int = 2500,
) -> np.ndarray:
    """Frame + page corners -> finished scan (corners None: the whole frame)."""
    page = frame_bgr if corners is None else warp_page(frame_bgr, corners)
    if auto_portrait and page.shape[1] > page.shape[0]:
        page = rotate(page, 90)
    page = rotate(page, rotation)
    page = limit_long_side(page, max_long_side)
    return apply_color_mode(page, color_mode)


def encode_jpeg(img: np.ndarray, quality: int = 85) -> bytes:
    quality = min(100, max(1, int(quality)))
    ok, buffer = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("JPEG encoding failed")
    return buffer.tobytes()
