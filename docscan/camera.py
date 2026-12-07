"""Camera reader thread: always has the newest frame, reconnects on its own."""

from __future__ import annotations

import threading
import time

import cv2
import numpy as np

RETRY_SECONDS = 1.0     # pause before reopening a camera that failed
STALE_SECONDS = 2.0     # latest() stops returning a frame older than this
MAX_FAILED_READS = 10   # consecutive failed reads before the camera is reopened
JOIN_TIMEOUT = 5.0      # stop() gives up waiting on a read stuck inside the driver

_UNAVAILABLE = "Camera not available (check permission)"
_RECONNECTING = "Reconnecting…"


class CameraReader:
    """Background thread that keeps only the newest frame. Survives disconnects."""

    def __init__(self, index: int = 0, resolutions=((3840, 2160), (1920, 1080))) -> None:
        self._index = index
        self._resolutions = tuple(resolutions)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._reopen = threading.Event()
        self._thread: threading.Thread | None = None
        self._frame: np.ndarray | None = None
        self._frame_time = 0.0
        self._sequence = 0
        self._connected = False
        self._resolution: tuple[int, int] | None = None
        self._status = "Camera off"

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._set_state(False, "Connecting…")
        self._thread = threading.Thread(target=self._run, name="CameraReader", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(JOIN_TIMEOUT)
            self._thread = None
        self._set_state(False, "Camera off")

    def set_index(self, index: int) -> None:
        with self._lock:
            self._index = index
            self._frame = None   # never hand out a frame of the previous camera
            self._reopen.set()

    def latest(self) -> tuple[np.ndarray, int] | None:
        with self._lock:
            if self._frame is None or time.monotonic() - self._frame_time > STALE_SECONDS:
                return None
            return self._frame, self._sequence

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def resolution(self) -> tuple[int, int] | None:
        return self._resolution

    @property
    def status(self) -> str:
        return self._status

    def _set_state(self, connected: bool, status: str, resolution: tuple[int, int] | None = None) -> None:
        with self._lock:
            self._connected = connected
            self._resolution = resolution
            self._status = status
            if not connected:
                self._frame = None

    def _run(self) -> None:
        capture = None
        failed_reads = 0
        lost_status = _UNAVAILABLE   # becomes "Reconnecting…" once this camera has worked
        while not self._stop.is_set():
            try:
                if self._reopen.is_set():
                    self._reopen.clear()
                    capture = _release(capture)
                    lost_status = _UNAVAILABLE
                    self._set_state(False, "Connecting…")
                if capture is None:
                    capture = self._open()
                    failed_reads = 0
                    if capture is None:
                        self._set_state(False, lost_status)
                        self._stop.wait(RETRY_SECONDS)
                        continue
                ok, frame = capture.read()
                if ok and frame is not None and frame.size:
                    failed_reads = 0
                    lost_status = _RECONNECTING
                    self._publish(frame)
                    continue
                failed_reads += 1
                if failed_reads < MAX_FAILED_READS:
                    self._stop.wait(0.02)
                    continue
            except Exception:
                # Drivers fail in many ways when a phone walks away; all of them mean "reopen".
                pass
            capture = _release(capture)
            self._set_state(False, lost_status)
            self._stop.wait(RETRY_SECONDS)
        _release(capture)

    def _open(self) -> cv2.VideoCapture | None:
        capture = cv2.VideoCapture(self._index, cv2.CAP_AVFOUNDATION)
        if not capture.isOpened():
            _release(capture)
            return None
        for width, height in self._resolutions:
            capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            reported = (int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)), int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)))
            if reported == (width, height):
                break
        return capture

    def _publish(self, frame: np.ndarray) -> None:
        # The size comes from the frame itself: it is what the pipeline really gets.
        resolution = (frame.shape[1], frame.shape[0])
        with self._lock:
            if self._reopen.is_set():
                return   # read from the camera that was just switched away from
            self._frame = frame
            self._frame_time = time.monotonic()
            self._sequence += 1
            self._connected = True
            self._resolution = resolution
            self._status = f"Connected {resolution[0]}x{resolution[1]}"


def _release(capture: cv2.VideoCapture | None) -> None:
    """Release quietly; returns None so callers can write `capture = _release(capture)`."""
    if capture is not None:
        try:
            capture.release()
        except Exception:
            pass
    return None
