"""Dialogs to add, edit, delete and reorder the document templates of a project."""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import project_store, sequencer, storage
from ..models import ROTATIONS, ColorMode, Mode, Project, Template
from .goto_dialog import DATE_FORMAT, MonthYearEdit

MODE_LABELS = {
    Mode.DAILY: "Daily",
    Mode.MONTHLY: "Monthly",
    Mode.DAILY_MULTI: "Daily, multiple pages",
}
MODE_HINTS = {
    Mode.DAILY: "One page per date. The date moves on after every capture.",
    Mode.MONTHLY: "One document per month, with a fixed number of pages.",
    Mode.DAILY_MULTI: "One document per date, with one or more pages.",
}
COLOR_LABELS = {
    ColorMode.COLOR: "Color",
    ColorMode.GRAY: "Grayscale (shadows removed)",
    ColorMode.BW: "Black & white",
}
# The name is used as the folder name, so it must not contain path characters.
BAD_NAME_CHARS = "/\\:"
SHORTCUT_COUNT = 9


class TemplateEditDialog(QDialog):
    """Create a template (template=None) or edit an existing one."""

    def __init__(self, project: Project, template: Template | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project = project
        self._template = template
        self.setWindowTitle("Edit template" if template else "New template")

        source = template or Template(name="", start=date(project.year, 1, 1))

        self.name_edit = QLineEdit(source.name)
        self.name_edit.setPlaceholderText("For example: Cash Report")

        self.mode_combo = QComboBox()
        for mode, label in MODE_LABELS.items():
            self.mode_combo.addItem(label, mode.value)
        self.mode_combo.setCurrentIndex(self.mode_combo.findData(source.mode.value))
        self.mode_hint = _hint_label("")
        # Daily and monthly files are named differently: once scans exist, switching between
        # the two would orphan them. Daily <-> daily multi-page keeps the same names.
        self._mode_locked = template is not None and storage.total_files(project, template) > 0
        if self._mode_locked:
            monthly = source.mode is Mode.MONTHLY
            for row in range(self.mode_combo.count()):
                same_names = (Mode(self.mode_combo.itemData(row)) is Mode.MONTHLY) == monthly
                self.mode_combo.model().item(row).setEnabled(same_names)

        start = source.start
        self.date_edit = QDateEdit(QDate(start.year, start.month, start.day))
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat(DATE_FORMAT)
        self.month_edit = MonthYearEdit(start)

        self.max_pages_spin = QSpinBox()
        self.max_pages_spin.setRange(1, 999)
        self.max_pages_spin.setValue(source.max_pages or 1)
        self.no_limit_check = QCheckBox("No limit")
        self.no_limit_check.setChecked(source.max_pages is None)
        self.max_pages_label = QLabel()
        self._pages_row = QHBoxLayout()
        self._pages_row.addWidget(self.max_pages_spin)
        self._pages_row.addWidget(self.no_limit_check)
        self._pages_row.addStretch(1)

        self.color_combo = QComboBox()
        for color_mode, label in COLOR_LABELS.items():
            self.color_combo.addItem(label, color_mode.value)
        self.color_combo.setCurrentIndex(self.color_combo.findData(source.color_mode.value))

        self.rotation_combo = QComboBox()
        for degrees in ROTATIONS:
            self.rotation_combo.addItem("None" if degrees == 0 else f"{degrees}° clockwise", degrees)
        self.rotation_combo.setCurrentIndex(self.rotation_combo.findData(source.rotation))

        self.error_label = QLabel()
        self.error_label.setStyleSheet("color: #c0392b;")
        self.error_label.setWordWrap(True)
        self.error_label.hide()

        self._form = QFormLayout()
        self._form.addRow("Name:", self.name_edit)
        self._form.addRow("Mode:", self.mode_combo)
        self._form.addRow("", self.mode_hint)
        self._form.addRow("Start date:", self.date_edit)
        self._form.addRow("Start month:", self.month_edit)
        self._form.addRow(self.max_pages_label, self._pages_row)
        self._form.addRow("Color mode:", self.color_combo)
        self._form.addRow("Rotation:", self.rotation_combo)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(self._form)
        layout.addWidget(self.error_label)
        layout.addWidget(buttons)
        self.setMinimumWidth(440)

        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        self.no_limit_check.toggled.connect(self._update_fields)
        self._shown_mode = source.mode
        self._update_fields()

    # -- field state -------------------------------------------------------

    def _mode(self) -> Mode:
        # Item data holds the enum value: Qt hands str-based enums back as plain strings.
        return Mode(self.mode_combo.currentData())

    def _start(self) -> date:
        if self._mode() is Mode.MONTHLY:
            return self.month_edit.date()
        return self.date_edit.date().toPython()

    def _max_pages(self) -> int | None:
        mode = self._mode()
        if mode is Mode.DAILY:
            return None
        if mode is Mode.DAILY_MULTI and self.no_limit_check.isChecked():
            return None
        return self.max_pages_spin.value()

    def _mode_changed(self) -> None:
        # Carry the start over between the date picker and the month picker.
        if self._mode() is Mode.MONTHLY and self._shown_mode is not Mode.MONTHLY:
            self.month_edit.set_date(self.date_edit.date().toPython())
        elif self._mode() is not Mode.MONTHLY and self._shown_mode is Mode.MONTHLY:
            first = self.month_edit.date()
            self.date_edit.setDate(QDate(first.year, first.month, first.day))
        self._shown_mode = self._mode()
        self._update_fields()

    def _update_fields(self) -> None:
        mode = self._mode()
        locked_note = " Daily and monthly cannot be swapped once files are scanned." if self._mode_locked else ""
        self.mode_hint.setText(MODE_HINTS[mode] + locked_note)
        self._form.setRowVisible(self.date_edit, mode is not Mode.MONTHLY)
        self._form.setRowVisible(self.month_edit, mode is Mode.MONTHLY)
        self._form.setRowVisible(self._pages_row, mode is not Mode.DAILY)
        self.max_pages_label.setText("Pages per month:" if mode is Mode.MONTHLY else "Max pages per date:")
        # A monthly document always needs a page count; only multi-page daily can be unlimited.
        self.no_limit_check.setVisible(mode is Mode.DAILY_MULTI)
        self.max_pages_spin.setEnabled(mode is Mode.MONTHLY or not self.no_limit_check.isChecked())

    # -- validation and result ---------------------------------------------

    def _validation_error(self) -> str:
        name = self.name_edit.text().strip()
        if not name:
            return "Enter a name for the template."
        if name.startswith(".") or any(char in name for char in BAD_NAME_CHARS):
            return 'The name cannot start with "." or contain "/", "\\" or ":".'
        # Compared without case: the names become folders on a case-insensitive disk.
        for other in self._project.templates:
            if other is not self._template and other.name.strip().lower() == name.lower():
                return f'This project already has a template named "{other.name}".'
        return ""

    def accept(self) -> None:
        error = self._validation_error()
        self.error_label.setText(error)
        self.error_label.setVisible(bool(error))
        if error:
            self.name_edit.setFocus()
            return
        super().accept()

    def result_template(self) -> Template:
        """Apply the fields: returns a new Template, or the edited one updated in place."""
        if self._template is None:
            self._template = Template(name="")
        template = self._template
        template.name = self.name_edit.text().strip()
        template.mode = self._mode()
        template.start = self._start()
        template.max_pages = self._max_pages()
        template.color_mode = ColorMode(self.color_combo.currentData())
        template.rotation = self.rotation_combo.currentData()
        # Re-run the model's own normalization (monthly start on the 1st, page limits).
        template.__post_init__()
        return template


class TemplateManagerDialog(QDialog):
    """List of the project's templates. Their order sets the 1-9 shortcut keys."""

    def __init__(self, project: Project, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project = project
        self.setWindowTitle(f"Templates — {project.name}")

        self.list_widget = QListWidget()
        self.list_widget.itemDoubleClicked.connect(lambda _item: self._edit())
        self.list_widget.currentRowChanged.connect(lambda _row: self._update_buttons())

        self.add_button = QPushButton("Add…")
        self.edit_button = QPushButton("Edit…")
        self.delete_button = QPushButton("Delete…")
        self.up_button = QPushButton("Move up")
        self.down_button = QPushButton("Move down")
        self.add_button.clicked.connect(self._add)
        self.edit_button.clicked.connect(self._edit)
        self.delete_button.clicked.connect(self._delete)
        self.up_button.clicked.connect(lambda: self._move(-1))
        self.down_button.clicked.connect(lambda: self._move(1))

        side = QVBoxLayout()
        for button in (self.add_button, self.edit_button, self.delete_button, self.up_button, self.down_button):
            button.setAutoDefault(False)
            side.addWidget(button)
        side.addStretch(1)

        body = QHBoxLayout()
        body.addWidget(self.list_widget, 1)
        body.addLayout(side)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(body)
        layout.addWidget(_hint_label("The first nine templates are switched with the keys 1-9, in this order."))
        layout.addWidget(buttons)
        self.resize(560, 360)
        self._refresh(0)

    # -- list ----------------------------------------------------------------

    def _refresh(self, select_row: int) -> None:
        self.list_widget.clear()
        for index, template in enumerate(self._project.templates):
            self.list_widget.addItem(_describe(index, template))
        if self._project.templates:
            self.list_widget.setCurrentRow(max(0, min(select_row, len(self._project.templates) - 1)))
        self._update_buttons()

    def _update_buttons(self) -> None:
        row = self.list_widget.currentRow()
        selected = 0 <= row < len(self._project.templates)
        self.edit_button.setEnabled(selected)
        self.delete_button.setEnabled(selected)
        self.up_button.setEnabled(selected and row > 0)
        self.down_button.setEnabled(selected and row < len(self._project.templates) - 1)

    def _current(self) -> Template | None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._project.templates):
            return self._project.templates[row]
        return None

    def _save(self) -> None:
        try:
            project_store.save_project(self._project)
        except OSError as error:
            QMessageBox.warning(self, "Templates", f"The project could not be saved.\n\n{error}")

    # -- actions ---------------------------------------------------------------

    def _add(self) -> None:
        dialog = TemplateEditDialog(self._project, None, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._add_template(dialog.result_template())

    def _add_template(self, template: Template) -> None:
        self._project.templates.append(template)
        self._save()
        self._refresh(len(self._project.templates) - 1)

    def _edit(self) -> None:
        template = self._current()
        if template is None:
            return
        old_name = template.name
        dialog = TemplateEditDialog(self._project, template, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            dialog.result_template()
            self._template_edited(template, old_name)

    def _template_edited(self, template: Template, old_name: str) -> None:
        if template.name != old_name:
            try:
                storage.rename_template(self._project, template, old_name)
            except OSError as error:
                # Keep the old name so the template still points at its files.
                template.name = old_name
                QMessageBox.warning(self, "Templates", f"The template could not be renamed.\n\n{error}")
        self._save()
        self._refresh(self._project.templates.index(template))

    def _delete(self) -> None:
        template = self._current()
        if template is None:
            return
        answer = QMessageBox.question(
            self,
            "Delete template",
            f'Delete the template "{template.name}"?\n\nFiles already scanned stay on disk.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        row = self._project.templates.index(template)
        self._project.templates.remove(template)
        if self._project.last_template_id == template.id:
            self._project.last_template_id = ""
        self._save()
        self._refresh(row)

    def _move(self, step: int) -> None:
        row = self.list_widget.currentRow()
        target = row + step
        templates = self._project.templates
        if not (0 <= row < len(templates) and 0 <= target < len(templates)):
            return
        templates[row], templates[target] = templates[target], templates[row]
        self._save()
        self._refresh(target)


def _describe(index: int, template: Template) -> str:
    key = f"{index + 1}.  " if index < SHORTCUT_COUNT else "     "
    details = [MODE_LABELS[template.mode], f"from {sequencer.period_label(template, template.start)}"]
    if template.mode is not Mode.DAILY:
        details.append(f"max {template.max_pages} pages" if template.max_pages else "no page limit")
    return f"{key}{template.name}  —  {', '.join(details)}"


def _hint_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setEnabled(False)  # native secondary-text grey
    font = label.font()
    font.setPointSizeF(font.pointSizeF() * 0.85)
    label.setFont(font)
    return label
