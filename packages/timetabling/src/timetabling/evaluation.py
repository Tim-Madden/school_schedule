"""Recompute the confirmed scheduling checks from a complete solution snapshot."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from timetabling.input import Row, TimetableInput
from timetabling.models import Section, Solution

UNCHECKED_RULES = (
    "Student requirements and request fulfillment",
    "Teacher eligibility and workload",
    "Course room type, grade restrictions, and repeatability",
    "Teacher planning requirements and non-required preferences",
)


@dataclass(frozen=True)
class Violation:
    code: str
    message: str
    section_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Evaluation:
    violations: tuple[Violation, ...]
    unchecked_rules: tuple[str, ...] = UNCHECKED_RULES

    @property
    def confirmed_checks_passed(self) -> bool:
        """Only the checks implemented here passed; this does not establish feasibility."""
        return not self.violations


def _str(row: Row, column: str) -> str:
    value = row[column]
    if not isinstance(value, str):
        raise TypeError(f"Expected text in {column!r}, got {value!r}")
    return value


def _int(row: Row, column: str) -> int:
    value = row[column]
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"Expected integer in {column!r}, got {value!r}")
    return value


def evaluate(school: TimetableInput, solution: Solution) -> Evaluation:
    """Evaluate confirmed rules; sections meet every day in their assigned period."""
    tables = school.tables
    required = (
        "course_offerings",
        "rooms",
        "room_types",
        "students",
        "teachers",
        "periods",
        "semesters",
        "room_unavailability",
        "teacher_period_block_preferences",
    )
    missing = [name for name in required if name not in tables]
    if missing:
        raise ValueError(f"Missing validated tables: {', '.join(missing)}")

    offerings = {_int(row, "offering_id"): row for row in tables["course_offerings"]}
    room_types = {_str(row, "room_type"): _int(row, "seats_max") for row in tables["room_types"]}
    rooms = {_str(row, "room"): _str(row, "room_type") for row in tables["rooms"]}
    students = {_str(row, "student_id") for row in tables["students"]}
    teachers = {_str(row, "teacher") for row in tables["teachers"]}
    periods = {_str(row, "period") for row in tables["periods"]}
    semesters = {_str(row, "semester") for row in tables["semesters"]}
    blocked_rooms = {
        (_str(row, "semester"), _str(row, "room"), _str(row, "period")) for row in tables["room_unavailability"]
    }
    blocked_teachers = {
        (_str(row, "semester"), _str(row, "teacher"), _str(row, "period"))
        for row in tables["teacher_period_block_preferences"]
        if _str(row, "preference_description").strip().casefold() == "required"
    }

    issues: list[Violation] = []
    counts: Counter[int] = Counter()
    ids: set[str] = set()
    occupancy: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    sections_by_offering: dict[int, list[Section]] = defaultdict(list)

    for section in solution.sections:
        sid = section.section_id
        if sid in ids:
            issues.append(Violation("duplicate_section", f"Section ID {sid!r} is duplicated.", (sid,)))
        ids.add(sid)
        offering = offerings.get(section.offering_id)
        if offering is None:
            issues.append(Violation("unknown_offering", f"Section {sid!r} has an unknown offering.", (sid,)))
        elif section.semester != _str(offering, "semester"):
            issues.append(Violation("offering_semester", f"Section {sid!r} is in the wrong semester.", (sid,)))
        else:
            counts[section.offering_id] += 1
            sections_by_offering[section.offering_id].append(section)

        if section.semester not in semesters:
            issues.append(Violation("unknown_semester", f"Section {sid!r} has an unknown semester.", (sid,)))
        period = section.period
        valid_period = period is not None and period in periods
        if period is None:
            issues.append(Violation("unplaced_section", f"Section {sid!r} has no period.", (sid,)))
        elif not valid_period:
            issues.append(Violation("unknown_period", f"Section {sid!r} has an unknown period.", (sid,)))

        for kind, resource, known in (("teacher", section.teacher, teachers), ("room", section.room, rooms)):
            if resource is None:
                issues.append(Violation("unplaced_section", f"Section {sid!r} has no {kind}.", (sid,)))
            elif resource not in known:
                issues.append(Violation(f"unknown_{kind}", f"Section {sid!r} has unknown {kind} {resource!r}.", (sid,)))
            elif period is not None and valid_period and section.semester in semesters:
                occupancy[(kind, section.semester, period, resource)].append(sid)

        if section.room in rooms:
            room_type = rooms[section.room]
            if room_type not in room_types:
                raise ValueError(f"Room {section.room!r} has unknown room type {room_type!r}")
            capacity = room_types[room_type]
            if len(set(section.student_ids)) > capacity:
                issues.append(Violation("capacity", f"Section {sid!r} exceeds room capacity {capacity}.", (sid,)))
            if (section.semester, section.room, section.period) in blocked_rooms:
                issues.append(Violation("room_unavailable", f"Room {section.room!r} is unavailable.", (sid,)))
        if (section.semester, section.teacher, section.period) in blocked_teachers:
            issues.append(Violation("teacher_blocked", f"Teacher {section.teacher!r} has a required block.", (sid,)))

        student_counts = Counter(section.student_ids)
        for student, count in student_counts.items():
            if count > 1:
                issues.append(Violation("duplicate_student", f"Student {student!r} appears more than once.", (sid,)))
            if student not in students:
                issues.append(Violation("unknown_student", f"Student {student!r} is unknown.", (sid,)))
            elif period is not None and valid_period and section.semester in semesters:
                occupancy[("student", section.semester, period, student)].append(sid)

    for (kind, semester, period, resource), section_ids in occupancy.items():
        if len(section_ids) > 1:
            issues.append(
                Violation(
                    f"{kind}_conflict",
                    f"{kind.title()} {resource!r} is double-booked in {semester!r}, period {period!r}.",
                    tuple(section_ids),
                )
            )

    for offering_id, offering in offerings.items():
        minimum, maximum = _int(offering, "sections_min"), _int(offering, "sections_max")
        if not minimum <= counts[offering_id] <= maximum:
            issues.append(
                Violation(
                    "section_count",
                    f"Offering {offering_id} has {counts[offering_id]} sections; expected {minimum} to {maximum}.",
                )
            )

    offerings_by_course: dict[str, list[int]] = defaultdict(list)
    for offering_id, offering in offerings.items():
        offerings_by_course[_str(offering, "course")].append(offering_id)

    checked_pairs: set[tuple[int, int]] = set()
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
            for other_id in offerings_by_course[linked_course]
            if _str(offerings[other_id], "semester") != _str(offering, "semester")
        ]
        if not matches:
            raise ValueError(f"No offering for linked course {linked_course!r} in another semester")
        for other_id in matches:
            pair = (min(offering_id, other_id), max(offering_id, other_id))
            if pair in checked_pairs:
                continue
            checked_pairs.add(pair)
            left = sections_by_offering[offering_id]
            right = sections_by_offering[other_id]
            left_assignments = Counter(
                (s.teacher, s.period) for s in left if s.teacher is not None and s.period is not None
            )
            right_assignments = Counter(
                (s.teacher, s.period) for s in right if s.teacher is not None and s.period is not None
            )
            if (
                left_assignments != right_assignments
                or sum(left_assignments.values()) != len(left)
                or sum(right_assignments.values()) != len(right)
            ):
                issues.append(
                    Violation(
                        "linked_sections",
                        f"Linked offerings {offering_id} and {other_id} must have matching teachers and periods.",
                        tuple(s.section_id for s in (*left, *right)),
                    )
                )
    return Evaluation(tuple(issues))
