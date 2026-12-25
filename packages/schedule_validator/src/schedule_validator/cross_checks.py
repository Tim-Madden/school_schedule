"""Cross-tab checks: foreign keys and teacher-room coverage, reported per offending row."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pandas as pd

from schedule_validator.pandera_issues import excel_row_for, stringify
from schedule_validator.report import Issue
from schedule_validator.schemas.spec import FkRule

COVERAGE_CHECK_ID = "coverage:teacher_room_preferences"
ROOM_TYPE_CHECK_ID = "compatibility:teacher_room_preferences"
STUDENT_SEMESTER_CHECK_ID = "coverage:student_semester"
ELECTIVE_COUNT_CHECK_ID = "consistency:elective_count"


def check_student_semesters(
    students: pd.DataFrame, semesters: pd.DataFrame, requirements: pd.DataFrame, *, sheet: str | None
) -> tuple[list[Issue], str | None]:
    existing = set(zip(requirements["student_id"], requirements["semester"], strict=True))
    missing = [
        (student, semester)
        for student in students["student_id"]
        for semester in semesters["semester"]
        if (student, semester) not in existing
    ]
    issues = [
        Issue(
            "error", STUDENT_SEMESTER_CHECK_ID, "student_semester", sheet, None, None,
            "student_semester_coverage", f"{student} / {semester}",
            f"Student '{student}' has no Student Semester row for semester '{semester}'",
        )
        for student, semester in missing
    ]
    return issues, f"{len(missing)} student-semester row(s) are missing." if missing else None


def check_elective_counts(
    requirements: pd.DataFrame, wishes: pd.DataFrame, *, sheet: str | None, row_map: Sequence[int] | None
) -> tuple[list[Issue], str | None]:
    ranks = int((wishes["wish_priority"] != 0).sum())
    issues = [
        Issue(
            "error", ELECTIVE_COUNT_CHECK_ID, "student_semester", sheet, excel_row_for(position, row_map),
            "elective_count", "elective_rank_count", str(count),
            f"Elective count {count} exceeds the {ranks} available elective ranks",
        )
        for position, count in enumerate(requirements["elective_count"])
        if count > ranks
    ]
    return issues, f"{len(issues)} elective count(s) exceed the available ranks." if issues else None


def check_fk(
    rule: FkRule,
    child: pd.DataFrame,
    parent: pd.DataFrame,
    *,
    sheet: str | None,
    row_map: Sequence[int] | None,
    title_of: Callable[[str], str],
) -> tuple[list[Issue], str | None]:
    """Return (issues, legacy one-line detail) for values of child.column missing from parent.parent_col."""
    values = child[rule.column]
    known = set(parent[rule.parent_col].dropna())
    mask = values.notna() & ~values.isin(known)
    if rule.allow_blank:
        mask &= values.astype(str).str.strip() != ""
    if not mask.any():
        return [], None

    parent_title = title_of(rule.parent)
    issues = [
        Issue(
            "error",
            rule.check_id,
            rule.child,
            sheet,
            excel_row_for(position, row_map),
            rule.column,
            "foreign_key",
            stringify(value),
            f"'{stringify(value)}' is not listed in the {parent_title} tab (column '{rule.parent_col}')",
        )
        for position, value in zip(range(len(values)), values, strict=True)
        if mask.iloc[position]
    ]
    missing = sorted({str(v) for v in values[mask]})
    sample = missing[:5]
    detail = (
        f"Table '{rule.child}.{rule.column}' references unknown '{rule.parent}.{rule.parent_col}': "
        f"{sample}{' (and more)' if len(missing) > 5 else ''}"
    )
    return issues, detail


def check_teacher_room_coverage(
    tcp: pd.DataFrame,
    trp: pd.DataFrame,
    *,
    sheet: str | None,
    row_map: Sequence[int] | None,
) -> tuple[list[Issue], str | None]:
    """Every listed teacher/course pair needs at least one Teacher Room Preferences row."""
    have = set(zip(trp["teacher"], trp["course"], strict=True))
    issues: list[Issue] = []
    missing_pairs: list[tuple[str, str]] = []
    for position, (teacher, course) in enumerate(zip(tcp["teacher"], tcp["course"], strict=True)):
        if (teacher, course) not in have:
            if (teacher, course) not in missing_pairs:
                missing_pairs.append((teacher, course))
            issues.append(
                Issue(
                    "error",
                    COVERAGE_CHECK_ID,
                    "teacher_course_preferences",
                    sheet,
                    excel_row_for(position, row_map),
                    "course",
                    "room_coverage",
                    f"{teacher} / {course}",
                    f"Teacher '{teacher}' may teach '{course}' but has no row in the Teacher Room Preferences tab",
                )
            )
    if not issues:
        return [], None
    sample = pd.DataFrame(missing_pairs[:5], columns=["teacher", "course"]).to_string(index=False)
    detail = (
        f"{len(missing_pairs)} teacher_course_preferences (teacher, course) pair(s) have no "
        f"teacher_room_preferences row:\n{sample}"
    )
    return issues, detail


def check_teacher_room_types(
    trp: pd.DataFrame,
    courses: pd.DataFrame,
    rooms: pd.DataFrame,
    *,
    sheet: str | None,
    row_map: Sequence[int] | None,
) -> tuple[list[Issue], str | None]:
    """Each preferred room must match at least one offering's room type for its course."""
    course_types = courses.groupby("course")["room_type"].agg(set).to_dict()
    room_types = rooms.set_index("room")["room_type"].to_dict()
    issues: list[Issue] = []
    for position, (teacher, course, room) in enumerate(
        zip(trp["teacher"], trp["course"], trp["room"], strict=True)
    ):
        if course not in course_types or room not in room_types:
            continue
        actual = room_types[room]
        required = course_types[course]
        if actual not in required:
            expected = ", ".join(sorted(map(str, required)))
            issues.append(
                Issue(
                    "error",
                    ROOM_TYPE_CHECK_ID,
                    "teacher_room_preferences",
                    sheet,
                    excel_row_for(position, row_map),
                    "room",
                    "room_type_compatibility",
                    str(room),
                    f"Teacher '{teacher}': room '{room}' has type '{actual}', but course '{course}' "
                    f"requires room type(s): {expected}",
                )
            )
    if not issues:
        return [], None
    examples = "\n".join(issue.message for issue in issues[:5])
    suffix = f"\n(and {len(issues) - 5} more)" if len(issues) > 5 else ""
    return issues, f"{len(issues)} teacher room preference(s) have incompatible room types:\n{examples}{suffix}"


__all__ = [
    "COVERAGE_CHECK_ID",
    "ELECTIVE_COUNT_CHECK_ID",
    "ROOM_TYPE_CHECK_ID",
    "STUDENT_SEMESTER_CHECK_ID",
    "check_elective_counts",
    "check_fk",
    "check_student_semesters",
    "check_teacher_room_coverage",
    "check_teacher_room_types",
]
