"""Camera names for the camera dropdowns (never opens a camera)."""

from __future__ import annotations

FALLBACK_COUNT = 4


def list_cameras() -> list[tuple[int, str]]:
    """Return (OpenCV AVFoundation index, display name) for each camera."""
    try:
        from PySide6.QtMultimedia import QMediaDevices

        # OpenCV orders AVFoundation devices by uniqueID, so sorting by id gives its indexes.
        devices = sorted(QMediaDevices.videoInputs(), key=lambda device: bytes(device.id()))
    except Exception:  # QtMultimedia missing or no backend: use the generic list
        devices = []
    if not devices:
        return [(index, f"Camera {index}") for index in range(FALLBACK_COUNT)]
    return [(index, device.description() or f"Camera {index}") for index, device in enumerate(devices)]
