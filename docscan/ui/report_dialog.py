"""Completeness report: the dates and months that have no file yet."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import report, sequencer
from ..models import Project
from .goto_dialog import DATE_FORMAT
from .template_dialogs import MODE_LABELS


class ReportDialog(QDialog):
    """Missing periods per template, up to a chosen date, with CSV export."""

    def __init__(self, project: Project, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project = project
        self._rows: list[report.MissingRow] = []
        self.setWindowTitle(f"Completeness report — {project.name}")

        end = report.default_report_end(project)
        self.end_edit = QDateEdit(QDate(end.year, end.month, end.day))
        self.end_edit.setCalendarPopup(True)
        self.end_edit.setDisplayFormat(DATE_FORMAT)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        top = QHBoxLayout()
        top.addWidget(QLabel("Up to:"))
        top.addWidget(self.end_edit)
        top.addWidget(self.refresh_button)
        top.addStretch(1)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Template", "Mode", "Period"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.export_button = buttons.addButton("Export CSV…", QDialogButtonBox.ButtonRole.ActionRole)
        self.export_button.clicked.connect(self._export)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.summary_label)
        layout.addWidget(buttons)
        self.resize(620, 520)
        self.refresh()

    def refresh(self) -> None:
        """Scan the project folder again. Runs on the main thread, so show a wait cursor."""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._rows = report.build_report(self._project, self.end_edit.date().toPython())
        except OSError as error:
            self._rows = []
            self.summary_label.setText(f"The project folder could not be read: {error}")
            self.table.setRowCount(0)
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._fill_table()
        self.summary_label.setText(self._summary())

    def _fill_table(self) -> None:
        templates = {template.name: template for template in self._project.templates}
        self.table.setRowCount(len(self._rows))
        for index, row in enumerate(self._rows):
            template = templates.get(row.template_name)
            period = sequencer.period_label(template, row.period) if template else row.key
            for column, text in enumerate((row.template_name, MODE_LABELS[row.mode], period)):
                self.table.setItem(index, column, QTableWidgetItem(text))

    def _summary(self) -> str:
        if not self._project.templates:
            return "This project has no templates yet."
        counts = Counter(row.template_name for row in self._rows)
        parts = [f"{template.name}: {counts[template.name]}" for template in self._project.templates]
        return f"{len(self._rows)} missing in total.  " + "  ·  ".join(parts)

    def _export(self) -> None:
        default = self._project.folder / f"{self._project.name} missing.csv"
        path, _filter = QFileDialog.getSaveFileName(self, "Export CSV", str(default), "CSV files (*.csv)")
        if not path:
            return
        try:
            report.export_csv(self._rows, Path(path))
        except OSError as error:
            QMessageBox.warning(self, "Export CSV", f"The file could not be saved.\n\n{error}")
