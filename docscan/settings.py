"""App-wide settings (camera choice, capture thresholds), stored as JSON on this Mac."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import APP_NAME


def settings_path() -> Path:
    # DOCSCAN_SETTINGS lets tests point at a throwaway file.
    override = os.environ.get("DOCSCAN_SETTINGS")
    if override:
        return Path(override)
    return Path.home() / "Library" / "Application Support" / APP_NAME / "settings.json"


@dataclass
class AppSettings:
    # Camera
    camera_index: int = 0
    camera_name: str = ""
    camera_rotation: int = 0       # degrees clockwise (0/90/180/270) applied to every frame

    # Projects (folder paths, most recent first)
    recent_projects: list[str] = field(default_factory=list)
    last_project: str = ""

    # Auto capture
    auto_capture: bool = True
    min_area_frac: float = 0.15    # page must cover at least this share of the frame
    canny_low: int = 50
    canny_high: int = 150
    detect_history: int = 10       # look at this many recent frames...
    detect_min_hits: int = 7       # ...and need the page detected in this many of them
    corner_tol_frac: float = 0.02  # allowed corner movement, as a share of frame width
    stable_seconds: float = 0.5    # corners must stay within tolerance this long
    sharpness_min: float = 60.0    # minimum Laplacian variance
    change_threshold: float = 0.25 # content change (0..1) that counts as a new page

    # Image processing
    auto_portrait: bool = True
    max_long_side: int = 2500
    jpeg_quality: int = 85
    save_jpegs: bool = False       # also keep visible JPEG copies next to the PDF

    # Feedback
    play_sound: bool = True

    @classmethod
    def load(cls, path: Path | None = None) -> "AppSettings":
        path = path or settings_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    def save(self, path: Path | None = None) -> None:
        path = path or settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        # Temp file + os.replace so a crash never leaves a half-written file.
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(asdict(self), handle, indent=2)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def remember_project(self, folder: Path | str) -> None:
        """Move a project folder to the top of the recent list."""
        folder = str(folder)
        self.recent_projects = [folder] + [p for p in self.recent_projects if p != folder]
        self.last_project = folder

    def forget_project(self, folder: Path | str) -> None:
        folder = str(folder)
        self.recent_projects = [p for p in self.recent_projects if p != folder]
        if self.last_project == folder:
            self.last_project = ""
