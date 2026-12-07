"""Offscreen tests for the dialogs: logic is driven through widgets, exec() is never called."""

from __future__ import annotations

import io
import os
from datetime import date
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog, QMessageBox

from docscan import project_store, report, storage
from docscan.autocapture import CaptureState, Metrics
from docscan.models import ColorMode, Mode, Project, Template
from docscan.settings import AppSettings, settings_path
from docscan.ui import camera_list, project_dialogs, settings_dialog
from docscan.ui.goto_dialog import GotoDialog
from docscan.ui.project_dialogs import NewProjectDialog, ProjectManagerDialog
from docscan.ui.report_dialog import ReportDialog
from docscan.ui.settings_dialog import FAIL_STYLE, PASS_STYLE, SettingsDialog
from docscan.ui.template_dialogs import TemplateEditDialog, TemplateManagerDialog

ACCEPTED = QDialog.DialogCode.Accepted
CAMERAS = [(0, "FaceTime HD Camera"), (1, "USB Document Camera")]


@pytest.fixture(scope="session", autouse=True)
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def settings_file(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "app-settings" / "settings.json"
    monkeypatch.setenv("DOCSCAN_SETTINGS", str(path))
    return path


@pytest.fixture(autouse=True)
def boxes(monkeypatch) -> dict:
    """Make every blocking call harmless: message boxes are recorded, exec() is an error."""
    state = {"warnings": [], "questions": [], "answer": QMessageBox.StandardButton.Yes}

    def warning(_parent, _title, text, *_args):
        state["warnings"].append(text)
        return QMessageBox.StandardButton.Ok

    def question(_parent, _title, text, *_args):
        state["questions"].append(text)
        return state["answer"]

    def no_exec(self):
        raise AssertionError(f"{type(self).__name__}.exec() called in a test")

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(warning))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(question))
    monkeypatch.setattr(QDialog, "exec", no_exec)
    monkeypatch.setattr(QMessageBox, "exec", no_exec)
    return state


@pytest.fixture
def project(tmp_path) -> Project:
    project = project_store.create_project(tmp_path / "projects", "Test 2025", 2025)
    project.templates = [
        Template(name="Cash Report", mode=Mode.DAILY, start=date(2025, 1, 1)),
        Template(name="Monthly Summary", mode=Mode.MONTHLY, start=date(2025, 1, 1), max_pages=3),
    ]
    project_store.save_project(project)
    return project


def jpeg_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (60, 80), "white").save(buffer, "JPEG")
    return buffer.getvalue()


def set_mode(dialog: TemplateEditDialog, mode: Mode) -> None:
    dialog.mode_combo.setCurrentIndex(dialog.mode_combo.findData(mode.value))


# ---- camera list ----

class FakeCamera:
    def __init__(self, uid: bytes, name: str) -> None:
        self._uid, self._name = uid, name

    def id(self) -> bytes:
        return self._uid

    def description(self) -> str:
        return self._name


def test_list_cameras_sorted_by_id(monkeypatch):
    from PySide6.QtMultimedia import QMediaDevices

    devices = [FakeCamera(b"0x2", "USB"), FakeCamera(b"0x1", "Built-in")]
    monkeypatch.setattr(QMediaDevices, "videoInputs", staticmethod(lambda: devices))
    assert camera_list.list_cameras() == [(0, "Built-in"), (1, "USB")]


def test_list_cameras_fallback(monkeypatch):
    from PySide6.QtMultimedia import QMediaDevices

    monkeypatch.setattr(QMediaDevices, "videoInputs", staticmethod(lambda: []))
    assert camera_list.list_cameras() == [(0, "Camera 0"), (1, "Camera 1"), (2, "Camera 2"), (3, "Camera 3")]


# ---- template editor ----

def test_template_fields_follow_mode(project):
    dialog = TemplateEditDialog(project)
    assert dialog.date_edit.isVisibleTo(dialog)
    assert not dialog.month_edit.isVisibleTo(dialog)
    assert not dialog.max_pages_spin.isVisibleTo(dialog)  # DAILY: always one page

    set_mode(dialog, Mode.MONTHLY)
    assert dialog.month_edit.isVisibleTo(dialog)
    assert not dialog.date_edit.isVisibleTo(dialog)
    assert dialog.max_pages_spin.isVisibleTo(dialog) and dialog.max_pages_spin.isEnabled()
    assert not dialog.no_limit_check.isVisibleTo(dialog)

    set_mode(dialog, Mode.DAILY_MULTI)
    assert dialog.date_edit.isVisibleTo(dialog)
    assert dialog.max_pages_spin.isVisibleTo(dialog)
    assert dialog.no_limit_check.isVisibleTo(dialog)
    dialog.no_limit_check.setChecked(True)
    assert not dialog.max_pages_spin.isEnabled()
    dialog.no_limit_check.setChecked(False)
    assert dialog.max_pages_spin.isEnabled()

    set_mode(dialog, Mode.DAILY)
    assert not dialog.max_pages_spin.isVisibleTo(dialog)
    assert not dialog.no_limit_check.isVisibleTo(dialog)


def test_template_start_carries_over_between_pickers(project):
    dialog = TemplateEditDialog(project)
    dialog.date_edit.setDate(QDate(2025, 3, 17))
    set_mode(dialog, Mode.MONTHLY)
    assert dialog.month_edit.date() == date(2025, 3, 1)
    dialog.month_edit.set_date(date(2025, 6, 1))
    set_mode(dialog, Mode.DAILY)
    assert dialog.date_edit.date().toPython() == date(2025, 6, 1)


@pytest.mark.parametrize("name", ["", "   ", "cash report", "Bad/Name", "Bad:Name", ".hidden"])
def test_template_invalid_name_keeps_dialog_open(project, name):
    dialog = TemplateEditDialog(project)
    dialog.name_edit.setText(name)
    dialog.accept()
    assert dialog.result() != ACCEPTED
    assert dialog.error_label.text()
    assert not dialog.error_label.isHidden()


def test_template_error_clears_after_fix(project):
    dialog = TemplateEditDialog(project)
    dialog.accept()
    assert dialog.error_label.text()
    dialog.name_edit.setText("Invoices")
    dialog.accept()
    assert dialog.result() == ACCEPTED
    assert dialog.error_label.isHidden()


def test_template_new_defaults_to_project_year(project):
    dialog = TemplateEditDialog(project)
    dialog.name_edit.setText("  Invoices  ")
    dialog.accept()
    template = dialog.result_template()
    assert template.name == "Invoices"
    assert template.mode is Mode.DAILY
    assert template.start == date(2025, 1, 1)
    assert template.page_limit == 1
    assert template not in project.templates  # the manager adds it


def test_template_new_monthly(project):
    dialog = TemplateEditDialog(project)
    dialog.name_edit.setText("Bank Statement")
    set_mode(dialog, Mode.MONTHLY)
    dialog.month_edit.set_date(date(2025, 3, 1))
    dialog.max_pages_spin.setValue(4)
    dialog.color_combo.setCurrentIndex(dialog.color_combo.findData(ColorMode.BW.value))
    dialog.rotation_combo.setCurrentIndex(dialog.rotation_combo.findData(180))
    dialog.accept()
    assert dialog.result() == ACCEPTED
    template = dialog.result_template()
    assert (template.mode, template.start, template.max_pages) == (Mode.MONTHLY, date(2025, 3, 1), 4)
    assert (template.color_mode, template.rotation) == (ColorMode.BW, 180)
    assert dialog.max_pages_spin.minimum() == 1  # monthly always needs a page count


def test_template_daily_multi_page_limit(project):
    dialog = TemplateEditDialog(project)
    dialog.name_edit.setText("Receipts")
    set_mode(dialog, Mode.DAILY_MULTI)
    dialog.date_edit.setDate(QDate(2025, 2, 10))
    dialog.no_limit_check.setChecked(True)
    template = dialog.result_template()
    assert (template.mode, template.start, template.max_pages) == (Mode.DAILY_MULTI, date(2025, 2, 10), None)
    dialog.no_limit_check.setChecked(False)
    dialog.max_pages_spin.setValue(5)
    assert dialog.result_template().max_pages == 5


def test_template_edit_updates_same_object(project):
    template = project.templates[1]
    dialog = TemplateEditDialog(project, template)
    assert dialog.name_edit.text() == "Monthly Summary"
    assert Mode(dialog.mode_combo.currentData()) is Mode.MONTHLY
    assert dialog.max_pages_spin.value() == 3
    dialog.accept()  # keeping its own name is not a duplicate
    assert dialog.result() == ACCEPTED

    template_id = template.id
    dialog.name_edit.setText("Month End")
    dialog.max_pages_spin.setValue(6)
    assert dialog.result_template() is template
    assert (template.name, template.max_pages, template.id) == ("Month End", 6, template_id)


# ---- template manager ----

def test_manager_lists_templates_with_shortcut_numbers(project):
    dialog = TemplateManagerDialog(project)
    assert dialog.list_widget.count() == 2
    assert dialog.list_widget.item(0).text().startswith("1.")
    assert "Cash Report" in dialog.list_widget.item(0).text()
    assert "Monthly Summary" in dialog.list_widget.item(1).text()


def test_manager_add_saves_project(project, monkeypatch):
    dialog = TemplateManagerDialog(project)

    def fake_exec(editor):
        editor.name_edit.setText("Invoices")
        return ACCEPTED

    monkeypatch.setattr(TemplateEditDialog, "exec", fake_exec)
    dialog._add()
    assert [t.name for t in project.templates] == ["Cash Report", "Monthly Summary", "Invoices"]
    assert [t.name for t in project_store.load_project(project.folder).templates][-1] == "Invoices"
    assert dialog.list_widget.currentRow() == 2


def test_manager_edit_renames_files_on_disk(project, monkeypatch):
    template = project.templates[0]
    storage.add_page(project, template, date(2025, 1, 2), jpeg_bytes())
    dialog = TemplateManagerDialog(project)
    dialog.list_widget.setCurrentRow(0)

    def fake_exec(editor):
        editor.name_edit.setText("Daily Cash")
        return ACCEPTED

    monkeypatch.setattr(TemplateEditDialog, "exec", fake_exec)
    dialog._edit()
    assert template.name == "Daily Cash"
    assert storage.existing_periods(project, template) == [date(2025, 1, 2)]
    assert storage.pdf_path(project, template, date(2025, 1, 2)).name == "2025-01-02_Daily-Cash.pdf"
    assert project_store.load_project(project.folder).templates[0].name == "Daily Cash"


def test_manager_edit_cancel_changes_nothing(project, monkeypatch):
    dialog = TemplateManagerDialog(project)
    monkeypatch.setattr(TemplateEditDialog, "exec", lambda editor: QDialog.DialogCode.Rejected)
    dialog._edit()
    assert project.templates[0].name == "Cash Report"


def test_manager_failed_rename_keeps_old_name(project, monkeypatch, boxes):
    def fail(*_args):
        raise OSError("disk says no")

    monkeypatch.setattr(storage, "rename_template", fail)
    template = project.templates[0]
    dialog = TemplateManagerDialog(project)
    template.name = "Other"
    dialog._template_edited(template, "Cash Report")
    assert template.name == "Cash Report"
    assert boxes["warnings"]


def test_manager_delete_keeps_files(project, boxes):
    template = project.templates[0]
    storage.add_page(project, template, date(2025, 1, 2), jpeg_bytes())
    pdf = storage.pdf_path(project, template, date(2025, 1, 2))
    project.last_template_id = template.id
    dialog = TemplateManagerDialog(project)
    dialog.list_widget.setCurrentRow(0)

    boxes["answer"] = QMessageBox.StandardButton.No
    dialog._delete()
    assert len(project.templates) == 2

    boxes["answer"] = QMessageBox.StandardButton.Yes
    dialog._delete()
    assert "Cash Report" in boxes["questions"][-1]
    assert [t.name for t in project.templates] == ["Monthly Summary"]
    assert project.last_template_id == ""
    assert pdf.exists()
    assert len(project_store.load_project(project.folder).templates) == 1


def test_manager_move_changes_order(project):
    dialog = TemplateManagerDialog(project)
    dialog.list_widget.setCurrentRow(0)
    assert not dialog.up_button.isEnabled() and dialog.down_button.isEnabled()
    dialog._move(1)
    assert [t.name for t in project.templates] == ["Monthly Summary", "Cash Report"]
    assert dialog.list_widget.currentRow() == 1
    assert not dialog.down_button.isEnabled()
    assert [t.name for t in project_store.load_project(project.folder).templates] == ["Monthly Summary", "Cash Report"]
    dialog._move(1)  # already last: nothing happens
    assert [t.name for t in project.templates] == ["Monthly Summary", "Cash Report"]


# ---- settings ----

@pytest.fixture
def settings_dlg(monkeypatch):
    monkeypatch.setattr(settings_dialog, "list_cameras", lambda: list(CAMERAS))
    settings = AppSettings()
    dialog = SettingsDialog(settings)
    emitted = []
    dialog.settingsChanged.connect(emitted.append)
    return dialog, settings, emitted


def test_settings_construction_changes_nothing(settings_dlg, settings_file):
    dialog, settings, emitted = settings_dlg
    assert settings == AppSettings()
    assert emitted == []
    assert not dialog.isModal()
    assert dialog.corner_tol_spin.value() == pytest.approx(2.0)
    assert dialog.min_hits_spin.value() == 7
    assert not settings_file.exists()  # saving is the caller's job


def test_settings_edits_update_object_and_emit(settings_dlg):
    dialog, settings, emitted = settings_dlg
    dialog.corner_tol_spin.setValue(3.5)
    assert settings.corner_tol_frac == pytest.approx(0.035)
    assert emitted == [settings] and emitted[0] is settings

    dialog.min_area_spin.setValue(25)
    dialog.stable_spin.setValue(0.8)
    dialog.sharpness_spin.setValue(90)
    dialog.change_spin.setValue(40)
    dialog.max_side_spin.setValue(3000)
    dialog.quality_spin.setValue(70)
    dialog.auto_portrait_check.setChecked(False)
    dialog.save_jpegs_check.setChecked(True)
    dialog.sound_check.setChecked(False)
    assert settings.min_area_frac == pytest.approx(0.25)
    assert settings.stable_seconds == pytest.approx(0.8)
    assert settings.sharpness_min == pytest.approx(90.0)
    assert settings.change_threshold == pytest.approx(0.40)
    assert (settings.max_long_side, settings.jpeg_quality) == (3000, 70)
    assert (settings.auto_portrait, settings.save_jpegs, settings.play_sound) == (False, True, False)
    assert len(emitted) == 10


def test_settings_linked_limits(settings_dlg):
    dialog, settings, _emitted = settings_dlg
    dialog.history_spin.setValue(5)  # fewer frames than the 7 detections needed
    assert (settings.detect_history, settings.detect_min_hits) == (5, 5)
    dialog.min_hits_spin.setValue(9)
    assert settings.detect_min_hits == 5

    dialog.canny_high_spin.setValue(30)  # the high threshold stops just above the low one (50)
    assert (settings.canny_low, settings.canny_high) == (50, 51)
    dialog.canny_low_spin.setValue(400)
    assert (settings.canny_low, settings.canny_high) == (50, 51)
    dialog.canny_high_spin.setValue(200)
    dialog.canny_low_spin.setValue(120)
    assert (settings.canny_low, settings.canny_high) == (120, 200)


def test_settings_camera_selection(settings_dlg):
    dialog, settings, emitted = settings_dlg
    assert dialog.camera_combo.count() == 2
    assert dialog.camera_combo.currentData() == 0
    dialog.camera_combo.setCurrentIndex(1)
    assert (settings.camera_index, settings.camera_name) == (1, "USB Document Camera")
    assert emitted == [settings]

    dialog.refresh_button.click()
    assert dialog.camera_combo.currentData() == 1
    assert len(emitted) == 1  # refreshing is not an edit


def test_settings_camera_rotation(settings_dlg):
    dialog, settings, emitted = settings_dlg
    combo = dialog.rotation_combo
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "None", "90° clockwise", "180° clockwise", "270° clockwise"]
    assert combo.currentData() == 0
    combo.setCurrentIndex(combo.findData(270))
    assert settings.camera_rotation == 270
    assert emitted == [settings]
    combo.setCurrentIndex(0)
    assert settings.camera_rotation == 0
    assert len(emitted) == 2


def test_settings_resyncs_when_shown_again(settings_dlg):
    dialog, settings, emitted = settings_dlg
    settings.camera_index = 1  # changed from the main window while the dialog was closed
    settings.camera_rotation = 180
    settings.sharpness_min = 75.0
    dialog.show()
    assert dialog.camera_combo.currentData() == 1
    assert dialog.rotation_combo.currentData() == 180
    assert dialog.sharpness_spin.value() == 75
    assert emitted == []
    dialog.close()


def test_settings_unlisted_camera_is_left_alone(monkeypatch):
    monkeypatch.setattr(settings_dialog, "list_cameras", lambda: list(CAMERAS))
    settings = AppSettings(camera_index=7, camera_name="Gone")
    dialog = SettingsDialog(settings)
    assert dialog.camera_combo.currentIndex() == -1
    assert (settings.camera_index, settings.camera_name) == (7, "Gone")


def test_settings_restore_defaults(settings_dlg):
    dialog, settings, emitted = settings_dlg
    dialog.camera_combo.setCurrentIndex(1)
    dialog.rotation_combo.setCurrentIndex(1)
    dialog.sharpness_spin.setValue(200)
    dialog.history_spin.setValue(4)
    dialog.sound_check.setChecked(False)
    settings.recent_projects = ["/somewhere"]
    emitted.clear()

    dialog.defaults_button.click()
    defaults = AppSettings()
    for name in settings_dialog.TUNING_FIELDS:
        assert getattr(settings, name) == getattr(defaults, name), name
    assert (dialog.sharpness_spin.value(), dialog.history_spin.value(), dialog.min_hits_spin.value()) == (60, 10, 7)
    assert dialog.sound_check.isChecked()
    assert settings.camera_index == 1 and settings.recent_projects == ["/somewhere"]
    assert settings.camera_rotation == 90 and dialog.rotation_combo.currentData() == 90
    assert emitted == [settings]


def metrics(**changes) -> Metrics:
    values = dict(detected=True, hits=8, window=10, corner_move_frac=0.01, stable_for=0.6,
                  sharpness=120.0, change=0.0, state=CaptureState.STEADY)
    values.update(changes)
    return Metrics(**values)


def test_settings_update_metrics(settings_dlg):
    dialog, _settings, emitted = settings_dlg
    dialog.update_metrics(metrics())  # hidden: ignored
    assert dialog.live_sharpness.text() == "—"
    dialog.update_metrics(None)

    dialog.show()
    dialog.update_metrics(metrics())
    assert dialog.live_detected.text().startswith("Yes") and "8/10" in dialog.live_detected.text()
    assert dialog.live_detected.styleSheet() == PASS_STYLE
    assert dialog.live_corner.styleSheet() == PASS_STYLE
    assert dialog.live_stable.styleSheet() == PASS_STYLE
    assert dialog.live_sharpness.text().startswith("120") and dialog.live_sharpness.styleSheet() == PASS_STYLE
    assert dialog.live_change.styleSheet() == ""  # only judged while waiting for the next page
    assert "Steady" in dialog.live_state.text()

    dialog.update_metrics(metrics(hits=3, corner_move_frac=0.2, stable_for=0.0, sharpness=10.0,
                                  state=CaptureState.DETECTED))
    for label in (dialog.live_detected, dialog.live_corner, dialog.live_stable, dialog.live_sharpness):
        assert label.styleSheet() == FAIL_STYLE

    dialog.update_metrics(metrics(change=0.1, state=CaptureState.WAITING))
    assert dialog.live_change.styleSheet() == FAIL_STYLE
    dialog.update_metrics(metrics(change=0.6, state=CaptureState.WAITING))
    assert dialog.live_change.styleSheet() == PASS_STYLE

    dialog.update_metrics(metrics(detected=False, hits=0, state=CaptureState.SEARCHING))
    assert dialog.live_detected.text().startswith("No")
    assert dialog.live_sharpness.text() == "—" and dialog.live_sharpness.styleSheet() == ""
    for state in CaptureState:
        dialog.update_metrics(metrics(state=state))
    assert emitted == []
    dialog.close()


def test_settings_live_values_follow_edited_threshold(settings_dlg):
    dialog, _settings, _emitted = settings_dlg
    dialog.show()
    dialog.update_metrics(metrics(sharpness=120.0))
    assert dialog.live_sharpness.styleSheet() == PASS_STYLE
    dialog.sharpness_spin.setValue(300)
    dialog.update_metrics(metrics(sharpness=120.0))
    assert dialog.live_sharpness.styleSheet() == FAIL_STYLE
    dialog.close()


# ---- go to ----

def test_goto_daily(project):
    template = Template(name="Daily", mode=Mode.DAILY, start=date(2025, 3, 10))
    dialog = GotoDialog(template, date(2025, 4, 2))
    assert dialog.selected_period() == date(2025, 4, 2)
    dialog.date_edit.setDate(QDate(2025, 5, 20))
    assert dialog.selected_period() == date(2025, 5, 20)
    dialog.date_edit.setDate(QDate(2025, 1, 1))  # before the start: the picker stops at the start
    assert dialog.selected_period() == date(2025, 3, 10)


def test_goto_current_before_start_is_clamped():
    template = Template(name="Daily", mode=Mode.DAILY_MULTI, start=date(2025, 3, 10))
    assert GotoDialog(template, date(2024, 12, 31)).selected_period() == date(2025, 3, 10)


def test_goto_monthly():
    template = Template(name="Monthly", mode=Mode.MONTHLY, start=date(2025, 3, 1), max_pages=2)
    dialog = GotoDialog(template, date(2025, 5, 17))
    assert dialog.date_edit is None
    assert dialog.selected_period() == date(2025, 5, 1)
    dialog.month_edit.set_date(date(2025, 11, 1))
    assert dialog.selected_period() == date(2025, 11, 1)
    dialog.month_edit.month_combo.setCurrentIndex(0)  # January
    dialog.month_edit.year_spin.setValue(2026)
    assert dialog.selected_period() == date(2026, 1, 1)
    dialog.month_edit.set_date(date(2025, 1, 1))  # before the start month
    assert dialog.selected_period() == date(2025, 3, 1)


# ---- report ----

def test_report_default_end_and_rows(project):
    daily, monthly = project.templates
    storage.add_page(project, daily, date(2025, 1, 2), jpeg_bytes())
    storage.add_skipped(project, daily, date(2025, 1, 3))

    dialog = ReportDialog(project)
    assert dialog.end_edit.date().toPython() == report.default_report_end(project)

    dialog.end_edit.setDate(QDate(2025, 1, 5))
    dialog.refresh_button.click()
    rows = [[dialog.table.item(row, column).text() for column in range(3)] for row in range(dialog.table.rowCount())]
    assert rows == [
        ["Cash Report", "Daily", "Wed 01 Jan 2025"],
        ["Cash Report", "Daily", "Sat 04 Jan 2025"],
        ["Cash Report", "Daily", "Sun 05 Jan 2025"],
        ["Monthly Summary", "Monthly", "January 2025"],
    ]
    summary = dialog.summary_label.text()
    assert "4 missing" in summary and "Cash Report: 3" in summary and "Monthly Summary: 1" in summary
    assert QApplication.overrideCursor() is None

    storage.add_page(project, monthly, date(2025, 1, 1), jpeg_bytes())
    dialog.refresh()
    assert dialog.table.rowCount() == 3
    assert "Monthly Summary: 0" in dialog.summary_label.text()


def test_report_export_csv(project, tmp_path, monkeypatch):
    dialog = ReportDialog(project)
    dialog.end_edit.setDate(QDate(2025, 1, 3))
    dialog.refresh()
    target = tmp_path / "missing.csv"

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *_args, **_kwargs: ("", "")))
    dialog._export()
    assert not target.exists()

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *_args, **_kwargs: (str(target), "")))
    dialog.export_button.click()
    assert target.read_text(encoding="utf-8").splitlines() == [
        "template,mode,period",
        "Cash Report,DAILY,2025-01-01",
        "Cash Report,DAILY,2025-01-02",
        "Cash Report,DAILY,2025-01-03",
        "Monthly Summary,MONTHLY,2025-01",
    ]


def test_report_without_templates(tmp_path):
    empty = project_store.create_project(tmp_path, "Empty", 2025)
    dialog = ReportDialog(empty)
    assert dialog.table.rowCount() == 0
    assert "no templates" in dialog.summary_label.text()


# ---- projects ----

@pytest.fixture
def manager(project, tmp_path):
    missing = str(tmp_path / "gone" / "Old Project")
    settings = AppSettings(recent_projects=[str(project.folder), missing], last_project=str(project.folder))
    return ProjectManagerDialog(settings), settings, missing


def select(dialog: ProjectManagerDialog, row: int) -> None:
    dialog.tree.setCurrentItem(dialog.tree.topLevelItem(row))


def test_projects_list_and_missing_folder(manager, project):
    dialog, _settings, missing = manager
    assert dialog.tree.topLevelItemCount() == 2
    first = dialog.tree.topLevelItem(0)
    assert [first.text(column) for column in range(3)] == ["Test 2025", "2025", str(project.folder)]
    assert dialog.tree.currentItem() is first  # the last project is preselected
    assert dialog.open_button.isEnabled() and dialog.rename_button.isEnabled()

    select(dialog, 1)
    gone = dialog.tree.topLevelItem(1)
    assert gone.text(0) == "Old Project" and gone.text(2) == missing
    assert gone.foreground(0).color() != first.foreground(0).color()
    assert not dialog.open_button.isEnabled() and not dialog.rename_button.isEnabled()
    assert dialog.delete_button.isEnabled()
    dialog._open()
    assert dialog.selected_folder is None and dialog.result() != ACCEPTED


def test_projects_open_sets_selected_folder(manager, project):
    dialog, _settings, _missing = manager
    assert dialog.selected_folder is None
    dialog.open_button.click()
    assert dialog.selected_folder == project.folder
    assert dialog.result() == ACCEPTED


def test_new_project_dialog_validation(tmp_path, project):
    dialog = NewProjectDialog()
    assert dialog.base_folder() == Path.home() / "Documents"
    assert dialog.year() == date.today().year

    dialog.folder_edit.setText(str(tmp_path))
    dialog.accept()  # no name
    assert dialog.result() != ACCEPTED and dialog.error_label.text()

    dialog.name_edit.setText("A/B")
    dialog.accept()
    assert dialog.result() != ACCEPTED

    dialog.name_edit.setText("Fine")
    dialog.folder_edit.setText(str(tmp_path / "does-not-exist"))
    dialog.accept()
    assert dialog.result() != ACCEPTED

    dialog.folder_edit.setText(str(project.folder.parent))
    dialog.name_edit.setText(project.name)  # already a project there
    dialog.accept()
    assert dialog.result() != ACCEPTED

    dialog.name_edit.setText("  Fresh 2024 ")
    dialog.year_spin.setValue(2024)
    dialog.accept()
    assert dialog.result() == ACCEPTED
    assert (dialog.name(), dialog.base_folder(), dialog.year()) == ("Fresh 2024", project.folder.parent, 2024)


def test_new_project_browse(tmp_path, monkeypatch):
    dialog = NewProjectDialog()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *_args, **_kwargs: str(tmp_path)))
    dialog._browse()
    assert dialog.base_folder() == tmp_path
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *_args, **_kwargs: ""))
    dialog._browse()
    assert dialog.base_folder() == tmp_path


def test_projects_new_creates_and_lists(manager, project, tmp_path, monkeypatch, settings_file):
    dialog, settings, _missing = manager

    def fake_exec(new_dialog):
        new_dialog.name_edit.setText("AeroSports 2024")
        new_dialog.folder_edit.setText(str(tmp_path))
        new_dialog.year_spin.setValue(2024)
        return ACCEPTED

    monkeypatch.setattr(NewProjectDialog, "exec", fake_exec)
    dialog._new()
    folder = tmp_path / "AeroSports 2024"
    created = project_store.load_project(folder)
    assert (created.name, created.year) == ("AeroSports 2024", 2024)
    assert settings.recent_projects[0] == str(folder)
    assert settings.last_project == str(project.folder)  # listing does not change what opens at launch
    assert AppSettings.load(settings_file).recent_projects[0] == str(folder)
    assert dialog.tree.currentItem().text(0) == "AeroSports 2024"
    assert settings_path() == settings_file


def test_projects_create_existing_warns(manager, project, boxes):
    dialog, settings, _missing = manager
    assert dialog._create_project(project.name, project.folder.parent, 2025) is None
    assert boxes["warnings"]
    assert len(settings.recent_projects) == 2


def test_projects_add_existing_folder(manager, tmp_path, monkeypatch, boxes):
    dialog, settings, _missing = manager
    other = project_store.create_project(tmp_path / "elsewhere", "Other", 2023)
    plain = tmp_path / "plain"
    plain.mkdir()

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *_args, **_kwargs: str(plain)))
    dialog._add_existing()
    assert boxes["warnings"] and len(settings.recent_projects) == 2

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *_args, **_kwargs: ""))
    dialog._add_existing()
    assert len(settings.recent_projects) == 2

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *_args, **_kwargs: str(other.folder)))
    dialog._add_existing()
    assert settings.recent_projects[0] == str(other.folder)
    assert dialog.tree.topLevelItemCount() == 3
    dialog._add_existing()  # adding it twice does not duplicate it
    assert settings.recent_projects.count(str(other.folder)) == 1


def test_projects_rename(manager, project, monkeypatch, settings_file):
    dialog, settings, missing = manager
    old_folder = project.folder
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *_args, **_kwargs: (" Renamed 2025 ", True)))
    dialog._rename()
    new_folder = old_folder.with_name("Renamed 2025")
    assert not old_folder.exists()
    assert project_store.load_project(new_folder).name == "Renamed 2025"
    assert settings.recent_projects == [str(new_folder), missing]
    assert settings.last_project == str(new_folder)
    assert AppSettings.load(settings_file).last_project == str(new_folder)
    assert dialog.tree.currentItem().text(0) == "Renamed 2025"


def test_projects_rename_rejected(manager, project, monkeypatch, boxes):
    dialog, settings, _missing = manager
    (project.folder.parent / "Taken").mkdir()
    for answer in (("Taken", True), ("Bad/Name", True), ("", True), ("Whatever", False)):
        monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *_args, _answer=answer, **_kwargs: _answer))
        dialog._rename()
    assert len(boxes["warnings"]) == 3
    assert project.folder.exists()
    assert settings.recent_projects[0] == str(project.folder)


def test_projects_delete_only_forgets_by_default(manager, project, monkeypatch, settings_file):
    dialog, settings, missing = manager
    asked = []

    def confirm(name, folder):
        asked.append(name)
        return len(asked) > 1, False

    monkeypatch.setattr(dialog, "_confirm_delete", confirm)
    dialog._delete()  # cancelled
    assert len(settings.recent_projects) == 2

    dialog._delete()
    assert asked == ["Test 2025", "Test 2025"]
    assert settings.recent_projects == [missing]
    assert settings.last_project == ""
    assert project_store.is_project_folder(project.folder)  # files untouched
    assert AppSettings.load(settings_file).recent_projects == [missing]
    assert dialog.tree.topLevelItemCount() == 1


class FakeQFile:
    trashed: list[str] = []

    def __init__(self, path: str) -> None:
        self._path = path

    def moveToTrash(self) -> bool:
        FakeQFile.trashed.append(self._path)
        return True


def test_projects_delete_with_trash(manager, project, monkeypatch):
    dialog, settings, missing = manager
    FakeQFile.trashed = []
    monkeypatch.setattr(project_dialogs, "QFile", FakeQFile)

    dialog._delete_project(missing, trash=True)  # nothing there: never trashed
    assert FakeQFile.trashed == []
    dialog._delete_project(str(project.folder), trash=True)
    assert FakeQFile.trashed == [str(project.folder)]
    assert settings.recent_projects == []


def test_projects_confirm_delete_defaults_to_keeping_files(manager, project, monkeypatch):
    dialog, _settings, _missing = manager
    seen = []

    def fake_exec(box):
        seen.append((box.text(), box.checkBox().text(), box.checkBox().isChecked()))
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    assert dialog._confirm_delete("Test 2025", str(project.folder)) == (False, False)
    text, checkbox, checked = seen[0]
    assert "Test 2025" in text
    assert checkbox == "Also move the project folder to the Trash" and checked is False
