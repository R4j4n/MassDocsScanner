""""Go to date" dialog, plus the month + year picker shared with the template editor."""

from __future__ import annotations

import calendar
from datetime import date

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import sequencer
from ..models import Mode, Template

DATE_FORMAT = "ddd dd MMM yyyy"


class MonthYearEdit(QWidget):
    """Month dropdown + year box. Its date is always the 1st of the month."""

    def __init__(self, value: date, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.month_combo = QComboBox()
        for month in range(1, 13):
            self.month_combo.addItem(calendar.month_name[month], month)
        self.year_spin = QSpinBox()
        self.year_spin.setRange(1990, 2100)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.month_combo, 1)
        layout.addWidget(self.year_spin)
        self.set_date(value)

    def date(self) -> date:
        return date(self.year_spin.value(), self.month_combo.currentData(), 1)

    def set_date(self, value: date) -> None:
        self.month_combo.setCurrentIndex(value.month - 1)
        self.year_spin.setValue(value.year)


class GotoDialog(QDialog):
    """Pick the date (or month, for monthly templates) to jump to."""

    def __init__(self, template: Template, current: date, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._template = template
        self.setWindowTitle("Go to month" if template.mode is Mode.MONTHLY else "Go to date")
        current = max(sequencer.normalize_period(template, current), template.start)

        form = QFormLayout()
        if template.mode is Mode.MONTHLY:
            self.month_edit: MonthYearEdit | None = MonthYearEdit(current)
            self.date_edit: QDateEdit | None = None
            form.addRow("Month:", self.month_edit)
        else:
            self.month_edit = None
            self.date_edit = QDateEdit(QDate(current.year, current.month, current.day))
            self.date_edit.setCalendarPopup(True)
            self.date_edit.setDisplayFormat(DATE_FORMAT)
            start = template.start
            self.date_edit.setMinimumDate(QDate(start.year, start.month, start.day))
            form.addRow("Date:", self.date_edit)

        earliest = QLabel(f"{template.name} starts at {sequencer.period_label(template, template.start)}.")
        earliest.setEnabled(False)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Go")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(earliest)
        layout.addWidget(buttons)
        self.setMinimumWidth(320)

    def selected_period(self) -> date:
        """The chosen period, normalized and never before the template start."""
        if self.month_edit is not None:
            chosen = self.month_edit.date()
        else:
            chosen = self.date_edit.date().toPython()
        return max(sequencer.normalize_period(self._template, chosen), self._template.start)
