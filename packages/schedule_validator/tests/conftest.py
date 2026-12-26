"""Synthetic v1 data and a workbook builder for schedule_validator tests (no real school data)."""

from __future__ import annotations

import io
from collections.abc import Callable, Mapping

import pandas as pd
import pytest
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName

from schedule_validator.schemas import get_schema

# Top-left corner of every named range: offset so row/column bookkeeping is exercised.
START_ROW = 3
START_COL = 2


def _records(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


@pytest.fixture
def valid_dfs() -> dict[str, pd.DataFrame]:
    """A small, complete and valid v1 dataset keyed by table key."""
    return {
        "school_ids": _records([{"school_id": "DEMO"}]),
        "block_reasons": _records([{"block_reason": "Planning"}, {"block_reason": "Admin"}]),
        "course_preference_scores": _records(
            [
                {"score": -1, "preference_description": "Dislike"},
                {"score": 0, "preference_description": "Neutral"},
                {"score": 1, "preference_description": "Positive"},
                {"score": 2, "preference_description": "Ideal"},
            ]
        ),
        "courses": _records(
            [
                {
                    "course": "MATH101", "subject": "Math", "is_repeatable": False,
                    "grade_level": "9", "same_grade_only": False,
                    "room_type": "Standard", "sections_min": 1, "sections_expected": 2, "sections_max": 3,
                    "semester": "Fall", "link_across_semesters": None,
                },
                {
                    "course": "ENG101", "subject": "English", "is_repeatable": False,
                    "grade_level": "9", "same_grade_only": True,
                    "room_type": "Standard", "sections_min": 1, "sections_expected": 2, "sections_max": 2,
                    "semester": "Fall", "link_across_semesters": None,
                },
            ]
        ),
        "grade_levels": _records([{"grade_level": "6"}, {"grade_level": "9"}]),
        "periods": _records([{"period": "Period 1", "sort_order": 1}, {"period": "Period 2", "sort_order": 2}]),
        "preference_scores": _records(
            [
                {"score": -1, "preference_description": "Dislike"},
                {"score": 0, "preference_description": "Neutral"},
                {"score": 1, "preference_description": "Positive"},
                {"score": 2, "preference_description": "Ideal"},
                {"score": 3, "preference_description": "Required"},
            ]
        ),
        "room_types": _records([{"room_type": "Standard", "seats_max": 25}, {"room_type": "Lecture", "seats_max": 50}]),
        "room_unavailability": _records(
            [
                {"room": "101", "semester": "Fall", "day": "Mon", "period": "Period 1", "reason": "Maintenance"},
                {"room": "102", "semester": "Fall", "day": "Mon", "period": "Period 2", "reason": "Cleaning"},
            ]
        ),
        "rooms": _records([{"room": "101", "room_type": "Standard"}, {"room": "102", "room_type": "Standard"}]),
        "semesters": _records(
            [
                {"semester": "Fall", "semester_description": "Fall term"},
                {"semester": "Spring", "semester_description": "Spring term"},
            ]
        ),
        "student_semester": _records(
            [
                {"student_id": "S1001", "semester": "Fall", "core_count": 5, "elective_count": 2},
                {"student_id": "S1002", "semester": "Fall", "core_count": 5, "elective_count": 2},
                {"student_id": "S1001", "semester": "Spring", "core_count": 5, "elective_count": 2},
                {"student_id": "S1002", "semester": "Spring", "core_count": 5, "elective_count": 2},
            ]
        ),
        "student_wishes": _records(
            [
                {"student_id": "S1001", "semester": "Fall", "course": "MATH101", "wish_description": "Required"},
                {"student_id": "S1001", "semester": "Fall", "course": "ENG101", "wish_description": "1st Elective"},
                {"student_id": "S1002", "semester": "Fall", "course": "ENG101", "wish_description": "Required"},
                {"student_id": "S1002", "semester": "Fall", "course": "MATH101", "wish_description": "1st Elective"},
            ]
        ),
        "students": _records(
            [{"student_id": "S1001", "grade_level": "9"}, {"student_id": "S1002", "grade_level": "9"}]
        ),
        "subjects": _records([{"subject": "Math", "is_core": True}, {"subject": "English", "is_core": True}]),
        "teacher_course_preferences": _records(
            [
                {"teacher": "Smith, John", "course": "MATH101", "preference_description": "Ideal"},
                {"teacher": "Doe, Jane", "course": "ENG101", "preference_description": "Ideal"},
            ]
        ),
        "teacher_period_block_preferences": _records(
            [
                {"teacher": "Smith, John", "block_reason": "Planning", "semester": "Fall", "period": "Period 1",
                 "preference_description": "Ideal"},
                {"teacher": "Doe, Jane", "block_reason": "Planning", "semester": "Fall", "period": "Period 2",
                 "preference_description": "Positive"},
            ]
        ),
        "teacher_room_preferences": _records(
            [
                {"teacher": "Smith, John", "course": "MATH101", "room": "101", "preference_description": "Ideal"},
                {"teacher": "Doe, Jane", "course": "ENG101", "room": "102", "preference_description": "Ideal"},
            ]
        ),
        "teachers": _records(
            [
                {"teacher": "Smith, John", "home_grade": "9", "home_subject": "Math", "home_room": "101",
                 "sections_max": 5},
                {"teacher": "Doe, Jane", "home_grade": "9", "home_subject": "English", "home_room": "102",
                 "sections_max": 5},
            ]
        ),
        "wishes": _records(
            [
                {"wish_priority": 0, "wish_description": "Required", "weight": 1000, "wish_probability": 1.00},
                {"wish_priority": 1, "wish_description": "1st Elective", "weight": 40, "wish_probability": 0.75},
                {"wish_priority": 2, "wish_description": "2nd Elective", "weight": 20, "wish_probability": 0.5},
                {"wish_priority": 3, "wish_description": "Any", "weight": 1, "wish_probability": 0.0},
            ]
        ),
    }


def _cell(value):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    return value.item() if hasattr(value, "item") else value


def build_workbook(
    dfs: Mapping[str, pd.DataFrame],
    *,
    omit: tuple[str, ...] = (),
    blank_rows_after: Mapping[str, int] | None = None,
) -> bytes:
    """Write each table to its own sheet under a title row (when the template has one), starting at B3.

    ``blank_rows_after[key] = n`` inserts an empty spreadsheet row after the n-th data row of that table.
    """
    spec = get_schema("v1")
    blank_rows_after = blank_rows_after or {}
    wb = Workbook()
    wb.remove(wb.active)
    for table in spec.tables:
        if table.key in omit or table.key not in dfs:
            continue
        frame = dfs[table.key]
        ws = wb.create_sheet(table.named_range[:31])
        rows: list[list] = [[f"{table.title} (title row)"] for _ in range(table.skip_rows)]
        rows.append(list(frame.columns))
        for n, record in enumerate(frame.itertuples(index=False, name=None), start=1):
            rows.append([_cell(v) for v in record])
            if blank_rows_after.get(table.key) == n:
                rows.append([None] * len(frame.columns))
        for r, values in enumerate(rows):
            for c, value in enumerate(values):
                ws.cell(row=START_ROW + r, column=START_COL + c, value=value)
        first, last = get_column_letter(START_COL), get_column_letter(START_COL + max(len(frame.columns), 1) - 1)
        ref = f"'{ws.title}'!${first}${START_ROW}:${last}${START_ROW + len(rows) - 1}"
        wb.defined_names.add(DefinedName(table.named_range, attr_text=ref))
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


@pytest.fixture
def workbook_builder() -> Callable[..., bytes]:
    return build_workbook


@pytest.fixture
def first_data_row() -> Callable[[str], int]:
    """Excel row number of the first data row that build_workbook writes for a table."""
    spec = get_schema("v1")
    return lambda key: START_ROW + spec.table(key).skip_rows + 1
