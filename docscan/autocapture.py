"""Decides when a handheld page is steady and sharp enough to capture, once per page."""

from __future__ import annotations

import copy
import threading
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum

import numpy as np

from .detection import content_signature, detect_page, sharpness, shrink, signature_change
from .settings import AppSettings

# A pause this long between frames (camera reconnect, stalled loop) makes the history stale.
MAX_FRAME_GAP = 1.0


class CaptureState(str, Enum):
    SEARCHING = "searching"   # no page
    DETECTED = "detected"     # page seen but moving / not sharp yet
    STEADY = "steady"         # within tolerance, about to capture (UI draws the outline green)
    WAITING = "waiting"       # just captured: waiting for the page to leave or change


@dataclass
class Metrics:
    detected: bool
    hits: int                 # detections in the recent window
    window: int
    corner_move_frac: float   # largest corner movement over the stable window, as a fraction of frame width
    stable_for: float         # seconds
    sharpness: float
    change: float             # content change vs the last captured page (0..1; 0 when nothing captured yet)
    state: CaptureState


@dataclass
class CaptureEvent:
    frame: np.ndarray         # full-resolution BGR frame (the sharpest of the stable window)
    corners: np.ndarray       # 4x2 float32 in pixels of that frame
    sharpness: float


class AutoCaptureEngine:
    def __init__(self, settings: AppSettings) -> None:
        self.enabled = bool(settings.auto_capture)
        self._lock = threading.RLock()
        self._history: deque[bool] = deque(maxlen=max(1, settings.detect_history))
        self.update_settings(settings)
        self.reset()

    def update_settings(self, settings: AppSettings) -> None:
        # A snapshot: the settings dialog edits its object in place on another thread.
        self._settings = copy.copy(settings)

    def reset(self) -> None:
        with self._lock:
            self._history.clear()
            self._clear_window()
            self._guard: np.ndarray | None = None   # signature of the last captured page
            self._change = 0.0
            self._was_waiting = False
            self._last_time: float | None = None
            self._shape: tuple[int, ...] | None = None

    def notify_captured(self, frame_bgr: np.ndarray, corners: np.ndarray | None) -> None:
        with self._lock:
            s = self._settings
            if corners is None:
                corners = detect_page(frame_bgr, s.min_area_frac, s.canny_low, s.canny_high)
            self._clear_window()
            if corners is not None:
                self._arm_guard(frame_bgr, corners)

    def process(
        self, frame_bgr: np.ndarray, now: float | None = None
    ) -> tuple[np.ndarray | None, Metrics, CaptureEvent | None]:
        with self._lock:
            return self._process(frame_bgr, time.monotonic() if now is None else now)

    def _process(
        self, frame: np.ndarray, now: float
    ) -> tuple[np.ndarray | None, Metrics, CaptureEvent | None]:
        s = self._settings
        self._sync_history(max(1, s.detect_history), frame, now)

        small, k = shrink(frame)
        found = detect_page(small, s.min_area_frac, s.canny_low, s.canny_high)
        self._history.append(found is not None)
        hits = sum(self._history)
        if (len(self._history) - hits) * 2 > self._history.maxlen:
            # Missed in most of the window: the page has left, so the next one is new.
            self._clear_window()
            self._guard = None
            self._change = 0.0

        if found is not None and self._guard is not None:
            self._change = signature_change(self._guard, content_signature(small, found))
        # Still the page that was just captured: nothing counts towards the next capture.
        waiting = self._guard is not None and self._change <= s.change_threshold

        corners = None
        move = 0.0
        if found is not None:
            corners = (found + 0.5) * k - 0.5
            # A window that began on the captured page must not count for the next one.
            restart = waiting or self._was_waiting
            move = self._track(frame, corners, now, s.corner_tol_frac, restart)
        self._was_waiting = waiting

        stable_for = now - self._anchor_time if self._anchor is not None else 0.0
        best = self._best
        ready = (
            not waiting
            and best is not None
            and best.sharpness >= s.sharpness_min
            and hits >= min(s.detect_min_hits, self._history.maxlen)
        )
        fire = ready and found is not None and stable_for >= s.stable_seconds and self.enabled

        if waiting or fire:
            state = CaptureState.WAITING
        elif self._anchor is None:
            state = CaptureState.SEARCHING
        elif ready and stable_for >= s.stable_seconds / 2:
            # Green a little before the capture so it can be seen, and for as long
            # as the page is held steady when auto capture is off.
            state = CaptureState.STEADY
        else:
            state = CaptureState.DETECTED

        metrics = Metrics(
            detected=found is not None,
            hits=hits,
            window=self._history.maxlen,
            corner_move_frac=move,
            stable_for=stable_for,
            sharpness=best.sharpness if best is not None else 0.0,
            change=self._change,
            state=state,
        )
        if not fire:
            return corners, metrics, None
        self._arm_guard(small, found)
        self._clear_window()
        return corners, metrics, best

    def _track(
        self, frame: np.ndarray, corners: np.ndarray, now: float, tolerance: float, restart: bool
    ) -> float:
        """Add a detection to the stable window; returns the window's corner movement."""
        if self._anchor is not None:
            # Against the window's first frame: jitter stays small, real drift adds up.
            step = float(np.linalg.norm(corners - self._anchor, axis=1).max()) / frame.shape[1]
            self._move = max(self._move, step)
        move = self._move
        if restart or self._anchor is None or move > tolerance:
            self._anchor = corners
            self._anchor_time = now
            self._move = 0.0
            self._best = None
        sharp = sharpness(frame, corners)
        if self._best is None or sharp > self._best.sharpness:
            # A reference, not a copy: this is the only full-resolution frame kept alive.
            self._best = CaptureEvent(frame, corners, sharp)
        return move

    def _arm_guard(self, frame: np.ndarray, corners: np.ndarray) -> None:
        self._guard = content_signature(frame, corners)
        self._change = 0.0

    def _clear_window(self) -> None:
        self._anchor: np.ndarray | None = None   # corners at the start of the stable window
        self._anchor_time = 0.0
        self._move = 0.0
        self._best: CaptureEvent | None = None

    def _sync_history(self, window: int, frame: np.ndarray, now: float) -> None:
        if self._history.maxlen != window:
            self._history = deque(self._history, maxlen=window)
        gap = 0.0 if self._last_time is None else now - self._last_time
        if not 0.0 <= gap <= MAX_FRAME_GAP or frame.shape != self._shape:
            self._history.clear()
            self._clear_window()
        self._last_time = now
        self._shape = frame.shape
