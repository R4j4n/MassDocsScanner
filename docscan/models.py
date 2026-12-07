"""Core data types: projects and document templates (stored as project.json)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from pathlib import Path

PROJECT_FILE = "project.json"


class Mode(str, Enum):
    DAILY = "DAILY"              # exactly one page per date
    MONTHLY = "MONTHLY"          # one document per month, up to max_pages pages
    DAILY_MULTI = "DAILY_MULTI"  # one or more pages per date, optional max_pages


class ColorMode(str, Enum):
    COLOR = "color"
    GRAY = "gray"   # grayscale with shadow removal
    BW = "bw"       # black & white document (adaptive threshold)


ROTATIONS = (0, 90, 180, 270)


def new_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class Template:
    """One kind of document inside a project (for example "Cash Report")."""

    name: str
    mode: Mode = Mode.DAILY
    # First date to scan. For MONTHLY this is always the 1st of the start month.
    start: date = field(default_factory=date.today)
    # MONTHLY: max pages per month (>= 1). DAILY_MULTI: optional max pages per day
    # (None = unlimited). DAILY: ignored, always one page.
    max_pages: int | None = None
    color_mode: ColorMode = ColorMode.COLOR
    rotation: int = 0  # extra manual rotation in degrees: 0, 90, 180 or 270
    id: str = field(default_factory=new_id)

    def __post_init__(self) -> None:
        self.mode = Mode(self.mode)
        self.color_mode = ColorMode(self.color_mode)
        if self.rotation not in ROTATIONS:
            self.rotation = 0
        if self.mode is Mode.MONTHLY:
            self.start = self.start.replace(day=1)
            self.max_pages = max(1, self.max_pages or 1)
        elif self.mode is Mode.DAILY:
            self.max_pages = 1
        elif self.max_pages is not None and self.max_pages < 1:
            self.max_pages = None

    @property
    def page_limit(self) -> int | None:
        """Pages allowed per date/month before moving on (None = no limit)."""
        if self.mode is Mode.DAILY:
            return 1
        return self.max_pages

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "mode": self.mode.value,
            "start": self.start.isoformat(),
            "max_pages": self.max_pages,
            "color_mode": self.color_mode.value,
            "rotation": self.rotation,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Template":
        return cls(
            id=data.get("id") or new_id(),
            name=data["name"],
            mode=Mode(data.get("mode", Mode.DAILY.value)),
            start=date.fromisoformat(data["start"]),
            max_pages=data.get("max_pages"),
            color_mode=ColorMode(data.get("color_mode", ColorMode.COLOR.value)),
            rotation=int(data.get("rotation", 0)),
        )


@dataclass
class Project:
    """A scanning project. `folder` is the project folder that holds project.json."""

    name: str
    folder: Path
    year: int
    templates: list[Template] = field(default_factory=list)
    last_template_id: str = ""  # template selected last time, restored on open

    def __post_init__(self) -> None:
        self.folder = Path(self.folder)

    def template_by_id(self, template_id: str) -> Template | None:
        for template in self.templates:
            if template.id == template_id:
                return template
        return None

    def to_dict(self) -> dict:
        # The folder is not stored: a project is wherever its project.json lives,
        # so the whole folder can be moved or restored from a backup.
        return {
            "name": self.name,
            "year": self.year,
            "last_template_id": self.last_template_id,
            "templates": [t.to_dict() for t in self.templates],
        }

    @classmethod
    def from_dict(cls, data: dict, folder: Path) -> "Project":
        return cls(
            name=data["name"],
            folder=Path(folder),
            year=int(data["year"]),
            templates=[Template.from_dict(t) for t in data.get("templates", [])],
            last_template_id=data.get("last_template_id", ""),
        )
