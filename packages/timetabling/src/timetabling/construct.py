"""Construct a deterministic initial timetable; no optimality is implied."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from itertools import combinations
from math import isfinite

from timetabling.evaluation import Evaluation, evaluate
from timetabling.input import (
    TimetableInput,
    course_repeatability,
    grade_allowed,
    linked_offering_pairs,
    require_integer,
    require_text,
)
from timetabling.linked_students import linked_section_components
from timetabling.models import Section, Solution, StudentRequest, TeacherBlock, UnfilledPeriod


@dataclass(frozen=True)
class ConstructionResult:
    solution: Solution
    evaluation: Evaluation


def construct(school: TimetableInput) -> ConstructionResult:
    """Create sections, place requested courses, and mark empty student periods as Any."""
    tables = school.tables
    offerings = {require_integer(r, "offering_id"): r for r in tables["course_offerings"]}
    periods = tuple(
        require_text(r, "period") for r in sorted(tables["periods"], key=lambda r: require_integer(r, "sort_order"))
    )
    semesters = tuple(require_text(r, "semester") for r in tables["semesters"])
    students = tuple(require_text(r, "student_id") for r in tables["students"])
    student_rows = {require_text(row, "student_id"): row for row in tables["students"]}
    teacher_limits = {require_text(r, "teacher"): require_integer(r, "sections_max") for r in tables["teachers"]}
    room_types = {require_text(r, "room"): require_text(r, "room_type") for r in tables["rooms"]}
    capacities = {require_text(r, "room_type"): require_integer(r, "seats_max") for r in tables["room_types"]}
    course_scores = {
        (require_text(r, "teacher"), require_text(r, "course")): require_integer(r, "teacher_course_score")
        for r in tables["teacher_course_preferences"]
    }
    room_scores = {
        (require_text(r, "teacher"), require_text(r, "course"), require_text(r, "room")): require_integer(
            r, "room_score"
        )
        for r in tables["teacher_room_preferences"]
    }
    blocked_teachers = {
        (require_text(r, "semester"), require_text(r, "teacher"), require_text(r, "period"))
        for r in tables["teacher_period_block_preferences"]
        if require_text(r, "preference_description").strip().casefold() == "required"
    }
    block_preferences = tables["teacher_period_block_preferences"]
    teacher_blocks = [
        TeacherBlock(
            require_text(row, "teacher"),
            require_text(row, "semester"),
            require_text(row, "period"),
            require_text(row, "block_reason"),
        )
        for row in block_preferences
        if require_text(row, "preference_description").strip().casefold() == "required"
    ]
    planning_load = Counter(
        (block.semester, block.period)
        for block in teacher_blocks
        if block.block_reason.strip().casefold() == "planning"
    )
    for teacher in teacher_limits:
        for semester in semesters:
            required_planning = [
                block
                for block in teacher_blocks
                if block.teacher == teacher
                and block.semester == semester
                and block.block_reason.strip().casefold() == "planning"
            ]
            if required_planning:
                continue
            unavailable = {
                block.period for block in teacher_blocks if block.teacher == teacher and block.semester == semester
            }
            scores = {
                require_text(row, "period"): require_integer(row, "teacher_period_block_score")
                for row in block_preferences
                if require_text(row, "teacher") == teacher
                and require_text(row, "semester") == semester
                and require_text(row, "block_reason").strip().casefold() == "planning"
            }
            options = [period for period in periods if period not in unavailable]
            planning = (
                min(options, key=lambda p: (-scores.get(p, 0), planning_load[(semester, p)], periods.index(p)))
                if options
                else None
            )
            teacher_blocks.append(TeacherBlock(teacher, semester, planning, "Planning"))
            planning_load[(semester, planning)] += 1
    blocked_teachers.update(
        (block.semester, block.teacher, block.period) for block in teacher_blocks if block.period is not None
    )
    blocked_rooms = {
        (require_text(r, "semester"), require_text(r, "room"), require_text(r, "period"))
        for r in tables["room_unavailability"]
    }

    probabilities: dict[int, float] = {}
    for row in tables["wishes"]:
        probability = row["wish_probability"]
        if isinstance(probability, bool) or not isinstance(probability, (int, float)):
            raise TypeError(f"Invalid wish probability {probability!r}")
        if not isfinite(probability) or not 0 <= probability <= 1:
            raise ValueError(f"Wish probability must be between 0 and 1, got {probability!r}")
        probabilities[require_integer(row, "wish_priority")] = float(probability)

    requests: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
    for row in tables["student_wishes"]:
        requests[(require_text(row, "student_id"), require_text(row, "semester"))].append(
            (require_integer(row, "wish_priority"), require_text(row, "course"))
        )
    conflict: dict[tuple[str, str, str], float] = defaultdict(float)
    for (_, semester), wishes in requests.items():
        for (priority_a, course_a), (priority_b, course_b) in combinations(wishes, 2):
            if course_a != course_b:
                first, second = sorted((course_a, course_b))
                conflict[(semester, first, second)] += probabilities[priority_a] * probabilities[priority_b]

    parents = {offering_id: offering_id for offering_id in offerings}

    def root(offering_id: int) -> int:
        while parents[offering_id] != offering_id:
            offering_id = parents[offering_id]
        return offering_id

    for left, right in linked_offering_pairs(offerings):
        parents[root(right)] = root(left)
    grouped: dict[int, list[int]] = defaultdict(list)
    for offering_id in offerings:
        grouped[root(offering_id)].append(offering_id)

    def teachers_for(group: list[int]) -> list[str]:
        return sorted(
            teacher
            for teacher in teacher_limits
            if all((teacher, require_text(offerings[oid], "course")) in course_scores for oid in group)
        )

    def room_options(teacher: str, oid: int, period: str) -> list[str]:
        row = offerings[oid]
        course, semester, room_type = (
            require_text(row, "course"),
            require_text(row, "semester"),
            require_text(row, "room_type"),
        )
        return sorted(
            (
                room
                for room, kind in room_types.items()
                if kind == room_type
                and (teacher, course, room) in room_scores
                and (semester, room, period) not in blocked_rooms
            ),
            key=lambda room: (-room_scores[(teacher, course, room)], room),
        )

    def candidate_count(group: list[int]) -> int:
        if len({require_text(offerings[oid], "semester") for oid in group}) != len(group):
            return 0
        return sum(
            1
            for teacher in teachers_for(group)
            for period in periods
            if all(
                (require_text(offerings[oid], "semester"), teacher, period) not in blocked_teachers
                and room_options(teacher, oid, period)
                for oid in group
            )
        )

    demand = Counter((semester, course) for (_, semester), wishes in requests.items() for _, course in wishes)
    groups = sorted(
        grouped.values(),
        key=lambda group: (
            candidate_count(group),
            -sum(
                demand[(require_text(offerings[oid], "semester"), require_text(offerings[oid], "course"))]
                for oid in group
            ),
            min(group),
        ),
    )
    occupied_teachers: set[tuple[str, str, str]] = set()
    occupied_rooms: set[tuple[str, str, str]] = set()
    teacher_load: Counter[tuple[str, str]] = Counter()
    scheduled_courses: dict[tuple[str, str], list[str]] = defaultdict(list)
    sections: list[Section] = []

    for group in groups:
        expected = {oid: require_integer(offerings[oid], "sections_expected") for oid in group}
        for number in range(1, max(expected.values(), default=0) + 1):
            active = [oid for oid in group if expected[oid] >= number]
            choices: list[tuple[float, int, int, str, int, tuple[str, ...]]] = []
            if len(active) == len(group) and len({require_text(offerings[oid], "semester") for oid in group}) == len(
                group
            ):
                for teacher in teachers_for(group):
                    for period_index, period in enumerate(periods):
                        selected_rooms: list[str] = []
                        for oid in group:
                            row = offerings[oid]
                            semester, course = require_text(row, "semester"), require_text(row, "course")
                            if (
                                (semester, teacher, period) in blocked_teachers
                                or (semester, teacher, period) in occupied_teachers
                                or teacher_load[(semester, teacher)] >= teacher_limits[teacher]
                            ):
                                break
                            available = [
                                room
                                for room in room_options(teacher, oid, period)
                                if (semester, room, period) not in occupied_rooms
                            ]
                            if not available:
                                break
                            selected_rooms.append(available[0])
                        else:
                            clash = 0.0
                            same_course = 0
                            preference = 0
                            for oid, room in zip(group, selected_rooms, strict=True):
                                row = offerings[oid]
                                semester, course = require_text(row, "semester"), require_text(row, "course")
                                for other in scheduled_courses[(semester, period)]:
                                    if other == course:
                                        same_course += 1
                                    else:
                                        first, second = sorted((course, other))
                                        clash += conflict[(semester, first, second)]
                                preference += course_scores[(teacher, course)] + room_scores[(teacher, course, room)]
                            choices.append(
                                (clash, same_course, -preference, teacher, period_index, tuple(selected_rooms))
                            )

            if choices:
                _, _, _, teacher, period_index, selected_rooms = min(choices)
                period = periods[period_index]
                for oid, room in zip(group, selected_rooms, strict=True):
                    row = offerings[oid]
                    semester, course = require_text(row, "semester"), require_text(row, "course")
                    sections.append(Section(f"{oid}-{number}", oid, semester, teacher, room, period))
                    occupied_teachers.add((semester, teacher, period))
                    occupied_rooms.add((semester, room, period))
                    teacher_load[(semester, teacher)] += 1
                    scheduled_courses[(semester, period)].append(course)
            else:
                for oid in active:
                    sections.append(Section(f"{oid}-{number}", oid, require_text(offerings[oid], "semester")))

    assigned_block_slots = {
        (block.semester, block.teacher, block.period) for block in teacher_blocks if block.period is not None
    }
    for row in block_preferences:
        if (
            require_text(row, "block_reason").strip().casefold() != "admin"
            or require_text(row, "preference_description").strip().casefold() == "required"
        ):
            continue
        teacher, semester, period = (
            require_text(row, "teacher"), require_text(row, "semester"), require_text(row, "period")
        )
        key = (semester, teacher, period)
        if key not in occupied_teachers and key not in assigned_block_slots:
            teacher_blocks.append(TeacherBlock(teacher, semester, period, require_text(row, "block_reason")))
            assigned_block_slots.add(key)

    sections_by_course: dict[tuple[str, str], list[int]] = defaultdict(list)
    for index, section in enumerate(sections):
        if section.teacher is not None and section.room is not None and section.period is not None:
            sections_by_course[(section.semester, require_text(offerings[section.offering_id], "course"))].append(index)
    enrollments: list[list[str]] = [[] for _ in sections]
    for student in students:
        for semester in semesters:
            assigned_periods: set[str] = set()
            for _, course in sorted(requests.get((student, semester), [])):
                eligible = []
                for index in sections_by_course[(semester, course)]:
                    section = sections[index]
                    room = section.room
                    if room is None:
                        raise ValueError(f"Placed section {section.section_id!r} has no room")
                    if (
                        section.period not in assigned_periods
                        and len(enrollments[index]) < capacities[room_types[room]]
                        and grade_allowed(student_rows[student], offerings[section.offering_id])
                    ):
                        eligible.append(index)
                if not eligible:
                    continue
                index = min(eligible, key=lambda i: (len(enrollments[i]), sections[i].section_id))
                enrollments[index].append(student)
                period = sections[index].period
                if period is None:
                    raise ValueError(f"Cannot assign a student to unplaced section {sections[index].section_id!r}")
                assigned_periods.add(period)
    section_indices = {section.section_id: index for index, section in enumerate(sections)}
    components = linked_section_components(offerings, sections)
    handled: set[tuple[str, ...]] = set()
    for section_id, component in components.items():
        if not component:
            enrollments[section_indices[section_id]].clear()
        elif component not in handled:
            common = set.intersection(*(set(enrollments[section_indices[sid]]) for sid in component))
            for sid in component:
                index = section_indices[sid]
                enrollments[index] = [student for student in enrollments[index] if student in common]
            handled.add(component)
    repeatable = course_repeatability(offerings)
    kept: set[tuple[str, str]] = set()
    processed: set[tuple[str, ...]] = set()
    for section in sections:
        component = components.get(section.section_id, (section.section_id,))
        if not component or component in processed:
            continue
        processed.add(component)
        indices = tuple(section_indices[sid] for sid in component)
        courses = {
            require_text(offerings[sections[index].offering_id], "course")
            for index in indices
            if not repeatable[require_text(offerings[sections[index].offering_id], "course")]
        }
        for student in tuple(enrollments[indices[0]]):
            if any((student, course) in kept for course in courses):
                for index in indices:
                    enrollments[index].remove(student)
            else:
                kept.update((student, course) for course in courses)
    final_sections = tuple(replace(section, student_ids=tuple(enrollments[i])) for i, section in enumerate(sections))
    fulfilled = {
        (student, section.semester, require_text(offerings[section.offering_id], "course"))
        for section in final_sections for student in section.student_ids
    }
    occupied = {
        (student, section.semester, section.period)
        for section in final_sections for student in section.student_ids
    }
    unmet = [
        StudentRequest(student, semester, course)
        for student in students for semester in semesters
        for _, course in sorted(requests.get((student, semester), ()))
        if (student, semester, course) not in fulfilled
    ]
    unfilled = [
        UnfilledPeriod(student, semester, period)
        for student in students for semester in semesters for period in periods
        if (student, semester, period) not in occupied
    ]
    solution = Solution(
        sections=final_sections,
        unmet_requests=tuple(unmet),
        unfilled_periods=tuple(unfilled),
        teacher_blocks=tuple(teacher_blocks),
    )
    return ConstructionResult(solution, evaluate(school, solution))
