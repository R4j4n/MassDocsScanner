from __future__ import annotations

import cv2
import numpy as np
import pytest

from docscan.detection import (
    SIGNATURE_SIZE,
    content_signature,
    detect_page,
    order_corners,
    sharpness,
    signature_change,
)

HD = (1280, 720)
UHD = (3840, 2160)
WORDS = "cash report total amount date invoice balance paid due sales tax net gross".split()


def page_image(seed: int, width: int = 620, height: int = 877) -> np.ndarray:
    """A light page with a few lines of text, different for every seed."""
    rng = np.random.default_rng(seed)
    page = np.full((height, width, 3), 236, np.uint8)
    y = 70
    while y < height - 40:
        text = " ".join(rng.choice(WORDS, int(rng.integers(2, 6))))
        cv2.putText(page, text, (int(rng.integers(40, 120)), y), cv2.FONT_HERSHEY_SIMPLEX,
                    0.6, (40, 40, 40), 2, cv2.LINE_AA)
        y += int(rng.integers(24, 60))
    return page


def page_quad(size: tuple[int, int], height_frac: float = 0.85, center_x: float = 0.5) -> np.ndarray:
    """Slightly tilted page corners (TL, TR, BR, BL) in a frame of `size`."""
    width, height = size
    h = height_frac * height
    w = h * 0.707
    x0, y0 = center_x * width - w / 2, (height - h) / 2
    t = 0.03 * h
    return np.float32([[x0 + t, y0], [x0 + w, y0 + t / 2], [x0 + w - t / 2, y0 + h], [x0, y0 + h - t]])


def render(page: np.ndarray, quad: np.ndarray, size: tuple[int, int], seed: int = 0, noise: float = 2.0) -> np.ndarray:
    """The page lying on a black table, as a noisy camera frame."""
    ph, pw = page.shape[:2]
    matrix = cv2.getPerspectiveTransform(np.float32([[0, 0], [pw, 0], [pw, ph], [0, ph]]), np.float32(quad))
    inside = cv2.warpPerspective(np.full((ph, pw), 255, np.uint8), matrix, size)
    frame = cv2.warpPerspective(page, matrix, size, flags=cv2.INTER_AREA)
    frame[inside == 0] = 14
    if noise:
        grain = np.random.default_rng(seed).normal(0, noise, frame.shape)
        frame = np.clip(frame + grain, 0, 255).astype(np.uint8)
    return frame


def corner_error(found: np.ndarray, truth: np.ndarray) -> float:
    return float(np.linalg.norm(found - truth, axis=1).max())


def test_order_corners_is_tl_tr_br_bl_for_any_input_order():
    expected = np.float32([[10, 12], [200, 5], [210, 300], [4, 290]])
    rng = np.random.default_rng(0)
    for _ in range(10):
        ordered = order_corners(expected[rng.permutation(4)])
        assert ordered.dtype == np.float32 and ordered.shape == (4, 2)
        np.testing.assert_array_equal(ordered, expected)


def test_order_corners_accepts_contour_shape():
    contour = np.array([[[210, 300]], [[10, 12]], [[4, 290]], [[200, 5]]], np.int32)
    np.testing.assert_array_equal(order_corners(contour)[0], [10, 12])


def test_detect_page_returns_ordered_corners():
    quad = page_quad(HD)
    found = detect_page(render(page_image(1), quad, HD))
    assert found is not None
    assert found.dtype == np.float32 and found.shape == (4, 2)
    assert corner_error(found, quad) < 2.0   # same order as the truth: TL, TR, BR, BL


def test_detect_page_on_full_resolution_frame():
    quad = page_quad(UHD)
    found = detect_page(render(page_image(1), quad, UHD, noise=0))
    assert found is not None
    # Detection ran on a ~5x smaller copy; corners must still be right in 4K pixels.
    assert corner_error(found, quad) < 5.0


def test_detect_page_with_a_rotated_page():
    quad = page_quad(HD, height_frac=0.7)
    center = quad.mean(axis=0)
    turn = cv2.getRotationMatrix2D((float(center[0]), float(center[1])), 25, 1.0)
    rotated = (np.hstack([quad, np.ones((4, 1), np.float32)]) @ turn.T).astype(np.float32)
    found = detect_page(render(page_image(2), rotated, HD))
    assert found is not None
    assert corner_error(found, order_corners(rotated)) < 2.0


def test_detect_page_none_on_empty_table():
    empty = render(page_image(1), page_quad(HD), HD)
    empty[:] = np.random.default_rng(3).integers(8, 22, empty.shape, dtype=np.uint8)
    assert detect_page(empty) is None


def test_detect_page_rejects_the_frame_border():
    bright = np.full((720, 1280, 3), 230, np.uint8)
    assert detect_page(bright) is None
    # A light frame with a dark rim: the only "quad" is the frame itself.
    cv2.rectangle(bright, (0, 0), (1279, 719), (10, 10, 10), 3)
    assert detect_page(bright) is None


def test_detect_page_rejects_a_page_cut_off_by_the_frame():
    quad = page_quad(HD) + np.float32([0, 250])   # bottom edge is outside the frame
    assert detect_page(render(page_image(1), quad, HD)) is None


def test_detect_page_rejects_small_pages():
    quad = page_quad(HD, height_frac=0.3)   # about 5% of the frame
    frame = render(page_image(1), quad, HD)
    assert detect_page(frame) is None
    assert detect_page(frame, min_area_frac=0.02) is not None


@pytest.mark.parametrize("shape", [
    [(300, 100), (640, 380), (980, 100), (640, 640)],                           # arrow head: 4 corners, not convex
    [(300, 80), (900, 80), (900, 360), (600, 360), (600, 640), (300, 640)],     # L shape
    [(640, 80), (1000, 640), (280, 640)],                                       # triangle
])
def test_detect_page_rejects_shapes_that_are_not_convex_quads(shape):
    frame = np.full((720, 1280, 3), 14, np.uint8)
    cv2.fillPoly(frame, [np.array(shape, np.int32)], (236, 236, 236))
    assert detect_page(frame) is None


def test_detect_page_falls_back_to_threshold_when_canny_finds_nothing():
    quad = page_quad(HD)
    frame = render(page_image(1), quad, HD)
    # Thresholds no edge can reach: only the Otsu fallback can find the page.
    found = detect_page(frame, canny_low=100000, canny_high=200000)
    assert found is not None
    assert corner_error(found, quad) < 2.5


def _field(rng: np.random.Generator, size: tuple[int, int], sigma_x: float, sigma_y: float) -> np.ndarray:
    width, height = size
    noise = cv2.GaussianBlur(rng.normal(0, 1, (height, width)).astype(np.float32), (0, 0),
                             sigmaX=sigma_x, sigmaY=sigma_y)
    return (noise / noise.std())[..., None]


def surface(kind: str, size: tuple[int, int] = HD, seed: int = 5) -> np.ndarray:
    """A table top (BGR) for the page to lie on."""
    rng = np.random.default_rng(seed)
    width, height = size
    plain = {"light gray": (195, 195, 195), "beige": (190, 215, 230), "green mat": (60, 120, 50),
             "white desk": (240, 240, 240), "white paper": (236, 236, 236), "shadowed gray": (120, 120, 120)}
    if kind in plain:
        table = np.float32(plain[kind]) + rng.normal(0, 3, (height, width, 3))
    elif kind == "light wood":
        table = np.float32((130, 175, 205)) + _field(rng, size, 40, 1.2) * 12
    elif kind == "dark wood":
        table = np.float32((40, 60, 90)) + _field(rng, size, 40, 1.2) * 12
    elif kind == "blue cloth":
        table = np.float32((150, 90, 40)) + _field(rng, size, 2, 2) * 8
    elif kind == "granite":
        table = np.float32((110, 110, 110)) + _field(rng, size, 2, 2) * 25
    else:
        raise ValueError(kind)
    if kind == "shadowed gray":
        # Light falling off across the table, as under one lamp or the shadow of the phone.
        table = table * np.linspace(1.0, 0.55, width, dtype=np.float32)[None, :, None]
    return np.clip(table, 0, 255).astype(np.uint8)


def lay(page: np.ndarray, quad: np.ndarray, table: np.ndarray, seed: int = 0) -> np.ndarray:
    """The page lying on `table`, as a noisy camera frame."""
    size = (table.shape[1], table.shape[0])
    ph, pw = page.shape[:2]
    matrix = cv2.getPerspectiveTransform(np.float32([[0, 0], [pw, 0], [pw, ph], [0, ph]]), np.float32(quad))
    inside = cv2.warpPerspective(np.full((ph, pw), 255, np.uint8), matrix, size)
    frame = table.copy()
    frame[inside > 0] = cv2.warpPerspective(page, matrix, size, flags=cv2.INTER_AREA)[inside > 0]
    grain = np.random.default_rng(seed).normal(0, 2, frame.shape)
    return np.clip(frame + grain, 0, 255).astype(np.uint8)


@pytest.mark.parametrize("kind", [
    "light wood", "dark wood", "light gray", "beige", "blue cloth", "granite", "green mat", "shadowed gray",
])
def test_detect_page_white_paper_on_any_surface(kind):
    quad = page_quad(HD)
    found = detect_page(lay(page_image(1), quad, surface(kind)))
    assert found is not None
    assert corner_error(found, quad) < 3.0


def test_detect_page_darker_than_the_surface():
    quad = page_quad(HD)
    kraft = page_image(2)
    kraft[(kraft > 200).all(axis=2)] = (120, 160, 190)   # brown paper
    for page in (kraft, 255 - page_image(3)):            # and a dark page with light text
        found = detect_page(lay(page, quad, surface("white desk")))
        assert found is not None
        assert corner_error(found, quad) < 3.0


def test_detect_page_keeps_a_dark_header_band():
    quad = page_quad(HD)
    page = page_image(4)
    page[:120] = (60, 40, 30)   # full-width dark letterhead: must not be cropped off
    found = detect_page(lay(page, quad, surface("light wood")))
    assert found is not None
    assert corner_error(found, quad) < 3.0


def test_detect_page_restores_a_folded_corner():
    quad = page_quad(HD)
    table = surface("dark wood")
    frame = lay(page_image(1), quad, table)
    # Dog-ear: the top right corner is folded away and the table shows there.
    ear = np.int32([quad[1], quad[1] + (-45, 0), quad[1] + (0, 45)])
    mask = cv2.fillPoly(np.zeros(frame.shape[:2], np.uint8), [ear], 255)
    frame[mask > 0] = table[mask > 0]
    found = detect_page(frame)
    assert found is not None
    assert corner_error(found, quad) < 4.0


def test_detect_page_none_when_the_surface_looks_like_the_paper():
    assert detect_page(lay(page_image(1), page_quad(HD), surface("white paper"))) is None


def test_detect_page_none_on_an_empty_textured_surface():
    for kind in ("light wood", "granite", "shadowed gray"):
        assert detect_page(surface(kind)) is None


def test_sharpness_drops_when_blurred():
    quad = page_quad(HD)
    frame = render(page_image(1), quad, HD)
    blurred = cv2.GaussianBlur(frame, (0, 0), 4)
    sharp_value = sharpness(frame, quad)
    assert sharp_value > 200
    assert sharpness(blurred, quad) < sharp_value / 10
    assert sharpness(blurred) < sharpness(frame)   # whole image, no corners


def test_sharpness_means_the_same_at_any_camera_resolution():
    quad = page_quad(UHD)
    big_page = cv2.resize(page_image(1), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    uhd = cv2.GaussianBlur(render(big_page, quad, UHD, noise=0), (0, 0), 1.2)
    full_hd = cv2.resize(uhd, (1920, 1080), interpolation=cv2.INTER_AREA)
    for blur in (0, 6):
        frame = cv2.GaussianBlur(uhd, (0, 0), blur) if blur else uhd
        smaller = cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_AREA) if blur else full_hd
        ratio = sharpness(frame, quad) / sharpness(smaller, quad / 2)
        assert 0.6 < ratio < 1.6, (blur, ratio)


def test_sharpness_of_an_empty_region_is_zero():
    assert sharpness(np.zeros((0, 10, 3), np.uint8)) == 0.0


def test_signature_same_page_with_jitter_barely_changes():
    rng = np.random.default_rng(5)
    page = page_image(1)
    base_quad = page_quad(HD)
    base = content_signature(render(page, base_quad, HD), base_quad)
    assert base.shape == (SIGNATURE_SIZE, SIGNATURE_SIZE) and base.dtype == np.float32
    for seed in range(5):
        quad = base_quad + rng.uniform(-5, 5, (4, 2)).astype(np.float32)
        frame = render(page, quad, HD, seed=seed + 1)
        found = detect_page(frame)
        assert signature_change(base, content_signature(frame, found)) < 0.1


def test_signature_ignores_a_soft_shadow():
    page, quad = page_image(1), page_quad(HD)
    frame = render(page, quad, HD)
    xx = np.arange(HD[0], dtype=np.float32)[None, :, None]
    yy = np.arange(HD[1], dtype=np.float32)[:, None, None]
    plain = content_signature(frame, quad)
    for center_x in (500, 640, 780):
        shadow = 1.0 - 0.5 * np.exp(-(((xx - center_x) / 170) ** 2 + ((yy - 400) / 200) ** 2))
        shaded = (frame * shadow).astype(np.uint8)
        assert signature_change(plain, content_signature(shaded, quad)) < 0.1


def test_signature_different_page_changes_a_lot():
    quad = page_quad(HD)
    first = content_signature(render(page_image(1), quad, HD), quad)
    second = content_signature(render(page_image(2), quad, HD), quad)
    change = signature_change(first, second)
    assert 0.4 < change <= 1.0
    assert signature_change(first, first) == 0.0


def test_signature_blank_pages_do_not_differ_by_noise():
    quad = page_quad(HD)
    blank = np.full((877, 620, 3), 236, np.uint8)
    first = content_signature(render(blank, quad, HD, seed=1, noise=4), quad)
    second = content_signature(render(blank, quad, HD, seed=2, noise=4), quad)
    assert signature_change(first, second) < 0.1
    # ...but a blank page is not the same as a written one.
    written = content_signature(render(page_image(1), quad, HD), quad)
    assert signature_change(first, written) > 0.25
