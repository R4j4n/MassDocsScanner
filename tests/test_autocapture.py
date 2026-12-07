from __future__ import annotations

import time

import cv2
import numpy as np
import pytest

from docscan import camera
from docscan.autocapture import AutoCaptureEngine, CaptureEvent, CaptureState, Metrics
from docscan.camera import CameraReader
from docscan.settings import AppSettings

HD = (1280, 720)
UHD = (3840, 2160)
FPS = 30.0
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


def page_quad(size: tuple[int, int], center_x: float = 0.5) -> np.ndarray:
    width, height = size
    h = 0.85 * height
    w = h * 0.707
    x0, y0 = center_x * width - w / 2, (height - h) / 2
    t = 0.03 * h
    return np.float32([[x0 + t, y0], [x0 + w, y0 + t / 2], [x0 + w - t / 2, y0 + h], [x0, y0 + h - t]])


# Sensor noise (sigma 2), generated once: a random window of it is added to each frame.
GRAIN = np.random.default_rng(0).normal(0, 2.0, (HD[1] + 64, HD[0] + 64, 3)).round().astype(np.int16)


def render(page: np.ndarray, quad: np.ndarray, size: tuple[int, int], seed: int = 0, noise: bool = True) -> np.ndarray:
    """The page lying on a black table, as a (noisy) camera frame."""
    ph, pw = page.shape[:2]
    matrix = cv2.getPerspectiveTransform(np.float32([[0, 0], [pw, 0], [pw, ph], [0, ph]]), np.float32(quad))
    frame = cv2.warpPerspective(page, matrix, size, borderValue=(14, 14, 14))
    if noise:
        dy, dx = np.random.default_rng(seed).integers(0, 64, 2)
        frame = cv2.add(frame, GRAIN[dy:dy + size[1], dx:dx + size[0]], dtype=cv2.CV_8U)
    return frame


def table(size: tuple[int, int] = HD) -> np.ndarray:
    return np.full((size[1], size[0], 3), 14, np.uint8)


def handheld(page_seed: int, count: int, seed: int = 0, size: tuple[int, int] = HD,
             jitter: float = 0.004, noise: bool = True) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """Frames of one page as seen from a shaky hand, with the true corners of each."""
    rng = np.random.default_rng(1000 * page_seed + seed)
    page = page_image(page_seed)
    base = page_quad(size)
    quads = [base + rng.uniform(-jitter, jitter, (4, 2)).astype(np.float32) * size[0] for _ in range(count)]
    frames = [render(page, quad, size, seed=int(rng.integers(1 << 30)), noise=noise) for quad in quads]
    return frames, quads


class Feeder:
    """Feeds frames at 30 fps with explicit times and collects what the engine says."""

    def __init__(self, engine: AutoCaptureEngine) -> None:
        self.engine = engine
        self.now = 100.0
        self.events: list[tuple[float, CaptureEvent]] = []
        self.metrics: Metrics | None = None
        self.corners: np.ndarray | None = None
        self.states: list[CaptureState] = []

    def feed(self, frames: list[np.ndarray]) -> list[CaptureEvent]:
        new = []
        for frame in frames:
            self.corners, self.metrics, event = self.engine.process(frame, now=self.now)
            self.states.append(self.metrics.state)
            if event is not None:
                self.events.append((self.now, event))
                new.append(event)
            self.now += 1 / FPS
        return new


@pytest.fixture
def feeder() -> Feeder:
    return Feeder(AutoCaptureEngine(AppSettings()))


def test_steady_page_with_jitter_fires_once(feeder):
    frames, quads = handheld(1, 60)
    start = feeder.now
    events = feeder.feed(frames)
    assert len(events) == 1
    event = events[0]
    # The event carries one of the original full frames and that frame's own corners.
    index = next(i for i, frame in enumerate(frames) if frame is event.frame)
    assert np.linalg.norm(event.corners - quads[index], axis=1).max() < 2.5
    assert event.corners.dtype == np.float32 and event.corners.shape == (4, 2)
    assert event.sharpness >= AppSettings().sharpness_min
    fired_at = feeder.events[0][0]
    assert AppSettings().stable_seconds <= fired_at - start < AppSettings().stable_seconds + 0.2
    assert CaptureState.STEADY in feeder.states   # green before the capture
    assert feeder.metrics.state is CaptureState.WAITING


def test_metrics_while_tracking(feeder):
    frames, quads = handheld(1, 8)
    feeder.feed(frames)
    metrics = feeder.metrics
    assert metrics.detected and metrics.hits == 8 and metrics.window == 10
    assert 0 < metrics.corner_move_frac < AppSettings().corner_tol_frac
    assert metrics.stable_for == pytest.approx(7 / FPS)
    assert metrics.sharpness > AppSettings().sharpness_min
    assert metrics.change == 0.0
    assert metrics.state is CaptureState.DETECTED
    assert np.linalg.norm(feeder.corners - quads[-1], axis=1).max() < 2.5


def test_no_page_is_searching(feeder):
    assert feeder.feed([table()] * 5) == []
    assert feeder.corners is None
    assert feeder.metrics.state is CaptureState.SEARCHING
    assert not feeder.metrics.detected and feeder.metrics.hits == 0


def test_event_is_the_sharpest_frame_of_the_window(feeder):
    frames, _ = handheld(1, 30)
    soft = [cv2.GaussianBlur(frame, (0, 0), 1.0) for frame in frames]
    soft[6] = frames[6]
    events = feeder.feed(soft)
    assert len(events) == 1
    assert events[0].frame is soft[6]


def test_blurred_page_does_not_fire(feeder):
    frames, _ = handheld(1, 60)
    blurred = [cv2.GaussianBlur(frame, (0, 0), 4) for frame in frames]
    assert feeder.feed(blurred) == []
    assert feeder.metrics.detected
    assert feeder.metrics.sharpness < AppSettings().sharpness_min
    assert feeder.metrics.state is CaptureState.DETECTED
    # The same page in focus is captured.
    assert len(feeder.feed(frames)) == 1


def test_moving_page_does_not_fire(feeder):
    page = page_image(1)
    frames = []
    for i in range(60):
        # Slides back and forth by 1% of the width per frame: never inside 2% for half a second.
        offset = 0.08 * abs((i % 16) - 8) / 8 - 0.04
        frames.append(render(page, page_quad(HD, center_x=0.5 + offset), HD, seed=i))
    assert feeder.feed(frames) == []
    assert feeder.metrics.stable_for < AppSettings().stable_seconds
    assert CaptureState.STEADY not in feeder.states


def test_occasional_missed_detections_are_tolerated(feeder):
    frames, _ = handheld(1, 40)
    for i in range(3, 40, 5):
        frames[i] = table()   # detection fails on every fifth frame
    assert len(feeder.feed(frames)) == 1


def test_too_many_missed_detections_do_not_fire(feeder):
    frames, _ = handheld(1, 60)
    for i in range(60):
        if i % 5 in (1, 3):
            frames[i] = table()   # 6 hits in 10: below detect_min_hits
    assert feeder.feed(frames) == []


def test_same_page_left_in_view_does_not_fire_twice(feeder):
    frames, _ = handheld(1, 150)
    assert len(feeder.feed(frames)) == 1
    assert feeder.metrics.state is CaptureState.WAITING
    assert feeder.metrics.change < AppSettings().change_threshold


def test_shadow_moving_over_the_captured_page_does_not_fire_again(feeder):
    frames, _ = handheld(1, 90)
    xx = np.arange(2 * HD[0], dtype=np.float32)[None, :]
    yy = np.arange(HD[1], dtype=np.float32)[:, None]
    # A soft shadow that halves the brightness, as cast by the hand holding the phone.
    shadow = 1.0 - 0.5 * np.exp(-(((xx - HD[0]) / 170) ** 2 + ((yy - 400) / 200) ** 2))
    shaded = []
    for i, frame in enumerate(frames):
        offset = 400 + 4 * i   # it drifts across the page
        shaded.append((frame * shadow[:, offset:offset + HD[0], None]).astype(np.uint8))
    assert len(feeder.feed(shaded)) == 1
    assert feeder.metrics.state is CaptureState.WAITING


def test_second_page_fires_after_the_first_left(feeder):
    assert len(feeder.feed(handheld(1, 40)[0])) == 1
    assert feeder.feed([table()] * 12) == []
    assert feeder.metrics.state is CaptureState.SEARCHING
    events = feeder.feed(handheld(2, 40)[0])
    assert len(events) == 1
    assert len(feeder.events) == 2


def test_identical_page_fires_again_after_leaving_the_view(feeder):
    assert len(feeder.feed(handheld(1, 40)[0])) == 1
    feeder.feed([table()] * 12)
    assert len(feeder.feed(handheld(1, 40, seed=1)[0])) == 1


def test_a_brief_dropout_does_not_release_the_duplicate_guard(feeder):
    assert len(feeder.feed(handheld(1, 40)[0])) == 1
    feeder.feed([table()] * 3)
    assert feeder.feed(handheld(1, 60, seed=1)[0]) == []


def test_different_page_swapped_in_place_fires_on_content_change(feeder):
    first, _ = handheld(1, 40)
    second, _ = handheld(2, 40)
    assert len(feeder.feed(first)) == 1
    changed_at = feeder.now
    events = feeder.feed(second)
    assert len(events) == 1
    assert any(events[0].frame is frame for frame in second)
    # The new page had to be steady for the full time again.
    assert feeder.events[1][0] - changed_at >= AppSettings().stable_seconds
    assert feeder.metrics.state is CaptureState.WAITING


def test_disabled_engine_updates_metrics_without_firing(feeder):
    feeder.engine.enabled = False
    frames, _ = handheld(1, 60)
    assert feeder.feed(frames[:40]) == []
    assert feeder.metrics.state is CaptureState.STEADY
    assert feeder.metrics.stable_for > AppSettings().stable_seconds
    feeder.engine.enabled = True
    assert len(feeder.feed(frames[40:])) == 1


def test_notify_captured_arms_the_duplicate_guard(feeder):
    frames, _ = handheld(1, 70)
    feeder.feed(frames[:5])
    feeder.engine.notify_captured(frames[4], feeder.corners)   # manual capture
    assert feeder.feed(frames[5:]) == []
    assert feeder.metrics.state is CaptureState.WAITING
    # A different page is still captured automatically.
    assert len(feeder.feed(handheld(2, 40)[0])) == 1


def test_notify_captured_without_corners_finds_the_page_itself(feeder):
    frames, _ = handheld(1, 60)
    feeder.engine.notify_captured(frames[0], None)
    assert feeder.feed(frames) == []
    # No page in the frame: nothing to guard, and no error.
    feeder.engine.reset()
    feeder.engine.notify_captured(table(), None)
    assert len(feeder.feed(frames)) == 1


def test_reset_forgets_the_duplicate_guard(feeder):
    frames, _ = handheld(1, 90)
    assert len(feeder.feed(frames[:45])) == 1
    feeder.engine.reset()
    assert len(feeder.feed(frames[45:])) == 1


def test_update_settings_changes_thresholds(feeder):
    frames, _ = handheld(1, 60)
    feeder.engine.update_settings(AppSettings(sharpness_min=1e9))
    assert feeder.feed(frames[:30]) == []
    start = feeder.now
    feeder.engine.update_settings(AppSettings(stable_seconds=1.0, detect_history=5, detect_min_hits=3))
    assert len(feeder.feed(frames[30:])) == 1
    assert feeder.metrics.window == 5
    assert feeder.events[0][0] - start < 0.2   # the page had been steady for a second already


def test_settings_object_is_snapshotted():
    settings = AppSettings()
    engine = AutoCaptureEngine(settings)
    settings.sharpness_min = 1e9   # edited in place without update_settings: no effect
    assert len(Feeder(engine).feed(handheld(1, 30)[0])) == 1


def test_long_gap_between_frames_restarts_the_window(feeder):
    frames, _ = handheld(1, 40)
    feeder.feed(frames[:12])
    feeder.now += 5.0   # camera dropped out; the page seen before the gap proves nothing
    resumed = feeder.now
    assert len(feeder.feed(frames[12:])) == 1
    assert feeder.events[0][0] - resumed >= AppSettings().stable_seconds


def test_full_resolution_frames():
    feeder = Feeder(AutoCaptureEngine(AppSettings()))
    frames, quads = handheld(1, 20, size=UHD, noise=False)
    events = feeder.feed(frames)
    assert len(events) == 1
    event = events[0]
    assert event.frame.shape == (2160, 3840, 3)
    index = next(i for i, frame in enumerate(frames) if frame is event.frame)
    assert np.linalg.norm(event.corners - quads[index], axis=1).max() < 5.0
    assert np.linalg.norm(feeder.corners - quads[-1], axis=1).max() < 5.0


def test_default_time_is_the_monotonic_clock():
    engine = AutoCaptureEngine(AppSettings())
    corners, metrics, event = engine.process(handheld(1, 1)[0][0])
    assert corners is not None and event is None
    assert metrics.state is CaptureState.DETECTED


# --- CameraReader, with cv2.VideoCapture replaced by a fake (never the real camera) ---


class FakeCapture:
    can_open = True
    can_read = True
    read_raises = False
    stalled = False
    supported = (1920, 1080)
    instances: list["FakeCapture"] = []

    def __init__(self, index: int, backend: int | None = None) -> None:
        self.index = index
        self.backend = backend
        self.opened = FakeCapture.can_open
        self.released = False
        self.size = [640, 480]
        self.requested = [640, 480]
        FakeCapture.instances.append(self)

    def isOpened(self) -> bool:
        return self.opened

    def set(self, prop: int, value: float) -> bool:
        self.requested[0 if prop == cv2.CAP_PROP_FRAME_WIDTH else 1] = int(value)
        if tuple(self.requested) == FakeCapture.supported:
            self.size = list(self.requested)
        return True

    def get(self, prop: int) -> float:
        return float(self.size[0 if prop == cv2.CAP_PROP_FRAME_WIDTH else 1])

    def read(self):
        time.sleep(0.002)
        while FakeCapture.stalled and not self.released:
            time.sleep(0.002)
        if FakeCapture.read_raises:
            raise RuntimeError("device vanished")
        if not FakeCapture.can_read:
            return False, None
        return True, np.full((self.size[1], self.size[0], 3), self.index, np.uint8)

    def release(self) -> None:
        self.released = True
        self.opened = False


def wait_for(condition, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def reader(monkeypatch):
    for name, value in (("can_open", True), ("can_read", True), ("read_raises", False),
                        ("stalled", False), ("instances", [])):
        monkeypatch.setattr(FakeCapture, name, value)
    monkeypatch.setattr(cv2, "VideoCapture", FakeCapture)
    monkeypatch.setattr(camera, "RETRY_SECONDS", 0.02)
    reader = CameraReader(index=1)
    yield reader
    FakeCapture.stalled = False
    reader.stop()


def test_reader_is_idle_before_start(reader):
    assert reader.latest() is None
    assert not reader.connected and reader.resolution is None
    assert FakeCapture.instances == []


def test_reader_connects_and_serves_the_newest_frame(reader):
    reader.start()
    assert wait_for(lambda: reader.latest() is not None)
    frame, sequence = reader.latest()
    assert frame.shape == (1080, 1920, 3) and frame[0, 0, 0] == 1
    assert wait_for(lambda: reader.latest()[1] > sequence)
    assert reader.connected
    # 3840x2160 was requested first but the camera only reported 1920x1080.
    assert reader.resolution == (1920, 1080)
    assert reader.status == "Connected 1920x1080"
    assert FakeCapture.instances[0].index == 1
    assert FakeCapture.instances[0].backend == cv2.CAP_AVFOUNDATION


def test_reader_keeps_retrying_when_the_camera_cannot_open(reader):
    FakeCapture.can_open = False
    reader.start()
    assert wait_for(lambda: len(FakeCapture.instances) >= 3)
    assert not reader.connected and reader.latest() is None and reader.resolution is None
    assert reader.status == "Camera not available (check permission)"
    assert all(capture.released for capture in FakeCapture.instances[:2])
    FakeCapture.can_open = True
    assert wait_for(lambda: reader.connected)
    assert reader.latest() is not None


def test_reader_reconnects_after_reads_fail(reader):
    reader.start()
    assert wait_for(lambda: reader.connected)
    first = FakeCapture.instances[0]
    FakeCapture.can_read = False
    assert wait_for(lambda: not reader.connected)
    assert reader.status == "Reconnecting…"
    assert reader.latest() is None
    assert wait_for(lambda: first.released)
    FakeCapture.can_read = True
    assert wait_for(lambda: reader.connected)
    assert len(FakeCapture.instances) > 1
    assert reader.latest() is not None


def test_reader_survives_the_device_vanishing(reader):
    reader.start()
    assert wait_for(lambda: reader.connected)
    FakeCapture.read_raises = True
    FakeCapture.can_open = False
    assert wait_for(lambda: not reader.connected)
    assert reader.status == "Reconnecting…"
    assert wait_for(lambda: len(FakeCapture.instances) >= 4)   # still trying, thread alive
    FakeCapture.read_raises = False
    FakeCapture.can_open = True
    assert wait_for(lambda: reader.connected)


def test_reader_survives_an_open_that_raises(reader, monkeypatch):
    def broken(index, backend=None):
        raise RuntimeError("no backend")

    monkeypatch.setattr(cv2, "VideoCapture", broken)
    reader.start()
    time.sleep(0.1)
    assert not reader.connected
    monkeypatch.setattr(cv2, "VideoCapture", FakeCapture)
    assert wait_for(lambda: reader.connected)


def test_reader_switches_camera(reader):
    reader.start()
    assert wait_for(lambda: reader.latest() is not None)
    first = FakeCapture.instances[0]
    reader.set_index(3)
    assert wait_for(lambda: reader.latest() is not None and reader.latest()[0][0, 0, 0] == 3)
    assert first.released
    assert FakeCapture.instances[-1].index == 3


def test_reader_drops_a_stale_frame(reader, monkeypatch):
    monkeypatch.setattr(camera, "STALE_SECONDS", 0.05)
    reader.start()
    assert wait_for(lambda: reader.latest() is not None)
    FakeCapture.stalled = True   # the driver hangs: no error, but no new frames either
    assert wait_for(lambda: reader.latest() is None)
    FakeCapture.stalled = False
    assert wait_for(lambda: reader.latest() is not None)


def test_reader_stop_releases_the_camera(reader):
    reader.start()
    assert wait_for(lambda: reader.connected)
    reader.stop()
    assert all(capture.released for capture in FakeCapture.instances)
    assert not reader.connected and reader.latest() is None
    opened = len(FakeCapture.instances)
    time.sleep(0.1)
    assert len(FakeCapture.instances) == opened   # the thread is gone
    # It can be started again.
    reader.start()
    assert wait_for(lambda: reader.connected)
