"""Adapt validated workbook data without changing the validator package."""

from __future__ import annotations

from collections import defaultdict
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


def require_text(row: Row, column: str) -> str:
    value = row[column]
    if not isinstance(value, str):
        raise TypeError(f"Expected text in {column!r}, got {value!r}")
    return value


def require_integer(row: Row, column: str) -> int:
    value = row[column]
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"Expected integer in {column!r}, got {value!r}")
    return value


def grade_allowed(student: Row, offering: Row) -> bool:
    restricted = offering["same_grade_only"]
    if not isinstance(restricted, bool):
        raise TypeError("Expected boolean in 'same_grade_only'")
    grade = offering["grade_level"]
    if grade is None or grade == "":
        return True
    if not isinstance(grade, str):
        raise TypeError("Expected text or None in 'grade_level'")
    return not restricted or require_text(student, "grade_level").strip() == grade.strip()


def course_repeatability(offerings: Mapping[int, Row]) -> dict[str, bool]:
    result: dict[str, bool] = {}
    for offering in offerings.values():
        course = require_text(offering, "course")
        repeatable = offering["is_repeatable"]
        if not isinstance(repeatable, bool):
            raise TypeError("Expected boolean in 'is_repeatable'")
        if course in result and result[course] != repeatable:
            raise ValueError(f"Course {course!r} has inconsistent repeatability")
        result[course] = repeatable
    return result


def course_core_types(tables: Mapping[str, Table]) -> dict[tuple[str, str], bool]:
    subjects: dict[str, bool] = {}
    for row in tables["subjects"]:
        value = row["is_core"]
        if not isinstance(value, bool):
            raise TypeError("Expected boolean in 'subjects.is_core'")
        subjects[require_text(row, "subject")] = value
    return {
        (require_text(row, "semester"), require_text(row, "course")): subjects[require_text(row, "subject")]
        for row in tables["course_offerings"]
    }


def placeholder_wish(wishes: Table) -> tuple[int, int]:
    matches = [row for row in wishes if require_text(row, "wish_description").strip().casefold() == "any"]
    if len(matches) != 1:
        raise ValueError("Wishes must contain exactly one 'Any' placeholder row")
    rank, weight = require_integer(matches[0], "wish_priority"), require_integer(matches[0], "weight")
    if rank == 0:
        raise ValueError("The 'Any' placeholder cannot use core wish priority 0")
    return rank, weight


def elective_targets(
    requests: Mapping[tuple[str, str, str], int],
    core_types: Mapping[tuple[str, str], bool],
    target_classes: int = 7,
) -> dict[tuple[str, str], int]:
    core: dict[tuple[str, str], int] = defaultdict(int)
    elective: dict[tuple[str, str], int] = defaultdict(int)
    for (student, semester, course), rank in requests.items():
        key = (student, semester)
        if rank == 0 or core_types[(semester, course)]:
            core[key] += 1
        elif rank != 0:
            elective[key] += 1
    return {key: min(count, max(0, target_classes - core[key])) for key, count in elective.items()}


def linked_offering_pairs(offerings: Mapping[int, Row]) -> tuple[tuple[int, int], ...]:
    by_course: dict[str, list[int]] = defaultdict(list)
    for offering_id, offering in offerings.items():
        by_course[require_text(offering, "course")].append(offering_id)
    pairs: set[tuple[int, int]] = set()
    for offering_id, offering in offerings.items():
        linked_course = offering["link_across_semesters"]
        if linked_course is None or linked_course == "":
            continue
        if not isinstance(linked_course, str):
            raise TypeError("Expected text or None in 'link_across_semesters'")
        linked_course = linked_course.strip()
        if not linked_course:
            continue
        matches = [
            other_id
            for other_id in by_course[linked_course]
            if require_text(offerings[other_id], "semester") != require_text(offering, "semester")
        ]
        if not matches:
            raise ValueError(f"No offering for linked course {linked_course!r} in another semester")
        pairs.update((min(offering_id, other_id), max(offering_id, other_id)) for other_id in matches)
    return tuple(sorted(pairs))


def linked_elective_requests(
    offerings: Mapping[int, Row],
    core_types: Mapping[tuple[str, str], bool],
    requests: Mapping[tuple[str, str, str], int],
) -> dict[tuple[str, str, str], int]:
    """Apply the best requested elective rank to each linked semester."""
    neighbors: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    for left, right in linked_offering_pairs(offerings):
        a = (require_text(offerings[left], "semester"), require_text(offerings[left], "course"))
        b = (require_text(offerings[right], "semester"), require_text(offerings[right], "course"))
        if not core_types[a] and not core_types[b]:
            neighbors[a].add(b)
            neighbors[b].add(a)
    components: dict[tuple[str, str], frozenset[tuple[str, str]]] = {}
    for node in neighbors:
        if node in components:
            continue
        members = {node}
        pending = [node]
        while pending:
            for neighbor in neighbors[pending.pop()] - members:
                members.add(neighbor)
                pending.append(neighbor)
        component = frozenset(members)
        components.update((member, component) for member in members)
    best: dict[tuple[str, frozenset[tuple[str, str]]], int] = {}
    for (student, semester, course), rank in requests.items():
        component = components.get((semester, course))
        if rank != 0 and component is not None:
            key = (student, component)
            best[key] = min(rank, best.get(key, rank))
    result = dict(requests)
    for (student, component), rank in best.items():
        for semester, course in component:
            key = (student, semester, course)
            if result.get(key) != 0:
                result[key] = rank
    return result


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
