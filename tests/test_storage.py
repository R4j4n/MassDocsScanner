from __future__ import annotations

import csv
import io
import os
import stat
from datetime import date

import pikepdf
import pytest
from PIL import Image

from docscan import storage
from docscan.models import Mode, Project, Template

JAN5 = date(2025, 1, 5)


def jpeg(color: str = "white", size: tuple[int, int] = (60, 80)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return buffer.getvalue()


def pdf_pages(path) -> int:
    with pikepdf.open(path) as pdf:
        return len(pdf.pages)


def pdf_page_sizes(path) -> list[tuple[int, int]]:
    """(width, height) in pixels of the image on each PDF page, in page order."""
    with pikepdf.open(path) as pdf:
        return [
            (int(image.Width), int(image.Height))
            for page in pdf.pages
            for _, image in page.Resources.XObject.items()
        ]


def all_files(folder) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())


@pytest.fixture
def project(tmp_path) -> Project:
    folder = tmp_path / "AeroSports 2025"
    folder.mkdir()
    return Project(name="AeroSports 2025", folder=folder, year=2025)


@pytest.fixture
def daily() -> Template:
    return Template(name="Cash Report", mode=Mode.DAILY, start=date(2025, 1, 1))


@pytest.fixture
def monthly() -> Template:
    return Template(name="Monthly Summary", mode=Mode.MONTHLY, start=date(2025, 1, 1), max_pages=3)


# ---- names and paths ----

def test_slugify():
    assert storage.slugify("Cash Report") == "Cash-Report"
    assert storage.slugify("  P&L / Sales: 2025?  ") == "PL-Sales-2025"
    assert storage.slugify("Z-Report_v2") == "Z-Report_v2"
    assert storage.slugify("///") == "document"


def test_period_key_and_parse_key(daily, monthly):
    assert storage.period_key(daily, JAN5) == "2025-01-05"
    assert storage.period_key(monthly, date(2025, 1, 1)) == "2025-01"
    assert storage.parse_key(daily, "2025-01-05") == JAN5
    assert storage.parse_key(monthly, "2025-01") == date(2025, 1, 1)
    # A key of the other mode, or an impossible date, is not a period.
    assert storage.parse_key(daily, "2025-01") is None
    assert storage.parse_key(monthly, "2025-01-05") is None
    assert storage.parse_key(daily, "2025-02-30") is None
    assert storage.parse_key(monthly, "2025-13") is None
    assert storage.parse_key(daily, "notes") is None


def test_paths_follow_the_layout(project, daily, monthly):
    folder = project.folder / "2025" / "01 - January" / "Cash Report"
    assert storage.template_dir(project, daily, JAN5) == folder
    assert storage.pdf_path(project, daily, JAN5) == folder / "2025-01-05_Cash-Report.pdf"
    assert storage.pages_dir(project, daily, JAN5) == folder / "_pages"
    assert storage.pdf_path(project, monthly, date(2025, 1, 1)) == (
        project.folder / "2025" / "01 - January" / "Monthly Summary" / "2025-01_Monthly-Summary.pdf"
    )


def test_year_folder_comes_from_the_period(project, daily):
    path = storage.pdf_path(project, daily, date(2026, 12, 31))
    assert path.relative_to(project.folder).parts[:2] == ("2026", "12 - December")


def test_template_name_with_path_characters_stays_inside_the_month(project):
    template = Template(name="In/Out: Log", start=JAN5)
    folder = storage.template_dir(project, template, JAN5)
    assert folder.parent == project.folder / "2025" / "01 - January"
    assert folder.name == "InOut Log"


# ---- pages and PDFs ----

def test_missing_folders_are_tolerated(project, daily):
    assert storage.list_pages(project, daily, JAN5) == []
    assert storage.page_count(project, daily, JAN5) == 0
    assert storage.rebuild_pdf(project, daily, JAN5) is None
    assert storage.existing_periods(project, daily) == []
    assert storage.last_saved_period(project, daily) is None
    assert storage.total_files(project, daily) == 0
    storage.delete_period(project, daily, JAN5)
    storage.remove_page(project, daily, JAN5, storage.pages_dir(project, daily, JAN5) / "x.jpg")
    assert all_files(project.folder) == []


def test_add_page_writes_page_and_pdf(project, daily):
    page = storage.add_page(project, daily, JAN5, jpeg())
    assert page == storage.pages_dir(project, daily, JAN5) / "2025-01-05_Cash-Report_p001.jpg"
    assert page.read_bytes() == jpeg()
    assert pdf_pages(storage.pdf_path(project, daily, JAN5)) == 1
    assert storage.list_pages(project, daily, JAN5) == [page]
    assert all_files(project.folder) == [
        "2025/01 - January/Cash Report/2025-01-05_Cash-Report.pdf",
        "2025/01 - January/Cash Report/_pages/2025-01-05_Cash-Report_p001.jpg",
    ]


@pytest.mark.skipif(not hasattr(os, "chflags"), reason="hidden flag is a macOS feature")
def test_pages_folder_is_hidden(project, daily):
    storage.add_page(project, daily, JAN5, jpeg())
    flags = os.stat(storage.pages_dir(project, daily, JAN5)).st_flags
    assert flags & stat.UF_HIDDEN


def test_pdf_pages_follow_page_order(project, monthly):
    period = date(2025, 1, 1)
    sizes = [(60, 80), (70, 80), (80, 80)]
    for size in sizes:
        storage.add_page(project, monthly, period, jpeg(size=size))
    assert storage.page_count(project, monthly, period) == 3
    assert pdf_page_sizes(storage.pdf_path(project, monthly, period)) == sizes


def test_page_numbers_never_shift(project, monthly):
    period = date(2025, 1, 1)
    first, second, third = (
        storage.add_page(project, monthly, period, jpeg(size=(60 + 10 * i, 80))) for i in range(3)
    )
    storage.remove_page(project, monthly, period, second)
    assert storage.list_pages(project, monthly, period) == [first, third]
    assert pdf_page_sizes(storage.pdf_path(project, monthly, period)) == [(60, 80), (80, 80)]
    # Next number is highest + 1, not count + 1.
    fourth = storage.add_page(project, monthly, period, jpeg())
    assert fourth.name == "2025-01_Monthly-Summary_p004.jpg"
    assert pdf_pages(storage.pdf_path(project, monthly, period)) == 3


def test_periods_in_one_folder_do_not_mix(project, daily):
    jan6 = date(2025, 1, 6)
    storage.add_page(project, daily, JAN5, jpeg())
    page = storage.add_page(project, daily, jan6, jpeg())
    assert page.name == "2025-01-06_Cash-Report_p001.jpg"
    assert storage.page_count(project, daily, JAN5) == 1
    storage.delete_period(project, daily, JAN5)
    assert storage.page_count(project, daily, jan6) == 1
    assert storage.existing_periods(project, daily) == [jan6]


def test_jpeg_copy_is_optional(project, daily):
    page = storage.add_page(project, daily, JAN5, jpeg(), save_jpeg_copy=True)
    copy = storage.template_dir(project, daily, JAN5) / page.name
    assert copy.read_bytes() == jpeg()
    storage.remove_page(project, daily, JAN5, page)
    assert not copy.exists()


def test_removing_the_last_page_removes_the_pdf_and_empty_folders(project, daily):
    page = storage.add_page(project, daily, JAN5, jpeg())
    storage.remove_page(project, daily, JAN5, page)
    assert not storage.pdf_path(project, daily, JAN5).exists()
    assert list(project.folder.iterdir()) == []


def test_delete_period_removes_pages_copies_and_pdf(project, monthly):
    period = date(2025, 3, 1)
    for _ in range(2):
        storage.add_page(project, monthly, period, jpeg(), save_jpeg_copy=True)
    storage.delete_period(project, monthly, period)
    assert all_files(project.folder) == []
    assert storage.existing_periods(project, monthly) == []


def test_no_temp_files_are_left(project, daily):
    page = storage.add_page(project, daily, JAN5, jpeg(), save_jpeg_copy=True)
    storage.add_page(project, daily, date(2025, 1, 6), jpeg())
    storage.remove_page(project, daily, JAN5, page)
    assert not [name for name in all_files(project.folder) if name.endswith(".tmp")]


def test_failed_pdf_build_keeps_the_old_pdf_and_drops_the_page(project, monthly, monkeypatch):
    period = date(2025, 1, 1)
    storage.add_page(project, monthly, period, jpeg())
    before = storage.pdf_path(project, monthly, period).read_bytes()
    files = all_files(project.folder)

    def fail(*args, **kwargs):
        raise RuntimeError("no PDF today")

    monkeypatch.setattr(storage.img2pdf, "convert", fail)
    with pytest.raises(RuntimeError):
        storage.add_page(project, monthly, period, jpeg(), save_jpeg_copy=True)
    assert storage.pdf_path(project, monthly, period).read_bytes() == before
    assert all_files(project.folder) == files


def test_atomic_write_bytes_replaces_and_cleans_up(tmp_path, monkeypatch):
    target = tmp_path / "sub" / "file.bin"
    storage.atomic_write_bytes(target, b"one")
    storage.atomic_write_bytes(target, b"two")
    assert target.read_bytes() == b"two"

    def fail(src, dst):
        raise OSError("disk says no")

    monkeypatch.setattr(storage.os, "replace", fail)
    with pytest.raises(OSError):
        storage.atomic_write_bytes(target, b"three")
    assert target.read_bytes() == b"two"
    assert [p.name for p in target.parent.iterdir()] == ["file.bin"]


# ---- what exists for a template ----

def test_existing_periods_scans_the_tree(project, daily, monthly):
    for period in (date(2025, 2, 1), JAN5, date(2026, 1, 2)):
        storage.add_page(project, daily, period, jpeg())
    storage.add_page(project, monthly, date(2025, 1, 1), jpeg())
    assert storage.existing_periods(project, daily) == [JAN5, date(2025, 2, 1), date(2026, 1, 2)]
    assert storage.last_saved_period(project, daily) == date(2026, 1, 2)
    assert storage.total_files(project, daily) == 3
    assert storage.existing_periods(project, monthly) == [date(2025, 1, 1)]


def test_existing_periods_ignores_unrelated_files(project, daily):
    storage.add_page(project, daily, JAN5, jpeg(), save_jpeg_copy=True)
    folder = storage.template_dir(project, daily, JAN5)
    for name in (
        "notes.pdf",
        "2025-01-06_Other-Thing.pdf",
        "2025-01_Cash-Report.pdf",            # monthly key in a daily template
        "2025-02-31_Cash-Report.pdf",         # not a date
        ".2025-01-07_Cash-Report.pdf.ab12cd34.tmp",
        "2025-01-08_Cash-Report.pdf.tmp",
    ):
        (folder / name).write_bytes(b"x")
    # A PDF-looking name inside _pages is not a saved period either.
    (folder / "_pages" / "2025-01-09_Cash-Report.pdf").write_bytes(b"x")
    (project.folder / "stray.txt").write_text("x")
    assert storage.existing_periods(project, daily) == [JAN5]


# ---- rename ----

def test_rename_template_with_nothing_on_disk(project, daily):
    daily.name = "Till Report"
    storage.rename_template(project, daily, "Cash Report")
    assert all_files(project.folder) == []


def test_rename_template_renames_folders_and_files(project, daily, monthly):
    feb1 = date(2025, 2, 1)
    storage.add_page(project, daily, JAN5, jpeg(), save_jpeg_copy=True)
    storage.add_page(project, daily, feb1, jpeg())
    storage.add_page(project, monthly, date(2025, 1, 1), jpeg())
    (storage.template_dir(project, daily, JAN5) / "notes.txt").write_text("keep me")

    daily.name = "Till Report"
    storage.rename_template(project, daily, "Cash Report")

    assert all_files(project.folder) == [
        "2025/01 - January/Monthly Summary/2025-01_Monthly-Summary.pdf",
        "2025/01 - January/Monthly Summary/_pages/2025-01_Monthly-Summary_p001.jpg",
        "2025/01 - January/Till Report/2025-01-05_Till-Report.pdf",
        "2025/01 - January/Till Report/2025-01-05_Till-Report_p001.jpg",
        "2025/01 - January/Till Report/_pages/2025-01-05_Till-Report_p001.jpg",
        "2025/01 - January/Till Report/notes.txt",
        "2025/02 - February/Till Report/2025-02-01_Till-Report.pdf",
        "2025/02 - February/Till Report/_pages/2025-02-01_Till-Report_p001.jpg",
    ]
    assert storage.existing_periods(project, daily) == [JAN5, feb1]
    assert storage.page_count(project, daily, JAN5) == 1
    # Pages keep working under the new name.
    page = storage.add_page(project, daily, JAN5, jpeg())
    assert page.name == "2025-01-05_Till-Report_p002.jpg"
    assert pdf_pages(storage.pdf_path(project, daily, JAN5)) == 2


def test_rename_template_same_folder_new_slug(project):
    template = Template(name="Cash Report", start=JAN5)
    storage.add_page(project, template, JAN5, jpeg())
    template.name = "Cash Report!"   # same slug, new folder
    storage.rename_template(project, template, "Cash Report")
    assert all_files(project.folder) == [
        "2025/01 - January/Cash Report!/2025-01-05_Cash-Report.pdf",
        "2025/01 - January/Cash Report!/_pages/2025-01-05_Cash-Report_p001.jpg",
    ]


def test_rename_template_merges_into_an_existing_folder(project, daily):
    storage.add_page(project, daily, JAN5, jpeg())
    leftover = project.folder / "2025" / "01 - January" / "Till Report" / "old.pdf"
    leftover.parent.mkdir()
    leftover.write_bytes(b"old")

    daily.name = "Till Report"
    storage.rename_template(project, daily, "Cash Report")

    assert all_files(project.folder) == [
        "2025/01 - January/Till Report/2025-01-05_Till-Report.pdf",
        "2025/01 - January/Till Report/_pages/2025-01-05_Till-Report_p001.jpg",
        "2025/01 - January/Till Report/old.pdf",
    ]
    assert not (project.folder / "2025" / "01 - January" / "Cash Report").exists()


# ---- skipped ----

def test_skipped_round_trip(project, daily, monthly):
    assert storage.skipped_periods(project, daily) == set()
    storage.remove_skipped(project, daily, JAN5)   # nothing there yet: no error, no file
    assert not (project.folder / storage.SKIPPED_FILE).exists()

    storage.add_skipped(project, daily, JAN5)
    storage.add_skipped(project, daily, JAN5)      # idempotent
    storage.add_skipped(project, monthly, date(2025, 2, 1))

    with open(project.folder / storage.SKIPPED_FILE, newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    assert rows[0] == ["template_id", "template", "period", "logged_at"]
    assert [row[:3] for row in rows[1:]] == [
        [daily.id, "Cash Report", "2025-01-05"],
        [monthly.id, "Monthly Summary", "2025-02"],
    ]
    assert all(row[3] for row in rows[1:])

    assert storage.skipped_periods(project, daily) == {JAN5}
    assert storage.skipped_periods(project, monthly) == {date(2025, 2, 1)}

    storage.remove_skipped(project, daily, JAN5)
    assert storage.skipped_periods(project, daily) == set()
    assert storage.skipped_periods(project, monthly) == {date(2025, 2, 1)}


def test_skipped_rows_match_by_template_id(project, daily):
    storage.add_skipped(project, daily, JAN5)
    daily.name = "Till Report"
    assert storage.skipped_periods(project, daily) == {JAN5}
    same_name = Template(name="Till Report", start=JAN5)
    assert storage.skipped_periods(project, same_name) == set()


def test_skipped_file_with_junk_rows(project, daily):
    (project.folder / storage.SKIPPED_FILE).write_text(
        "template_id,template,period,logged_at\n"
        f"{daily.id},Cash Report,not-a-date,x\n"
        "short row\n"
        f"{daily.id},Cash Report,2025-01-05,x\n",
        encoding="utf-8",
    )
    assert storage.skipped_periods(project, daily) == {JAN5}
