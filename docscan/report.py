"""Completeness report: which dates/months have no file and were not skipped."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import storage
from .models import Mode, Project, Template
from .sequencer import iter_periods


@dataclass
class MissingRow:
    template_name: str
    mode: Mode
    period: date
    key: str


def default_report_end(project: Project, today: date | None = None) -> date:
    return min(today or date.today(), date(project.year, 12, 31))


def missing_periods(project: Project, template: Template, end: date) -> list[date]:
    done = set(storage.existing_periods(project, template))
    done |= storage.skipped_periods(project, template)
    return [p for p in iter_periods(template, template.start, end) if p not in done]


def build_report(project: Project, end: date | None = None) -> list[MissingRow]:
    end = end or default_report_end(project)
    return [
        MissingRow(template.name, template.mode, period, storage.period_key(template, period))
        for template in project.templates
        for period in missing_periods(project, template, end)
    ]


def export_csv(rows: list[MissingRow], path: Path) -> None:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["template", "mode", "period"])
    for row in rows:
        writer.writerow([row.template_name, row.mode.value, row.key])
    storage.atomic_write_bytes(Path(path), buffer.getvalue().encode("utf-8"))
