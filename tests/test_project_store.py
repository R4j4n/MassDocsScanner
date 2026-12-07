from __future__ import annotations

import json
from datetime import date

import pytest

from docscan import project_store
from docscan.models import PROJECT_FILE, ColorMode, Mode, Template


def test_create_project_makes_the_folder(tmp_path):
    project = project_store.create_project(tmp_path / "base", "AeroSports 2025", 2025)
    assert project.folder == tmp_path / "base" / "AeroSports 2025"
    assert (project.name, project.year, project.templates) == ("AeroSports 2025", 2025, [])
    assert project_store.is_project_folder(project.folder)
    assert not project_store.is_project_folder(tmp_path / "base")
    assert not project_store.is_project_folder(tmp_path / "nowhere")


def test_create_project_refuses_an_existing_project(tmp_path):
    project_store.create_project(tmp_path, "A", 2025)
    with pytest.raises(FileExistsError):
        project_store.create_project(tmp_path, "A", 2026)


def test_create_project_in_an_existing_plain_folder(tmp_path):
    (tmp_path / "A").mkdir()
    (tmp_path / "A" / "notes.txt").write_text("x")
    project = project_store.create_project(tmp_path, "A", 2025)
    assert project_store.is_project_folder(project.folder)
    assert (project.folder / "notes.txt").exists()


@pytest.mark.parametrize("name", ["", "   ", "a/b", "..", "."])
def test_unusable_names_are_rejected(tmp_path, name):
    with pytest.raises(ValueError):
        project_store.create_project(tmp_path, name, 2025)
    assert list(tmp_path.iterdir()) == []


def test_save_and_load_round_trip(tmp_path):
    project = project_store.create_project(tmp_path, "A", 2025)
    cash = Template(name="Cash Report", mode=Mode.DAILY, start=date(2025, 1, 1),
                    color_mode=ColorMode.BW, rotation=90)
    summary = Template(name="Résumé mensuel", mode=Mode.MONTHLY, start=date(2025, 3, 9), max_pages=4)
    project.templates = [cash, summary]
    project.last_template_id = summary.id
    project_store.save_project(project)

    loaded = project_store.load_project(project.folder)
    assert loaded == project
    assert loaded.templates[1].start == date(2025, 3, 1)
    # Only project.json: no temp file left behind.
    assert [p.name for p in project.folder.iterdir()] == [PROJECT_FILE]
    assert "folder" not in json.loads((project.folder / PROJECT_FILE).read_text(encoding="utf-8"))


def test_load_project_follows_a_moved_folder(tmp_path):
    project = project_store.create_project(tmp_path, "A", 2025)
    moved = tmp_path / "elsewhere"
    project.folder.rename(moved)
    assert project_store.load_project(moved).folder == moved


def test_load_project_errors(tmp_path):
    with pytest.raises(FileNotFoundError):
        project_store.load_project(tmp_path / "nowhere")
    with pytest.raises(FileNotFoundError):
        project_store.load_project(tmp_path)

    for text in ("{ not json", "[1, 2]", '{"name": "A"}', '{"name": "A", "year": "soon"}',
                 '{"name": "A", "year": 2025, "templates": [{"name": "T", "start": "someday"}]}'):
        (tmp_path / PROJECT_FILE).write_text(text, encoding="utf-8")
        with pytest.raises(ValueError):
            project_store.load_project(tmp_path)


def test_rename_project_moves_the_folder(tmp_path):
    project = project_store.create_project(tmp_path, "Old", 2025)
    (project.folder / "2025").mkdir()
    old_folder = project.folder

    result = project_store.rename_project(project, "New")

    assert result is project
    assert (project.name, project.folder) == ("New", tmp_path / "New")
    assert not old_folder.exists()
    assert (project.folder / "2025").is_dir()
    assert project_store.load_project(project.folder).name == "New"


def test_rename_project_refuses_an_existing_target(tmp_path):
    project = project_store.create_project(tmp_path, "Old", 2025)
    (tmp_path / "Taken").mkdir()
    with pytest.raises(FileExistsError):
        project_store.rename_project(project, "Taken")
    assert (project.name, project.folder) == ("Old", tmp_path / "Old")
    assert project_store.load_project(tmp_path / "Old").name == "Old"


def test_rename_project_to_its_own_folder_name(tmp_path):
    # The folder was renamed in Finder; the project only has to catch up.
    project = project_store.create_project(tmp_path, "Old", 2025)
    project.folder = project.folder.rename(tmp_path / "New")
    project_store.rename_project(project, "New")
    assert project_store.load_project(tmp_path / "New").name == "New"
