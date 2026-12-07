"""Create, load, save and rename projects (a folder that holds project.json)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .models import PROJECT_FILE, Project
from .storage import atomic_write_bytes


def is_project_folder(folder: Path) -> bool:
    return (Path(folder) / PROJECT_FILE).is_file()


def _check_name(name: str) -> None:
    # The name becomes a folder name: it must be exactly one path component.
    if not name.strip() or name in (".", "..") or Path(name).name != name:
        raise ValueError(f"Not a usable project name: {name!r}")


def create_project(base_folder: Path, name: str, year: int) -> Project:
    _check_name(name)
    folder = Path(base_folder) / name
    if is_project_folder(folder):
        raise FileExistsError(f"There is already a project in {folder}")
    folder.mkdir(parents=True, exist_ok=True)
    project = Project(name=name, folder=folder, year=year)
    save_project(project)
    return project


def load_project(folder: Path) -> Project:
    path = Path(folder) / PROJECT_FILE
    text = path.read_text(encoding="utf-8")  # FileNotFoundError when there is no project
    try:
        return Project.from_dict(json.loads(text), Path(folder))
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise ValueError(f"Cannot read {path}: {exc!r}") from exc


def save_project(project: Project) -> None:
    text = json.dumps(project.to_dict(), indent=2, ensure_ascii=False)
    atomic_write_bytes(project.folder / PROJECT_FILE, text.encode("utf-8"))


def rename_project(project: Project, new_name: str) -> Project:
    _check_name(new_name)
    target = project.folder.with_name(new_name)
    # samefile: the folder already has that name (or differs only by letter case).
    if target.exists() and not os.path.samefile(project.folder, target):
        raise FileExistsError(f"{target} already exists")
    os.rename(project.folder, target)
    project.folder = target
    project.name = new_name
    save_project(project)
    return project
