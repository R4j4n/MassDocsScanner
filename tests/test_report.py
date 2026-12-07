from __future__ import annotations

import csv
import io
from datetime import date

import pytest
from PIL import Image

from docscan import report, storage
from docscan.models import Mode, Project, Template
from docscan.report import MissingRow


def jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 50), "white").save(buffer, "JPEG")
    return buffer.getvalue()


@pytest.fixture
def daily() -> Template:
    return Template(name="Cash Report", mode=Mode.DAILY, start=date(2025, 1, 1))


@pytest.fixture
def monthly() -> Template:
    return Template(name="Monthly Summary", mode=Mode.MONTHLY, start=date(2025, 1, 1), max_pages=2)


@pytest.fixture
def project(tmp_path, daily, monthly) -> Project:
    return Project(name="P", folder=tmp_path, year=2025, templates=[daily, monthly])


def test_default_report_end(project):
    assert report.default_report_end(project, date(2025, 6, 15)) == date(2025, 6, 15)
    assert report.default_report_end(project, date(2026, 2, 1)) == date(2025, 12, 31)
    assert report.default_report_end(project, date(2024, 5, 5)) == date(2024, 5, 5)
    assert report.default_report_end(project) == min(date.today(), date(2025, 12, 31))


def test_missing_periods_daily(project, daily):
    storage.add_page(project, daily, date(2025, 1, 2), jpeg())
    storage.add_skipped(project, daily, date(2025, 1, 4))
    assert report.missing_periods(project, daily, date(2025, 1, 5)) == [
        date(2025, 1, 1), date(2025, 1, 3), date(2025, 1, 5),
    ]
    assert report.missing_periods(project, daily, date(2024, 12, 31)) == []


def test_missing_periods_monthly(project, monthly):
    storage.add_page(project, monthly, date(2025, 2, 1), jpeg())
    storage.add_skipped(project, monthly, date(2025, 3, 1))
    # The end month counts even when the end date is inside it.
    assert report.missing_periods(project, monthly, date(2025, 4, 10)) == [
        date(2025, 1, 1), date(2025, 4, 1),
    ]


def test_nothing_missing_when_all_done(project, daily):
    for day in (1, 2, 3):
        storage.add_page(project, daily, date(2025, 1, day), jpeg())
    assert report.missing_periods(project, daily, date(2025, 1, 3)) == []


def test_build_report_lists_templates_in_order(project, daily, monthly):
    storage.add_page(project, daily, date(2025, 1, 1), jpeg())
    rows = report.build_report(project, date(2025, 1, 3))
    assert rows == [
        MissingRow("Cash Report", Mode.DAILY, date(2025, 1, 2), "2025-01-02"),
        MissingRow("Cash Report", Mode.DAILY, date(2025, 1, 3), "2025-01-03"),
        MissingRow("Monthly Summary", Mode.MONTHLY, date(2025, 1, 1), "2025-01"),
    ]


def test_build_report_default_end(project, daily, monthly, monkeypatch):
    monkeypatch.setattr(report, "default_report_end", lambda project: date(2025, 1, 2))
    assert [row.key for row in report.build_report(project)] == ["2025-01-01", "2025-01-02", "2025-01"]


def test_build_report_without_templates(tmp_path):
    assert report.build_report(Project(name="P", folder=tmp_path, year=2025)) == []


def test_export_csv(tmp_path):
    rows = [
        MissingRow("Cash, Report", Mode.DAILY, date(2025, 1, 2), "2025-01-02"),
        MissingRow("Monthly Summary", Mode.MONTHLY, date(2025, 1, 1), "2025-01"),
    ]
    path = tmp_path / "out" / "missing.csv"
    report.export_csv(rows, path)
    report.export_csv(rows, path)   # overwriting is fine
    with open(path, newline="", encoding="utf-8") as handle:
        assert list(csv.reader(handle)) == [
            ["template", "mode", "period"],
            ["Cash, Report", "DAILY", "2025-01-02"],
            ["Monthly Summary", "MONTHLY", "2025-01"],
        ]
    assert [p.name for p in path.parent.iterdir()] == ["missing.csv"]


def test_export_csv_with_no_rows(tmp_path):
    report.export_csv([], tmp_path / "empty.csv")
    assert (tmp_path / "empty.csv").read_text(encoding="utf-8") == "template,mode,period\n"
