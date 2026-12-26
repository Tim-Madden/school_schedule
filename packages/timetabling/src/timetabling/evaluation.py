"""Recompute the confirmed scheduling checks from a complete solution snapshot."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from timetabling.input import (
    TimetableInput,
    course_core_types,
    course_repeatability,
    grade_allowed,
    linked_elective_requests,
    linked_offering_pairs,
    placeholder_wish,
)
from timetabling.input import require_integer as _int
from timetabling.input import require_text as _str
from timetabling.linked_students import linked_section_components
from timetabling.models import Section, Solution, TeacherBlock

UNCHECKED_RULES = (
    "Student core/elective requirements",
    "Teacher planning requirements and non-required preferences",
)


@dataclass(frozen=True)
class Violation:
    code: str
    message: str
    section_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class RequirementSummary:
    missing_core_requests: int
    core_shortfall: int
    elective_shortfall: int


@dataclass(frozen=True)
class Evaluation:
    violations: tuple[Violation, ...]
    earned_points: int = 0
    unchecked_rules: tuple[str, ...] = UNCHECKED_RULES
    record_issues: tuple[Violation, ...] = ()
    requirements: RequirementSummary | None = None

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
            "subjects",
        )
        missing = [name for name in required if name not in tables]
        if missing:
            raise ValueError(f"Missing validated tables: {', '.join(missing)}")
        self.offerings = {_int(row, "offering_id"): row for row in tables["course_offerings"]}
        self.repeatable = course_repeatability(self.offerings)
        self.core_types = course_core_types(tables)
        self.room_types = {_str(row, "room_type"): _int(row, "seats_max") for row in tables["room_types"]}
        self.rooms = {_str(row, "room"): _str(row, "room_type") for row in tables["rooms"]}
        self.students = {_str(row, "student_id") for row in tables["students"]}
        self.student_rows = {_str(row, "student_id"): row for row in tables["students"]}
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
        self.any_priority, _ = placeholder_wish(tables["wishes"])
        self.requests = {
            (_str(row, "student_id"), _str(row, "semester"), _str(row, "course")): _int(row, "wish_priority")
            for row in tables["student_wishes"]
        }
        self.scored_ranks = linked_elective_requests(self.offerings, self.core_types, self.requests)
        self.requirements: dict[tuple[str, str], tuple[int, int]] | None = None
        if "student_semester" in tables:
            rows = tables["student_semester"]
            self.requirements = {
                (_str(row, "student_id"), _str(row, "semester")):
                (_int(row, "core_count"), _int(row, "elective_count"))
                for row in rows
            }
            if len(self.requirements) != len(rows) or set(self.requirements) != {
                (student, semester) for student in self.students for semester in self.semesters
            }:
                raise ValueError("Student Semester must contain exactly one row for every student and semester")
            if any(core < 0 or elective < 0 for core, elective in self.requirements.values()):
                raise ValueError("Student requirements must be nonnegative")

    def evaluate(self, solution: Solution, *, aggregate: bool = True) -> Evaluation:
        return _evaluate(self, solution, aggregate=aggregate)


def evaluate(school: TimetableInput, solution: Solution) -> Evaluation:
    """Evaluate confirmed rules; sections meet every day in their assigned period."""
    return _EvaluationContext(school).evaluate(solution)


def _block_conflict(
    section: Section, blocks: set[tuple[str, str, str]], required: set[tuple[str, str, str]]
) -> tuple[Violation, ...]:
    if section.teacher is None or section.period is None:
        return ()
    key = (section.semester, section.teacher, section.period)
    if key in blocks and key not in required:
        return (
            Violation(
                "teacher_block_conflict",
                f"Teacher {section.teacher!r} is teaching during an assigned block.",
                (section.section_id,),
            ),
        )
    return ()


def _linked_student_violations(left: list[Section], right: list[Section]) -> tuple[Violation, ...]:
    grouped: dict[tuple[str | None, str | None], tuple[list[Section], list[Section]]] = {}
    for side, sections in enumerate((left, right)):
        for section in sections:
            grouped.setdefault((section.teacher, section.period), ([], []))[side].append(section)
    violations = []
    for (teacher, period), (first, second) in grouped.items():
        if teacher is not None and period is not None and len(first) == len(second) == 1:
            if set(first[0].student_ids) == set(second[0].student_ids):
                continue
        elif not any(section.student_ids for section in (*first, *second)):
            continue
        violations.append(
            Violation(
                "linked_student_enrollment",
                "Linked sections must enroll the same students across semesters.",
                tuple(section.section_id for section in (*first, *second)),
            )
        )
    return tuple(violations)


def _repeatability_violations(context: _EvaluationContext, sections: tuple[Section, ...]) -> tuple[Violation, ...]:
    components = linked_section_components(context.offerings, sections)
    occurrences: dict[tuple[str, str], dict[tuple[str, ...], list[str]]] = defaultdict(lambda: defaultdict(list))
    for section in sections:
        offering = context.offerings.get(section.offering_id)
        if offering is None or section.semester != _str(offering, "semester"):
            continue
        course = _str(offering, "course")
        if context.repeatable[course]:
            continue
        component = components.get(section.section_id) or (section.section_id,)
        for student in set(section.student_ids) & context.students:
            occurrences[(student, course)][component].append(section.section_id)
    return tuple(
        Violation(
            "nonrepeatable_course",
            f"Student {student!r} has more than one enrollment in non-repeatable course {course!r}.",
            tuple(sid for component in groups.values() for sid in component),
        )
        for (student, course), groups in occurrences.items() if len(groups) > 1
    )


def _requirement_summary(
    context: _EvaluationContext, scored_requests: Counter[tuple[str, str, str]]
) -> RequirementSummary | None:
    if context.requirements is None:
        return None
    counts: Counter[tuple[str, str, bool]] = Counter()
    for key, count in scored_requests.items():
        counts[(key[0], key[1], context.requests.get(key) == 0)] += (
            count if context.repeatable[key[2]] else min(count, 1)
        )
    return RequirementSummary(
        sum(rank == 0 and not scored_requests[key] for key, rank in context.requests.items()),
        sum(max(0, core - counts[(*key, True)]) for key, (core, _) in context.requirements.items()),
        sum(max(0, elective - counts[(*key, False)]) for key, (_, elective) in context.requirements.items()),
    )


def _any_record_issues(context: _EvaluationContext, solution: Solution) -> tuple[Violation, ...]:
    occupied = {
        (student, section.semester, section.period)
        for section in solution.sections
        if section.teacher in context.teacher_limits and section.room in context.rooms and section.period in context.periods
        for student in set(section.student_ids) if student in context.students
    }
    expected = {
        (student, semester, period)
        for student in context.students for semester in context.semesters for period in context.periods
    } - occupied
    actual: Counter[tuple[str, str, str]] = Counter()
    issues: list[Violation] = []
    for record in solution.unfilled_periods:
        key = (record.student_id, record.semester, record.period)
        if record.course != "Any":
            issues.append(Violation("invalid_any_record", f"Unfilled period {key!r} must use 'Any'."))
        else:
            actual[key] += 1
    for key, count in sorted(actual.items()):
        if count > 1:
            issues.append(Violation("duplicate_any_record", f"Unfilled period {key!r} is recorded {count} times."))
        if key not in expected:
            issues.append(Violation("extra_any_record", f"Unfilled period {key!r} is not an empty student slot."))
    for key in sorted(expected - actual.keys()):
        issues.append(Violation("missing_any_record", f"Empty student slot {key!r} is missing its Any record."))
    return tuple(issues)


def _planning_violations(context: _EvaluationContext, blocks: tuple[TeacherBlock, ...]) -> tuple[Violation, ...]:
    issues: list[Violation] = []
    counts: Counter[tuple[str, str]] = Counter()
    occupied: Counter[tuple[str, str, str]] = Counter()
    represented: set[tuple[str, str, str, str]] = set()
    for block in blocks:
        if block.teacher not in context.teacher_limits or block.semester not in context.semesters:
            issues.append(Violation("unknown_teacher_block", "Teacher block has an unknown teacher or semester."))
            continue
        if block.period not in context.periods:
            issues.append(Violation("unplaced_teacher_block", f"Teacher {block.teacher!r} has an unplaced block."))
            continue
        assert block.period is not None
        occupied[(block.semester, block.teacher, block.period)] += 1
        reason = block.block_reason.strip().casefold()
        represented.add((block.semester, block.teacher, block.period, reason))
        if reason == "planning":
            counts[(block.semester, block.teacher)] += 1
    for key, count in occupied.items():
        if count > 1:
            issues.append(
                Violation(
                    "teacher_block_overlap",
                    f"Teacher {key[1]!r} has overlapping blocks in {key[0]!r}, period {key[2]!r}.",
                )
            )
    for semester in sorted(context.semesters):
        for teacher in sorted(context.teacher_limits):
            count = counts[(semester, teacher)]
            if count != 1:
                issues.append(
                    Violation(
                        "planning_count",
                        f"Teacher {teacher!r} has {count} planning periods in {semester!r}; exactly one is required.",
                    )
                )
    for row in context.school.tables["teacher_period_block_preferences"]:
        if _str(row, "preference_description").strip().casefold() != "required":
            continue
        key = (
            _str(row, "semester"),
            _str(row, "teacher"),
            _str(row, "period"),
            _str(row, "block_reason").strip().casefold(),
        )
        if key not in represented:
            issues.append(
                Violation(
                    "missing_required_block",
                    f"Teacher {key[1]!r} is missing the required {key[3]!r} block in {key[0]!r}, period {key[2]!r}.",
                )
            )
    return tuple(issues)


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
    scored_requests: Counter[tuple[str, str, str]] = Counter()
    assigned_blocks = {
        (block.semester, block.teacher, block.period)
        for block in solution.teacher_blocks or ()
        if block.period is not None
    }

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
        issues.extend(_block_conflict(section, assigned_blocks, blocked_teachers))

        student_counts = Counter(section.student_ids)
        for student, count in student_counts.items():
            if count > 1:
                issues.append(Violation("duplicate_student", f"Student {student!r} appears more than once.", (sid,)))
            if student not in students:
                issues.append(Violation("unknown_student", f"Student {student!r} is unknown.", (sid,)))
            else:
                if offering is not None and section.semester == _str(offering, "semester"):
                    if not grade_allowed(context.student_rows[student], offering):
                        issues.append(Violation(
                            "student_grade_restricted", f"Student {student!r} is not eligible for this grade.", (sid,)
                        ))
                    request = (student, section.semester, _str(offering, "course"))
                    if request not in requests and context.core_types[(section.semester, request[2])]:
                        issues.append(
                            Violation("unrequested_course", f"Student {student!r} did not request this course.", (sid,))
                        )
                    elif valid_period and section.teacher in teachers and section.room in rooms:
                        if context.repeatable[request[2]]:
                            scored_requests[request] += 1
                        else:
                            scored_requests[request] = 1
                if period is not None and valid_period and section.semester in semesters:
                    occupancy[("student", section.semester, period, student)].append(sid)

    if not aggregate:
        return Evaluation(
            tuple(issues),
            sum(wish_points[context.scored_ranks.get(key, context.any_priority)] * count
                for key, count in scored_requests.items()),
        )

    if solution.teacher_blocks is not None:
        issues.extend(_planning_violations(context, solution.teacher_blocks))
    issues.extend(_repeatability_violations(context, solution.sections))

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
        issues.extend(_linked_student_violations(left, right))
    unchecked = UNCHECKED_RULES if context.requirements is None else UNCHECKED_RULES[1:]
    if solution.teacher_blocks is not None:
        unchecked = (*unchecked[:-1], "Teacher non-required period preferences")
    return Evaluation(
        tuple(issues),
        sum(wish_points[context.scored_ranks.get(key, context.any_priority)] * count
            for key, count in scored_requests.items()),
        unchecked,
        _any_record_issues(context, solution), _requirement_summary(context, scored_requests),
    )
