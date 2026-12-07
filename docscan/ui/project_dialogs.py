"""Project manager: create, open, add, rename and delete scanning projects."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from PySide6.QtCore import QFile, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import project_store
from ..models import Project
from ..settings import AppSettings

# Characters that cannot be part of a folder name on macOS.
BAD_NAME_CHARS = "/:"
FOLDER_ROLE = Qt.ItemDataRole.UserRole


def _name_error(name: str) -> str:
    if not name:
        return "Enter a project name."
    if name.startswith(".") or any(char in name for char in BAD_NAME_CHARS):
        return 'The name cannot start with "." or contain "/" or ":".'
    return ""


class NewProjectDialog(QDialog):
    """Asks for the name, the folder to create the project in, and the year."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("New project")

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("For example: AeroSports 2025")
        self.folder_edit = QLineEdit(str(Path.home() / "Documents"))
        browse = QPushButton("Choose…")
        browse.setAutoDefault(False)
        browse.clicked.connect(self._browse)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(browse)
        self.year_spin = QSpinBox()
        self.year_spin.setRange(1990, 2100)
        self.year_spin.setValue(date.today().year)

        self.error_label = QLabel()
        self.error_label.setStyleSheet("color: #c0392b;")
        self.error_label.setWordWrap(True)
        self.error_label.hide()

        form = QFormLayout()
        form.addRow("Name:", self.name_edit)
        form.addRow("Create in:", folder_row)
        form.addRow("Year:", self.year_spin)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Create")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error_label)
        layout.addWidget(buttons)
        self.setMinimumWidth(480)

    def name(self) -> str:
        return self.name_edit.text().strip()

    def base_folder(self) -> Path:
        return Path(self.folder_edit.text().strip()).expanduser()

    def year(self) -> int:
        return self.year_spin.value()

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Create the project in", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(folder)

    def _validation_error(self) -> str:
        error = _name_error(self.name())
        if error:
            return error
        if not self.folder_edit.text().strip() or not self.base_folder().is_dir():
            return "Choose an existing folder to create the project in."
        if project_store.is_project_folder(self.base_folder() / self.name()):
            return f'"{self.name()}" already exists in that folder. Use "Add existing folder…" to list it.'
        return ""

    def accept(self) -> None:
        error = self._validation_error()
        self.error_label.setText(error)
        self.error_label.setVisible(bool(error))
        if not error:
            super().accept()


class ProjectManagerDialog(QDialog):
    """Lists the known projects. `selected_folder` is set when the user opens one."""

    def __init__(self, settings: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self.selected_folder: Path | None = None
        self.setWindowTitle("Projects")

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Project", "Year", "Folder"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setColumnWidth(0, 220)
        self.tree.setColumnWidth(1, 60)
        self.tree.itemDoubleClicked.connect(lambda _item, _column: self._open())
        self.tree.currentItemChanged.connect(lambda _current, _previous: self._update_buttons())

        self.new_button = QPushButton("New…")
        self.open_button = QPushButton("Open")
        self.add_button = QPushButton("Add existing folder…")
        self.rename_button = QPushButton("Rename…")
        self.delete_button = QPushButton("Delete…")
        self.new_button.clicked.connect(self._new)
        self.open_button.clicked.connect(self._open)
        self.add_button.clicked.connect(self._add_existing)
        self.rename_button.clicked.connect(self._rename)
        self.delete_button.clicked.connect(self._delete)

        side = QVBoxLayout()
        for button in (self.open_button, self.new_button, self.add_button, self.rename_button, self.delete_button):
            button.setAutoDefault(False)
            side.addWidget(button)
        side.addStretch(1)
        self.open_button.setDefault(True)

        body = QHBoxLayout()
        body.addWidget(self.tree, 1)
        body.addLayout(side)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setAutoDefault(False)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(body)
        layout.addWidget(buttons)
        self.resize(760, 380)
        self._refresh(settings.last_project)

    # -- list ----------------------------------------------------------------

    def _refresh(self, select: str = "") -> None:
        self.tree.clear()
        for folder in self._settings.recent_projects:
            project = self._load(folder)
            item = QTreeWidgetItem(
                [project.name if project else Path(folder).name, str(project.year) if project else "—", folder]
            )
            item.setData(0, FOLDER_ROLE, folder)
            item.setToolTip(2, folder)
            if project is None:
                item.setToolTip(0, "This folder is missing or is not a project.")
                for column in range(3):
                    item.setForeground(column, self.palette().placeholderText())
            self.tree.addTopLevelItem(item)
            if folder == select:
                self.tree.setCurrentItem(item)
        if self.tree.currentItem() is None and self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self._update_buttons()

    @staticmethod
    def _load(folder: str) -> Project | None:
        try:
            return project_store.load_project(Path(folder))
        except (OSError, ValueError):
            return None

    def _current_folder(self) -> str:
        item = self.tree.currentItem()
        return item.data(0, FOLDER_ROLE) if item else ""

    def _update_buttons(self) -> None:
        folder = self._current_folder()
        usable = bool(folder) and project_store.is_project_folder(Path(folder))
        self.open_button.setEnabled(usable)
        self.rename_button.setEnabled(usable)
        self.delete_button.setEnabled(bool(folder))

    def _add_recent(self, folder: Path) -> None:
        # Not remember_project(): listing a project must not change which one opens at launch.
        text = str(folder)
        self._settings.recent_projects = [text] + [p for p in self._settings.recent_projects if p != text]
        self._settings.save()
        self._refresh(text)

    # -- actions ---------------------------------------------------------------

    def _open(self) -> None:
        folder = self._current_folder()
        if not folder or not project_store.is_project_folder(Path(folder)):
            return
        self.selected_folder = Path(folder)
        self.accept()

    def _new(self) -> None:
        dialog = NewProjectDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._create_project(dialog.name(), dialog.base_folder(), dialog.year())

    def _create_project(self, name: str, base_folder: Path, year: int) -> Project | None:
        try:
            project = project_store.create_project(base_folder, name, year)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "New project", f"The project could not be created.\n\n{error}")
            return None
        self._add_recent(project.folder)
        return project

    def _add_existing(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose a project folder", str(Path.home() / "Documents"))
        if folder:
            self._add_folder(Path(folder))

    def _add_folder(self, folder: Path) -> bool:
        if not project_store.is_project_folder(folder):
            QMessageBox.warning(
                self, "Add existing folder", f'"{folder.name}" is not a project folder (it has no project.json).'
            )
            return False
        self._add_recent(folder)
        return True

    def _rename(self) -> None:
        folder = self._current_folder()
        project = self._load(folder) if folder else None
        if project is None:
            return
        new_name, ok = QInputDialog.getText(
            self, "Rename project", "New name (the folder is renamed too):", QLineEdit.EchoMode.Normal, project.name
        )
        if ok:
            self._rename_project(project, new_name.strip())

    def _rename_project(self, project: Project, new_name: str) -> bool:
        if new_name == project.name:
            return False
        error = _name_error(new_name)
        if error:
            QMessageBox.warning(self, "Rename project", error)
            return False
        old_folder = str(project.folder)
        try:
            project_store.rename_project(project, new_name)
        except FileExistsError:
            QMessageBox.warning(self, "Rename project", f'A folder named "{new_name}" already exists there.')
            return False
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Rename project", f"The project could not be renamed.\n\n{error}")
            return False
        new_folder = str(project.folder)
        settings = self._settings
        settings.recent_projects = [new_folder if p == old_folder else p for p in settings.recent_projects]
        if settings.last_project == old_folder:
            settings.last_project = new_folder
        settings.save()
        self._refresh(new_folder)
        return True

    def _delete(self) -> None:
        folder = self._current_folder()
        if not folder:
            return
        project = self._load(folder)
        confirmed, trash = self._confirm_delete(project.name if project else Path(folder).name, folder)
        if confirmed:
            self._delete_project(folder, trash)

    def _confirm_delete(self, name: str, folder: str) -> tuple[bool, bool]:
        """Ask before deleting. Returns (confirmed, also move the folder to the Trash)."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Delete project")
        box.setText(f'Remove the project "{name}" from this list?')
        box.setInformativeText(f"The scanned files stay in:\n{folder}")
        trash_check = QCheckBox("Also move the project folder to the Trash")
        trash_check.setEnabled(project_store.is_project_folder(Path(folder)))
        box.setCheckBox(trash_check)
        remove = box.addButton("Remove", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Cancel))
        box.exec()
        return box.clickedButton() == remove, trash_check.isChecked()

    def _delete_project(self, folder: str, trash: bool) -> None:
        # Only ever trash a real project folder, never whatever a stale list entry points at.
        if trash and project_store.is_project_folder(Path(folder)) and not QFile(folder).moveToTrash():
            QMessageBox.warning(
                self, "Delete project", "The folder could not be moved to the Trash. It was only removed from the list."
            )
        self._settings.forget_project(folder)
        self._settings.save()
        self._refresh()
