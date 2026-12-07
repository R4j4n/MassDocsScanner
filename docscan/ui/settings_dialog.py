"""Settings window: camera, auto-capture thresholds with live values, image processing."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..autocapture import CaptureState
from ..models import ROTATIONS
from ..settings import AppSettings
from .camera_list import list_cameras

# Fields reset by "Restore defaults" (the camera, its rotation and the project list are left alone).
TUNING_FIELDS = (
    "min_area_frac",
    "canny_low",
    "canny_high",
    "detect_history",
    "detect_min_hits",
    "corner_tol_frac",
    "stable_seconds",
    "sharpness_min",
    "change_threshold",
    "auto_portrait",
    "max_long_side",
    "jpeg_quality",
    "save_jpegs",
    "play_sound",
)
STATE_TEXT = {
    CaptureState.SEARCHING: "Searching for a page",
    CaptureState.DETECTED: "Page found, not steady yet",
    CaptureState.STEADY: "Steady",
    CaptureState.WAITING: "Waiting for the next page",
}
PASS_STYLE = "color: #1e8e3e;"
FAIL_STYLE = "color: #d93025;"


class _LiveValue(QLabel):
    """Label that only touches Qt when its text or pass/fail colour really changes."""

    def __init__(self) -> None:
        super().__init__("—")
        self.setMinimumWidth(190)  # room for the longest value, so the window never resizes
        self._text = "—"
        self._ok: bool | None = None

    def show_value(self, text: str, ok: bool | None = None) -> None:
        if text != self._text:
            self._text = text
            self.setText(text)
        if ok is not self._ok:
            self._ok = ok
            self.setStyleSheet("" if ok is None else PASS_STYLE if ok else FAIL_STYLE)


class SettingsDialog(QDialog):
    """Non-modal: edits the given AppSettings in place while the preview keeps running."""

    settingsChanged = Signal(object)  # AppSettings

    def __init__(self, settings: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._loading = True  # no signals while the widgets are being filled
        self.setWindowTitle("Settings")
        self.setModal(False)

        left = QVBoxLayout()
        left.addWidget(self._build_camera_group())
        left.addWidget(self._build_capture_group())
        left.addStretch(1)
        right = QVBoxLayout()
        right.addWidget(self._build_live_group())
        right.addWidget(self._build_processing_group())
        right.addWidget(self._build_feedback_group())
        right.addStretch(1)
        columns = QHBoxLayout()
        columns.addLayout(left)
        columns.addLayout(right)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.defaults_button = buttons.addButton("Restore defaults", QDialogButtonBox.ButtonRole.ResetRole)
        self.defaults_button.clicked.connect(self.restore_defaults)
        buttons.rejected.connect(self.close)
        for button in buttons.buttons():
            button.setAutoDefault(False)  # Return in a number box must not press a button

        layout = QVBoxLayout(self)
        layout.addLayout(columns)
        layout.addWidget(buttons)

        self._sync()

    def showEvent(self, event) -> None:
        # The window is reused: pick up changes made elsewhere (camera dropdown in the main window).
        self._sync()
        super().showEvent(event)

    def _sync(self) -> None:
        self._loading = True
        self.refresh_cameras()
        self._load()
        self._loading = False

    # -- building --------------------------------------------------------------

    def _build_camera_group(self) -> QGroupBox:
        self.camera_combo = QComboBox()
        self.camera_combo.currentIndexChanged.connect(self._camera_changed)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setAutoDefault(False)
        self.refresh_button.clicked.connect(self.refresh_cameras)
        row = QHBoxLayout()
        row.addWidget(self.camera_combo, 1)
        row.addWidget(self.refresh_button)
        self.rotation_combo = QComboBox()
        for degrees in ROTATIONS:
            self.rotation_combo.addItem("None" if degrees == 0 else f"{degrees}° clockwise", degrees)
        self.rotation_combo.currentIndexChanged.connect(self._rotation_changed)
        form = QFormLayout()
        form.addRow(row)
        _add_row(form, "Camera rotation:", self.rotation_combo,
                 "Turn the live picture if it arrives sideways or upside down.")
        group = QGroupBox("Camera")
        group.setLayout(form)
        return group

    def _build_capture_group(self) -> QGroupBox:
        self.min_area_spin = _percent_spin(1.0, 90.0, 1.0, 0)
        self.canny_low_spin = _int_spin(1, 499, 5)
        self.canny_high_spin = _int_spin(2, 500, 5)
        self.history_spin = _int_spin(1, 60, 1, " frames")
        self.min_hits_spin = _int_spin(1, 60, 1, " frames")
        self.corner_tol_spin = _percent_spin(0.1, 20.0, 0.1, 1)
        self.stable_spin = QDoubleSpinBox()
        self.stable_spin.setRange(0.1, 5.0)
        self.stable_spin.setSingleStep(0.1)
        self.stable_spin.setDecimals(1)
        self.stable_spin.setSuffix(" s")
        self.sharpness_spin = QDoubleSpinBox()
        self.sharpness_spin.setRange(0.0, 5000.0)
        self.sharpness_spin.setSingleStep(5.0)
        self.sharpness_spin.setDecimals(0)
        self.change_spin = _percent_spin(1.0, 100.0, 1.0, 0)

        form = QFormLayout()
        _add_row(form, "Minimum page size:", self.min_area_spin,
                 "Raise to ignore small objects; lower if the page is far from the camera.")
        _add_row(form, "Edge threshold, low:", self.canny_low_spin,
                 "Lower to pick up faint page edges; raise if table clutter gets outlined.")
        _add_row(form, "Edge threshold, high:", self.canny_high_spin,
                 "Lower if the page outline is not found; raise to keep only strong edges.")
        _add_row(form, "Detection window:", self.history_spin,
                 "Recent frames checked. Raise for steadier detection; lower to react faster.")
        _add_row(form, "Detections needed:", self.min_hits_spin,
                 "Raise to avoid false captures; lower if the outline flickers.")
        _add_row(form, "Corner tolerance:", self.corner_tol_spin,
                 "Share of the picture width. Raise if it never settles; lower for sharper pages.")
        _add_row(form, "Hold still for:", self.stable_spin,
                 "Raise to avoid capturing a moving page; lower to scan faster.")
        _add_row(form, "Minimum sharpness:", self.sharpness_spin,
                 "Raise to reject blurry pages; lower if sharp pages are never captured.")
        _add_row(form, "New page change:", self.change_spin,
                 "Raise if one page is captured twice; lower if a new page is missed.")

        self.min_area_spin.valueChanged.connect(lambda v: self._set("min_area_frac", round(v / 100, 4)))
        self.canny_low_spin.valueChanged.connect(self._canny_low_changed)
        self.canny_high_spin.valueChanged.connect(self._canny_high_changed)
        self.history_spin.valueChanged.connect(self._history_changed)
        self.min_hits_spin.valueChanged.connect(lambda v: self._set("detect_min_hits", v))
        self.corner_tol_spin.valueChanged.connect(lambda v: self._set("corner_tol_frac", round(v / 100, 4)))
        self.stable_spin.valueChanged.connect(lambda v: self._set("stable_seconds", round(v, 2)))
        self.sharpness_spin.valueChanged.connect(lambda v: self._set("sharpness_min", float(v)))
        self.change_spin.valueChanged.connect(lambda v: self._set("change_threshold", round(v / 100, 4)))

        group = QGroupBox("Auto capture")
        group.setLayout(form)
        return group

    def _build_live_group(self) -> QGroupBox:
        self.live_detected = _LiveValue()
        self.live_corner = _LiveValue()
        self.live_stable = _LiveValue()
        self.live_sharpness = _LiveValue()
        self.live_change = _LiveValue()
        self.live_state = _LiveValue()
        form = QFormLayout()
        form.addRow("Page detected:", self.live_detected)
        form.addRow("Corner movement:", self.live_corner)
        form.addRow("Held still for:", self.live_stable)
        form.addRow("Sharpness:", self.live_sharpness)
        form.addRow("Change since capture:", self.live_change)
        form.addRow("State:", self.live_state)
        group = QGroupBox("Live values")
        group.setLayout(form)
        return group

    def _build_processing_group(self) -> QGroupBox:
        self.auto_portrait_check = QCheckBox("Turn landscape pages upright")
        self.max_side_spin = _int_spin(800, 6000, 100, " px")
        self.quality_spin = _int_spin(30, 100, 5)
        self.save_jpegs_check = QCheckBox("Save JPEGs as well as the PDF")
        form = QFormLayout()
        form.addRow(self.auto_portrait_check)
        _add_row(form, "Longest side:", self.max_side_spin, "Pages are scaled down to this. Higher is sharper but larger.")
        _add_row(form, "JPEG quality:", self.quality_spin, "Higher looks better and makes larger files.")
        form.addRow(self.save_jpegs_check)
        self.auto_portrait_check.toggled.connect(lambda on: self._set("auto_portrait", on))
        self.max_side_spin.valueChanged.connect(lambda v: self._set("max_long_side", v))
        self.quality_spin.valueChanged.connect(lambda v: self._set("jpeg_quality", v))
        self.save_jpegs_check.toggled.connect(lambda on: self._set("save_jpegs", on))
        group = QGroupBox("Image processing")
        group.setLayout(form)
        return group

    def _build_feedback_group(self) -> QGroupBox:
        self.sound_check = QCheckBox("Play a sound on every capture")
        self.sound_check.toggled.connect(lambda on: self._set("play_sound", on))
        box = QVBoxLayout()
        box.addWidget(self.sound_check)
        group = QGroupBox("Feedback")
        group.setLayout(box)
        return group

    # -- settings <-> widgets ----------------------------------------------------

    def _load(self) -> None:
        settings = self._settings
        self.rotation_combo.setCurrentIndex(self.rotation_combo.findData(settings.camera_rotation))
        self.min_area_spin.setValue(settings.min_area_frac * 100)
        # Open the ranges first so neither value is clamped by the other's old limit.
        self.canny_low_spin.setMaximum(499)
        self.canny_high_spin.setMinimum(2)
        self.canny_low_spin.setValue(settings.canny_low)
        self.canny_high_spin.setValue(settings.canny_high)
        self.canny_low_spin.setMaximum(self.canny_high_spin.value() - 1)
        self.canny_high_spin.setMinimum(self.canny_low_spin.value() + 1)
        self.min_hits_spin.setMaximum(60)
        self.history_spin.setValue(settings.detect_history)
        self.min_hits_spin.setValue(settings.detect_min_hits)
        self.min_hits_spin.setMaximum(self.history_spin.value())
        self.corner_tol_spin.setValue(settings.corner_tol_frac * 100)
        self.stable_spin.setValue(settings.stable_seconds)
        self.sharpness_spin.setValue(settings.sharpness_min)
        self.change_spin.setValue(settings.change_threshold * 100)
        self.auto_portrait_check.setChecked(settings.auto_portrait)
        self.max_side_spin.setValue(settings.max_long_side)
        self.quality_spin.setValue(settings.jpeg_quality)
        self.save_jpegs_check.setChecked(settings.save_jpegs)
        self.sound_check.setChecked(settings.play_sound)

    def _set(self, name: str, value: object) -> None:
        if self._loading:
            return
        setattr(self._settings, name, value)
        self.settingsChanged.emit(self._settings)

    def _canny_low_changed(self, value: int) -> None:
        self.canny_high_spin.setMinimum(value + 1)  # low must stay below high
        self._set("canny_low", value)

    def _canny_high_changed(self, value: int) -> None:
        self.canny_low_spin.setMaximum(value - 1)
        self._set("canny_high", value)

    def _history_changed(self, value: int) -> None:
        self._set("detect_history", value)
        # Cannot need more detections than there are frames in the window.
        self.min_hits_spin.setMaximum(value)

    def restore_defaults(self) -> None:
        defaults = AppSettings()
        for name in TUNING_FIELDS:
            setattr(self._settings, name, getattr(defaults, name))
        self._sync()
        self.settingsChanged.emit(self._settings)

    # -- camera ------------------------------------------------------------------

    def refresh_cameras(self) -> None:
        """Re-list the cameras (names only, no camera is opened) and keep the selection."""
        was_loading, self._loading = self._loading, True
        self.camera_combo.clear()
        for index, name in list_cameras():
            self.camera_combo.addItem(name, index)
        self.camera_combo.setCurrentIndex(self.camera_combo.findData(self._settings.camera_index))
        self._loading = was_loading

    def _camera_changed(self, row: int) -> None:
        if self._loading or row < 0:
            return
        self._settings.camera_index = self.camera_combo.itemData(row)
        self._settings.camera_name = self.camera_combo.itemText(row)
        self.settingsChanged.emit(self._settings)

    def _rotation_changed(self, row: int) -> None:
        if row >= 0:
            self._set("camera_rotation", self.rotation_combo.itemData(row))

    # -- live values ---------------------------------------------------------------

    def update_metrics(self, metrics) -> None:
        """Show the latest autocapture.Metrics. Called for every preview frame."""
        if metrics is None or not self.isVisible():
            return
        settings = self._settings
        self.live_detected.show_value(
            f"{'Yes' if metrics.detected else 'No'}  ({metrics.hits}/{metrics.window}, need {settings.detect_min_hits})",
            metrics.hits >= settings.detect_min_hits,
        )
        if metrics.detected:
            self.live_corner.show_value(
                f"{metrics.corner_move_frac * 100:.1f} %  (max {settings.corner_tol_frac * 100:.1f} %)",
                metrics.corner_move_frac <= settings.corner_tol_frac,
            )
            self.live_stable.show_value(
                f"{metrics.stable_for:.1f} s  (need {settings.stable_seconds:.1f} s)",
                metrics.stable_for >= settings.stable_seconds,
            )
            self.live_sharpness.show_value(
                f"{metrics.sharpness:.0f}  (min {settings.sharpness_min:.0f})",
                metrics.sharpness >= settings.sharpness_min,
            )
        else:
            for label in (self.live_corner, self.live_stable, self.live_sharpness):
                label.show_value("—")
        # The change only decides anything while waiting for the next page.
        waiting = metrics.state == CaptureState.WAITING
        self.live_change.show_value(
            f"{metrics.change * 100:.0f} %  (need {settings.change_threshold * 100:.0f} %)",
            metrics.change >= settings.change_threshold if waiting else None,
        )
        self.live_state.show_value(STATE_TEXT.get(metrics.state, str(metrics.state)))


def _int_spin(low: int, high: int, step: int, suffix: str = "") -> QSpinBox:
    spin = QSpinBox()
    spin.setRange(low, high)
    spin.setSingleStep(step)
    spin.setSuffix(suffix)
    return spin


def _percent_spin(low: float, high: float, step: float, decimals: int) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(low, high)
    spin.setSingleStep(step)
    spin.setDecimals(decimals)
    spin.setSuffix(" %")
    return spin


def _add_row(form: QFormLayout, label: str, control: QWidget, hint: str) -> None:
    hint_label = QLabel(hint)
    hint_label.setEnabled(False)  # native secondary-text grey
    font = hint_label.font()
    font.setPointSizeF(font.pointSizeF() * 0.85)
    hint_label.setFont(font)
    box = QVBoxLayout()
    box.setSpacing(2)
    box.addWidget(control, 0, Qt.AlignmentFlag.AlignLeft)
    box.addWidget(hint_label)
    form.addRow(label, box)
