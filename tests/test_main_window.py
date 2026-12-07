"""Main window and preview widget, offscreen, with a real Controller that is never started."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit, QMessageBox, QPushButton

from docscan import APP_NAME, project_store, storage
from docscan.autocapture import CaptureState, Metrics
from docscan.controller import Controller
from docscan.models import ColorMode, Mode, Template
from docscan.settings import AppSettings, settings_path
from docscan.ui import main_window, preview_widget, settings_dialog
from docscan.ui.main_window import MainWindow
from docscan.ui.preview_widget import PreviewWidget

START = date(2025, 1, 1)
CAMERAS = [(0, "Cam A"), (1, "Cam B")]
SQUARE = np.array([[0.25, 0.25], [0.75, 0.25], [0.75, 0.75], [0.25, 0.75]], dtype=np.float32)


def make_metrics(state: CaptureState = CaptureState.STEADY) -> Metrics:
    return Metrics(detected=True, hits=8, window=10, corner_move_frac=0.004, stable_for=0.6,
                   sharpness=120.0, change=0.3, state=state)


def red_image() -> QImage:
    image = QImage(200, 100, QImage.Format.Format_RGB888)
    image.fill(QColor(255, 0, 0))
    return image


def activate(widget) -> None:
    """Show the widget and wait until it really is the active window."""
    widget.show()
    widget.activateWindow()
    # qWaitForWindowActive is not enough: a dialog counts as active while its parent still is.
    for _ in range(200):
        if QApplication.activeWindow() is widget:
            return
        QTest.qWait(10)
    raise AssertionError(f"{widget} did not become the active window")


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def project_folder(tmp_path):
    project = project_store.create_project(tmp_path, "AeroSports 2025", 2025)
    project.templates = [
        Template("Cash Report", Mode.DAILY, START),
        Template("Monthly Summary", Mode.MONTHLY, START, max_pages=3),
        Template("Receipts", Mode.DAILY_MULTI, START),
    ]
    project_store.save_project(project)
    return project.folder


@pytest.fixture
def ui(qapp, tmp_path, monkeypatch):
    """Window on a controller with no project; the settings file lives in tmp_path."""
    monkeypatch.setenv("DOCSCAN_SETTINGS", str(tmp_path / "settings" / "settings.json"))
    # Fixed camera list: no QtMultimedia device lookup in tests.
    monkeypatch.setattr(main_window, "list_cameras", lambda: list(CAMERAS))
    monkeypatch.setattr(settings_dialog, "list_cameras", lambda: list(CAMERAS))
    settings = AppSettings(play_sound=False, camera_index=1, camera_name="Cam B")
    controller = Controller(settings)
    window = MainWindow(controller, settings)
    activate(window)
    yield SimpleNamespace(window=window, controller=controller, settings=settings)
    window.close()
    window.shutdown()


@pytest.fixture
def scan(ui, project_folder):
    """The same window with the temp project open on its first template."""
    assert ui.controller.open_project(project_folder)
    return ui


def press(window: MainWindow, key: Qt.Key, modifier: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier) -> None:
    QTest.keyClick(window, key, modifier)


# ---- status text ------------------------------------------------------


def test_no_project_asks_to_open_one(ui):
    window = ui.window
    assert window.windowTitle() == APP_NAME
    assert window.period_label.text() == "No project open"
    assert "Project > Projects…" in window.template_label.text()
    for action in (window.capture_action, window.next_action, window.prev_action, window.skip_action,
                   window.undo_action, window.goto_action, window.rotate_action, window.color_action,
                   window.templates_action, window.report_action):
        assert not action.isEnabled()
    assert window.projects_action.isEnabled() and window.settings_action.isEnabled()
    assert window.template_combo.count() == 0

    press(window, Qt.Key.Key_Return)
    press(window, Qt.Key.Key_1)
    assert ui.controller.period is None


def test_labels_follow_status(scan):
    window, controller = scan.window, scan.controller
    assert "AeroSports 2025" in window.windowTitle()
    assert window.project_label.text() == "AeroSports 2025"
    assert window.template_label.text() == "Cash Report"
    assert window.period_label.text() == controller.status().period_label
    assert window.page_label.text() == "Page 1 of 1"
    assert window.total_label.text() == "Files for this template: 0"
    assert window.capture_action.isEnabled() and window.templates_action.isEnabled()

    controller.goto_period(date(2025, 3, 9))
    assert window.period_label.text() == controller.status().period_label
    assert "Mar" in window.period_label.text()

    controller.select_template_index(2)
    assert window.template_label.text() == "Receipts"
    assert window.page_label.text() == "Page 1"

    controller.close_project()
    assert window.windowTitle() == APP_NAME
    assert window.period_label.text() == "No project open"
    assert not window.capture_action.isEnabled()


def test_period_label_is_the_largest_text(ui):
    window = ui.window
    size = window.period_label.font().pointSize()
    assert size >= 40
    others = (window.template_label, window.page_label, window.project_label, window.session_label)
    assert all(size > label.font().pointSize() for label in others)


def test_template_dropdown_lists_numbered_templates(scan):
    window, controller = scan.window, scan.controller
    combo = window.template_combo
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "1  Cash Report", "2  Monthly Summary", "3  Receipts"]
    assert combo.currentIndex() == 0

    controller.select_template_index(1)
    assert combo.currentIndex() == 1

    combo.activated.emit(2)   # what a mouse pick sends
    assert controller.template.name == "Receipts"
    assert combo.currentIndex() == 2
    assert [a.text() for a in window.template_menu.actions()] == [
        "1  Cash Report", "2  Monthly Summary", "3  Receipts"]


def test_auto_capture_label_is_colored(scan, tmp_path):
    window, controller = scan.window, scan.controller
    assert controller.status().auto_capture
    assert window.auto_label.text() == "AUTO CAPTURE ON"
    assert main_window.AUTO_ON_COLOR in window.auto_label.styleSheet()

    press(window, Qt.Key.Key_T)
    assert not controller.status().auto_capture
    assert window.auto_label.text() == "AUTO CAPTURE OFF"
    assert main_window.AUTO_OFF_COLOR in window.auto_label.styleSheet()
    assert not AppSettings.load().auto_capture   # saved to the temp settings file only
    assert tmp_path in settings_path().parents


# ---- shortcuts --------------------------------------------------------


def test_navigation_shortcuts(scan):
    window, controller = scan.window, scan.controller
    assert controller.period == START
    press(window, Qt.Key.Key_Return)
    assert controller.period == START + timedelta(days=1)
    press(window, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
    assert controller.period == START + timedelta(days=2)
    press(window, Qt.Key.Key_Right)
    assert controller.period == START + timedelta(days=3)
    press(window, Qt.Key.Key_Left)
    assert controller.period == START + timedelta(days=2)
    assert window.period_label.text() == controller.status().period_label


def test_space_captures(scan, monkeypatch):
    calls = []
    monkeypatch.setattr(scan.controller, "capture_manual", lambda: calls.append("capture"))
    press(scan.window, Qt.Key.Key_Space)
    assert calls == ["capture"]


def test_skip_and_undo_shortcuts(scan):
    window, controller = scan.window, scan.controller
    project, template = controller.project, controller.template
    press(window, Qt.Key.Key_X)
    assert controller.period == START + timedelta(days=1)
    assert controller.wait_idle()
    assert storage.skipped_periods(project, template) == {START}

    press(window, Qt.Key.Key_U)
    assert controller.period == START
    assert controller.wait_idle()
    assert storage.skipped_periods(project, template) == set()

    press(window, Qt.Key.Key_X)
    press(window, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)   # Cmd+Z on macOS
    assert controller.period == START
    assert controller.wait_idle()
    assert storage.skipped_periods(project, template) == set()


def test_template_rotate_and_color_shortcuts(scan):
    window, controller = scan.window, scan.controller
    press(window, Qt.Key.Key_2)
    assert controller.template.name == "Monthly Summary"
    assert window.template_combo.currentIndex() == 1
    assert window.page_label.text() == "Page 1 of 3"
    press(window, Qt.Key.Key_9)   # no ninth template: ignored
    assert controller.template.name == "Monthly Summary"

    press(window, Qt.Key.Key_R)
    assert controller.template.rotation == 90
    assert window.rotation_label.text() == "Rotation: 90°"

    assert window.color_label.text() == "Color: Color"
    press(window, Qt.Key.Key_M)
    assert controller.template.color_mode is not ColorMode.COLOR
    assert window.color_label.text() == f"Color: {main_window.COLOR_NAMES[controller.template.color_mode]}"


def test_shift_r_and_the_toolbar_button_rotate_the_camera(scan):
    window, controller = scan.window, scan.controller
    press(window, Qt.Key.Key_R, Qt.KeyboardModifier.ShiftModifier)
    assert scan.settings.camera_rotation == 90
    assert controller.template.rotation == 0   # plain R is the page rotation
    assert window.statusBar().currentMessage() == "Camera rotation: 90°"
    assert AppSettings.load().camera_rotation == 90   # the temp settings file

    window.camera_rotate_button.click()
    assert scan.settings.camera_rotation == 180
    press(window, Qt.Key.Key_R)
    assert (scan.settings.camera_rotation, controller.template.rotation) == (180, 90)

    scan_menu = window.menuBar().actions()[1].menu()
    assert window.camera_rotate_action in scan_menu.actions()
    # The camera can be turned before any project is open.
    controller.close_project()
    assert window.camera_rotate_action.isEnabled() and not window.rotate_action.isEnabled()
    press(window, Qt.Key.Key_R, Qt.KeyboardModifier.ShiftModifier)
    press(window, Qt.Key.Key_R, Qt.KeyboardModifier.ShiftModifier)
    assert scan.settings.camera_rotation == 0


def test_go_to_shortcut_uses_the_dialog(scan, monkeypatch):
    seen = []

    class FakeGoto:
        def __init__(self, template, current, parent=None):
            seen.append((template, current, parent))

        def exec(self):
            return QDialog.DialogCode.Accepted

        def selected_period(self):
            return date(2025, 2, 14)

    monkeypatch.setattr(main_window, "GotoDialog", FakeGoto)
    press(scan.window, Qt.Key.Key_G)
    assert seen == [(scan.controller.template, START, scan.window)]
    assert scan.controller.period == date(2025, 2, 14)


def test_shortcuts_do_not_fire_while_a_dialog_is_active(scan):
    window, controller = scan.window, scan.controller
    dialog = QDialog(window)
    edit = QLineEdit(dialog)
    activate(dialog)
    edit.setFocus()

    QTest.keyClicks(edit, "xtu1")
    assert edit.text() == "xtu1"
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Right, Qt.Key.Key_Space, Qt.Key.Key_X, Qt.Key.Key_2):
        QTest.keyClick(dialog, key)
    assert controller.period == START
    assert controller.template.name == "Cash Report"
    assert controller.status().auto_capture

    dialog.close()
    activate(window)
    press(window, Qt.Key.Key_Return)
    assert controller.period == START + timedelta(days=1)


def test_buttons_and_combos_never_take_focus(scan):
    window = scan.window
    widgets = window.findChildren(QPushButton) + window.findChildren(QComboBox)
    assert len(window.findChildren(QPushButton)) == 10   # nine in the panel, "Rotate camera" in the toolbar
    assert all(widget.focusPolicy() == Qt.FocusPolicy.NoFocus for widget in widgets)


def test_buttons_trigger_actions_and_follow_enabled_state(scan):
    window, controller = scan.window, scan.controller
    buttons = {button.text(): button for button in window.findChildren(QPushButton)}
    buttons["Next (Return)"].click()
    assert controller.period == START + timedelta(days=1)
    controller.close_project()
    assert not buttons["Next (Return)"].isEnabled()
    assert buttons["Auto (T)"].isEnabled()


# ---- captures ---------------------------------------------------------


def test_capture_shows_thumbnail_and_flashes(scan):
    window, controller = scan.window, scan.controller
    assert window.thumb_label.pixmap().isNull()
    frame = np.full((480, 640, 3), 200, dtype=np.uint8)
    controller.on_capture(frame, None, True)
    assert controller.period == START + timedelta(days=1)   # DAILY moves on at once
    assert controller.wait_idle()

    assert not window.thumb_label.pixmap().isNull()
    assert "Cash Report" in window.caption_label.text()
    assert window.preview.is_flashing()
    assert window.session_label.text() == "Pages this session: 1"
    assert window.total_label.text() == "Files for this template: 1"

    press(window, Qt.Key.Key_Left)
    assert window.rescan_label.text() == "Already scanned: 1 page"
    press(window, Qt.Key.Key_Right)
    assert window.rescan_label.text() == ""


def test_ask_rescan_maps_buttons(scan, monkeypatch):
    window = scan.window
    assert scan.controller.ask_rescan == window.ask_rescan
    texts = []

    def click(button_text):
        def fake_exec(box):
            texts.append(box.text())
            next(b for b in box.buttons() if b.text() == button_text).click()
            return 0
        return fake_exec

    for button_text, expected in (("Replace", "replace"), ("Add pages", "add"), ("Cancel", "cancel")):
        monkeypatch.setattr(QMessageBox, "exec", click(button_text))
        assert window.ask_rescan("Sun 05 Jan 2025") == expected
    assert texts[0] == "Sun 05 Jan 2025 already has a file. Replace it or add pages?"

    monkeypatch.setattr(QMessageBox, "exec", lambda box: 0)   # closed without a choice
    assert window.ask_rescan("Sun 05 Jan 2025") == "cancel"


# ---- status bar, cameras, metrics -------------------------------------


def test_message_and_camera_state(ui):
    window, controller = ui.window, ui.controller
    controller.message.emit("Saved something")
    assert window.statusBar().currentMessage() == "Saved something"
    controller.cameraState.emit(False, "Reconnecting…")
    assert window.camera_label.text() == "Camera: Reconnecting…"
    controller.cameraState.emit(True, "Connected 1920x1080")
    assert window.camera_label.text() == "Camera: Connected 1920x1080"


def test_camera_dropdown_restores_and_sets_camera(ui):
    combo = ui.window.camera_combo
    assert [combo.itemText(i) for i in range(combo.count())] == ["Cam A", "Cam B"]
    assert combo.currentData() == 1

    combo.setCurrentIndex(0)
    combo.activated.emit(0)
    assert (ui.settings.camera_index, ui.settings.camera_name) == (0, "Cam A")
    assert AppSettings.load().camera_index == 0


def test_camera_dropdown_keeps_an_unlisted_saved_camera(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("DOCSCAN_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setattr(main_window, "list_cameras", lambda: list(CAMERAS))
    settings = AppSettings(camera_index=5, camera_name="iPhone")
    window = MainWindow(Controller(settings), settings)
    assert window.camera_combo.currentText() == "iPhone"
    assert window.camera_combo.currentData() == 5
    window.shutdown()


def test_preview_frames_update_metrics(scan):
    window, controller = scan.window, scan.controller
    assert window.detected_label.text() == "Page detected: -"
    controller.previewFrame.emit(red_image(), SQUARE, make_metrics(CaptureState.STEADY))
    assert window.detected_label.text() == "Page detected: yes (8/10)"
    assert window.movement_label.text() == "Movement: 0.4% (max 2.0%)"
    assert window.sharpness_label.text() == "Sharpness: 120 (min 60)"
    assert window.change_label.text() == "Change: 30% (new page 25%)"
    assert window.state_label.text() == main_window.STATE_TEXT[CaptureState.STEADY]

    # Same state again right away: the numbers wait for the next refresh interval...
    busy = make_metrics(CaptureState.STEADY)
    busy.sharpness = 500.0
    controller.previewFrame.emit(red_image(), SQUARE, busy)
    assert window.sharpness_label.text() == "Sharpness: 120 (min 60)"
    # ...but a new state shows at once.
    busy.state = CaptureState.WAITING
    controller.previewFrame.emit(red_image(), SQUARE, busy)
    assert window.sharpness_label.text() == "Sharpness: 500 (min 60)"
    assert window.state_label.text() == main_window.STATE_TEXT[CaptureState.WAITING]
    window.grab()


# ---- dialogs ----------------------------------------------------------


def test_settings_dialog_is_non_modal_and_applied(scan):
    window, controller = scan.window, scan.controller
    window.settings_action.trigger()
    dialog = window._settings_dialog
    assert dialog.isVisible() and not dialog.isModal()
    window.show_settings()
    assert window._settings_dialog is dialog   # reused, not stacked

    controller.previewFrame.emit(red_image(), None, make_metrics(CaptureState.SEARCHING))

    scan.settings.sharpness_min = 99.0
    scan.settings.camera_index = 0
    dialog.settingsChanged.emit(scan.settings)
    assert AppSettings.load().sharpness_min == 99.0
    assert window.camera_combo.currentData() == 0
    controller.previewFrame.emit(red_image(), None, make_metrics())
    assert window.sharpness_label.text() == "Sharpness: 120 (min 99)"

    window.close()
    assert not dialog.isVisible()


def fake_dialog(seen: list, on_exec=None, code=QDialog.DialogCode.Accepted, **attrs):
    class Fake:
        def __init__(self, *args):
            seen.append(args)
            for name, value in attrs.items():
                setattr(self, name, value)

        def exec(self):
            if on_exec is not None:
                on_exec()
            return code

    return Fake


def test_project_manager_opens_the_selected_project(ui, project_folder, monkeypatch):
    seen = []
    monkeypatch.setattr(main_window, "ProjectManagerDialog", fake_dialog(seen, selected_folder=project_folder))
    ui.window.projects_action.trigger()
    assert seen == [(ui.settings, ui.window)]
    assert ui.controller.project.name == "AeroSports 2025"
    assert "AeroSports 2025" in ui.window.windowTitle()
    assert ui.window.template_combo.count() == 3


def test_project_manager_cancel_keeps_the_project(scan, monkeypatch):
    fake = fake_dialog([], code=QDialog.DialogCode.Rejected, selected_folder=None)
    monkeypatch.setattr(main_window, "ProjectManagerDialog", fake)
    scan.window.show_project_manager()
    assert scan.controller.project is not None


def test_project_removed_by_the_manager_is_closed(scan, project_folder, monkeypatch):
    renamed = project_folder.with_name("Renamed")
    fake = fake_dialog([], on_exec=lambda: project_folder.rename(renamed),
                       code=QDialog.DialogCode.Rejected, selected_folder=None)
    monkeypatch.setattr(main_window, "ProjectManagerDialog", fake)
    scan.window.show_project_manager()
    assert scan.controller.project is None
    assert scan.window.period_label.text() == "No project open"
    assert scan.window.template_combo.count() == 0


def test_templates_dialog_reloads_the_project(scan, monkeypatch):
    window, controller = scan.window, scan.controller
    seen = []

    def add_template():
        project = seen[0][0]
        project.templates.append(Template("Invoices", Mode.DAILY, START))
        project_store.save_project(project)

    monkeypatch.setattr(main_window, "TemplateManagerDialog", fake_dialog(seen, on_exec=add_template))
    opened_with = controller.project
    window.templates_action.trigger()
    assert seen == [(opened_with, window)]
    assert window.template_combo.count() == 4
    assert window.template_combo.itemText(3) == "4  Invoices"
    assert window.template_combo.currentIndex() == 0
    press(window, Qt.Key.Key_4)
    assert controller.template.name == "Invoices"


def test_report_dialog_gets_the_project(scan, monkeypatch):
    seen = []
    monkeypatch.setattr(main_window, "ReportDialog", fake_dialog(seen))
    scan.window.report_action.trigger()
    assert seen == [(scan.controller.project, scan.window)]


def test_real_dialogs_accept_the_window_calls(scan, monkeypatch):
    opened = []

    def fake_exec(dialog):   # nothing is shown: only the constructors run
        opened.append(type(dialog).__name__)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    window = scan.window
    window.go_to()
    window.show_project_manager()
    window.show_templates()
    window.show_report()
    assert opened == ["GotoDialog", "ProjectManagerDialog", "TemplateManagerDialog", "ReportDialog"]
    assert scan.controller.project is not None
    assert scan.controller.period == START


def test_shutdown_runs_once(ui, monkeypatch):
    calls = []
    real = ui.controller.shutdown

    def counted():
        calls.append(1)
        real()

    monkeypatch.setattr(ui.controller, "shutdown", counted)
    ui.window.close()
    ui.window.shutdown()
    ui.window.close()
    assert len(calls) == 1


def test_app_opens_only_a_valid_last_project(ui, project_folder, tmp_path):
    from docscan import app

    assert not app._open_last_project(ui.controller, AppSettings())
    assert not app._open_last_project(ui.controller, AppSettings(last_project=str(tmp_path / "gone")))
    assert ui.controller.project is None
    assert app._open_last_project(ui.controller, AppSettings(last_project=str(project_folder)))
    assert ui.controller.project.name == "AeroSports 2025"


# ---- preview widget ---------------------------------------------------


@pytest.fixture
def preview(qapp):
    widget = PreviewWidget()
    widget.resize(400, 300)
    return widget


def blank(image: QImage) -> QImage:
    empty = QImage(image.size(), image.format())
    empty.fill(preview_widget.BACKGROUND)
    return empty


def test_preview_without_frame_shows_waiting_text(preview):
    image = preview.grab().toImage()
    assert image != blank(image)   # the overlay text was painted


def test_preview_letterboxes_the_frame(preview):
    preview.set_frame(red_image(), None, None)
    image = preview.grab().toImage()
    # 200x100 in 400x300 -> 400x200 with 50 px bars above and below.
    assert image.pixelColor(200, 150) == QColor(255, 0, 0)
    assert image.pixelColor(200, 60) == QColor(255, 0, 0)
    assert image.pixelColor(200, 20) == preview_widget.BACKGROUND
    assert image.pixelColor(200, 280) == preview_widget.BACKGROUND


@pytest.mark.parametrize("state", [CaptureState.STEADY, CaptureState.DETECTED, CaptureState.WAITING])
def test_preview_outline_color_follows_state(preview, state):
    preview.set_frame(red_image(), SQUARE, make_metrics(state))
    image = preview.grab().toImage()
    # Top edge of the square: y = 50 + 0.25 * 200, between x = 100 and x = 300.
    assert image.pixelColor(200, 100) == preview_widget.OUTLINE_COLORS[state]
    assert image.pixelColor(200, 150) == QColor(255, 0, 0)

    preview.set_frame(red_image(), None, make_metrics(CaptureState.SEARCHING))
    assert preview.grab().toImage().pixelColor(200, 100) == QColor(255, 0, 0)


def test_preview_flash_border_ends(preview):
    preview.set_frame(red_image(), None, None)
    preview.flash()
    assert preview.is_flashing()
    assert preview.grab().toImage().pixelColor(3, 3) == preview_widget.FLASH_COLOR
    QTest.qWait(preview_widget.FLASH_MS + 150)
    assert not preview.is_flashing()
    assert preview.grab().toImage().pixelColor(3, 3) == preview_widget.BACKGROUND


def test_preview_disconnected_drops_the_stale_frame(preview):
    preview.set_frame(red_image(), SQUARE, make_metrics())
    preview.set_camera_state(False, "Camera not available")
    image = preview.grab().toImage()
    assert image.pixelColor(200, 60) != QColor(255, 0, 0)
    assert image != blank(image)

    preview.set_camera_state(True, "Connected 1920x1080")
    preview.set_frame(red_image(), None, None)
    assert preview.grab().toImage().pixelColor(200, 150) == QColor(255, 0, 0)
