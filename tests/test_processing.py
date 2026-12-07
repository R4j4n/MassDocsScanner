from __future__ import annotations

import cv2
import numpy as np
import pytest

from docscan.detection import detect_page
from docscan.models import ColorMode
from docscan.processing import (
    apply_color_mode,
    encode_jpeg,
    limit_long_side,
    process_page,
    remove_shadows_gray,
    rotate,
    to_bw,
    warp_page,
)

FRAME = (1920, 1080)
WORDS = "cash report total amount date invoice balance paid due sales tax net gross".split()


def page_image(seed: int = 1, width: int = 800, height: int = 1130) -> np.ndarray:
    """A light page: text in the upper part, a solid block, blank paper at the bottom."""
    rng = np.random.default_rng(seed)
    page = np.full((height, width, 3), 236, np.uint8)
    for y in range(90, height - 400, 45):
        text = " ".join(rng.choice(WORDS, int(rng.integers(5, 9))))
        cv2.putText(page, text, (60, y), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (40, 40, 40), 2, cv2.LINE_AA)
    cv2.rectangle(page, (500, height - 380), (700, height - 280), (30, 30, 30), -1)
    return page


def page_quad(size: tuple[int, int] = FRAME, height_frac: float = 0.85) -> np.ndarray:
    width, height = size
    h = height_frac * height
    w = h * 0.707
    x0, y0 = (width - w) / 2, (height - h) / 2
    t = 0.03 * h
    return np.float32([[x0 + t, y0], [x0 + w, y0 + t / 2], [x0 + w - t / 2, y0 + h], [x0, y0 + h - t]])


def render(page: np.ndarray, quad: np.ndarray, size: tuple[int, int] = FRAME) -> np.ndarray:
    ph, pw = page.shape[:2]
    matrix = cv2.getPerspectiveTransform(np.float32([[0, 0], [pw, 0], [pw, ph], [0, ph]]), np.float32(quad))
    return cv2.warpPerspective(page, matrix, size, borderValue=(14, 14, 14))


def shaded(img: np.ndarray, darkest: float = 0.45, noise: float = 3.0) -> np.ndarray:
    """Soft shadow growing towards the right edge, plus sensor noise."""
    ramp = np.linspace(1.0, darkest, img.shape[1], dtype=np.float32)[None, :, None]
    grain = np.random.default_rng(7).normal(0, noise, img.shape)
    return np.clip(img * ramp + grain, 0, 255).astype(np.uint8)


def edge_lengths(quad: np.ndarray) -> tuple[float, float]:
    tl, tr, br, bl = quad
    width = max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))
    height = max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))
    return float(width), float(height)


def test_warp_size_comes_from_the_page_edges():
    quad = page_quad()
    warped = warp_page(render(page_image(), quad), quad)
    width, height = edge_lengths(quad)
    assert warped.ndim == 3 and warped.dtype == np.uint8
    # Only a thin rim (well under 1% per side) is trimmed off.
    assert 0.985 * width <= warped.shape[1] <= width + 1
    assert 0.985 * height <= warped.shape[0] <= height + 1


def test_warp_flattens_the_page_without_a_dark_rim():
    page = page_image()
    quad = page_quad()
    warped = warp_page(render(page, quad), quad)
    gray = cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY)
    for edge in (gray[0], gray[-1], gray[:, 0], gray[:, -1]):
        assert edge.min() > 200   # paper all the way round, no table
    expected = cv2.resize(page, (warped.shape[1], warped.shape[0]), interpolation=cv2.INTER_AREA)
    difference = cv2.absdiff(cv2.GaussianBlur(warped, (0, 0), 3), cv2.GaussianBlur(expected, (0, 0), 3))
    assert difference.mean() < 4


def test_warp_accepts_corners_in_any_order():
    quad = page_quad()
    frame = render(page_image(), quad)
    np.testing.assert_array_equal(warp_page(frame, quad), warp_page(frame, quad[[2, 0, 3, 1]]))


def test_remove_shadows_gives_white_paper_and_dark_ink():
    page = page_image()
    flat = remove_shadows_gray(shaded(page))
    assert flat.ndim == 2 and flat.dtype == np.uint8 and flat.shape == page.shape[:2]
    blank = flat[-200:, :]
    # Near-white everywhere, in the lit half and in the shadow.
    assert blank[:, :400].mean() > 250 and blank[:, 400:].mean() > 250
    assert (blank < 225).mean() < 0.001
    ink = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)[:700] < 60
    lit, shadow = ink.copy(), ink.copy()
    lit[:, 250:] = False
    shadow[:, :450] = False
    assert lit.sum() > 500 and shadow.sum() > 500
    assert flat[:700][lit].mean() < 50      # ink is dark in the light...
    assert flat[:700][shadow].mean() < 50   # ...and just as dark inside the shadow


def test_remove_shadows_keeps_a_solid_dark_area_dark():
    flat = remove_shadows_gray(shaded(page_image()))
    block = flat[1130 - 360:1130 - 300, 520:680]
    assert block.mean() < 40


def test_remove_shadows_leaves_a_blank_page_blank():
    blank = np.full((1130, 800, 3), 236, np.uint8)
    flat = remove_shadows_gray(shaded(blank))
    assert flat.mean() > 252
    assert flat.min() > 200   # noise is not stretched into grey specks


def test_bw_is_two_level_with_crisp_text_and_no_speckle():
    page = page_image()
    bw = to_bw(shaded(page))
    assert bw.ndim == 2 and bw.dtype == np.uint8
    assert set(np.unique(bw)) == {0, 255}
    assert (bw[-200:, :] == 0).sum() == 0                        # blank paper: not one black pixel
    assert (bw[: 60, :] == 0).sum() == 0
    ink = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY) < 128
    agreement = ((bw == 0) == ink).mean()
    assert agreement > 0.985                                     # the same strokes as the original
    assert (bw[1130 - 360:1130 - 300, 520:680] == 0).all()       # solid block is filled, not hollow


def test_bw_of_a_blank_page_is_all_white():
    blank = np.full((1130, 800, 3), 236, np.uint8)
    assert (to_bw(shaded(blank)) == 255).all()


def test_apply_color_mode():
    page = shaded(page_image())
    assert apply_color_mode(page, ColorMode.COLOR) is page
    np.testing.assert_array_equal(apply_color_mode(page, ColorMode.GRAY), remove_shadows_gray(page))
    np.testing.assert_array_equal(apply_color_mode(page, ColorMode.BW), to_bw(page))
    assert apply_color_mode(page, "gray").ndim == 2   # stored values work too


def test_rotate_is_clockwise():
    img = np.zeros((20, 30, 3), np.uint8)
    img[0, 0] = (1, 2, 3)   # marker in the top-left corner
    assert rotate(img, 0) is img
    quarter = rotate(img, 90)
    assert quarter.shape == (30, 20, 3) and tuple(quarter[0, -1]) == (1, 2, 3)   # now top-right
    half = rotate(img, 180)
    assert half.shape == (20, 30, 3) and tuple(half[-1, -1]) == (1, 2, 3)
    three = rotate(img, 270)
    assert three.shape == (30, 20, 3) and tuple(three[-1, 0]) == (1, 2, 3)       # bottom-left
    np.testing.assert_array_equal(rotate(img, 360), img)
    np.testing.assert_array_equal(rotate(img, -90), three)
    with pytest.raises(ValueError):
        rotate(img, 45)


def test_limit_long_side():
    img = np.zeros((1000, 400, 3), np.uint8)
    assert limit_long_side(img, 500).shape == (500, 200, 3)
    assert limit_long_side(np.zeros((400, 1000), np.uint8), 500).shape == (200, 500)
    assert limit_long_side(img, 1000) is img
    assert limit_long_side(img, 5000) is img   # never enlarges


def test_process_page_makes_a_clean_upright_scan():
    quad = page_quad()
    frame = shaded(render(page_image(), quad), darkest=0.6)
    found = detect_page(frame)
    assert found is not None
    scan = process_page(frame, found, ColorMode.GRAY)
    width, height = edge_lengths(quad)
    assert scan.ndim == 2
    assert scan.shape[0] > scan.shape[1]
    assert abs(scan.shape[0] - height) < 0.02 * height and abs(scan.shape[1] - width) < 0.02 * width
    assert (scan > 240).mean() > 0.85   # mostly clean white paper
    assert (scan < 80).mean() > 0.02    # with dark text on it
    for edge in (scan[0], scan[-1], scan[:, 0], scan[:, -1]):
        assert edge.mean() > 245        # no dark rim from the table


def test_process_page_color_modes_and_size_limit():
    quad = page_quad()
    frame = render(page_image(), quad)
    color = process_page(frame, quad, ColorMode.COLOR, max_long_side=600)
    assert color.ndim == 3 and max(color.shape[:2]) == 600
    bw = process_page(frame, quad, ColorMode.BW, max_long_side=600)
    assert bw.shape == color.shape[:2] and set(np.unique(bw)) == {0, 255}


def test_process_page_auto_portrait_and_manual_rotation():
    page = page_image()
    landscape_quad = np.float32([[400, 200], [1500, 220], [1480, 900], [380, 880]])
    frame = render(page, landscape_quad)
    assert process_page(frame, landscape_quad, ColorMode.COLOR).shape[0] > 1000         # turned upright
    kept = process_page(frame, landscape_quad, ColorMode.COLOR, auto_portrait=False)
    assert kept.shape[1] > kept.shape[0]
    # Manual rotation is applied after auto portrait.
    turned = process_page(frame, landscape_quad, ColorMode.COLOR, rotation=90)
    assert turned.shape[1] > turned.shape[0]
    upright = process_page(frame, landscape_quad, ColorMode.COLOR)
    np.testing.assert_array_equal(process_page(frame, landscape_quad, ColorMode.COLOR, rotation=180),
                                  rotate(upright, 180))


def test_process_page_without_corners_uses_the_whole_frame():
    frame = render(page_image(), page_quad())
    whole = process_page(frame, None, ColorMode.COLOR, auto_portrait=False)
    assert whole is frame
    assert process_page(frame, None, ColorMode.COLOR).shape == (1920, 1080, 3)
    assert process_page(frame, None, ColorMode.GRAY, max_long_side=960).shape == (960, 540)


def test_encode_jpeg():
    color = shaded(page_image())
    data = encode_jpeg(color)
    assert isinstance(data, bytes) and data[:2] == b"\xff\xd8" and data[-2:] == b"\xff\xd9"
    decoded = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
    assert decoded.shape == color.shape
    assert cv2.absdiff(decoded, color).mean() < 5
    assert len(encode_jpeg(color, 95)) > len(data) > len(encode_jpeg(color, 40))


def test_encode_jpeg_single_channel():
    gray = remove_shadows_gray(page_image())
    decoded = cv2.imdecode(np.frombuffer(encode_jpeg(gray), np.uint8), cv2.IMREAD_UNCHANGED)
    assert decoded.shape == gray.shape   # stays a one-channel JPEG
