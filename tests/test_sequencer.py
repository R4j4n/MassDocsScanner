from __future__ import annotations

import io
from datetime import date

import pytest
from PIL import Image

from docscan import sequencer, storage
from docscan.models import Mode, Project, Template


def jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 50), "white").save(buffer, "JPEG")
    return buffer.getvalue()


@pytest.fixture
def project(tmp_path) -> Project:
    return Project(name="P", folder=tmp_path, year=2025)


@pytest.fixture
def daily() -> Template:
    return Template(name="Cash Report", mode=Mode.DAILY, start=date(2025, 1, 3))


@pytest.fixture
def multi() -> Template:
    return Template(name="Receipts", mode=Mode.DAILY_MULTI, start=date(2025, 1, 3))


@pytest.fixture
def monthly() -> Template:
    return Template(name="Monthly Summary", mode=Mode.MONTHLY, start=date(2025, 1, 1), max_pages=2)


def test_normalize_period(daily, multi, monthly):
    d = date(2025, 3, 17)
    assert sequencer.normalize_period(daily, d) == d
    assert sequencer.normalize_period(multi, d) == d
    assert sequencer.normalize_period(monthly, d) == date(2025, 3, 1)


def test_daily_steps(daily, multi):
    assert sequencer.next_period(daily, date(2025, 1, 31)) == date(2025, 2, 1)
    assert sequencer.next_period(multi, date(2024, 2, 28)) == date(2024, 2, 29)
    assert sequencer.next_period(daily, date(2025, 12, 31)) == date(2026, 1, 1)
    assert sequencer.prev_period(daily, date(2025, 3, 1)) == date(2025, 2, 28)
    assert sequencer.prev_period(multi, date(2025, 1, 1)) == date(2024, 12, 31)


def test_monthly_steps(monthly):
    assert sequencer.next_period(monthly, date(2025, 1, 1)) == date(2025, 2, 1)
    assert sequencer.next_period(monthly, date(2025, 12, 1)) == date(2026, 1, 1)
    assert sequencer.prev_period(monthly, date(2025, 1, 1)) == date(2024, 12, 1)
    # A date inside the month counts as that month.
    assert sequencer.next_period(monthly, date(2025, 1, 31)) == date(2025, 2, 1)
    assert sequencer.prev_period(monthly, date(2025, 3, 31)) == date(2025, 2, 1)


def test_iter_periods_is_inclusive(daily, monthly):
    days = list(sequencer.iter_periods(daily, date(2025, 1, 30), date(2025, 2, 2)))
    assert days == [date(2025, 1, 30), date(2025, 1, 31), date(2025, 2, 1), date(2025, 2, 2)]
    assert list(sequencer.iter_periods(daily, date(2025, 1, 5), date(2025, 1, 5))) == [date(2025, 1, 5)]
    assert list(sequencer.iter_periods(daily, date(2025, 1, 5), date(2025, 1, 4))) == []

    months = list(sequencer.iter_periods(monthly, date(2025, 11, 20), date(2026, 1, 2)))
    assert months == [date(2025, 11, 1), date(2025, 12, 1), date(2026, 1, 1)]
    assert list(sequencer.iter_periods(monthly, date(2025, 3, 1), date(2025, 2, 28))) == []


def test_period_label(daily, multi, monthly):
    assert sequencer.period_label(daily, date(2025, 1, 5)) == "Sun 05 Jan 2025"
    assert sequencer.period_label(multi, date(2025, 9, 30)) == "Tue 30 Sep 2025"
    assert sequencer.period_label(monthly, date(2025, 1, 1)) == "January 2025"
    assert sequencer.period_label(monthly, date(2025, 12, 25)) == "December 2025"


def test_resume_starts_at_template_start(project, daily, monthly):
    assert sequencer.resume_period(project, daily) == date(2025, 1, 3)
    assert sequencer.resume_period(project, monthly) == date(2025, 1, 1)


def test_resume_after_last_saved_file(project, daily, monthly):
    storage.add_page(project, daily, date(2025, 1, 3), jpeg())
    storage.add_page(project, daily, date(2025, 1, 31), jpeg())
    assert sequencer.resume_period(project, daily) == date(2025, 2, 1)

    storage.add_page(project, monthly, date(2025, 12, 1), jpeg())
    assert sequencer.resume_period(project, monthly) == date(2026, 1, 1)


def test_resume_after_the_later_of_saved_and_skipped(project, daily):
    storage.add_page(project, daily, date(2025, 1, 6), jpeg())
    storage.add_skipped(project, daily, date(2025, 1, 4))
    assert sequencer.resume_period(project, daily) == date(2025, 1, 7)

    storage.add_skipped(project, daily, date(2025, 1, 7))
    storage.add_skipped(project, daily, date(2025, 1, 8))
    assert sequencer.resume_period(project, daily) == date(2025, 1, 9)


def test_resume_with_only_skipped_periods(project, monthly):
    storage.add_skipped(project, monthly, date(2025, 1, 1))
    assert sequencer.resume_period(project, monthly) == date(2025, 2, 1)


def test_resume_is_never_before_start(project, daily):
    # Files from before the start date (the start was moved later).
    storage.add_page(project, daily, date(2024, 12, 20), jpeg())
    storage.add_skipped(project, daily, date(2024, 12, 21))
    assert sequencer.resume_period(project, daily) == date(2025, 1, 3)


def test_resume_is_per_template(project, daily, multi):
    storage.add_page(project, daily, date(2025, 1, 10), jpeg())
    storage.add_skipped(project, daily, date(2025, 1, 11))
    assert sequencer.resume_period(project, multi) == date(2025, 1, 3)
