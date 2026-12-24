"""Adapt validated workbook data without changing the validator package."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TypeAlias

import numpy as np
import pandas as pd
from schedule_validator import Issue, ValidationReport, validate_workbook
from schedule_validator.errors import report_to_exception

Scalar: TypeAlias = str | int | float | bool | None
Row: TypeAlias = Mapping[str, Scalar]
Table: TypeAlias = tuple[Row, ...]


@dataclass(frozen=True)
class TimetableInput:
    """A read-only snapshot of the validator's tables and warnings."""

    schema: str
    validator_version: str
    tables: Mapping[str, Table]
    warnings: tuple[Issue, ...]


def _scalar(value: object, table: str, column: str) -> Scalar:
    if isinstance(value, np.generic):
        value = value.item()
    if value is None or value is pd.NA:
        return None
    if isinstance(value, (str, bool, int, float)):
        if isinstance(value, float) and pd.isna(value):
            return None
        return value
    raise TypeError(f"Unsupported value in {table}.{column}: {type(value).__name__}")


def from_report(report: ValidationReport) -> TimetableInput:
    """Copy all validated tables into a snapshot, rejecting failed reports."""
    error = report_to_exception(report)
    if error is not None:
        raise error

    tables: dict[str, Table] = {}
    for name, frame in report.frames.items():
        columns = list(frame.columns)
        if any(not isinstance(column, str) for column in columns):
            raise TypeError(f"Table {name} has a non-string column name")
        rows: list[Row] = []
        for values in frame.itertuples(index=False, name=None):
            rows.append(
                MappingProxyType(
                    {column: _scalar(value, name, column) for column, value in zip(columns, values, strict=True)}
                )
            )
        tables[name] = tuple(rows)

    return TimetableInput(
        schema=report.schema,
        validator_version=report.package_version,
        tables=MappingProxyType(tables),
        warnings=tuple(report.warnings),
    )


def load_workbook(path: str | Path) -> TimetableInput:
    """Read and validate a workbook before creating a solver input snapshot."""
    report = validate_workbook(Path(path).read_bytes())
    return from_report(report)
