"""Stepping through periods: dates for daily templates, months for monthly ones."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Iterator

from . import storage
from .models import Mode, Project, Template

_DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def normalize_period(template: Template, d: date) -> date:
    return d.replace(day=1) if template.mode is Mode.MONTHLY else d


def next_period(template: Template, period: date) -> date:
    period = normalize_period(template, period)
    if template.mode is not Mode.MONTHLY:
        return period + timedelta(days=1)
    if period.month == 12:
        return date(period.year + 1, 1, 1)
    return date(period.year, period.month + 1, 1)


def prev_period(template: Template, period: date) -> date:
    period = normalize_period(template, period)
    if template.mode is not Mode.MONTHLY:
        return period - timedelta(days=1)
    if period.month == 1:
        return date(period.year - 1, 12, 1)
    return date(period.year, period.month - 1, 1)


def iter_periods(template: Template, start: date, end: date) -> Iterator[date]:
    period = normalize_period(template, start)
    last = normalize_period(template, end)
    while period <= last:
        yield period
        period = next_period(template, period)


def period_label(template: Template, period: date) -> str:
    # Built by hand: strftime names would follow the system locale.
    period = normalize_period(template, period)
    month = storage.MONTH_NAMES[period.month - 1]
    if template.mode is Mode.MONTHLY:
        return f"{month} {period.year}"
    return f"{_DAY_NAMES[period.weekday()]} {period.day:02d} {month[:3]} {period.year}"


def resume_period(project: Project, template: Template) -> date:
    start = normalize_period(template, template.start)
    done = [
        period
        for period in (
            storage.last_saved_period(project, template),
            max(storage.skipped_periods(project, template), default=None),
        )
        if period is not None
    ]
    if not done:
        return start
    return max(next_period(template, max(done)), start)
