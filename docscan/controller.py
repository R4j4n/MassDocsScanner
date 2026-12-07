"""Scan session logic on the GUI thread: where the next page goes, undo, navigation."""

from __future__ import annotations

import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Signal, Slot
from PySide6.QtGui import QImage

from . import project_store, sequencer, storage
from .models import ROTATIONS, ColorMode, Mode, Project, Template
from .settings import AppSettings
from .workers import IOWorker, PipelineThread

if TYPE_CHECKING:
    import numpy as np

SOUND_FILE = "/System/Library/Sounds/Tink.aiff"


@dataclass
class Status:
    project_name: str            # "" when no project
    template_name: str           # "" when no template
    mode: Mode | None
    period: date | None
    period_label: str
    page_number: int             # 1-based number the next captured page will get in the current period
    max_pages: int | None        # template.page_limit (None = unlimited)
    session_pages: int           # pages captured since the app started (undo decrements)
    total_files: int             # PDFs on disk for the current template
    color_mode: ColorMode | None
    rotation: int
    auto_capture: bool
    period_has_pages: bool       # the current period already has pages on disk


@dataclass
class _UndoRecord:
    template_id: str
    period: date
    save_id: int | None                 # IO job id of the capture; None for a skip
    template_stamp: tuple[str, Mode]    # name and mode decide the file names


def _stamp(template: Template) -> tuple[str, Mode]:
    return (template.name, template.mode)


class Controller(QObject):
    statusChanged = Signal(object)                 # Status
    previewFrame = Signal(QImage, object, object)  # image, corners_norm (4x2 in 0..1) or None, Metrics
    captured = Signal(QImage, str)                 # thumbnail, caption ("2025-01-05 Cash Report p1")
    message = Signal(str)                          # short text for the status bar
    cameraState = Signal(bool, str)
    projectChanged = Signal(object)                # Project | None

    def __init__(self, settings: AppSettings, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.project: Project | None = None
        self.template: Template | None = None
        self.period: date | None = None
        # Replaced by the UI. "add" never destroys anything.
        self.ask_rescan: Callable[[str], str] = lambda label: "add"

        self._io = IOWorker()
        self._io.pageSaved.connect(self._on_page_saved)
        self._io.failed.connect(self._on_job_failed)
        self._io.done.connect(self._on_job_done)
        self._pipeline: PipelineThread | None = None
        self._started = False
        self._closed = False
        self._camera_connected = False

        self._pending = 0   # IO jobs queued or running whose `done` has not arrived yet
        # (template id, period) -> page count including queued jobs. Only trusted
        # while jobs are pending; the disk is read again once the queue is empty.
        self._counts: dict[tuple[str, date], int] = {}
        self._ask_pending = False   # the period had pages when entered: ask before adding
        self._pause_depth = 0       # > 0 while a modal dialog is open
        self._undo: list[_UndoRecord] = []
        self._session_pages = 0
        self._total_files = 0

    # ---- lifecycle ----

    def start(self) -> None:
        if self._pipeline is not None:
            return
        self._started = True
        self._pipeline = PipelineThread(self.settings)
        self._pipeline.preview.connect(self.previewFrame)
        self._pipeline.capture.connect(self.on_capture)
        self._pipeline.cameraState.connect(self._on_camera_state)
        self._pipeline.start()

    def shutdown(self) -> None:
        # Frames still on their way from the pipeline are dropped, not saved.
        self._closed = True
        if self._pipeline is not None:
            self._pipeline.stop()
            self._pipeline = None
        self._io.stop()
        # Deliver the results of the jobs that were just flushed.
        QCoreApplication.sendPostedEvents(self, QEvent.Type.MetaCall)

    def wait_idle(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while self._pending > 0:
            if time.monotonic() > deadline:
                return False
            QCoreApplication.processEvents()
            time.sleep(0.002)
        return True

    # ---- projects and templates ----

    def open_project(self, folder: Path) -> bool:
        try:
            project = project_store.load_project(Path(folder))
        except (OSError, ValueError) as exc:
            self.message.emit(f"Could not open project: {exc}")
            return False
        self.project = project
        self.template = None
        self.period = None
        self._undo.clear()
        self.settings.remember_project(project.folder)
        self._save_settings()
        template = project.template_by_id(project.last_template_id)
        if template is None and project.templates:
            template = project.templates[0]
        if template is not None:
            self._set_template(template)
            self._set_period(self._resume_period())
        self.projectChanged.emit(project)
        self._emit_status()
        return True

    def close_project(self) -> None:
        self.project = None
        self.template = None
        self.period = None
        self._undo.clear()
        self._total_files = 0
        self.projectChanged.emit(None)
        self._emit_status()

    def reload_project(self) -> None:
        if self.project is None:
            return
        try:
            project = project_store.load_project(self.project.folder)
        except (OSError, ValueError) as exc:
            self.message.emit(f"Could not reload project: {exc}")
            return
        selected = self.template.id if self.template else ""
        period = self.period
        self.project = project
        self.template = None
        self.period = None
        # A renamed or re-typed template has other file names: its undo steps are void.
        self._undo = [u for u in self._undo if self._undo_still_valid(u)]
        template = project.template_by_id(selected)
        if template is not None:
            self._set_template(template)
            kept = max(sequencer.normalize_period(template, period), template.start)
            self._set_period(kept, ask=kept != period or self._ask_pending)
        elif project.templates:
            self._set_template(project.templates[0])
            self._set_period(self._resume_period())
        else:
            self._total_files = 0
        self.projectChanged.emit(project)
        self._emit_status()

    def select_template(self, template_id: str) -> None:
        template = self.project.template_by_id(template_id) if self.project else None
        if template is None:
            return
        self._set_template(template)
        self._set_period(self._resume_period())
        self._emit_status()

    def select_template_index(self, index: int) -> None:
        if self.project is not None and 0 <= index < len(self.project.templates):
            self.select_template(self.project.templates[index].id)

    # ---- capture ----

    def capture_manual(self) -> None:
        if not self._ready():
            return
        if self._pipeline is None or not self._camera_connected:
            self.message.emit("Camera not connected")
            return
        self._pipeline.request_manual()

    @Slot(object, object, bool)
    def on_capture(self, frame: np.ndarray, corners: np.ndarray | None, manual: bool) -> None:
        # While a modal dialog is open, frames that still arrive are dropped.
        if self._pause_depth or self._closed or not self._ready():
            return
        project, template, period = self.project, self.template, self.period
        key = (template.id, period)
        if self._ask_pending:
            choice = self._ask(sequencer.period_label(template, period))
            if choice not in ("replace", "add"):
                self.message.emit("Capture cancelled")
                return
            self._ask_pending = False
            if choice == "replace":
                self._track(self._io.delete_period(project, template, period))
                self._counts[key] = 0
                # The replaced pages are gone: their undo steps must not hit the new ones.
                self._undo = [
                    u for u in self._undo
                    if u.save_id is None or (u.template_id, u.period) != key
                ]
        count = self._count_of(project, template, period) + 1
        self._counts[key] = count
        save_id = self._track(self._io.save_page(
            project, template, period, frame, corners,
            color_mode=template.color_mode,
            rotation=template.rotation,
            auto_portrait=self.settings.auto_portrait,
            max_long_side=self.settings.max_long_side,
            jpeg_quality=self.settings.jpeg_quality,
            save_jpeg_copy=self.settings.save_jpegs,
        ))
        self._undo.append(_UndoRecord(template.id, period, save_id, _stamp(template)))
        self._session_pages += 1
        self._play_sound()
        limit = template.page_limit
        still_there = self.template is template and self.period == period
        if still_there and limit is not None and count >= limit:
            self._set_period(sequencer.next_period(template, period))
        self._emit_status()

    # ---- navigation (never changes files) ----

    def next_period(self) -> None:
        if self._ready():
            self._set_period(sequencer.next_period(self.template, self.period))
            self._emit_status()

    def prev_period(self) -> None:
        if not self._ready():
            return
        period = sequencer.prev_period(self.template, self.period)
        if period < self.template.start:
            self.message.emit("Already at the start of this template")
            return
        self._set_period(period)
        self._emit_status()

    def goto_period(self, d: date) -> None:
        if self._ready():
            period = sequencer.normalize_period(self.template, d)
            self._set_period(max(period, self.template.start))
            self._emit_status()

    def skip_period(self) -> None:
        if not self._ready():
            return
        template, period = self.template, self.period
        self._track(self._io.add_skipped(self.project, template, period))
        self._undo.append(_UndoRecord(template.id, period, None, _stamp(template)))
        self.message.emit(f"Skipped {sequencer.period_label(template, period)}")
        self._set_period(sequencer.next_period(template, period))
        self._emit_status()

    def undo(self) -> None:
        record = self._undo.pop() if self._undo else None
        template = self.project.template_by_id(record.template_id) if record and self.project else None
        if template is None:
            self.message.emit("Nothing to undo")
            return
        label = sequencer.period_label(template, record.period)
        if template is not self.template:
            self._set_template(template)
        if record.save_id is None:
            self._track(self._io.remove_skipped(self.project, template, record.period))
            self._set_period(record.period)
            self.message.emit(f"Skip undone: {label}")
        else:
            count = self._count_of(self.project, template, record.period)
            self._counts[(template.id, record.period)] = max(0, count - 1)
            self._track(self._io.remove_page(self.project, template, record.period, record.save_id))
            self._session_pages -= 1
            # Back in the document being scanned: no "replace or add" question.
            self._set_period(record.period, ask=False)
            self.message.emit(f"Page removed: {label}")
        self._emit_status()

    # ---- options ----

    def toggle_auto(self) -> None:
        self.settings.auto_capture = not self.settings.auto_capture
        self._save_settings()
        if self._pipeline is not None:
            self._pipeline.set_auto(self.settings.auto_capture)
        self.message.emit(f"Auto capture {'on' if self.settings.auto_capture else 'off'}")
        self._emit_status()

    def cycle_rotation(self) -> None:
        if self._ready():
            index = ROTATIONS.index(self.template.rotation)
            self.template.rotation = ROTATIONS[(index + 1) % len(ROTATIONS)]
            self._save_project()
            self._emit_status()

    def cycle_color_mode(self) -> None:
        if self._ready():
            modes = list(ColorMode)
            index = modes.index(self.template.color_mode)
            self.template.color_mode = modes[(index + 1) % len(modes)]
            self._save_project()
            self._emit_status()

    def set_camera(self, index: int, name: str = "") -> None:
        self.settings.camera_index = index
        self.settings.camera_name = name
        self._save_settings()
        if self._pipeline is not None:
            self._pipeline.set_camera(index)

    def cycle_camera_rotation(self) -> None:
        self.settings.camera_rotation = (self.settings.camera_rotation + 90) % 360
        self._save_settings()
        if self._pipeline is not None:
            self._pipeline.set_rotation(self.settings.camera_rotation)
        self.message.emit(f"Camera rotation: {self.settings.camera_rotation}°")

    def apply_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        self._save_settings()
        if self._pipeline is not None:
            self._pipeline.update_settings(settings)
            self._pipeline.set_auto(settings.auto_capture)
            self._pipeline.set_camera(settings.camera_index)
            self._pipeline.set_rotation(settings.camera_rotation)
        self._emit_status()

    def status(self) -> Status:
        template = self.template
        count = self._count()
        return Status(
            project_name=self.project.name if self.project else "",
            template_name=template.name if template else "",
            mode=template.mode if template else None,
            period=self.period,
            period_label=self._period_label(),
            page_number=count + 1,
            max_pages=template.page_limit if template else None,
            session_pages=self._session_pages,
            total_files=self._total_files,
            color_mode=template.color_mode if template else None,
            rotation=template.rotation if template else 0,
            auto_capture=self.settings.auto_capture,
            period_has_pages=count > 0,
        )

    # ---- internals ----

    def _ready(self) -> bool:
        if self.project is None:
            self.message.emit("Open a project first")
            return False
        if self.template is None or self.period is None:
            self.message.emit("Add a template first")
            return False
        return True

    def _emit_status(self) -> None:
        self.statusChanged.emit(self.status())

    def _period_label(self) -> str:
        if self.template is None or self.period is None:
            return ""
        return sequencer.period_label(self.template, self.period)

    def _set_template(self, template: Template) -> None:
        self.template = template
        if self.project.last_template_id != template.id:
            self.project.last_template_id = template.id
            self._save_project()
        self._refresh_total()

    def _set_period(self, period: date, ask: bool = True) -> None:
        self.period = period
        if self._pending == 0:
            # Nothing queued: the disk is the truth, read it again.
            self._counts.pop((self.template.id, period), None)
        self._ask_pending = ask and self._count() > 0

    def _resume_period(self) -> date:
        period = sequencer.resume_period(self.project, self.template)
        # Captures and skips still in the queue are not on disk yet.
        queued = [u.period for u in self._undo if u.template_id == self.template.id]
        if self._pending and queued:
            period = max(period, sequencer.next_period(self.template, max(queued)))
        return period

    def _count(self) -> int:
        if self.project is None or self.template is None or self.period is None:
            return 0
        return self._count_of(self.project, self.template, self.period)

    def _count_of(self, project: Project, template: Template, period: date) -> int:
        key = (template.id, period)
        if key not in self._counts:
            self._counts[key] = storage.page_count(project, template, period)
        return self._counts[key]

    def _refresh_total(self) -> None:
        if self.project is None or self.template is None:
            self._total_files = 0
        else:
            self._total_files = storage.total_files(self.project, self.template)

    def _undo_still_valid(self, record: _UndoRecord) -> bool:
        template = self.project.template_by_id(record.template_id)
        return template is not None and _stamp(template) == record.template_stamp

    def _track(self, job_id: int) -> int:
        self._pending += 1
        return job_id

    @contextmanager
    def paused(self) -> Iterator[None]:
        """No captures while a modal dialog is open (the scene keeps changing behind it)."""
        self._pause_depth += 1
        if self._pipeline is not None:
            self._pipeline.set_auto(False)
        try:
            yield
        finally:
            self._pause_depth -= 1
            if self._pause_depth == 0 and self._pipeline is not None:
                self._pipeline.set_auto(self.settings.auto_capture)

    def _ask(self, label: str) -> str:
        with self.paused():
            return self.ask_rescan(label)

    def _play_sound(self) -> None:
        if not (self._started and self.settings.play_sound):
            return
        try:
            subprocess.Popen(
                ["afplay", SOUND_FILE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def _save_project(self) -> None:
        try:
            project_store.save_project(self.project)
        except OSError as exc:
            self.message.emit(f"Could not save project: {exc}")

    def _save_settings(self) -> None:
        try:
            self.settings.save()
        except OSError as exc:
            self.message.emit(f"Could not save settings: {exc}")

    @Slot(bool, str)
    def _on_camera_state(self, connected: bool, text: str) -> None:
        self._camera_connected = connected
        self.cameraState.emit(connected, text)

    @Slot(int, QImage, str)
    def _on_page_saved(self, _job_id: int, thumbnail: QImage, caption: str) -> None:
        self.captured.emit(thumbnail, caption)
        self.message.emit(f"Saved {caption}")

    @Slot(int, str)
    def _on_job_failed(self, job_id: int, text: str) -> None:
        for record in self._undo:
            if record.save_id == job_id:
                # That page never reached the disk: nothing to undo or count.
                self._undo.remove(record)
                self._session_pages -= 1
                break
        self.message.emit(text)

    @Slot(int)
    def _on_job_done(self, _job_id: int) -> None:
        self._pending -= 1
        if self._pending == 0:
            self._counts.clear()
        self._refresh_total()
        self._emit_status()
