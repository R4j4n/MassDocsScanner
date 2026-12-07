"""Controller and worker tests: temp project, synthetic frames, no camera, no start()."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from datetime import date

import numpy as np
import pytest
from PySide6.QtCore import QCoreApplication, QObject, Slot
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from docscan import project_store, storage, workers
from docscan.controller import Controller
from docscan.models import PROJECT_FILE, ColorMode, Mode, Template
from docscan.settings import AppSettings

JAN1, JAN2, JAN3 = date(2025, 1, 1), date(2025, 1, 2), date(2025, 1, 3)
FEB1 = date(2025, 2, 1)
CORNERS = np.float32([[60, 40], [260, 40], [260, 200], [60, 200]])


def make_frame() -> np.ndarray:
    frame = np.full((240, 320, 3), 30, np.uint8)
    frame[40:200, 60:260] = (200, 210, 220)
    return frame


def capture(controller: Controller, count: int = 1) -> None:
    for _ in range(count):
        controller.on_capture(make_frame(), CORNERS, False)


def spin(condition, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            return False
        QCoreApplication.processEvents()
        time.sleep(0.002)
    return True


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Settings go to a temp file, and no test may play a sound."""
    path = tmp_path / "settings" / "settings.json"
    monkeypatch.setenv("DOCSCAN_SETTINGS", str(path))

    def no_sound(*args, **kwargs):
        raise AssertionError("tests must not start processes")

    monkeypatch.setattr(subprocess, "Popen", no_sound)
    return path


@pytest.fixture
def project(tmp_path):
    project = project_store.create_project(tmp_path, "AeroSports 2025", 2025)
    project.templates = [
        Template("Cash Report", Mode.DAILY, JAN1),
        Template("Monthly Summary", Mode.MONTHLY, JAN1, max_pages=2),
        Template("Receipts", Mode.DAILY_MULTI, JAN1),
        Template("Slips", Mode.DAILY_MULTI, JAN1, max_pages=2),
    ]
    project_store.save_project(project)
    return project


@pytest.fixture
def controller(qapp, project):
    controller = Controller(AppSettings())
    assert controller.open_project(project.folder)
    yield controller
    controller.shutdown()


def template(controller: Controller, name: str) -> Template:
    return next(t for t in controller.project.templates if t.name == name)


def select(controller: Controller, name: str) -> Template:
    controller.select_template(template(controller, name).id)
    return controller.template


def pages(controller: Controller, name: str, period: date) -> int:
    return storage.page_count(controller.project, template(controller, name), period)


def pdf(controller: Controller, name: str, period: date):
    return storage.pdf_path(controller.project, template(controller, name), period)


class BlockedSaves:
    """Holds the IO worker inside storage.add_page until released."""

    def __init__(self, monkeypatch) -> None:
        self.release = threading.Event()
        real = storage.add_page

        def add_page(*args, **kwargs):
            assert self.release.wait(10)
            return real(*args, **kwargs)

        monkeypatch.setattr(storage, "add_page", add_page)


# ---- opening ----

def test_open_selects_first_template_at_its_start(controller, isolated):
    status = controller.status()
    assert status.project_name == "AeroSports 2025"
    assert status.template_name == "Cash Report"
    assert status.mode is Mode.DAILY
    assert status.period == JAN1
    assert status.period_label == "Wed 01 Jan 2025"
    assert (status.page_number, status.max_pages) == (1, 1)
    assert (status.session_pages, status.total_files) == (0, 0)
    assert status.color_mode is ColorMode.COLOR and status.rotation == 0
    assert status.auto_capture is True
    assert status.period_has_pages is False
    # Remembered in the temp settings file, not the real one.
    saved = json.loads(isolated.read_text())
    assert saved["last_project"] == str(controller.project.folder)


def test_open_missing_project_fails_with_message(qapp, tmp_path):
    controller = Controller(AppSettings())
    messages = []
    controller.message.connect(messages.append)
    assert controller.open_project(tmp_path / "nope") is False
    assert controller.project is None and messages
    controller.shutdown()


def test_no_project_ignores_captures(qapp):
    controller = Controller(AppSettings())
    messages = []
    controller.message.connect(messages.append)
    capture(controller)
    controller.skip_period()
    controller.next_period()
    controller.undo()
    assert controller.wait_idle()
    assert len(messages) == 4
    assert controller.status().project_name == "" and controller.status().period is None
    controller.shutdown()


# ---- the three modes ----

def test_daily_one_page_per_date(controller):
    statuses, shots = [], []
    controller.statusChanged.connect(statuses.append)
    controller.captured.connect(lambda image, caption: shots.append((image, caption)))
    capture(controller)
    # The position moves on before the save has finished.
    assert controller.status().period == JAN2
    assert statuses[-1].period == JAN2
    capture(controller)
    assert controller.wait_idle()

    assert pdf(controller, "Cash Report", JAN1).name == "2025-01-01_Cash-Report.pdf"
    assert pdf(controller, "Cash Report", JAN1).is_file()
    assert pdf(controller, "Cash Report", JAN2).is_file()
    assert pages(controller, "Cash Report", JAN1) == 1
    status = controller.status()
    assert status.period == JAN3
    assert (status.session_pages, status.total_files, status.page_number) == (2, 2, 1)
    assert [caption for _, caption in shots] == [
        "2025-01-01 Cash Report p1", "2025-01-02 Cash Report p1"]
    thumbnail = shots[0][0]
    assert isinstance(thumbnail, QImage) and not thumbnail.isNull()
    assert max(thumbnail.width(), thumbnail.height()) <= 400


def test_monthly_moves_on_when_full(controller):
    select(controller, "Monthly Summary")
    assert controller.status().period_label == "January 2025"
    capture(controller)
    status = controller.status()
    assert (status.period, status.page_number, status.max_pages) == (JAN1, 2, 2)
    capture(controller)
    assert controller.status().period == FEB1
    assert controller.wait_idle()
    assert pages(controller, "Monthly Summary", JAN1) == 2
    assert pdf(controller, "Monthly Summary", JAN1).name == "2025-01_Monthly-Summary.pdf"
    assert controller.status().total_files == 1


def test_daily_multi_unlimited_stays_until_next(controller):
    select(controller, "Receipts")
    capture(controller, 3)
    status = controller.status()
    assert (status.period, status.page_number, status.max_pages) == (JAN1, 4, None)
    controller.next_period()
    capture(controller)
    assert controller.wait_idle()
    assert pages(controller, "Receipts", JAN1) == 3
    assert pages(controller, "Receipts", JAN2) == 1
    assert controller.status().period == JAN2


def test_daily_multi_with_limit_moves_on(controller):
    select(controller, "Slips")
    capture(controller)
    assert controller.status().period == JAN1
    capture(controller)
    assert controller.status().period == JAN2
    assert controller.wait_idle()
    assert pages(controller, "Slips", JAN1) == 2


def test_capture_without_corners_uses_whole_frame(controller):
    controller.on_capture(make_frame(), None, True)
    assert controller.wait_idle()
    assert pages(controller, "Cash Report", JAN1) == 1


def test_save_jpegs_keeps_visible_copy(controller):
    controller.settings.save_jpegs = True
    capture(controller)
    assert controller.wait_idle()
    folder = storage.template_dir(controller.project, controller.template, JAN1)
    assert (folder / "2025-01-01_Cash-Report_p001.jpg").is_file()


# ---- rescan ----

def test_rescan_replace(controller):
    select(controller, "Receipts")
    capture(controller, 2)
    controller.next_period()
    controller.prev_period()
    assert controller.status().period_has_pages is True
    asked = []
    controller.ask_rescan = lambda label: asked.append(label) or "replace"
    capture(controller, 2)
    assert controller.wait_idle()
    # Asked once for this visit; the two old pages were replaced by the two new ones.
    assert asked == ["Wed 01 Jan 2025"]
    assert pages(controller, "Receipts", JAN1) == 2
    assert controller.status().page_number == 3


def test_rescan_replace_daily(controller):
    capture(controller)
    controller.prev_period()
    controller.ask_rescan = lambda label: "replace"
    capture(controller)
    assert controller.wait_idle()
    assert pages(controller, "Cash Report", JAN1) == 1
    assert controller.status().period == JAN2
    # Only the replacing page can be undone; the replaced one is gone for good.
    controller.undo()
    controller.undo()
    assert controller.wait_idle()
    assert pages(controller, "Cash Report", JAN1) == 0
    assert controller.status().session_pages == 1


def test_rescan_add(controller):
    capture(controller)
    assert controller.wait_idle()
    controller.goto_period(JAN1)
    asked = []
    controller.ask_rescan = lambda label: asked.append(label) or "add"
    capture(controller)
    assert controller.wait_idle()
    assert asked == ["Wed 01 Jan 2025"]
    assert pages(controller, "Cash Report", JAN1) == 2
    assert controller.status().period == JAN2


def test_rescan_cancel_drops_frame_and_asks_again(controller):
    capture(controller)
    controller.prev_period()
    answers = ["cancel", "add"]
    controller.ask_rescan = lambda label: answers.pop(0)
    capture(controller)
    assert controller.wait_idle()
    assert pages(controller, "Cash Report", JAN1) == 1
    assert controller.status().period == JAN1
    capture(controller)
    assert controller.wait_idle()
    assert answers == []
    assert pages(controller, "Cash Report", JAN1) == 2


def test_frames_arriving_while_asking_are_dropped(controller):
    capture(controller)
    controller.prev_period()

    def ask(label):
        capture(controller)   # e.g. an auto capture that was already on its way
        return "add"

    controller.ask_rescan = ask
    capture(controller)
    assert controller.wait_idle()
    assert pages(controller, "Cash Report", JAN1) == 2


# ---- skip, undo, navigation ----

def test_skip_logs_and_moves_on(controller):
    controller.skip_period()
    assert controller.status().period == JAN2
    assert controller.wait_idle()
    assert (controller.project.folder / storage.SKIPPED_FILE).is_file()
    assert storage.skipped_periods(controller.project, controller.template) == {JAN1}
    assert controller.status().session_pages == 0


def test_undo_skip(controller):
    controller.skip_period()
    controller.undo()
    assert controller.status().period == JAN1
    assert controller.wait_idle()
    assert storage.skipped_periods(controller.project, controller.template) == set()


def test_undo_capture_removes_page_and_goes_back(controller):
    capture(controller, 2)
    controller.undo()   # queued behind the saves it undoes
    status = controller.status()
    assert (status.period, status.session_pages, status.page_number) == (JAN2, 1, 1)
    assert controller.wait_idle()
    assert pdf(controller, "Cash Report", JAN1).is_file()
    assert not pdf(controller, "Cash Report", JAN2).exists()
    assert pages(controller, "Cash Report", JAN2) == 0
    status = controller.status()
    assert (status.total_files, status.period_has_pages) == (1, False)
    # The freed date is scanned again without a question.
    controller.ask_rescan = lambda label: pytest.fail("must not ask")
    capture(controller)
    assert controller.wait_idle()
    assert pages(controller, "Cash Report", JAN2) == 1


def test_undo_last_page_of_multi_page_document(controller):
    select(controller, "Monthly Summary")
    capture(controller, 2)
    assert controller.wait_idle()
    assert controller.status().period == FEB1
    controller.undo()
    status = controller.status()
    assert (status.period, status.page_number) == (JAN1, 2)
    controller.ask_rescan = lambda label: pytest.fail("must not ask")
    capture(controller)
    assert controller.wait_idle()
    assert pages(controller, "Monthly Summary", JAN1) == 2
    assert controller.status().period == FEB1


def test_undo_returns_to_the_other_template(controller):
    capture(controller)
    select(controller, "Receipts")
    controller.undo()
    assert controller.template.name == "Cash Report"
    assert controller.status().period == JAN1
    assert controller.wait_idle()
    assert pages(controller, "Cash Report", JAN1) == 0


def test_undo_with_nothing_to_undo(controller):
    messages = []
    controller.message.connect(messages.append)
    controller.undo()
    assert messages == ["Nothing to undo"]


def test_goto_and_previous_respect_template_start(controller):
    controller.goto_period(date(2025, 3, 9))
    assert controller.status().period == date(2025, 3, 9)
    controller.goto_period(date(2024, 12, 25))
    assert controller.status().period == JAN1
    controller.prev_period()
    assert controller.status().period == JAN1
    controller.next_period()
    controller.next_period()
    controller.prev_period()
    assert controller.status().period == JAN2
    select(controller, "Monthly Summary")
    controller.goto_period(date(2025, 6, 17))
    assert controller.status().period == date(2025, 6, 1)
    # Navigation never creates files.
    assert controller.wait_idle()
    assert storage.total_files(controller.project, template(controller, "Cash Report")) == 0


def test_select_template_index(controller):
    controller.select_template_index(2)
    assert controller.template.name == "Receipts"
    controller.select_template_index(9)
    controller.select_template_index(-1)
    assert controller.template.name == "Receipts"
    assert project_store.load_project(controller.project.folder).last_template_id == controller.template.id


# ---- resume ----

def test_resume_after_reopen(qapp, project):
    first = Controller(AppSettings())
    first.open_project(project.folder)
    capture(first, 2)
    first.skip_period()
    select(first, "Monthly Summary")
    capture(first)
    first.shutdown()   # flushes the queue: no wait_idle needed

    second = Controller(AppSettings())
    second.open_project(project.folder)
    # Last template, the month after its last file.
    assert second.template.name == "Monthly Summary"
    assert second.status().period == FEB1
    assert second.status().session_pages == 0
    select(second, "Cash Report")
    status = second.status()
    assert (status.period, status.total_files) == (date(2025, 1, 4), 2)
    second.shutdown()


def test_shutdown_writes_pending_saves(qapp, project, monkeypatch):
    controller = Controller(AppSettings())
    controller.open_project(project.folder)
    blocked = BlockedSaves(monkeypatch)
    capture(controller, 3)
    assert storage.total_files(project, project.templates[0]) == 0
    blocked.release.set()
    controller.shutdown()
    assert storage.total_files(project, project.templates[0]) == 3
    assert controller.wait_idle(0.1)   # results were delivered by shutdown


# ---- queued jobs ----

def test_counts_and_resume_account_for_queued_saves(controller, monkeypatch):
    blocked = BlockedSaves(monkeypatch)
    capture(controller)
    assert pages(controller, "Cash Report", JAN1) == 0   # still in the queue
    controller.prev_period()
    assert controller.status().period_has_pages is True
    select(controller, "Receipts")
    select(controller, "Cash Report")
    assert controller.status().period == JAN2
    blocked.release.set()
    assert controller.wait_idle()
    assert pages(controller, "Cash Report", JAN1) == 1


def test_results_arrive_on_the_main_thread(controller):
    threads = []
    controller.captured.connect(lambda image, caption: threads.append(threading.current_thread()))
    controller.statusChanged.connect(lambda status: threads.append(threading.current_thread()))
    capture(controller)
    assert controller.wait_idle()
    assert threads and set(threads) == {threading.main_thread()}


def test_failed_save_becomes_a_message(controller, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk full")

    real = storage.add_page
    monkeypatch.setattr(storage, "add_page", broken)
    messages = []
    controller.message.connect(messages.append)
    capture(controller)
    assert controller.status().session_pages == 1
    assert controller.wait_idle()
    assert any("disk full" in text for text in messages)
    monkeypatch.setattr(storage, "add_page", real)

    # Nothing was saved: nothing counted, nothing to undo, and the worker still runs.
    assert controller.status().session_pages == 0
    controller.undo()
    assert messages[-1] == "Nothing to undo"
    controller.goto_period(JAN1)
    assert controller.status().period_has_pages is False
    capture(controller)
    assert controller.wait_idle()
    assert pages(controller, "Cash Report", JAN1) == 1


# ---- options ----

def test_rotation_and_color_mode_cycle_and_persist(controller):
    for expected in (90, 180, 270, 0, 90):
        controller.cycle_rotation()
        assert controller.status().rotation == expected
    for expected in (ColorMode.GRAY, ColorMode.BW, ColorMode.COLOR, ColorMode.GRAY):
        controller.cycle_color_mode()
        assert controller.status().color_mode is expected
    stored = json.loads((controller.project.folder / PROJECT_FILE).read_text())
    assert (stored["templates"][0]["rotation"], stored["templates"][0]["color_mode"]) == (90, "gray")
    # A grayscale page goes through the whole save path too.
    capture(controller)
    assert controller.wait_idle()
    assert pages(controller, "Cash Report", JAN1) == 1


def test_toggle_auto_and_camera_are_saved(controller, isolated):
    controller.toggle_auto()
    assert controller.status().auto_capture is False
    controller.set_camera(2, "Document Camera")
    saved = json.loads(isolated.read_text())
    assert (saved["auto_capture"], saved["camera_index"], saved["camera_name"]) == (
        False, 2, "Document Camera")


def test_apply_settings(controller, isolated):
    statuses = []
    controller.statusChanged.connect(statuses.append)
    changed = AppSettings(auto_capture=False, jpeg_quality=60)
    controller.apply_settings(changed)
    assert controller.settings is changed
    assert statuses[-1].auto_capture is False
    assert json.loads(isolated.read_text())["jpeg_quality"] == 60


class FakePipeline:
    """Records what the controller pushes to a running pipeline."""

    def __init__(self) -> None:
        self.calls = []

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name, *args))


def test_camera_rotation_cycles_and_is_saved(controller, isolated):
    messages = []
    controller.message.connect(messages.append)
    for expected in (90, 180, 270, 0, 90):
        controller.cycle_camera_rotation()   # no pipeline yet: only the setting changes
        assert controller.settings.camera_rotation == expected
        assert json.loads(isolated.read_text())["camera_rotation"] == expected
    assert messages == [f"Camera rotation: {degrees}°" for degrees in (90, 180, 270, 0, 90)]
    # The page rotation of the template is a different thing.
    assert controller.status().rotation == 0


def test_camera_rotation_is_pushed_to_a_running_pipeline(controller):
    pipeline = controller._pipeline = FakePipeline()
    controller.cycle_camera_rotation()
    assert pipeline.calls == [("set_rotation", 90)]
    controller.apply_settings(AppSettings(camera_rotation=270))
    assert ("set_rotation", 270) in pipeline.calls


def test_capture_manual_without_camera_only_reports(controller):
    messages = []
    controller.message.connect(messages.append)
    controller.capture_manual()
    assert messages == ["Camera not connected"]


# ---- project changes ----

def test_reload_keeps_selection_and_follows_edits(controller):
    select(controller, "Receipts")
    controller.goto_period(JAN3)
    edited = project_store.load_project(controller.project.folder)
    edited.templates = [t for t in edited.templates if t.name != "Cash Report"]
    edited.templates[1].name = "Till Receipts"
    project_store.save_project(edited)
    events = []
    controller.projectChanged.connect(events.append)

    controller.reload_project()
    assert events == [controller.project]
    assert [t.name for t in controller.project.templates] == [
        "Monthly Summary", "Till Receipts", "Slips"]
    status = controller.status()
    assert (status.template_name, status.period) == ("Till Receipts", JAN3)


def test_reload_falls_back_when_the_template_is_gone(controller):
    capture(controller)
    assert controller.wait_idle()
    edited = project_store.load_project(controller.project.folder)
    del edited.templates[0]
    project_store.save_project(edited)
    controller.reload_project()
    assert controller.template.name == "Monthly Summary"
    assert controller.status().period == JAN1
    # The capture belonged to the removed template: it cannot be undone any more.
    messages = []
    controller.message.connect(messages.append)
    controller.undo()
    assert messages == ["Nothing to undo"]


def test_close_project(controller):
    events = []
    controller.projectChanged.connect(events.append)
    controller.close_project()
    assert events == [None]
    status = controller.status()
    assert (status.project_name, status.template_name, status.period) == ("", "", None)
    assert (status.period_label, status.page_number, status.max_pages) == ("", 1, None)


# ---- pipeline thread (fake camera) ----

class FakeReader:
    def __init__(self, index: int = 0, resolutions=()) -> None:
        self.index = index
        self.seq = 0
        self.running = False
        self.connected = True
        self.status = "Connected 1920x1080"
        self.resolution = (1920, 1080)
        self.frame = np.zeros((1080, 1920, 3), np.uint8)

    def start(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False

    def set_index(self, index: int) -> None:
        self.index = index

    def latest(self):
        time.sleep(0.01)
        self.seq += 1
        return self.frame, self.seq


class Sink(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.previews, self.captures, self.states, self.threads = [], [], [], set()

    @Slot(QImage, object, object)
    def on_preview(self, image, corners, metrics) -> None:
        self.previews.append((image, corners, metrics))
        self.threads.add(threading.current_thread())

    @Slot(object, object, bool)
    def on_capture(self, frame, corners, manual) -> None:
        self.captures.append((frame, corners, manual))

    @Slot(bool, str)
    def on_state(self, connected, text) -> None:
        self.states.append((connected, text))


def test_pipeline_thread_previews_and_manual_capture(qapp, monkeypatch):
    monkeypatch.setattr(workers, "CameraReader", FakeReader)
    thread = workers.PipelineThread(AppSettings(auto_capture=False))
    reader = thread._reader
    sink = Sink()
    thread.preview.connect(sink.on_preview)
    thread.capture.connect(sink.on_capture)
    thread.cameraState.connect(sink.on_state)
    thread.start()
    try:
        assert spin(lambda: sink.previews)
        image, corners, metrics = sink.previews[0]
        assert (image.width(), image.height()) == (1280, 720)
        assert corners is None and metrics.detected is False   # black frame: no page
        assert sink.states == [(True, "Connected 1920x1080")]
        assert sink.threads == {threading.main_thread()}
        assert sink.captures == []

        thread.request_manual()
        thread.set_camera(3)
        assert spin(lambda: sink.captures)
        frame, corners, manual = sink.captures[0]
        assert frame is reader.frame   # passed by reference, not copied
        assert corners is None and manual is True
        assert spin(lambda: reader.index == 3)

        reader.connected, reader.status = False, "Reconnecting…"
        assert spin(lambda: sink.states[-1] == (False, "Reconnecting…"))
    finally:
        thread.stop()
    assert not thread.isRunning() and reader.running is False


def test_pipeline_thread_rotates_every_frame(qapp, monkeypatch):
    monkeypatch.setattr(workers, "CameraReader", FakeReader)
    thread = workers.PipelineThread(AppSettings(auto_capture=False, camera_rotation=90))
    reader = thread._reader
    reader.frame[:100, :200] = 255   # a mark in the top left corner shows which way it turned
    sink = Sink()
    thread.preview.connect(sink.on_preview)
    thread.capture.connect(sink.on_capture)

    def manual_capture() -> np.ndarray:
        sink.captures.clear()
        thread.request_manual()
        assert spin(lambda: sink.captures)
        return sink.captures[0][0]

    def preview_size() -> tuple[int, int]:
        image = sink.previews[-1][0]
        return image.width(), image.height()

    thread.start()
    try:
        # 1920x1080 turned clockwise is 1080x1920; the preview is that shape with its long side at 1280.
        assert spin(lambda: sink.previews)
        assert preview_size() == (720, 1280)
        assert sink.previews[0][0].pixelColor(719, 0).red() == 255
        assert sink.previews[0][0].pixelColor(0, 0).red() == 0
        frame = manual_capture()
        assert frame.shape == (1920, 1080, 3)
        assert np.array_equal(frame, np.rot90(reader.frame, -1))

        # A new setting is picked up while the thread runs.
        thread.set_rotation(180)
        assert spin(lambda: preview_size() == (1280, 720))
        assert np.array_equal(manual_capture(), reader.frame[::-1, ::-1])

        thread.set_rotation(270)
        assert spin(lambda: preview_size() == (720, 1280))
        assert np.array_equal(manual_capture(), np.rot90(reader.frame))

        thread.set_rotation(0)
        assert spin(lambda: preview_size() == (1280, 720))
        assert manual_capture() is reader.frame   # not rotated, not copied
    finally:
        thread.stop()
