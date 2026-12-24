"""Read workbook named ranges from bytes into raw DataFrames, remembering the real Excel row of every data row.

No filesystem or config access happens here, so the module runs unchanged under Pyodide.
"""

from __future__ import annotations

import io
import warnings
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, BinaryIO

import pandas as pd
from openpyxl import load_workbook
from openpyxl.utils.cell import range_boundaries


@dataclass
class RawTable:
    """A named range read into a DataFrame; ``row_map[i]`` is the 1-based worksheet row of ``frame.iloc[i]``."""

    key: str
    named_range: str
    sheet: str | None
    frame: pd.DataFrame
    row_map: list[int] = field(default_factory=list)


@dataclass
class WorkbookRead:
    tables: dict[str, RawTable] = field(default_factory=dict)
    # range key -> (message for staff, technical detail)
    errors: dict[str, tuple[str, str]] = field(default_factory=dict)
    fatal: str | None = None


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def repair_excel_numeric_strings(frames: dict[str, pd.DataFrame], columns: Iterable[str]) -> None:
    """Converts integer-valued floats and integers in specified string columns to standard strings."""
    for frame in frames.values():
        for col in columns:
            if col in frame.columns:
                frame[col] = frame[col].apply(
                    lambda val: (
                        str(int(val))
                        if isinstance(val, float) and not pd.isna(val) and val.is_integer()
                        else (str(int(val)) if isinstance(val, int) and not isinstance(val, bool) else val)
                    )
                )


def _find_defined_name(book, name: str):
    """Workbook-scoped name first, then case-insensitive, then sheet-scoped (Google Sheets / Excel variants)."""
    candidates = []
    direct = book.defined_names.get(name)
    if direct is not None:
        return direct, None
    lowered = name.casefold()
    for key, defined in book.defined_names.items():
        if key.casefold() == lowered:
            candidates.append((defined, None))
    for ws in book.worksheets:
        for key, defined in getattr(ws, "defined_names", {}).items():
            if key.casefold() == lowered:
                candidates.append((defined, ws.title))
    return candidates[0] if candidates else (None, None)


def _read_grid(ws, cell_range: str) -> list[tuple[int, list[Any]]]:
    """Return ``(excel_row, values)`` for every row of the range (whole-column/row ranges supported)."""
    min_col, min_row, max_col, max_row = range_boundaries(cell_range.replace("$", ""))
    min_col = min_col or 1
    min_row = min_row or 1
    max_col = max_col or ws.max_column
    max_row = max_row or ws.max_row
    rows = ws.iter_rows(min_row=min_row, max_row=max_row, min_col=min_col, max_col=max_col, values_only=True)
    return [(min_row + offset, list(values)) for offset, values in enumerate(rows)]


def grid_to_table(key: str, named_range: str, sheet: str | None, grid, skip_rows: int) -> tuple[RawTable, str | None]:
    """Drop blank rows, skip title rows, use the next row as header. Returns (table, header_problem)."""
    clean = [(row, values) for row, values in grid if any(not _is_blank(v) for v in values)]
    clean = clean[skip_rows:] if skip_rows > 0 else clean
    if not clean:
        return RawTable(key, named_range, sheet, pd.DataFrame(), []), "no header row was found in the named range"

    header_values = clean[0][1]
    headers = [
        str(v).strip() if not _is_blank(v) else f"column_{i}" for i, v in enumerate(header_values, start=1)
    ]
    duplicates = sorted({h for h in headers if headers.count(h) > 1})
    data = clean[1:]
    frame = pd.DataFrame([values for _, values in data], columns=headers)
    problem = f"the header row has duplicate column names: {duplicates}" if duplicates else None
    return RawTable(key, named_range, sheet, frame, [row for row, _ in data]), problem


def read_named_ranges(
    data: bytes | bytearray | memoryview | BinaryIO,
    ranges: Sequence[tuple[str, int]],
    numeric_string_columns: Iterable[str] = (),
) -> WorkbookRead:
    """Read every ``(named_range, skip_rows)`` from an .xlsx payload. Never raises on bad input."""
    result = WorkbookRead()
    stream = io.BytesIO(bytes(data)) if isinstance(data, (bytes, bytearray, memoryview)) else data
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            book = load_workbook(stream, data_only=True)
    except Exception as exc:  # noqa: BLE001 - any parse failure means "not a usable .xlsx"
        result.fatal = (
            "This file could not be opened as an Excel (.xlsx) workbook. In Google Sheets use "
            f"File → Download → Microsoft Excel (.xlsx). ({type(exc).__name__}: {exc})"
        )
        return result

    try:
        for named_range, skip_rows in ranges:
            key = named_range.lower()
            defined, scoped_sheet = _find_defined_name(book, named_range)
            if defined is None or getattr(defined, "type", "RANGE") != "RANGE":
                result.errors[key] = (
                    f"The named range '{named_range}' was not found. Add it via Data → Named ranges.",
                    f"Valid named range not found: {named_range}",
                )
                continue
            try:
                sheet_name, cell_range = next(iter(defined.destinations))
            except (StopIteration, ValueError, TypeError):
                result.errors[key] = (
                    f"The named range '{named_range}' does not point to a cell range.",
                    f"Valid named range not found: {named_range}",
                )
                continue
            sheet_name = sheet_name or scoped_sheet
            if sheet_name not in book.sheetnames:
                result.errors[key] = (
                    f"The named range '{named_range}' points to a missing tab '{sheet_name}'.",
                    f"Named range {named_range} refers to unknown sheet {sheet_name!r}",
                )
                continue
            try:
                grid = _read_grid(book[sheet_name], cell_range)
            except ValueError as exc:
                result.errors[key] = (
                    f"The named range '{named_range}' has an unreadable address '{cell_range}'.",
                    f"Named range {named_range} has invalid range {cell_range!r}: {exc}",
                )
                continue
            table, problem = grid_to_table(key, named_range, sheet_name, grid, skip_rows)
            if problem:
                result.errors[key] = (
                    f"In tab '{sheet_name}', {problem}.",
                    f"Named range {named_range}: {problem}",
                )
                continue
            result.tables[key] = table
    finally:
        book.close()

    repair_excel_numeric_strings({k: t.frame for k, t in result.tables.items()}, numeric_string_columns)
    return result


__all__ = ["RawTable", "WorkbookRead", "grid_to_table", "read_named_ranges", "repair_excel_numeric_strings"]
