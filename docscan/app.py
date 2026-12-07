"""Application entry point: wires settings, controller and the main window together."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from . import APP_NAME
from .controller import Controller
from .models import PROJECT_FILE
from .settings import AppSettings
from .ui.main_window import MainWindow


def _open_last_project(controller: Controller, settings: AppSettings) -> bool:
    if not settings.last_project:
        return False
    folder = Path(settings.last_project)
    return (folder / PROJECT_FILE).is_file() and controller.open_project(folder)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)

    settings = AppSettings.load()
    controller = Controller(settings)
    window = MainWindow(controller, settings)
    # Covers quits that bypass closeEvent; shutdown() itself runs only once.
    app.aboutToQuit.connect(window.shutdown)
    controller.start()
    window.show()

    if not _open_last_project(controller, settings):
        # Queued so the project list opens once the event loop is running.
        QTimer.singleShot(0, window.show_project_manager)
    return app.exec()
