"""Main window: live preview, large status text and keyboard-driven scanning."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction, QCloseEvent, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME
from ..autocapture import CaptureState
from ..controller import Controller, Status
from ..models import PROJECT_FILE, ColorMode
from ..settings import AppSettings
from .camera_list import list_cameras
from .goto_dialog import GotoDialog
from .preview_widget import PreviewWidget
from .project_dialogs import ProjectManagerDialog
from .report_dialog import ReportDialog
from .settings_dialog import SettingsDialog
from .template_dialogs import TemplateManagerDialog

PANEL_MIN_WIDTH = 470
PANEL_PADDING = 48
# The widest texts the period line shows; the panel is sized so they fit on one line.
WIDEST_PERIODS = ("Wed 28 Sep 2025", "September 2025", "No project open")
THUMB_SIZE = QSize(430, 120)
MESSAGE_MS = 8000
METRICS_INTERVAL = 0.1   # seconds between refreshes of the live tuning numbers
NUMBERED_TEMPLATES = 9

COLOR_NAMES = {ColorMode.COLOR: "Color", ColorMode.GRAY: "Grayscale", ColorMode.BW: "Black & white"}
STATE_TEXT = {
    CaptureState.SEARCHING: "Looking for a page",
    CaptureState.DETECTED: "Page found: hold still",
    CaptureState.STEADY: "Steady: capturing",
    CaptureState.WAITING: "Captured: change the page",
}
AUTO_STYLE = "color: white; background: {color}; border-radius: 8px; padding: 6px 12px;"
AUTO_ON_COLOR = "#1e8e3e"
AUTO_OFF_COLOR = "#c5221f"
WARNING_STYLE = "color: #b26a00;"


def _text_label(point_size: int, bold: bool = False) -> QLabel:
    label = QLabel()
    font = label.font()
    font.setPointSize(point_size)
    font.setBold(bold)
    label.setFont(font)
    label.setWordWrap(True)
    return label


def numbered_name(index: int, name: str) -> str:
    """Dropdown/menu text: the first nine templates carry their number key."""
    return f"{index + 1}  {name}" if index < NUMBERED_TEMPLATES else name


class MainWindow(QMainWindow):
    def __init__(self, controller: Controller, settings: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.settings = settings
        self._settings_dialog: SettingsDialog | None = None
        self._shut_down = False
        self._template_items: list[tuple[str, str]] = []
        self._scan_buttons: list[tuple[str, QAction]] = []
        self._metrics_state: object = None
        self._metrics_time = 0.0

        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_central()
        self._build_status_bar()
        self._build_shortcuts()
        self._fill_cameras()
        self._connect_controller()
        self._on_status(controller.status())
        self.resize(1320, 820)

    # ---- construction -------------------------------------------------

    def _action(self, text: str, slot: Callable[[], None], button: str = "") -> QAction:
        action = QAction(text, self)
        # NoRole: macOS must not move "Settings…" and friends into the application menu.
        action.setMenuRole(QAction.MenuRole.NoRole)
        action.triggered.connect(lambda _checked=False: slot())
        if button:
            self._scan_buttons.append((button, action))
        return action

    def _build_actions(self) -> None:
        # Keys are shown in the text instead of being set as QAction shortcuts: menu
        # shortcuts become macOS key equivalents, which fire from any window (dialogs too).
        c = self.controller
        self.capture_action = self._action("Capture (Space)", lambda: c.capture_manual(), "Capture (Space)")
        self.next_action = self._action("Next date/month (Return or →)", lambda: c.next_period(), "Next (Return)")
        self.prev_action = self._action("Previous date/month (←)", lambda: c.prev_period(), "Previous (←)")
        self.skip_action = self._action("Skip: no document (X)", lambda: c.skip_period(), "Skip (X)")
        self.undo_action = self._action("Undo (U or ⌘Z)", lambda: c.undo(), "Undo (U)")
        self.goto_action = self._action("Go to date… (G)", self.go_to, "Go to… (G)")
        self.auto_action = self._action("Auto capture on/off (T)", lambda: c.toggle_auto(), "Auto (T)")
        self.rotate_action = self._action("Rotate (R)", lambda: c.cycle_rotation(), "Rotate (R)")
        self.color_action = self._action("Color mode (M)", lambda: c.cycle_color_mode(), "Color (M)")
        # Its button sits in the toolbar, next to the camera dropdown.
        self.camera_rotate_action = self._action("Rotate camera (⇧R)", lambda: c.cycle_camera_rotation())

        self.projects_action = self._action("Projects…", self.show_project_manager)
        self.templates_action = self._action("Templates…", self.show_templates)
        self.report_action = self._action("Completeness report…", self.show_report)
        self.settings_action = self._action("Settings…", self.show_settings)

    def _build_menus(self) -> None:
        project_menu = self.menuBar().addMenu("Project")
        project_menu.addActions(
            [self.projects_action, self.templates_action, self.report_action, self.settings_action]
        )
        scan_menu = self.menuBar().addMenu("Scan")
        scan_menu.addActions([action for _text, action in self._scan_buttons])
        scan_menu.addAction(self.camera_rotate_action)
        scan_menu.addSeparator()
        self.template_menu = scan_menu.addMenu("Switch template (1-9)")

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("Main", self)
        toolbar.setMovable(False)
        toolbar.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.addToolBar(toolbar)

        self.template_combo = QComboBox()
        self.template_combo.setMinimumWidth(240)
        self.template_combo.activated.connect(self._template_chosen)
        self.camera_combo = QComboBox()
        self.camera_combo.setMinimumWidth(200)
        self.camera_combo.activated.connect(self._camera_chosen)
        for combo in (self.template_combo, self.camera_combo):
            # Mouse only: a focused combo box would swallow Space and the arrow keys.
            combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.camera_rotate_button = QPushButton("Rotate camera")
        self.camera_rotate_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.camera_rotate_button.setToolTip(self.camera_rotate_action.text())
        self.camera_rotate_button.clicked.connect(self.camera_rotate_action.trigger)

        self.color_label = _text_label(14, bold=True)
        self.rotation_label = _text_label(14, bold=True)
        for label in (self.color_label, self.rotation_label):
            label.setWordWrap(False)
            label.setContentsMargins(12, 0, 12, 0)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        toolbar.addWidget(QLabel(" Template: "))
        toolbar.addWidget(self.template_combo)
        toolbar.addWidget(QLabel("   Camera: "))
        toolbar.addWidget(self.camera_combo)
        toolbar.addWidget(self.camera_rotate_button)
        toolbar.addWidget(spacer)
        toolbar.addWidget(self.color_label)
        toolbar.addWidget(self.rotation_label)

    def _build_central(self) -> None:
        self.preview = PreviewWidget()
        central = QWidget()
        layout = QHBoxLayout(central)
        layout.addWidget(self.preview, 1)
        layout.addWidget(self._build_panel())
        self.setCentralWidget(central)

    def _build_panel(self) -> QWidget:
        self.period_label = _text_label(44, bold=True)
        self.period_label.setWordWrap(False)
        self.template_label = _text_label(26, bold=True)
        self.page_label = _text_label(26)
        self.project_label = _text_label(18)
        self.rescan_label = _text_label(14, bold=True)
        self.rescan_label.setStyleSheet(WARNING_STYLE)
        self.session_label = _text_label(14)
        self.total_label = _text_label(14)

        self.auto_label = _text_label(22, bold=True)
        self.auto_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state_label = _text_label(16)
        self.detected_label = _text_label(12)
        self.movement_label = _text_label(12)
        self.sharpness_label = _text_label(12)
        self.change_label = _text_label(12)
        tuning = QGridLayout()
        tuning.addWidget(self.detected_label, 0, 0)
        tuning.addWidget(self.movement_label, 0, 1)
        tuning.addWidget(self.sharpness_label, 1, 0)
        tuning.addWidget(self.change_label, 1, 1)

        self.thumb_label = QLabel()
        self.thumb_label.setFixedHeight(THUMB_SIZE.height())
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.caption_label = _text_label(12)
        self.caption_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        counters = QHBoxLayout()
        counters.addWidget(self.session_label)
        counters.addWidget(self.total_label)

        panel = QWidget()
        metrics = self.period_label.fontMetrics()
        widest = max(metrics.horizontalAdvance(text) for text in WIDEST_PERIODS)
        panel.setFixedWidth(max(PANEL_MIN_WIDTH, widest + PANEL_PADDING))
        layout = QVBoxLayout(panel)
        layout.setSpacing(6)
        for widget in (self.period_label, self.template_label, self.page_label, self.project_label,
                       self.rescan_label):
            layout.addWidget(widget)
        layout.addLayout(counters)
        layout.addSpacing(8)
        layout.addWidget(self.auto_label)
        layout.addWidget(self.state_label)
        layout.addLayout(tuning)
        layout.addStretch(1)
        layout.addWidget(self.thumb_label)
        layout.addWidget(self.caption_label)
        layout.addLayout(self._build_buttons())
        self._show_metrics(None)
        return panel

    def _build_buttons(self) -> QGridLayout:
        grid = QGridLayout()
        for position, (text, action) in enumerate(self._scan_buttons):
            button = QPushButton(text)
            # Never focusable, so Space/Return always reach the window shortcuts.
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setToolTip(action.text())
            button.clicked.connect(action.trigger)
            button.setEnabled(action.isEnabled())
            action.enabledChanged.connect(button.setEnabled)
            grid.addWidget(button, position // 3, position % 3)
        return grid

    def _build_status_bar(self) -> None:
        self.camera_label = QLabel("Camera: starting…")
        self.statusBar().addPermanentWidget(self.camera_label)

    def _shortcut(self, key: QKeySequence | QKeySequence.StandardKey | str, slot: Callable[[], None],
                  repeat: bool = False) -> None:
        shortcut = QShortcut(QKeySequence(key), self)
        # Window context: inactive while a dialog (modal or not) is the active window.
        shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        shortcut.setAutoRepeat(repeat)
        shortcut.activated.connect(slot)

    def _build_shortcuts(self) -> None:
        self._shortcut("Space", self.capture_action.trigger)
        # Only navigation repeats while a key is held; it never changes files.
        for key in ("Return", "Enter", "Right"):
            self._shortcut(key, self.next_action.trigger, repeat=True)
        self._shortcut("Left", self.prev_action.trigger, repeat=True)
        self._shortcut("X", self.skip_action.trigger)
        self._shortcut("U", self.undo_action.trigger)
        self._shortcut(QKeySequence.StandardKey.Undo, self.undo_action.trigger)
        self._shortcut("G", self.goto_action.trigger)
        self._shortcut("T", self.auto_action.trigger)
        self._shortcut("R", self.rotate_action.trigger)
        self._shortcut("Shift+R", self.camera_rotate_action.trigger)
        self._shortcut("M", self.color_action.trigger)
        for index in range(NUMBERED_TEMPLATES):
            self._shortcut(str(index + 1), lambda index=index: self._select_template_index(index))

    def _connect_controller(self) -> None:
        c = self.controller
        c.statusChanged.connect(self._on_status)
        c.previewFrame.connect(self._on_preview)
        c.captured.connect(self._on_captured)
        c.message.connect(self._on_message)
        c.cameraState.connect(self._on_camera_state)
        c.projectChanged.connect(self._on_project_changed)
        c.ask_rescan = self.ask_rescan

    # ---- controller -> UI ---------------------------------------------

    def _on_project_changed(self, _project: object) -> None:
        self._on_status(self.controller.status())

    def _on_status(self, status: Status) -> None:
        has_project = bool(status.project_name)
        has_template = has_project and bool(status.template_name)
        self.setWindowTitle(f"{status.project_name} - {APP_NAME}" if has_project else APP_NAME)
        self._sync_templates()
        self._show_position(status, has_project, has_template)
        self._show_auto(status.auto_capture)
        color = COLOR_NAMES.get(status.color_mode, "-")
        self.color_label.setText(f"Color: {color}")
        self.rotation_label.setText(f"Rotation: {status.rotation}°")

        for action in (self.capture_action, self.next_action, self.prev_action, self.skip_action,
                       self.goto_action, self.rotate_action, self.color_action):
            action.setEnabled(has_template)
        for action in (self.undo_action, self.templates_action, self.report_action):
            action.setEnabled(has_project)

    def _show_position(self, status: Status, has_project: bool, has_template: bool) -> None:
        if not has_project:
            period, template = "No project open", "Open a project: Project > Projects…"
        elif not has_template:
            period, template = "No template", "Add a template: Project > Templates…"
        else:
            period, template = status.period_label, status.template_name
        self.period_label.setText(period)
        self.template_label.setText(template)
        self.project_label.setText(status.project_name)
        if not has_template:
            page = ""
        elif status.max_pages and status.page_number > status.max_pages:
            # Navigated back to a date or month that is already complete.
            page = f"Complete ({status.max_pages} of {status.max_pages})"
        elif status.max_pages:
            page = f"Page {status.page_number} of {status.max_pages}"
        else:
            page = f"Page {status.page_number}"
        self.page_label.setText(page)
        saved = status.page_number - 1
        has_pages = has_template and status.period_has_pages
        self.rescan_label.setText(f"Already scanned: {saved} page{'s' if saved != 1 else ''}" if has_pages else "")
        self.session_label.setText(f"Pages this session: {status.session_pages}")
        self.total_label.setText(f"Files for this template: {status.total_files}" if has_template else "")

    def _show_auto(self, enabled: bool) -> None:
        self.auto_label.setText("AUTO CAPTURE ON" if enabled else "AUTO CAPTURE OFF")
        self.auto_label.setStyleSheet(AUTO_STYLE.format(color=AUTO_ON_COLOR if enabled else AUTO_OFF_COLOR))

    def _show_metrics(self, metrics) -> None:
        if metrics is None:
            self.state_label.setText("")
            for label, name in ((self.detected_label, "Page detected"), (self.movement_label, "Movement"),
                                (self.sharpness_label, "Sharpness"), (self.change_label, "Change")):
                label.setText(f"{name}: -")
            return
        s = self.settings
        self.state_label.setText(STATE_TEXT.get(metrics.state, ""))
        detected = "yes" if metrics.detected else "no"
        self.detected_label.setText(f"Page detected: {detected} ({metrics.hits}/{metrics.window})")
        self.movement_label.setText(
            f"Movement: {metrics.corner_move_frac * 100:.1f}% (max {s.corner_tol_frac * 100:.1f}%)"
        )
        self.sharpness_label.setText(f"Sharpness: {metrics.sharpness:.0f} (min {s.sharpness_min:.0f})")
        self.change_label.setText(f"Change: {metrics.change * 100:.0f}% (new page {s.change_threshold * 100:.0f}%)")

    def _on_preview(self, image: QImage, corners_norm, metrics) -> None:
        self.preview.set_frame(image, corners_norm, metrics)
        now = time.monotonic()
        state = getattr(metrics, "state", None)
        # The numbers change with every frame: refresh them slowly, but a new state at once.
        if state != self._metrics_state or now - self._metrics_time >= METRICS_INTERVAL:
            self._metrics_state, self._metrics_time = state, now
            self._show_metrics(metrics)
        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            self._settings_dialog.update_metrics(metrics)

    def _on_captured(self, thumbnail: QImage, caption: str) -> None:
        self.preview.flash()
        ratio = self.devicePixelRatioF()
        pixmap = QPixmap.fromImage(thumbnail).scaled(
            THUMB_SIZE * ratio, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        pixmap.setDevicePixelRatio(ratio)
        self.thumb_label.setPixmap(pixmap)
        self.caption_label.setText(caption)

    def _on_message(self, text: str) -> None:
        self.statusBar().showMessage(text, MESSAGE_MS)

    def _on_camera_state(self, connected: bool, text: str) -> None:
        self.preview.set_camera_state(connected, text)
        self.camera_label.setText(f"Camera: {text}")

    # ---- templates and cameras ----------------------------------------

    def _sync_templates(self) -> None:
        """Rebuild the dropdown when the template list changed, then follow controller.template."""
        project = self.controller.project
        templates = project.templates if project is not None else []
        items = [(template.id, numbered_name(index, template.name)) for index, template in enumerate(templates)]
        combo = self.template_combo
        # Programmatic updates must not look like the user picking a template.
        blocked = combo.blockSignals(True)
        if items != self._template_items:
            self._template_items = items
            combo.clear()
            self.template_menu.clear()
            for template_id, text in items:
                combo.addItem(text, template_id)
                entry = self.template_menu.addAction(text)
                entry.setMenuRole(QAction.MenuRole.NoRole)
                entry.triggered.connect(
                    lambda _checked=False, template_id=template_id: self.controller.select_template(template_id)
                )
        current = self.controller.template
        combo.setCurrentIndex(combo.findData(current.id) if current is not None else -1)
        combo.blockSignals(blocked)
        combo.setEnabled(bool(items))
        self.template_menu.setEnabled(bool(items))

    def _template_chosen(self, row: int) -> None:
        template_id = self.template_combo.itemData(row)
        if template_id:
            self.controller.select_template(template_id)

    def _select_template_index(self, index: int) -> None:
        if self.controller.project is not None:
            self.controller.select_template_index(index)

    def _fill_cameras(self) -> None:
        cameras = list_cameras()
        index = self.settings.camera_index
        if index not in [camera for camera, _name in cameras]:
            cameras.append((index, self.settings.camera_name or f"Camera {index}"))
        for camera, name in cameras:
            self.camera_combo.addItem(name, camera)
        self._sync_camera()

    def _sync_camera(self) -> None:
        combo = self.camera_combo
        blocked = combo.blockSignals(True)
        combo.setCurrentIndex(combo.findData(self.settings.camera_index))
        combo.blockSignals(blocked)

    def _camera_chosen(self, row: int) -> None:
        self.controller.set_camera(self.camera_combo.itemData(row), self.camera_combo.itemText(row))

    # ---- dialogs ------------------------------------------------------

    def ask_rescan(self, label: str) -> str:
        """Modal question for the controller: "replace", "add" or "cancel"."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Already scanned")
        box.setText(f"{label} already has a file. Replace it or add pages?")
        replace = box.addButton("Replace", QMessageBox.ButtonRole.DestructiveRole)
        add = box.addButton("Add pages", QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        # Return also means "next" in the main window: a stray press must not replace a file.
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is replace:
            return "replace"
        if clicked is add:
            return "add"
        return "cancel"

    def go_to(self) -> None:
        template, period = self.controller.template, self.controller.period
        if template is None or period is None:
            return
        dialog = GotoDialog(template, period, self)
        with self.controller.paused():
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        if accepted:
            self.controller.goto_period(dialog.selected_period())

    def show_project_manager(self) -> None:
        dialog = ProjectManagerDialog(self.settings, self)
        with self.controller.paused():
            # Queued saves must land before the dialog can rename or trash the folder.
            self.controller.wait_idle()
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        if accepted and dialog.selected_folder is not None:
            # A failed open is reported by the controller's own message.
            self.controller.open_project(Path(dialog.selected_folder))
        # The dialog may have deleted or renamed the project that is open.
        project = self.controller.project
        if project is not None and not (project.folder / PROJECT_FILE).is_file():
            self.controller.close_project()

    def show_templates(self) -> None:
        if self.controller.project is None:
            return
        with self.controller.paused():
            # Queued saves must land before the dialog can rename template folders.
            self.controller.wait_idle()
            TemplateManagerDialog(self.controller.project, self).exec()
        self.controller.reload_project()
        self._on_status(self.controller.status())

    def show_report(self) -> None:
        if self.controller.project is not None:
            with self.controller.paused():
                ReportDialog(self.controller.project, self).exec()

    def show_settings(self) -> None:
        if self._settings_dialog is None:
            self._settings_dialog = SettingsDialog(self.settings, self)
            self._settings_dialog.settingsChanged.connect(self._on_settings_changed)
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    def _on_settings_changed(self, settings: AppSettings) -> None:
        self.controller.apply_settings(settings)
        self._sync_camera()

    # ---- shutdown -----------------------------------------------------

    def shutdown(self) -> None:
        """Stop the controller once, however the app exits (window close or quit)."""
        if self._shut_down:
            return
        self._shut_down = True
        self.controller.shutdown()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._settings_dialog is not None:
            self._settings_dialog.close()
        self.shutdown()
        super().closeEvent(event)
