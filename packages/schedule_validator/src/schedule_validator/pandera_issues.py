"""Convert lazy Pandera failures into staff-friendly, row-located Issues."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Any

import pandas as pd
import pandera.errors

from schedule_validator.report import Issue

MAX_VALUE_CHARS = 120
_DTYPE_MESSAGES = {
    "int": "Must be a whole number",
    "bool": "Must be TRUE or FALSE",
    "float": "Must be a number",
    "str": "Must be text",
    "string": "Must be text",
    "datetime": "Must be a date",
}


def stringify(value: Any) -> str | None:
    """Readable, truncated cell value; None for blanks."""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        value = int(value)
    text = str(value)
    return text if len(text) <= MAX_VALUE_CHARS else text[: MAX_VALUE_CHARS - 1] + "…"


def excel_row_for(index: Any, row_map: Sequence[int] | None) -> int | None:
    if row_map is None or index is None:
        return None
    try:
        position = int(index)
    except (TypeError, ValueError):
        return None
    return row_map[position] if 0 <= position < len(row_map) else None


def _docstring_message(schema_cls: Any, check: str) -> str | None:
    attr = getattr(schema_cls, check, None)
    doc = getattr(attr, "__doc__", None)
    if not doc or attr is None or not callable(attr):
        return None
    first = doc.strip().splitlines()[0].strip()
    for prefix in ("Ensures ", "Ensure ", "Checks that ", "Check that ", "Validates that "):
        if first.startswith(prefix):
            first = first[len(prefix):]
            first = "Rule broken: " + first[0].lower() + first[1:]
            break
    return first.rstrip(".") + "."


def _dtype_message(check: str) -> str:
    match = re.search(r"dtype\('?([A-Za-z]+)", check)
    name = (match.group(1) if match else "").lower()
    for key, message in _DTYPE_MESSAGES.items():
        if name.startswith(key):
            return message
    return f"Wrong data type (expected {name or 'a different type'})"


def _builtin_message(check: str) -> str:
    if check == "not_nullable":
        return "This cell is required but blank"
    if check.startswith(("coerce_dtype", "dtype")):
        return _dtype_message(check)
    if check in ("field_uniqueness", "unique"):
        return "Duplicate value — each value in this column must be unique"
    match = re.fullmatch(r"(greater_than_or_equal_to|less_than_or_equal_to|greater_than|less_than)\((.*)\)", check)
    if match:
        words = {
            "greater_than_or_equal_to": "{} or more",
            "less_than_or_equal_to": "{} or less",
            "greater_than": "more than {}",
            "less_than": "less than {}",
        }
        return "Must be " + words[match.group(1)].format(match.group(2))
    if check.startswith("isin"):
        return "Not one of the allowed values"
    if check.startswith("in_range"):
        return f"Out of the allowed range {check[len('in_range'):]}"
    return f"Failed check '{check}'"


def schema_errors_to_issues(
    exc: pandera.errors.SchemaErrors | pandera.errors.SchemaError,
    *,
    check_id: str,
    table: str,
    sheet: str | None,
    row_map: Sequence[int] | None,
    schema_cls: Any,
) -> list[Issue]:
    """Turn ``failure_cases`` into one Issue per (problem, row); dataframe checks collapse across columns."""
    cases = getattr(exc, "failure_cases", None)
    if not isinstance(cases, pd.DataFrame) or cases.empty:
        message = str(exc).strip().splitlines()[0] if str(exc).strip() else "Schema validation failed"
        return [Issue("error", check_id, table, sheet, None, None, "schema", None, message)]

    if "column" not in cases.columns:
        cases = cases.assign(column=getattr(getattr(exc, "schema", None), "name", None))
    if "index" not in cases.columns:
        cases = cases.assign(index=None)

    records = cases.to_dict("records")
    checks = [str(r.get("check")) for r in records]
    coerce_cols = {str(r.get("column")) for r, c in zip(records, checks, strict=True) if c.startswith("coerce_dtype")}
    has_type_errors = bool(coerce_cols)

    issues: list[Issue] = []
    seen: set[tuple] = set()
    unique_groups: dict[tuple[str, Any], list[tuple[str, Any]]] = {}

    def add(row_index: Any, column: str | None, check: str, value: Any, message: str) -> None:
        key = (check, column, None if row_index is None else str(row_index), stringify(value))
        if key in seen:
            return
        seen.add(key)
        issues.append(
            Issue(
                "error",
                check_id,
                table,
                sheet,
                excel_row_for(row_index, row_map),
                column,
                check,
                stringify(value),
                message,
            )
        )

    for record, check in zip(records, checks, strict=True):
        column = record.get("column")
        column = None if column is None or (isinstance(column, float) and math.isnan(column)) else str(column)
        value = record.get("failure_case")
        index = record.get("index")
        index = None if index is None or (isinstance(index, float) and math.isnan(index)) else index

        if check == "column_in_schema":
            add(None, stringify(value), check, None,
                f"Unexpected column '{stringify(value)}' — remove it or fix the header spelling")
        elif check == "column_in_dataframe":
            add(None, stringify(value), check, None, f"Missing required column '{stringify(value)}'")
        elif check.startswith("dtype(") and column in coerce_cols:
            continue  # duplicate of the coerce_dtype failure for the same cells
        elif check == "multiple_fields_uniqueness":
            unique_groups.setdefault((check, index), []).append((column, value))
        elif isinstance(value, str) and value.startswith("TypeError") and index is None:
            if has_type_errors:
                continue  # a custom check tripped over values that already failed type coercion
            add(None, None, check, None, _docstring_message(schema_cls, check) or f"Check '{check}' could not run")
        elif (doc := _docstring_message(schema_cls, check)) is not None:
            # custom @pa.dataframe_check: one row per column per failing row -> collapse by row
            add(index, None, check, None, doc)
        else:
            add(index, column, check, value, _builtin_message(check))

    for (check, index), cells in unique_groups.items():
        columns = [c for c, _ in cells if c]
        values = " / ".join(stringify(v) or "" for _, v in cells)
        key_name = " + ".join(columns)
        add(index, key_name or None, check, values, f"Duplicate of another row (key: {key_name})")
    return issues


__all__ = ["excel_row_for", "schema_errors_to_issues", "stringify"]
