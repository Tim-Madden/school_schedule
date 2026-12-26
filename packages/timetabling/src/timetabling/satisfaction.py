"""Aggregate schedule satisfaction without exposing individual student records."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from statistics import mean, pstdev

from timetabling.evaluation import Evaluation, evaluate
from timetabling.input import (
    TimetableInput,
    course_core_types,
    course_repeatability,
    elective_targets,
    placeholder_wish,
    require_integer,
    require_text,
)
from timetabling.models import Solution


@dataclass(frozen=True)
class Satisfaction:
    earned: int
    ideal: int

    @property
    def percent(self) -> float | None:
        return 100 * self.earned / self.ideal if self.ideal > 0 else None


@dataclass(frozen=True)
class ChoiceGroup:
    choices: tuple[str, ...] | None
    students: int
    population_percent: float
    average_satisfaction_percent: float | None


@dataclass(frozen=True)
class SatisfactionReport:
    overall: Satisfaction
    course: Satisfaction
    room: Satisfaction
    plan_admin: Satisfaction
    core: Satisfaction
    elective: Satisfaction
    elective_standard_deviation: float | None
    lowest_student_elective_percent: float | None
    no_elective_requirement_students: int
    annual_choices: tuple[ChoiceGroup, ...]
    evaluation: Evaluation
    mean_student_elective_percent: float | None = None
    lowest_student_count: int = 0

    def to_text(self) -> str:
        def percent(value: float | None) -> str:
            return "N/A" if value is None else f"{value:.1f}%"

        rows = [
            f"Overall Satisfaction: {percent(self.overall.percent)}",
            f"Course Satisfaction: {percent(self.course.percent)}",
            f"Room Satisfaction: {percent(self.room.percent)}",
            f"Plan / Admin Satisfaction: {percent(self.plan_admin.percent)}",
            f"Student Satisfaction (core): {percent(self.core.percent)}",
            f"Elective Course Satisfaction: {percent(self.elective.percent)}",
            f"Mean Student Elective Satisfaction: {percent(self.mean_student_elective_percent)}",
            f"Student Elective Fairness (population standard deviation): {percent(self.elective_standard_deviation)}",
            f"Lowest Student Elective Satisfaction: {percent(self.lowest_student_elective_percent)}",
            f"Students at Lowest Elective Satisfaction: {self.lowest_student_count}",
            f"Students without an elective ideal: {self.no_elective_requirement_students}",
            f"Checked hard violations: {len(self.evaluation.violations)}",
            f"Any record inconsistencies: {len(self.evaluation.record_issues)}",
            f"Unchecked rules: {', '.join(self.evaluation.unchecked_rules)}",
            "Student Annual Elective Satisfaction:",
        ]
        for group in self.annual_choices:
            label = ", ".join(group.choices) if group.choices is not None else "Other"
            if not label:
                label = "No electives received"
            bar = "#" * round(group.population_percent / 2.5)
            rows.append(
                f"  {label}: {bar} {group.population_percent:.1f}% "
                f"({group.students} students; average {percent(group.average_satisfaction_percent)})"
            )
        return "\n".join(rows)


def _annual_elective_totals(
    targets: Mapping[tuple[str, str], int],
    weights: Mapping[int, int],
    requests: Mapping[tuple[str, str, str], int],
    fulfilled: Mapping[tuple[str, str, str], int],
    core_types: Mapping[tuple[str, str], bool],
) -> tuple[Counter[str], Counter[str]]:
    earned: Counter[str] = Counter()
    ideal: Counter[str] = Counter()
    assigned: Counter[tuple[str, str]] = Counter()
    ideal_weights = sorted((weight for rank, weight in weights.items() if rank != 0), reverse=True)
    for key, count in fulfilled.items():
        if not core_types[(key[1], key[2])]:
            assigned[key[:2]] += count
            if key in requests and (rank := requests[key]) != 0:
                earned[key[0]] += weights[rank] * count
    for student, semester in targets.keys() | assigned.keys():
        count = max(targets.get((student, semester), 0), assigned[(student, semester)])
        ideal[student] += sum(ideal_weights[:count])
    return earned, ideal


def report_satisfaction(school: TimetableInput, solution: Solution) -> SatisfactionReport:
    """Report percentages; ranking and teacher blocks are separate from optimization scoring."""
    tables = school.tables
    required = (
        "students", "semesters", "student_semester", "student_wishes", "wishes", "course_offerings", "subjects",
        "teachers", "rooms", "periods", "teacher_course_preferences", "teacher_room_preferences",
        "teacher_period_block_preferences", "course_preference_scores", "preference_scores",
    )
    missing = [name for name in required if name not in tables]
    if missing:
        raise ValueError(f"Missing validated tables: {', '.join(missing)}")
    if solution.teacher_blocks is None:
        raise ValueError("Satisfaction reporting requires explicit teacher blocks")
    evaluation = evaluate(school, solution)
    students = tuple(require_text(row, "student_id") for row in tables["students"])
    semesters = tuple(require_text(row, "semester") for row in tables["semesters"])
    student_set = set(students)
    teachers = {require_text(row, "teacher") for row in tables["teachers"]}
    rooms = {require_text(row, "room") for row in tables["rooms"]}
    periods = {require_text(row, "period") for row in tables["periods"]}
    offerings = {require_integer(row, "offering_id"): row for row in tables["course_offerings"]}
    core_types = course_core_types(tables)
    any_rank, _ = placeholder_wish(tables["wishes"])
    wishes = {
        require_integer(row, "wish_priority"): (require_integer(row, "weight"), require_text(row, "wish_description"))
        for row in tables["wishes"]
    }
    elective_ranks = sorted(rank for rank in wishes if rank != 0)
    requirements: dict[tuple[str, str], int] = {}
    for row in tables["student_semester"]:
        key = (require_text(row, "student_id"), require_text(row, "semester"))
        count = require_integer(row, "elective_count")
        if key in requirements or count < 0 or count > len(elective_ranks):
            raise ValueError(f"Invalid or duplicate elective requirement for {key!r}")
        requirements[key] = count
    expected = {(student, semester) for student in students for semester in semesters}
    if set(requirements) != expected:
        raise ValueError("Student Semester must contain exactly one row for every student and semester")

    requests: dict[tuple[str, str, str], int] = {}
    ranks: set[tuple[str, str, int]] = set()
    for row in tables["student_wishes"]:
        key = (require_text(row, "student_id"), require_text(row, "semester"), require_text(row, "course"))
        rank = require_integer(row, "wish_priority")
        if key in requests or rank not in wishes or (rank != 0 and (*key[:2], rank) in ranks):
            raise ValueError(f"Invalid or duplicate student request: {key!r}")
        requests[key] = rank
        if rank != 0:
            ranks.add((*key[:2], rank))

    course_scores = {
        (require_text(row, "teacher"), require_text(row, "course")): require_integer(row, "teacher_course_score")
        for row in tables["teacher_course_preferences"]
    }
    room_scores = {
        (require_text(row, "teacher"), require_text(row, "course"), require_text(row, "room")):
        require_integer(row, "room_score") for row in tables["teacher_room_preferences"]
    }

    def maximum(table: str) -> int:
        scores = [
            require_integer(row, "score") for row in tables[table]
            if require_text(row, "preference_description").strip().casefold() != "required"
            and require_integer(row, "score") > 0
        ]
        if not scores:
            raise ValueError(f"{table} must include a positive non-required preference score")
        return max(scores)

    course_max = maximum("course_preference_scores")
    preference_max = maximum("preference_scores")
    course_total = room_total = 0
    course_ideal = room_ideal = 0
    required_courses = {
        (require_text(row, "teacher"), require_text(row, "course"))
        for row in tables["teacher_course_preferences"]
        if require_text(row, "preference_description").strip().casefold() == "required"
    }
    required_rooms = {
        (require_text(row, "teacher"), require_text(row, "course"), require_text(row, "room"))
        for row in tables["teacher_room_preferences"]
        if require_text(row, "preference_description").strip().casefold() == "required"
    }
    fulfilled: Counter[tuple[str, str, str]] = Counter()
    repeatable = course_repeatability(offerings)
    teaching_slots: set[tuple[str, str, str]] = set()
    for section in solution.sections:
        course_ideal += course_max
        room_ideal += preference_max
        if section.teacher is not None and section.period is not None:
            teaching_slots.add((section.semester, section.teacher, section.period))
        offering = offerings.get(section.offering_id)
        if offering is None or require_text(offering, "semester") != section.semester:
            continue
        course = require_text(offering, "course")
        if section.teacher in teachers and section.room in rooms and section.period in periods:
            course_key = (section.teacher, course)
            room_key = (section.teacher, course, section.room)
            if course_key in required_courses:
                course_ideal += 3 - course_max
                course_total += 3
            else:
                course_total += course_scores.get(course_key, 0)
            if room_key in required_rooms:
                room_ideal += 3 - preference_max
                room_total += 3
            else:
                room_total += room_scores.get(room_key, 0)
            for student in set(section.student_ids):
                key = (student, section.semester, course)
                if student in student_set:
                    if repeatable[course]:
                        fulfilled[key] += 1
                    else:
                        fulfilled[key] = 1

    block_counts = Counter(
        (block.semester, block.teacher, block.period) for block in solution.teacher_blocks if block.period is not None
    )
    blocks = {
        (block.semester, block.teacher, block.period, block.block_reason.strip().casefold())
        for block in solution.teacher_blocks if block.period in periods
    }

    def honored(semester: str, teacher: str, period: str, reason: str) -> bool:
        slot = (semester, teacher, period)
        return (
            (*slot, reason) in blocks and slot not in teaching_slots and block_counts[slot] == 1
        )

    block_preferences = tables["teacher_period_block_preferences"]
    required_blocks: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    optional_admin: list[tuple[str, str, str, int]] = []
    planning_scores: dict[tuple[str, str, str], int] = {}
    for row in block_preferences:
        semester, teacher, period = (
            require_text(row, "semester"), require_text(row, "teacher"), require_text(row, "period")
        )
        reason = require_text(row, "block_reason").strip().casefold()
        required_block = require_text(row, "preference_description").strip().casefold() == "required"
        if required_block:
            required_blocks[(semester, teacher)].append((period, reason))
        elif reason == "planning":
            planning_scores[(semester, teacher, period)] = require_integer(row, "teacher_period_block_score")
        elif reason == "admin":
            optional_admin.append((semester, teacher, period, require_integer(row, "teacher_period_block_score")))

    plan_earned = plan_ideal = 0
    for semester in semesters:
        for teacher in teachers:
            required_for_teacher = required_blocks[(semester, teacher)]
            required_planning = any(reason == "planning" for _, reason in required_for_teacher)
            for period, reason in required_for_teacher:
                plan_ideal += 3
                if honored(semester, teacher, period, reason):
                    plan_earned += 3
            if not required_planning:
                plan_ideal += preference_max
                assigned = [
                    block for block in solution.teacher_blocks
                    if block.semester == semester and block.teacher == teacher
                    and block.block_reason.strip().casefold() == "planning"
                    and block.period is not None and honored(semester, teacher, block.period, "planning")
                ]
                if len(assigned) == 1:
                    plan_earned += planning_scores.get((semester, teacher, assigned[0].period), 0)
    for semester, teacher, period, score in optional_admin:
        plan_ideal += preference_max
        if honored(semester, teacher, period, "admin"):
            plan_earned += score

    core_keys = {key for key, rank in requests.items() if rank == 0}
    core = Satisfaction(len(core_keys & fulfilled.keys()), len(core_keys))
    earned_by_student, ideal_by_student = _annual_elective_totals(
        elective_targets(requests, core_types), {rank: value[0] for rank, value in wishes.items()}, requests,
        fulfilled, core_types,
    )
    choices_by_student: dict[str, list[int]] = defaultdict(list)
    for key, count in fulfilled.items():
        rank = requests.get(key, any_rank)
        if not core_types[(key[1], key[2])] and rank != 0:
            choices_by_student[key[0]].extend([rank] * count)
    exact_ratios = {
        student: (Fraction(earned_by_student[student], ideal_by_student[student])
                  if ideal_by_student[student] > 0 else Fraction())
        for student in students
    }
    ratios = {student: 100 * float(ratio) for student, ratio in exact_ratios.items()}
    lowest_ratio = min(exact_ratios.values()) if exact_ratios else None
    groups: dict[tuple[int, ...], list[str]] = defaultdict(list)
    for student in students:
        groups[tuple(sorted(choices_by_student[student]))].append(student)
    ranked_groups = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))

    def group(choices: tuple[int, ...] | None, members: list[str]) -> ChoiceGroup:
        scores = [ratios[student] for student in members if student in ratios]
        return ChoiceGroup(
            None if choices is None else tuple(wishes[rank][1] for rank in choices),
            len(members), 100 * len(members) / len(students) if students else 0.0,
            mean(scores) if scores else None,
        )

    histogram = [group(choices, members) for choices, members in ranked_groups[:6]]
    if len(ranked_groups) > 6:
        histogram.append(group(None, [student for _, members in ranked_groups[6:] for student in members]))
    course = Satisfaction(course_total, course_ideal)
    room = Satisfaction(room_total, room_ideal)
    plan_admin = Satisfaction(plan_earned, plan_ideal)
    elective = Satisfaction(sum(earned_by_student.values()), sum(ideal_by_student.values()))
    return SatisfactionReport(
        Satisfaction(course.earned + room.earned + plan_admin.earned, course.ideal + room.ideal + plan_admin.ideal),
        course, room, plan_admin, core, elective,
        pstdev(ratios.values()) if ratios else None, min(ratios.values()) if ratios else None,
        sum(ideal_by_student[student] <= 0 for student in students), tuple(histogram), evaluation,
        mean(ratios.values()) if ratios else None,
        sum(ratio == lowest_ratio for ratio in exact_ratios.values()),
    )
