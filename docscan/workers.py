"""Background threads: the camera pipeline and the single image/disk worker."""

from __future__ import annotations

import itertools
import logging
import queue
import re
import threading
from dataclasses import replace
from datetime import date
from functools import partial
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtGui import QImage

from . import processing, storage
from .autocapture import AutoCaptureEngine
from .camera import CameraReader
from .models import ColorMode, Project, Template
from .settings import AppSettings

PREVIEW_MAX_WIDTH = 1280
THUMBNAIL_MAX_SIDE = 400

log = logging.getLogger(__name__)


def to_qimage(img: np.ndarray) -> QImage:
    """QImage (own pixel data) from a BGR or single-channel uint8 image."""
    if img.ndim == 2:
        data, fmt = np.ascontiguousarray(img), QImage.Format.Format_Grayscale8
    else:
        data, fmt = cv2.cvtColor(img, cv2.COLOR_BGR2RGB), QImage.Format.Format_RGB888
    height, width = data.shape[:2]
    # copy(): the QImage must not point into the numpy buffer once that is freed.
    return QImage(data.data, width, height, data.strides[0], fmt).copy()


def _preview_image(frame: np.ndarray) -> QImage:
    height, width = frame.shape[:2]
    # Long side, not width: a camera picture turned upright is taller than wide.
    scale = PREVIEW_MAX_WIDTH / max(width, height)
    if scale < 1:
        size = (round(width * scale), round(height * scale))
        frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
    return to_qimage(frame)


def _normalized(corners: np.ndarray | None, frame: np.ndarray) -> np.ndarray | None:
    if corners is None:
        return None
    height, width = frame.shape[:2]
    return np.asarray(corners, dtype=np.float32) / np.float32([width, height])


class PipelineThread(QThread):
    """Camera frames -> page detection -> preview and capture signals."""

    preview = Signal(QImage, object, object)   # image, corners_norm or None, Metrics
    capture = Signal(object, object, bool)     # full-res BGR frame, corners or None, manual
    cameraState = Signal(bool, str)

    def __init__(self, settings: AppSettings, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._camera_index = settings.camera_index
        self._reader = CameraReader(settings.camera_index)
        self._rotation = settings.camera_rotation
        # A copy: the settings dialog edits the original on the main thread.
        self._engine = AutoCaptureEngine(replace(settings))
        self._engine.enabled = settings.auto_capture
        # Calls from the main thread are run by the loop, so the engine is only
        # ever touched from this thread.
        self._commands: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._manual = threading.Event()
        self._stopping = threading.Event()

    # ---- called from the main thread ----

    def request_manual(self) -> None:
        self._manual.set()

    def set_auto(self, enabled: bool) -> None:
        self._commands.put(partial(setattr, self._engine, "enabled", bool(enabled)))

    def set_camera(self, index: int) -> None:
        if index != self._camera_index:
            self._camera_index = index
            self._commands.put(partial(self._reader.set_index, index))

    def set_rotation(self, degrees: int) -> None:
        self._commands.put(partial(self._apply_rotation, degrees))

    def update_settings(self, settings: AppSettings) -> None:
        self._commands.put(partial(self._engine.update_settings, replace(settings)))

    def stop(self) -> None:
        self._stopping.set()
        self.wait()

    # ---- pipeline thread ----

    def run(self) -> None:
        self._reader.start()
        try:
            self._loop()
        finally:
            self._reader.stop()

    def _loop(self) -> None:
        last_seq = None
        state = None
        while not self._stopping.is_set():
            self._run_commands()
            state = self._report_camera(state)
            latest = self._reader.latest()
            if latest is None:
                # No picture: forget a pending Space press so it cannot fire later.
                self._manual.clear()
                self._stopping.wait(0.05)
                continue
            frame, seq = latest
            if seq == last_seq:
                self._stopping.wait(0.005)
                continue
            last_seq = seq
            try:
                # Turned once, here: detection, preview and saved pages all see the same picture.
                self._process(processing.rotate(frame, self._rotation))
            except Exception:  # one bad frame must not end the preview
                log.exception("Frame processing failed")
                self._stopping.wait(0.5)

    def _run_commands(self) -> None:
        while True:
            try:
                command = self._commands.get_nowait()
            except queue.Empty:
                return
            command()

    def _apply_rotation(self, degrees: int) -> None:
        if degrees != self._rotation:
            self._rotation = degrees
            # Frames kept from before the turn must not be captured.
            self._engine.reset()

    def _report_camera(self, previous: tuple[bool, str] | None) -> tuple[bool, str]:
        state = (bool(self._reader.connected), str(self._reader.status))
        if state != previous:
            self.cameraState.emit(*state)
        return state

    def _process(self, frame: np.ndarray) -> None:
        corners, metrics, event = self._engine.process(frame)
        self.preview.emit(_preview_image(frame), _normalized(corners, frame), metrics)
        if self._manual.is_set():
            self._manual.clear()
            self._engine.notify_captured(frame, corners)
            self.capture.emit(frame, corners, True)
        elif event is not None:
            self.capture.emit(event.frame, event.corners, False)


class IOWorker(QObject):
    """One thread that runs image processing and every storage change, in order."""

    pageSaved = Signal(int, QImage, str)   # job id, thumbnail, caption
    failed = Signal(int, str)              # job id, message
    done = Signal(int)                     # after every job, successful or not

    def __init__(self) -> None:
        # No parent: the worker thread keeps this object alive while it runs.
        super().__init__()
        self._queue: queue.Queue = queue.Queue()
        self._ids = itertools.count(1)
        self._thread: threading.Thread | None = None
        # Save job id -> page path, so an undo queued before the save ran can find it.
        self._saved: dict[int, Path] = {}

    # ---- called from the main thread; each returns its job id ----

    def save_page(self, project: Project, template: Template, period: date,
                  frame: np.ndarray, corners: np.ndarray | None, *,
                  color_mode: ColorMode, rotation: int, auto_portrait: bool,
                  max_long_side: int, jpeg_quality: int, save_jpeg_copy: bool) -> int:
        return self._submit("Save", partial(
            self._save, project, template, period, frame, corners, color_mode, rotation,
            auto_portrait, max_long_side, jpeg_quality, save_jpeg_copy))

    def remove_page(self, project: Project, template: Template, period: date,
                    save_id: int) -> int:
        """Remove the page written by save job `save_id` (nothing if that save failed)."""
        return self._submit("Undo", partial(self._remove, project, template, period, save_id))

    def delete_period(self, project: Project, template: Template, period: date) -> int:
        return self._submit(
            "Replace", lambda _job: storage.delete_period(project, template, period))

    def add_skipped(self, project: Project, template: Template, period: date) -> int:
        return self._submit(
            "Skip", lambda _job: storage.add_skipped(project, template, period))

    def remove_skipped(self, project: Project, template: Template, period: date) -> int:
        return self._submit(
            "Undo", lambda _job: storage.remove_skipped(project, template, period))

    def stop(self) -> None:
        """Finish every queued job, then end the thread."""
        thread = self._thread
        if thread is None:
            return
        self._queue.put(None)
        thread.join()
        self._thread = None

    def _submit(self, label: str, work: Callable[[int], None]) -> int:
        job_id = next(self._ids)
        self._queue.put((job_id, label, work))
        if self._thread is None:
            # Daemon: a controller that was never shut down must not block exit.
            self._thread = threading.Thread(target=self._run, name="docscan-io", daemon=True)
            self._thread.start()
        return job_id

    # ---- worker thread ----

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            job_id, label, work = item
            try:
                work(job_id)
            except Exception as exc:
                log.exception("%s job failed", label)
                self.failed.emit(job_id, f"{label} failed: {str(exc) or type(exc).__name__}")
            self.done.emit(job_id)

    def _save(self, project: Project, template: Template, period: date, frame: np.ndarray,
              corners: np.ndarray | None, color_mode: ColorMode, rotation: int,
              auto_portrait: bool, max_long_side: int, jpeg_quality: int,
              save_jpeg_copy: bool, job_id: int) -> None:
        page = processing.process_page(
            frame, corners, color_mode, rotation, auto_portrait, max_long_side)
        jpeg = processing.encode_jpeg(page, jpeg_quality)
        path = storage.add_page(project, template, period, jpeg, save_jpeg_copy)
        self._saved[job_id] = path
        thumbnail = to_qimage(processing.limit_long_side(page, THUMBNAIL_MAX_SIDE))
        self.pageSaved.emit(job_id, thumbnail, _caption(project, template, period, path))

    def _remove(self, project: Project, template: Template, period: date,
                save_id: int, _job_id: int) -> None:
        path = self._saved.pop(save_id, None)
        if path is not None:
            storage.remove_page(project, template, period, path)


def _caption(project: Project, template: Template, period: date, page: Path) -> str:
    match = re.search(r"_p(\d+)$", page.stem)
    number = int(match.group(1)) if match else storage.page_count(project, template, period)
    return f"{storage.period_key(template, period)} {template.name} p{number}"
