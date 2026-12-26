"""Seeded search over independently implemented timetable moves."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import exp, isfinite
from random import Random
from time import monotonic
from typing import Literal

from timetabling.evaluation import Evaluation
from timetabling.input import (
    TimetableInput,
    course_core_types,
    course_repeatability,
    placeholder_wish,
    require_integer,
    require_text,
)
from timetabling.models import Section, Solution
from timetabling.moves import TimetableState, _Undo

Algorithm = Literal["descent", "annealing", "ils", "annealing_ils"]


@dataclass(frozen=True)
class SearchConfig:
    algorithm: Algorithm = "descent"
    seed: int = 0
    max_iterations: int = 1000
    time_limit_seconds: float | None = 10.0
    teacher_weight: float = 1.0
    temperature: float = 10.0
    cooling: float = 0.995
    reheat_after: int = 200
    stagnation_limit: int = 100
    perturbation_steps: int = 3

    def __post_init__(self) -> None:
        if self.algorithm not in ("descent", "annealing", "ils", "annealing_ils"):
            raise ValueError(f"Unknown search algorithm {self.algorithm!r}")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise TypeError("seed must be an integer")
        for name in ("max_iterations", "reheat_after", "stagnation_limit", "perturbation_steps"):
            value = getattr(self, name)
            minimum = 0 if name == "max_iterations" else 1
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer")
            if value < minimum:
                raise ValueError(f"{name} must be at least {minimum}")
        if self.time_limit_seconds is not None and (
            not isfinite(self.time_limit_seconds) or self.time_limit_seconds <= 0
        ):
            raise ValueError("time_limit_seconds must be finite and positive, or None")
        if not isfinite(self.teacher_weight) or self.teacher_weight < 0:
            raise ValueError("teacher_weight must be finite and nonnegative")
        if not isfinite(self.temperature) or self.temperature <= 0:
            raise ValueError("temperature must be finite and positive")
        if not isfinite(self.cooling) or not 0 < self.cooling <= 1:
            raise ValueError("cooling must be in (0, 1]")


@dataclass(frozen=True)
class SearchResult:
    solution: Solution
    evaluation: Evaluation
    teacher_points: int
    soft_score: float
    iterations: int
    termination: str
    config: SearchConfig


class _SearchData:
    def __init__(self, school: TimetableInput, solution: Solution) -> None:
        tables = school.tables
        self.offerings = {require_integer(row, "offering_id"): row for row in tables["course_offerings"]}
        self.repeatable = course_repeatability(self.offerings)
        self.core_types = course_core_types(tables)
        _, self.placeholder_weight = placeholder_wish(tables["wishes"])
        self.students = tuple(require_text(row, "student_id") for row in tables["students"])
        self.periods = tuple(require_text(row, "period") for row in tables["periods"])
        self.rooms = tuple(require_text(row, "room") for row in tables["rooms"])
        self.teachers = {require_text(row, "teacher") for row in tables["teachers"]}
        self.room_set = set(self.rooms)
        self.period_set = set(self.periods)
        self.course_scores = {
            (require_text(row, "teacher"), require_text(row, "course")): require_integer(row, "teacher_course_score")
            for row in tables["teacher_course_preferences"]
        }
        self.room_scores = {
            (require_text(row, "teacher"), require_text(row, "course"), require_text(row, "room")): require_integer(
                row, "room_score"
            )
            for row in tables["teacher_room_preferences"]
        }
        self.rooms_by_teacher_course: dict[tuple[str, str], list[str]] = defaultdict(list)
        for teacher, course, room in self.room_scores:
            self.rooms_by_teacher_course[(teacher, course)].append(room)
        for values in self.rooms_by_teacher_course.values():
            values.sort()
        self.teachers_by_course: dict[str, list[str]] = defaultdict(list)
        for teacher, course in self.course_scores:
            self.teachers_by_course[course].append(teacher)
        for values in self.teachers_by_course.values():
            values.sort()
        self.requests = tuple(
            (require_text(row, "student_id"), require_text(row, "semester"), require_text(row, "course"))
            for row in tables["student_wishes"]
        )
        self.section_ids = tuple(section.section_id for section in solution.sections)
        self.by_semester: dict[str, list[str]] = defaultdict(list)
        self.by_course: dict[tuple[str, str], list[str]] = defaultdict(list)
        for section in solution.sections:
            self.by_semester[section.semester].append(section.section_id)
            offering = self.offerings.get(section.offering_id)
            if offering is not None and require_text(offering, "semester") == section.semester:
                self.by_course[(section.semester, require_text(offering, "course"))].append(section.section_id)

    def placed(self, section: Section) -> bool:
        return section.teacher in self.teachers and section.room in self.room_set and section.period in self.period_set

    def teacher_points(self, section: Section) -> int:
        offering = self.offerings.get(section.offering_id)
        if offering is None or require_text(offering, "semester") != section.semester or not self.placed(section):
            return 0
        assert section.teacher is not None and section.room is not None
        course = require_text(offering, "course")
        return self.course_scores.get((section.teacher, course), 0) + self.room_scores.get(
            (section.teacher, course, section.room), 0
        )

    def propose(self, state: TimetableState, rng: Random) -> _Undo | None:
        if not self.section_ids:
            return None
        for _ in range(24):
            section = state.section(rng.choice(self.section_ids))
            choice = rng.randrange(5)
            if choice == 0:
                offering = self.offerings.get(section.offering_id)
                if rng.randrange(2) == 0 and self.periods:
                    period = rng.choice(self.periods)
                    if period != section.period:
                        return state.move_section(section.section_id, period=period)
                elif offering is not None and section.teacher is not None:
                    course = require_text(offering, "course")
                    candidates = self.rooms_by_teacher_course.get((section.teacher, course), ())
                    candidates = [room for room in candidates if room != section.room and room in self.room_set]
                    if candidates:
                        return state.move_section(section.section_id, room=rng.choice(candidates))
            elif choice == 1:
                offering = self.offerings.get(section.offering_id)
                if offering is not None:
                    candidates = self.teachers_by_course.get(require_text(offering, "course"), ())
                    candidates = [teacher for teacher in candidates if teacher != section.teacher]
                    if candidates:
                        return state.change_teacher(section.section_id, rng.choice(candidates))
            elif choice == 2 and self.placed(section):
                candidates = self.by_semester[section.semester]
                other = state.section(rng.choice(candidates))
                if (
                    other.section_id != section.section_id
                    and self.placed(other)
                    and (section.period, section.room) != (other.period, other.room)
                ):
                    return state.swap_sections(section.section_id, other.section_id)
            elif choice == 3 and (self.requests or (self.placeholder_weight > 0 and self.students)):
                use_placeholder = self.placeholder_weight > 0 and bool(self.students) and (
                    not self.requests or rng.randrange(2) == 0
                )
                if use_placeholder:
                    offering = self.offerings.get(section.offering_id)
                    if offering is None or require_text(offering, "semester") != section.semester:
                        continue
                    semester, course = section.semester, require_text(offering, "course")
                    if self.core_types[(semester, course)]:
                        continue
                    student, target = rng.choice(self.students), section
                else:
                    student, semester, course = rng.choice(self.requests)
                    candidates = self.by_course.get((semester, course), ())
                    if not candidates:
                        continue
                    target = state.section(rng.choice(candidates))
                if not self.placed(target):
                    continue
                enrolled = state.student_sections(student, semester)
                same = [
                    item
                    for item in enrolled
                    if item.offering_id in self.offerings
                    and require_text(self.offerings[item.offering_id], "course") == course
                ]
                if (same and self.repeatable[course] and student not in target.student_ids
                        and all(item.period != target.period for item in enrolled)):
                    return state.assign_student(student, target.section_id)
                if len(same) == 1 and same[0].section_id != target.section_id:
                    if (
                        same[0].student_ids.count(student) == 1
                        and student not in target.student_ids
                        and require_text(self.offerings[same[0].offering_id], "semester") == semester
                    ):
                        return state.reassign_student(student, same[0].section_id, target.section_id)
                elif not same:
                    conflicts = [item for item in enrolled if item.period == target.period]
                    if len(conflicts) == 1 and conflicts[0].student_ids.count(student) == 1:
                        return state.change_student_course(student, conflicts[0].section_id, target.section_id)
                    if not conflicts:
                        return state.assign_student(student, target.section_id)
            elif choice == 4 and section.student_ids:
                student = rng.choice(section.student_ids)
                if section.student_ids.count(student) == 1:
                    return state.remove_student(student, section.section_id)
        return None


def search(school: TimetableInput, initial: Solution, config: SearchConfig | None = None) -> SearchResult:
    """Search for fewer hard violations, then a larger weighted soft score."""
    config = config if config is not None else SearchConfig()
    if initial.teacher_blocks is None:
        raise ValueError("Search requires explicit teacher blocks; start from a constructed solution")
    deadline = None if config.time_limit_seconds is None else monotonic() + config.time_limit_seconds
    rng = Random(config.seed)
    state = TimetableState(school, initial)
    data = _SearchData(school, initial)
    teacher_points = sum(data.teacher_points(section) for section in state.sections)
    current = state.evaluation

    def quality(evaluation: Evaluation, points: int) -> tuple[int, float]:
        soft = evaluation.earned_points + config.teacher_weight * points
        if not isfinite(soft):
            raise ValueError("Weighted soft score is not finite")
        return len(evaluation.violations), soft

    current_quality = quality(current, teacher_points)
    best_solution, best_evaluation = initial, current
    best_points, best_quality = teacher_points, current_quality
    iterations = 0
    termination = "iteration_limit"
    temperature = config.temperature
    stale = 0
    perturb_remaining = 0

    while iterations < config.max_iterations:
        if deadline is not None and monotonic() >= deadline:
            termination = "time_limit"
            break
        phase = config.algorithm
        if phase == "annealing_ils":
            phase = "annealing" if iterations < config.max_iterations // 2 else "ils"
        token = data.propose(state, rng)
        if token is None:
            termination = "no_sampled_move"
            break
        iterations += 1
        candidate = state.evaluation
        candidate_points = teacher_points + sum(
            data.teacher_points(state.section(old.section_id)) - data.teacher_points(old) for old in token.sections
        )
        candidate_quality = quality(candidate, candidate_points)
        hard, soft = current_quality
        next_hard, next_soft = candidate_quality
        improved = next_hard < hard or (next_hard == hard and next_soft > soft)
        finished_perturbation = False
        if phase == "ils" and perturb_remaining:
            accept = True
            perturb_remaining -= 1
            finished_perturbation = perturb_remaining == 0
        elif phase == "annealing" and next_hard == hard and not improved:
            accept = rng.random() < exp((next_soft - soft) / temperature)
        else:
            accept = improved
        if accept:
            state.accept(token)
            current, teacher_points, current_quality = candidate, candidate_points, candidate_quality
            if next_hard < best_quality[0] or (next_hard == best_quality[0] and next_soft > best_quality[1]):
                best_solution, best_evaluation = state.solution, candidate
                best_points, best_quality = candidate_points, candidate_quality
                stale = 0
            else:
                stale += 1
        else:
            state.undo(token)
            stale += 1

        if phase == "annealing":
            temperature *= config.cooling
            if stale >= config.reheat_after or temperature < 1e-12:
                temperature, stale = config.temperature, 0
        elif finished_perturbation:
            stale = 0
        elif phase == "ils" and not perturb_remaining and stale >= config.stagnation_limit:
            state = TimetableState(school, best_solution)
            current, teacher_points, current_quality = best_evaluation, best_points, best_quality
            stale, perturb_remaining = 0, config.perturbation_steps

    return SearchResult(best_solution, best_evaluation, best_points, best_quality[1], iterations, termination, config)
