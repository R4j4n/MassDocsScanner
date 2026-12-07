"""Files on disk for scanned pages: paths, page JPEGs, PDFs and the skipped list."""

from __future__ import annotations

import csv
import io
import os
import re
import stat
import uuid
from datetime import date, datetime
from pathlib import Path

import img2pdf

from .models import Mode, Project, Template

SKIPPED_FILE = "_skipped.csv"       # columns: template_id, template, period, logged_at
PAGES_DIR = "_pages"
PDF_LONG_SIDE_PT = 11 * 72   # PDF points

# Fixed English names: folder names must not change with the system locale.
MONTH_NAMES = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)

_SKIPPED_FIELDS = ("template_id", "template", "period", "logged_at")


# ---- names and paths ----

def slugify(name: str) -> str:
    """"Cash Report" -> "Cash-Report": file-unsafe characters removed, spaces as hyphens."""
    cleaned = re.sub(r"[^\w\s-]", "", name).strip()
    return re.sub(r"\s+", "-", cleaned) or "document"


def _folder_name(name: str) -> str:
    # The folder keeps the readable template name; only characters that break paths go.
    return re.sub(r"[/\\:\x00]", "", name).strip().lstrip(".") or slugify(name)


def period_key(template: Template, period: date) -> str:
    if template.mode is Mode.MONTHLY:
        return f"{period.year:04d}-{period.month:02d}"
    return period.isoformat()


def parse_key(template: Template, key: str) -> date | None:
    monthly = template.mode is Mode.MONTHLY
    if not re.fullmatch(r"\d{4}-\d{2}" if monthly else r"\d{4}-\d{2}-\d{2}", key):
        return None
    try:
        return date.fromisoformat(f"{key}-01" if monthly else key)
    except ValueError:
        return None


def template_dir(project: Project, template: Template, period: date) -> Path:
    month = f"{period.month:02d} - {MONTH_NAMES[period.month - 1]}"
    return project.folder / f"{period.year:04d}" / month / _folder_name(template.name)


def _stem(template: Template, period: date) -> str:
    return f"{period_key(template, period)}_{slugify(template.name)}"


def pdf_path(project: Project, template: Template, period: date) -> Path:
    return template_dir(project, template, period) / f"{_stem(template, period)}.pdf"


def pages_dir(project: Project, template: Template, period: date) -> Path:
    return template_dir(project, template, period) / PAGES_DIR


# ---- low-level file helpers ----

def atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Temp file in the same folder so os.replace never crosses volumes.
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _entries(folder: Path) -> list[Path]:
    try:
        return list(folder.iterdir())
    except OSError:  # missing, or not a folder
        return []


def _hide(folder: Path) -> None:
    try:
        os.chflags(folder, os.stat(folder).st_flags | stat.UF_HIDDEN)
    except (AttributeError, OSError):  # not macOS, or the volume has no flags
        pass


def _move(src: Path, dst: Path) -> None:
    """Rename src to dst. If dst already exists: merge folders, never overwrite files."""
    if not dst.exists() or os.path.samefile(src, dst):
        os.rename(src, dst)
    elif src.is_dir() and dst.is_dir():
        for child in _entries(src):
            _move(child, dst / child.name)
        _rmdir_if_empty(src)


def _rmdir_if_empty(folder: Path) -> bool:
    try:
        folder.rmdir()
        return True
    except OSError:
        return False


def _prune_empty(folder: Path) -> None:
    # After an undo, leave no empty template / month / year folders behind.
    _rmdir_if_empty(folder / PAGES_DIR)
    for path in (folder, folder.parent, folder.parent.parent):
        if not _rmdir_if_empty(path):
            return


# ---- pages and PDFs ----

def _numbered(folder: Path, template: Template, period: date) -> list[tuple[int, Path]]:
    """(page number, path) for this period's page JPEGs in `folder`, in page order."""
    pattern = re.compile(re.escape(_stem(template, period)) + r"_p(\d+)\.jpg")
    found = []
    for path in _entries(folder):
        match = pattern.fullmatch(path.name)
        if match:
            found.append((int(match.group(1)), path))
    return sorted(found)


def list_pages(project: Project, template: Template, period: date) -> list[Path]:
    return [path for _, path in _numbered(pages_dir(project, template, period), template, period)]


def page_count(project: Project, template: Template, period: date) -> int:
    return len(list_pages(project, template, period))


def add_page(project: Project, template: Template, period: date, jpeg: bytes,
             save_jpeg_copy: bool = False) -> Path:
    folder = pages_dir(project, template, period)
    numbered = _numbered(folder, template, period)
    # Highest + 1 (not count + 1): removing a middle page never renumbers the rest.
    number = numbered[-1][0] + 1 if numbered else 1
    name = f"{_stem(template, period)}_p{number:03d}.jpg"
    if not folder.is_dir():
        folder.mkdir(parents=True, exist_ok=True)
        _hide(folder)
    page, copy = folder / name, folder.parent / name
    try:
        atomic_write_bytes(page, jpeg)
        if save_jpeg_copy:
            atomic_write_bytes(copy, jpeg)
        rebuild_pdf(project, template, period)
    except BaseException:
        # Keep pages and PDF in step: a page that is not in the PDF must not stay.
        page.unlink(missing_ok=True)
        if save_jpeg_copy:
            copy.unlink(missing_ok=True)
        raise
    return page


def remove_page(project: Project, template: Template, period: date, page: Path) -> None:
    folder = pages_dir(project, template, period)
    (folder / page.name).unlink(missing_ok=True)
    (folder.parent / page.name).unlink(missing_ok=True)
    rebuild_pdf(project, template, period)


def delete_period(project: Project, template: Template, period: date) -> None:
    folder = pages_dir(project, template, period)
    for where in (folder, folder.parent):
        for _, path in _numbered(where, template, period):
            path.unlink(missing_ok=True)
    rebuild_pdf(project, template, period)


def rebuild_pdf(project: Project, template: Template, period: date) -> Path | None:
    pdf = pdf_path(project, template, period)
    pages = list_pages(project, template, period)
    if not pages:
        pdf.unlink(missing_ok=True)
        _prune_empty(pdf.parent)
        return None
    atomic_write_bytes(pdf, img2pdf.convert([str(page) for page in pages], layout_fun=_page_layout))
    return pdf


def _page_layout(width_px: int, height_px: int, _dpi: tuple) -> tuple[float, float, float, float]:
    # Camera pictures carry no real size: make the long side 11 inches so the
    # PDF opens and prints at a normal page size instead of poster size.
    scale = PDF_LONG_SIDE_PT / max(width_px, height_px)
    width, height = width_px * scale, height_px * scale
    return width, height, width, height


# ---- what exists for a template ----

def _template_dirs(project: Project, name: str) -> list[Path]:
    """Every <year>/<month>/<template folder> that exists for a template name."""
    folder_name = _folder_name(name)
    found = []
    for year_dir in _entries(project.folder):
        for month_dir in _entries(year_dir):
            if (month_dir / folder_name).is_dir():
                found.append(month_dir / folder_name)
    return found


def existing_periods(project: Project, template: Template) -> list[date]:
    suffix = f"_{slugify(template.name)}.pdf"
    found = set()
    for folder in _template_dirs(project, template.name):
        for path in _entries(folder):
            if path.name.endswith(suffix):
                period = parse_key(template, path.name[: -len(suffix)])
                if period is not None:
                    found.add(period)
    return sorted(found)


def last_saved_period(project: Project, template: Template) -> date | None:
    periods = existing_periods(project, template)
    return periods[-1] if periods else None


def total_files(project: Project, template: Template) -> int:
    return len(existing_periods(project, template))


def rename_template(project: Project, template: Template, old_name: str) -> None:
    old_slug, new_slug = slugify(old_name), slugify(template.name)
    new_folder = _folder_name(template.name)
    if (_folder_name(old_name), old_slug) == (new_folder, new_slug):
        return
    pattern = re.compile(
        r"(\d{4}-\d{2}(?:-\d{2})?)_" + re.escape(old_slug) + r"(\.pdf|_p\d+\.jpg)"
    )
    for folder in _template_dirs(project, old_name):
        for path in _entries(folder) + _entries(folder / PAGES_DIR):
            match = pattern.fullmatch(path.name)
            if match:
                _move(path, path.with_name(f"{match.group(1)}_{new_slug}{match.group(2)}"))
        _move(folder, folder.with_name(new_folder))


# ---- skipped periods ("no document for this date") ----

def _read_skipped(project: Project) -> list[dict[str, str]]:
    try:
        # utf-8-sig: still readable after someone saved the file from a spreadsheet app.
        with open(project.folder / SKIPPED_FILE, newline="", encoding="utf-8-sig") as handle:
            return [
                {name: row.get(name) or "" for name in _SKIPPED_FIELDS}
                for row in csv.DictReader(handle)
            ]
    except OSError:
        return []


def _write_skipped(project: Project, rows: list[dict[str, str]]) -> None:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=_SKIPPED_FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    atomic_write_bytes(project.folder / SKIPPED_FILE, buffer.getvalue().encode("utf-8"))


def skipped_periods(project: Project, template: Template) -> set[date]:
    periods = set()
    for row in _read_skipped(project):
        if row["template_id"] == template.id:
            period = parse_key(template, row["period"])
            if period is not None:
                periods.add(period)
    return periods


def add_skipped(project: Project, template: Template, period: date) -> None:
    key = period_key(template, period)
    rows = _read_skipped(project)
    if any(row["template_id"] == template.id and row["period"] == key for row in rows):
        return
    rows.append({
        "template_id": template.id,
        "template": template.name,
        "period": key,
        "logged_at": datetime.now().isoformat(timespec="seconds"),
    })
    _write_skipped(project, rows)


def remove_skipped(project: Project, template: Template, period: date) -> None:
    key = period_key(template, period)
    rows = _read_skipped(project)
    kept = [row for row in rows if not (row["template_id"] == template.id and row["period"] == key)]
    if len(kept) != len(rows):
        _write_skipped(project, kept)
