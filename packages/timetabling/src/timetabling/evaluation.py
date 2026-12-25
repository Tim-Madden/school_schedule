"""Recompute the confirmed scheduling checks from a complete solution snapshot."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from timetabling.input import TimetableInput, linked_offering_pairs
from timetabling.input import require_integer as _int
from timetabling.input import require_text as _str
from timetabling.models import Section, Solution

UNCHECKED_RULES = (
    "Student core/elective requirements",
    "Student Any period records",
    "Course grade restrictions and repeatability",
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
    earned_points: int = 0
    unchecked_rules: tuple[str, ...] = UNCHECKED_RULES

    @property
    def confirmed_checks_passed(self) -> bool:
        """Only the checks implemented here passed; this does not establish feasibility."""
        return not self.violations


class _EvaluationContext:
    def __init__(self, school: TimetableInput) -> None:
        self.school = school
        self._prepare()

    def _prepare(self) -> None:
        school = self.school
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
            "teacher_course_preferences",
            "teacher_room_preferences",
            "student_wishes",
            "wishes",
        )
        missing = [name for name in required if name not in tables]
        if missing:
            raise ValueError(f"Missing validated tables: {', '.join(missing)}")
        self.offerings = {_int(row, "offering_id"): row for row in tables["course_offerings"]}
        self.room_types = {_str(row, "room_type"): _int(row, "seats_max") for row in tables["room_types"]}
        self.rooms = {_str(row, "room"): _str(row, "room_type") for row in tables["rooms"]}
        self.students = {_str(row, "student_id") for row in tables["students"]}
        self.teacher_limits = {_str(row, "teacher"): _int(row, "sections_max") for row in tables["teachers"]}
        self.periods = {_str(row, "period") for row in tables["periods"]}
        self.semesters = {_str(row, "semester") for row in tables["semesters"]}
        self.blocked_rooms = {
            (_str(row, "semester"), _str(row, "room"), _str(row, "period")) for row in tables["room_unavailability"]
        }
        self.blocked_teachers = {
            (_str(row, "semester"), _str(row, "teacher"), _str(row, "period"))
            for row in tables["teacher_period_block_preferences"]
            if _str(row, "preference_description").strip().casefold() == "required"
        }
        self.eligible_teachers = {
            (_str(row, "teacher"), _str(row, "course")) for row in tables["teacher_course_preferences"]
        }
        self.eligible_rooms = {
            (_str(row, "teacher"), _str(row, "course"), _str(row, "room")) for row in tables["teacher_room_preferences"]
        }
        self.wish_points = {_int(row, "wish_priority"): _int(row, "weight") for row in tables["wishes"]}
        self.requests = {
            (_str(row, "student_id"), _str(row, "semester"), _str(row, "course")): _int(row, "wish_priority")
            for row in tables["student_wishes"]
        }

    def evaluate(self, solution: Solution, *, aggregate: bool = True) -> Evaluation:
        return _evaluate(self, solution, aggregate=aggregate)


def evaluate(school: TimetableInput, solution: Solution) -> Evaluation:
    """Evaluate confirmed rules; sections meet every day in their assigned period."""
    return _EvaluationContext(school).evaluate(solution)


def _evaluate(context: _EvaluationContext, solution: Solution, *, aggregate: bool) -> Evaluation:
    offerings, room_types, rooms = context.offerings, context.room_types, context.rooms
    students, teacher_limits = context.students, context.teacher_limits
    teachers = set(teacher_limits)
    periods, semesters = context.periods, context.semesters
    blocked_rooms, blocked_teachers = context.blocked_rooms, context.blocked_teachers
    eligible_teachers, eligible_rooms = context.eligible_teachers, context.eligible_rooms
    wish_points, requests = context.wish_points, context.requests

    issues: list[Violation] = []
    counts: Counter[int] = Counter()
    ids: set[str] = set()
    occupancy: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    sections_by_offering: dict[int, list[Section]] = defaultdict(list)
    teacher_load: Counter[tuple[str, str]] = Counter()
    scored_requests: set[tuple[str, str, str]] = set()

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
            course = _str(offering, "course")
            if section.teacher in teachers and (section.teacher, course) not in eligible_teachers:
                issues.append(
                    Violation(
                        "teacher_ineligible", f"Teacher {section.teacher!r} is not listed for {course!r}.", (sid,)
                    )
                )
            if section.room in rooms:
                if rooms[section.room] != _str(offering, "room_type"):
                    issues.append(
                        Violation("room_type", f"Room {section.room!r} has the wrong type for {course!r}.", (sid,))
                    )
                if section.teacher in teachers and (section.teacher, course, section.room) not in eligible_rooms:
                    issues.append(
                        Violation(
                            "room_ineligible",
                            f"Room {section.room!r} is not listed for this teacher and course.",
                            (sid,),
                        )
                    )

        if section.semester not in semesters:
            issues.append(Violation("unknown_semester", f"Section {sid!r} has an unknown semester.", (sid,)))
        elif section.teacher in teachers:
            teacher_load[(section.semester, section.teacher)] += 1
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
            else:
                if offering is not None and section.semester == _str(offering, "semester"):
                    request = (student, section.semester, _str(offering, "course"))
                    if request not in requests:
                        issues.append(
                            Violation("unrequested_course", f"Student {student!r} did not request this course.", (sid,))
                        )
                    elif valid_period and section.teacher in teachers and section.room in rooms:
                        scored_requests.add(request)
                if period is not None and valid_period and section.semester in semesters:
                    occupancy[("student", section.semester, period, student)].append(sid)

    if not aggregate:
        return Evaluation(tuple(issues), sum(wish_points[requests[key]] for key in scored_requests))

    for (kind, semester, period, resource), section_ids in occupancy.items():
        if len(section_ids) > 1:
            issues.append(
                Violation(
                    f"{kind}_conflict",
                    f"{kind.title()} {resource!r} is double-booked in {semester!r}, period {period!r}.",
                    tuple(section_ids),
                )
            )

    for (semester, teacher), count in teacher_load.items():
        if count > teacher_limits[teacher]:
            issues.append(
                Violation(
                    "teacher_workload",
                    f"Teacher {teacher!r} has {count} sections in {semester!r}; limit {teacher_limits[teacher]}.",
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

    for offering_id, other_id in linked_offering_pairs(offerings):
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
    return Evaluation(tuple(issues), sum(wish_points[requests[key]] for key in scored_requests))
