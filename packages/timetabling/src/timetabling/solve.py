"""Two-phase constraint-based scheduling with best-effort student requirements."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from math import isfinite
from time import monotonic, perf_counter
from typing import TYPE_CHECKING

from timetabling.construct import construct
from timetabling.evaluation import Evaluation, evaluate
from timetabling.input import (
    TimetableInput,
    course_core_types,
    course_repeatability,
    grade_allowed,
    linked_offering_pairs,
    linked_elective_requests,
    placeholder_wish,
    require_integer,
    require_text,
)
from timetabling.linked_students import linked_section_components
from timetabling.models import Section, Solution, StudentRequest, TeacherBlock, UnfilledPeriod

if TYPE_CHECKING:
    from ortools.sat.python import cp_model


@dataclass(frozen=True)
class SolveConfig:
    master_seconds: float = 60.0
    student_seconds: float = 30.0
    seed: int = 0
    workers: int = 8
    feedback_rounds: int = 1
    feedback_seconds: float = 30.0
    joint_seconds: float = 30.0
    joint_courses: int = 6
    joint_rounds: int = 3
    joint_students: int = 20
    joint_fairness: bool = True
    joint_resource_courses: int = 0
    staged_placeholders: bool = False

    def __post_init__(self) -> None:
        for value in (self.master_seconds, self.student_seconds, self.feedback_seconds):
            if not isfinite(value) or value <= 0:
                raise ValueError("Phase time limits must be finite and positive")
        if not isfinite(self.joint_seconds) or self.joint_seconds < 0:
            raise ValueError("joint_seconds must be finite and nonnegative")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int) or not 0 <= self.seed < 2**31:
            raise ValueError("seed must be an integer from 0 to 2**31 - 1")
        if isinstance(self.workers, bool) or not isinstance(self.workers, int) or self.workers < 1:
            raise ValueError("workers must be a positive integer")
        if isinstance(self.feedback_rounds, bool) or not isinstance(self.feedback_rounds, int) or self.feedback_rounds < 0:
            raise ValueError("feedback_rounds must be a nonnegative integer")
        for name in ("joint_courses", "joint_resource_courses"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")
        for name in ("joint_rounds", "joint_students"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if not isinstance(self.joint_fairness, bool):
            raise TypeError("joint_fairness must be a boolean")
        if not isinstance(self.staged_placeholders, bool):
            raise TypeError("staged_placeholders must be a boolean")


@dataclass(frozen=True)
class OptimizationPhase:
    name: str
    status: str
    objective: float | None = None
    bound: float | None = None


@dataclass(frozen=True)
class SolveTimings:
    construction_seconds: float
    master_seconds: float
    student_seconds: float
    feedback_seconds: float | None
    joint_seconds: float | None
    total_seconds: float


@dataclass(frozen=True)
class SolveResult:
    solution: Solution
    evaluation: Evaluation
    master_status: str
    student_status: str
    used_greedy_students: bool
    used_baseline: bool
    missing_core_requests: int
    core_shortfall: int
    elective_shortfall: int
    feedback_attempts: int = 0
    feedback_improvements: int = 0
    feedback_status: str = "disabled"
    joint_phases: tuple[OptimizationPhase, ...] = ()
    used_joint: bool = False
    joint_scope: str = "disabled"
    phase_reports: tuple[OptimizationPhase, ...] = ()
    timings: SolveTimings | None = field(default=None, compare=False)
    joint_attempts: int = 0
    joint_improvements: int = 0

    @property
    def checked_requirements_met(self) -> bool:
        """Confirmed checks and student deficits pass, not necessarily every school rule."""
        return (
            self.evaluation.confirmed_checks_passed
            and not self.evaluation.record_issues
            and self.missing_core_requests == 0
            and self.core_shortfall == 0
            and self.elective_shortfall == 0
        )


def _solver(seconds: float, seed: int, workers: int) -> cp_model.CpSolver:
    from ortools.sat.python import cp_model

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_search_workers = workers
    solver.parameters.random_seed = seed
    return solver


def _master(
    school: TimetableInput,
    initial: Solution,
    config: SolveConfig,
    *,
    feedback: Mapping[tuple[str, str, str], int] | None = None,
    joint_phases: list[OptimizationPhase] | None = None,
    joint_courses: frozenset[tuple[str, str]] | None = None,
    joint_students: frozenset[str] | None = None,
    phase_reports: list[OptimizationPhase] | None = None,
    phase_prefix: str = "master",
) -> tuple[Solution, str]:
    from ortools.sat.python import cp_model

    deadline = monotonic() + config.master_seconds
    tables = school.tables
    offerings = {require_integer(row, "offering_id"): row for row in tables["course_offerings"]}
    periods = tuple(require_text(row, "period") for row in tables["periods"])
    semesters = tuple(require_text(row, "semester") for row in tables["semesters"])
    teachers = {require_text(row, "teacher"): require_integer(row, "sections_max") for row in tables["teachers"]}
    room_types = {require_text(row, "room"): require_text(row, "room_type") for row in tables["rooms"]}
    teacher_courses = {
        (require_text(row, "teacher"), require_text(row, "course")) for row in tables["teacher_course_preferences"]
    }
    rooms_by_course: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for row in tables["teacher_room_preferences"]:
        teacher, course, room = require_text(row, "teacher"), require_text(row, "course"), require_text(row, "room")
        if (teacher, course) in teacher_courses and teacher in teachers and room in room_types:
            rooms_by_course[course].append((teacher, room))
    unavailable_rooms = {
        (require_text(row, "semester"), require_text(row, "room"), require_text(row, "period"))
        for row in tables["room_unavailability"]
    }
    preferences = tables["teacher_period_block_preferences"]
    required = tuple(
        TeacherBlock(
            require_text(row, "teacher"), require_text(row, "semester"),
            require_text(row, "period"), require_text(row, "block_reason"),
        )
        for row in preferences if require_text(row, "preference_description").strip().casefold() == "required"
    )
    required_slots = {(b.semester, b.teacher, b.period) for b in required}
    required_nonplanning = {
        (b.semester, b.teacher, b.period) for b in required if b.block_reason.strip().casefold() != "planning"
    }
    model = cp_model.CpModel()
    planning: dict[tuple[str, str, str], cp_model.IntVar] = {}
    initial_blocks = {
        (b.semester, b.teacher, b.period) for b in initial.teacher_blocks or ()
        if b.block_reason.strip().casefold() == "planning"
    }
    for semester in semesters:
        for teacher in teachers:
            choices = []
            for period in periods:
                if (semester, teacher, period) in required_nonplanning:
                    continue
                variable = model.NewBoolVar(f"planning_{len(planning)}")
                planning[(semester, teacher, period)] = variable
                choices.append(variable)
                model.AddHint(variable, int((semester, teacher, period) in initial_blocks))
            model.AddExactlyOne(choices)
    for block in required:
        if block.block_reason.strip().casefold() == "planning":
            key = (block.semester, block.teacher, block.period)
            if key not in planning:
                return initial, "INVALID_REQUIRED_BLOCKS"
            model.Add(planning[key] == 1)

    teacher_slots: dict[tuple[str, str, str], list[cp_model.IntVar]] = defaultdict(list)
    room_slots: dict[tuple[str, str, str], list[cp_model.IntVar]] = defaultdict(list)
    loads: dict[tuple[str, str], list[cp_model.IntVar]] = defaultdict(list)
    linked_slots: dict[tuple[int, str, str], list[cp_model.IntVar]] = defaultdict(list)
    options: list[list[tuple[cp_model.IntVar, str, str, str]]] = []
    unplaced: list[cp_model.IntVar] = []
    for index, section in enumerate(initial.sections):
        offering = offerings.get(section.offering_id)
        choices = []
        if offering is not None and require_text(offering, "semester") == section.semester:
            course = require_text(offering, "course")
            room_type = require_text(offering, "room_type")
            for teacher, room in sorted(rooms_by_course[course]):
                if room_types[room] != room_type:
                    continue
                for period in periods:
                    if (joint_phases is not None and joint_courses is not None
                            and (section.semester, course) not in joint_courses
                            and (teacher, room, period) != (section.teacher, section.room, section.period)):
                        continue
                    slot = (section.semester, teacher, period)
                    if slot in required_slots or (section.semester, room, period) in unavailable_rooms:
                        continue
                    variable = model.NewBoolVar(f"section_{index}_{len(choices)}")
                    choices.append((variable, teacher, room, period))
                    teacher_slots[slot].append(variable)
                    room_slots[(section.semester, room, period)].append(variable)
                    loads[(section.semester, teacher)].append(variable)
                    linked_slots[(section.offering_id, teacher, period)].append(variable)
                    model.AddHint(variable, int((teacher, room, period) == (section.teacher, section.room, section.period)))
        missing = model.NewBoolVar(f"unplaced_{index}")
        model.AddExactlyOne([entry[0] for entry in choices] + [missing])
        model.AddHint(missing, int(not any((t, r, p) == (section.teacher, section.room, section.period)
                                           for _, t, r, p in choices)))
        options.append(choices)
        unplaced.append(missing)
    for slot, variables in teacher_slots.items():
        model.Add(sum(variables) + planning.get(slot, 0) <= 1)
    for variables in room_slots.values():
        model.AddAtMostOne(variables)
    for (_, teacher), variables in loads.items():
        model.Add(sum(variables) <= teachers[teacher])
    pairs = linked_offering_pairs(offerings)
    mismatches = []
    for left, right in pairs:
        mismatch = model.NewBoolVar(f"link_{left}_{right}")
        mismatches.append(mismatch)
        if joint_phases is None:
            model.AddHint(mismatch, 1)
        else:
            placements = [
                Counter((section.teacher, section.period) for section in initial.sections
                        if section.offering_id == offering and section.teacher is not None
                        and section.room is not None and section.period is not None)
                for offering in (left, right)
            ]
            model.AddHint(mismatch, int(placements[0] != placements[1]))
        keys = {(teacher, period) for offering, teacher, period in linked_slots if offering in (left, right)}
        for teacher, period in keys:
            model.Add(
                sum(linked_slots.get((left, teacher, period), ()))
                == sum(linked_slots.get((right, teacher, period), ()))
            ).OnlyEnforceIf(mismatch.Not())
    model.Minimize((len(pairs) + 1) * sum(unplaced) + sum(mismatches))
    remaining = max(0.001, deadline - monotonic())
    solver = _solver(remaining, config.seed, config.workers)
    status = solver.Solve(model)
    name = solver.StatusName(status)
    if joint_phases is not None:
        joint_phases.append(OptimizationPhase(
            "placement", name,
            solver.ObjectiveValue() if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
            solver.BestObjectiveBound() if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
        ))
    elif phase_reports is not None:
        phase_reports.append(OptimizationPhase(
            f"{phase_prefix}_placement", name,
            solver.ObjectiveValue() if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
            solver.BestObjectiveBound() if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
        ))
    if status == cp_model.MODEL_INVALID:
        raise ValueError(f"Invalid master scheduling model: {model.Validate()}")
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return initial, name
    remaining = deadline - monotonic()
    joint_enrollments: dict[int, list[str]] | None = None
    if joint_phases is not None and remaining > 0.1:
        from timetabling.joint import refine_joint

        refined_joint = refine_joint(
            school, initial, model, solver, options, unplaced, planning, mismatches, pairs,
            remaining, config.seed, config.workers, joint_phases, joint_courses, joint_students,
            config.joint_fairness,
        )
        if refined_joint is None:
            return initial, "JOINT_NO_SOLUTION"
        solver, name, joint_enrollments = refined_joint
    elif joint_phases is not None:
        joint_phases.append(OptimizationPhase("joint_model", "TIME_LIMIT"))
        return initial, "JOINT_NO_SOLUTION"
    elif remaining > 0.1:
        refined = _refine_master(
            school, initial, model, solver, options, unplaced, planning, mismatches, pairs,
            remaining, config.seed, config.workers, feedback, phase_reports, phase_prefix,
        )
        if refined is not None:
            solver, name = refined
    blocks = list(required)
    blocks.extend(
        TeacherBlock(teacher, semester, period, "Planning")
        for (semester, teacher, period), variable in planning.items()
        if solver.Value(variable) and (semester, teacher, period) not in required_slots
    )
    sections = []
    for section, choices in zip(initial.sections, options, strict=True):
        chosen = next(((teacher, room, period) for variable, teacher, room, period in choices if solver.Value(variable)),
                      None)
        if chosen is None:
            sections.append(replace(section, teacher=None, room=None, period=None, student_ids=()))
        else:
            teacher, room, period = chosen
            sections.append(replace(section, teacher=teacher, room=room, period=period, student_ids=()))
    used = {(b.semester, b.teacher, b.period) for b in blocks}
    used.update((section.semester, section.teacher, section.period) for section in sections if section.teacher is not None)
    for row in preferences:
        if (
            require_text(row, "block_reason").strip().casefold() == "admin"
            and require_text(row, "preference_description").strip().casefold() != "required"
        ):
            teacher, semester, period = (
                require_text(row, "teacher"), require_text(row, "semester"), require_text(row, "period")
            )
            if (semester, teacher, period) not in used:
                blocks.append(TeacherBlock(teacher, semester, period, require_text(row, "block_reason")))
                used.add((semester, teacher, period))
    if joint_enrollments is None:
        return Solution(tuple(sections), teacher_blocks=tuple(blocks)), name
    sections = [
        replace(section, student_ids=tuple(joint_enrollments.get(index, ())))
        for index, section in enumerate(sections)
    ]
    fulfilled = {
        (student, section.semester, require_text(offerings[section.offering_id], "course"))
        for section in sections for student in section.student_ids
    }
    unmet = tuple(
        StudentRequest(require_text(row, "student_id"), require_text(row, "semester"), require_text(row, "course"))
        for row in tables["student_wishes"]
        if (require_text(row, "student_id"), require_text(row, "semester"), require_text(row, "course")) not in fulfilled
    )
    occupied = {
        (student, section.semester, section.period)
        for section in sections for student in section.student_ids
    }
    unfilled = tuple(
        UnfilledPeriod(student, semester, period)
        for student in (require_text(row, "student_id") for row in tables["students"])
        for semester in semesters for period in periods if (student, semester, period) not in occupied
    )
    return Solution(tuple(sections), unmet, unfilled, tuple(blocks)), name


def _refine_master(
    school: TimetableInput,
    initial: Solution,
    model: cp_model.CpModel,
    incumbent: cp_model.CpSolver,
    options: list[list[tuple[cp_model.IntVar, str, str, str]]],
    unplaced: list[cp_model.IntVar],
    planning: dict[tuple[str, str, str], cp_model.IntVar],
    mismatches: list[cp_model.IntVar],
    pairs: tuple[tuple[int, int], ...],
    seconds: float,
    seed: int,
    workers: int,
    feedback: Mapping[tuple[str, str, str], int] | None,
    phase_reports: list[OptimizationPhase] | None,
    phase_prefix: str,
) -> tuple[cp_model.CpSolver, str] | None:
    from ortools.sat.python import cp_model

    start = monotonic()
    offerings = {require_integer(row, "offering_id"): row for row in school.tables["course_offerings"]}
    requested_by_student: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in school.tables["student_wishes"]:
        if require_integer(row, "wish_priority") == 0:
            key = (require_text(row, "student_id"), require_text(row, "semester"))
            requested_by_student[key].add(require_text(row, "course"))
    cohorts = Counter(
        (semester, tuple(sorted(courses))) for (_, semester), courses in requested_by_student.items()
    )
    if not cohorts and not feedback:
        return None
    core_courses = {(semester, course) for semester, courses in cohorts for course in courses}
    for semester, first, second in feedback or ():
        core_courses.update(((semester, first), (semester, second)))
    period_options: dict[tuple[str, str, str], list[cp_model.IntVar]] = defaultdict(list)
    for section, choices in zip(initial.sections, options, strict=True):
        offering = offerings.get(section.offering_id)
        if offering is None or require_text(offering, "semester") != section.semester:
            continue
        course = require_text(offering, "course")
        if (section.semester, course) in core_courses:
            for variable, _, _, period in choices:
                period_options[(section.semester, course, period)].append(variable)
    best_cost = (len(pairs) + 1) * sum(incumbent.Value(variable) for variable in unplaced)
    best_cost += sum(incumbent.Value(variable) for variable in mismatches)
    model.Add((len(pairs) + 1) * sum(unplaced) + sum(mismatches) <= best_cost)
    model.ClearHints()
    for choices in options:
        for variable, _, _, _ in choices:
            model.AddHint(variable, incumbent.Value(variable))
    for variable in (*unplaced, *planning.values(), *mismatches):
        model.AddHint(variable, incumbent.Value(variable))
    available: dict[tuple[str, str, str], cp_model.IntVar] = {}
    available_incumbent: set[tuple[str, str, str]] = set()
    for key, variables in period_options.items():
        variable = model.NewBoolVar(f"course_period_{len(available)}")
        model.Add(sum(variables) >= variable)
        model.Add(sum(variables) <= len(variables) * variable)
        active = int(any(incumbent.Value(item) for item in variables))
        model.AddHint(variable, active)
        if active:
            available_incumbent.add(key)
        available[key] = variable
    Cohort = tuple[str, tuple[str, ...]]
    Request = tuple[Cohort, str]
    proxies: list[tuple[cp_model.IntVar, int]] = []
    cohort_slots: dict[tuple[Cohort, str], list[cp_model.IntVar]] = defaultdict(list)
    proxy_by_request: dict[Request, list[tuple[str, cp_model.IntVar]]] = defaultdict(list)
    for cohort, size in cohorts.items():
        semester, courses = cohort
        for course in courses:
            choices = []
            for period in (require_text(row, "period") for row in school.tables["periods"]):
                slot = (semester, course, period)
                if slot not in available:
                    continue
                variable = model.NewBoolVar(f"core_slot_{len(proxies)}")
                model.Add(variable <= available[slot])
                choices.append(variable)
                proxies.append((variable, size))
                proxy_by_request[(cohort, course)].append((period, variable))
                cohort_slots[(cohort, period)].append(variable)
            model.AddAtMostOne(choices)
    for choices in cohort_slots.values():
        model.AddAtMostOne(choices)
    matched: dict[tuple[Cohort, str], Request] = {}
    selected: dict[Request, str] = {}

    def assign(request: Request, seen: set[str]) -> bool:
        cohort, course = request
        semester, _ = cohort
        for period, _ in proxy_by_request[request]:
            if period in seen or (semester, course, period) not in available_incumbent:
                continue
            seen.add(period)
            slot = (cohort, period)
            previous = matched.get(slot)
            if previous is None or assign(previous, seen):
                matched[slot] = request
                selected[request] = period
                return True
        return False

    for cohort in cohorts:
        for course in cohort[1]:
            assign((cohort, course), set())
    for request, choices in proxy_by_request.items():
        for period, variable in choices:
            model.AddHint(variable, int(selected.get(request) == period))
    overlaps: list[tuple[cp_model.IntVar, int, int]] = []
    for (semester, first, second), weight in (feedback or {}).items():
        if weight <= 0 or first == second:
            raise ValueError("Feedback weights must be positive and refer to different courses")
        for row in school.tables["periods"]:
            period = require_text(row, "period")
            first_slot, second_slot = (semester, first, period), (semester, second, period)
            if first_slot not in available or second_slot not in available:
                continue
            variable = model.NewBoolVar(f"feedback_overlap_{len(overlaps)}")
            model.Add(variable <= available[first_slot])
            model.Add(variable <= available[second_slot])
            model.Add(variable >= available[first_slot] + available[second_slot] - 1)
            active = int(first_slot in available_incumbent and second_slot in available_incumbent)
            model.AddHint(variable, active)
            overlaps.append((variable, weight, active))
    overlap_bound = sum(weight for _, weight, _ in overlaps)
    core_weight = overlap_bound + 1
    if core_weight * sum(size for _, size in proxies) + overlap_bound >= 2**62:
        raise ValueError("Master feedback exceeds the supported optimization range")
    model.Maximize(
        core_weight * sum(variable * size for variable, size in proxies)
        - sum(variable * weight for variable, weight, _ in overlaps)
    )
    remaining = seconds - (monotonic() - start)
    if remaining <= 0.1:
        return None
    solver = _solver(remaining, seed, workers)
    status = solver.Solve(model)
    if phase_reports is not None:
        phase_reports.append(OptimizationPhase(
            f"{phase_prefix}_refinement", solver.StatusName(status),
            solver.ObjectiveValue() if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
            solver.BestObjectiveBound() if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None,
        ))
    if status == cp_model.MODEL_INVALID:
        raise ValueError(f"Invalid master refinement model: {model.Validate()}")
    incumbent_score = sum(cohorts[cohort] for cohort, _ in selected)
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        candidate_quality = (
            sum(solver.Value(variable) * size for variable, size in proxies),
            -sum(solver.Value(variable) * weight for variable, weight, _ in overlaps),
        )
        incumbent_quality = (incumbent_score, -sum(weight * active for _, weight, active in overlaps))
        if candidate_quality >= incumbent_quality:
            return solver, solver.StatusName(status)
    return None


def _students(
    school: TimetableInput,
    master: Solution,
    config: SolveConfig,
    *,
    preserve_core: frozenset[tuple[str, str, str]] = frozenset(),
    phase_reports: list[OptimizationPhase] | None = None,
    phase_prefix: str = "student",
) -> tuple[Solution, str, bool]:
    _, any_weight = placeholder_wish(school.tables["wishes"])
    if not config.staged_placeholders or any_weight <= 0:
        return _students_once(
            school, master, config, preserve_core=preserve_core,
            phase_reports=phase_reports, phase_prefix=phase_prefix,
        )
    started = monotonic()
    requested, status, used_greedy = _students_once(
        school, master, replace(config, student_seconds=config.student_seconds * 0.65),
        preserve_core=preserve_core, phase_reports=phase_reports,
        phase_prefix=f"{phase_prefix}_requested", include_placeholders=False,
    )
    if status not in ("OPTIMAL", "FEASIBLE") and not used_greedy:
        return requested, status, used_greedy
    offerings = {require_integer(row, "offering_id"): row for row in school.tables["course_offerings"]}
    fulfilled = {
        (student, section.semester, require_text(offerings[section.offering_id], "course"))
        for section in requested.sections
        if section.offering_id in offerings and section.teacher is not None
        and section.room is not None and section.period is not None
        for student in section.student_ids
    }
    if not preserve_core.issubset(fulfilled):
        return requested, status, used_greedy
    remaining = config.student_seconds - (monotonic() - started)
    if not requested.unfilled_periods or remaining <= 0.1:
        if phase_reports is not None:
            phase_reports.append(OptimizationPhase(
                f"{phase_prefix}_placeholders", "SKIPPED" if not requested.unfilled_periods else "TIME_LIMIT",
            ))
        return requested, "STAGED_FEASIBLE", used_greedy
    completed, completion_status, completion_greedy = _students_once(
        school, master, replace(config, student_seconds=remaining),
        preserve_core=preserve_core, phase_reports=phase_reports,
        phase_prefix=f"{phase_prefix}_placeholders", frozen=requested,
    )
    if completion_status not in ("OPTIMAL", "FEASIBLE") and not completion_greedy:
        return requested, "STAGED_FEASIBLE", used_greedy
    return completed, "STAGED_FEASIBLE", used_greedy or completion_greedy


def _students_once(
    school: TimetableInput,
    master: Solution,
    config: SolveConfig,
    *,
    preserve_core: frozenset[tuple[str, str, str]] = frozenset(),
    phase_reports: list[OptimizationPhase] | None = None,
    phase_prefix: str = "student",
    include_placeholders: bool = True,
    frozen: Solution | None = None,
) -> tuple[Solution, str, bool]:
    from ortools.sat.python import cp_model

    tables = school.tables
    offerings = {require_integer(row, "offering_id"): row for row in tables["course_offerings"]}
    periods = tuple(require_text(row, "period") for row in tables["periods"])
    students = tuple(require_text(row, "student_id") for row in tables["students"])
    student_rows = {require_text(row, "student_id"): row for row in tables["students"]}
    semesters = tuple(require_text(row, "semester") for row in tables["semesters"])
    rooms = {require_text(row, "room"): require_text(row, "room_type") for row in tables["rooms"]}
    teachers = {require_text(row, "teacher") for row in tables["teachers"]}
    capacity = {require_text(row, "room_type"): require_integer(row, "seats_max") for row in tables["room_types"]}
    requirements = {
        (require_text(row, "student_id"), require_text(row, "semester")):
        (require_integer(row, "core_count"), require_integer(row, "elective_count"))
        for row in tables["student_semester"]
    }
    if len(requirements) != len(tables["student_semester"]) or set(requirements) != {
        (student, semester) for student in students for semester in semesters
    }:
        raise ValueError("Student Semester must contain exactly one row for every student and semester")
    if any(core < 0 or elective < 0 for core, elective in requirements.values()):
        raise ValueError("Student requirements must be nonnegative")
    weights = {require_integer(row, "wish_priority"): require_integer(row, "weight") for row in tables["wishes"]}
    requests = {
        (require_text(row, "student_id"), require_text(row, "semester"), require_text(row, "course")):
        require_integer(row, "wish_priority") for row in tables["student_wishes"]
    }
    core_types = course_core_types(tables)
    any_rank, any_weight = placeholder_wish(tables["wishes"])
    candidate_ranks = linked_elective_requests(offerings, core_types, requests)
    if include_placeholders and any_weight > 0:
        for student in students:
            for (semester, course), is_core in core_types.items():
                if not is_core:
                    candidate_ranks.setdefault((student, semester, course), any_rank)
    sections_by_course: dict[tuple[str, str], list[int]] = defaultdict(list)
    repeatable = course_repeatability(offerings)
    for index, section in enumerate(master.sections):
        offering = offerings.get(section.offering_id)
        if (
            offering is not None and section.semester == require_text(offering, "semester")
            and section.period in periods and section.teacher in teachers and section.room in rooms
        ):
            sections_by_course[(section.semester, require_text(offering, "course"))].append(index)
    fixed_entries: set[tuple[tuple[str, str, str], int]] = set()
    fixed_slots: set[tuple[str, str, str]] = set()
    fixed_counts: Counter[int] = Counter()
    if frozen is not None:
        if len(frozen.sections) != len(master.sections):
            raise ValueError("Frozen student assignments must match the master sections")
        for index, (section, assigned) in enumerate(zip(master.sections, frozen.sections, strict=True)):
            if replace(assigned, student_ids=section.student_ids) != section:
                raise ValueError("Frozen student assignments must not change the master schedule")
            offering = offerings.get(section.offering_id)
            if offering is None or section.period is None:
                if assigned.student_ids:
                    raise ValueError("Frozen student assignments require placed sections")
                continue
            course = require_text(offering, "course")
            for student in assigned.student_ids:
                fixed_entries.add(((student, section.semester, course), index))
                fixed_slots.add((student, section.semester, section.period))
                fixed_counts[index] += 1
    missing_fixed = set(fixed_entries)

    def conflicts_with_fixed(request: tuple[str, str, str], index: int) -> bool:
        section = master.sections[index]
        if section.period is None or section.room is None:
            raise ValueError("Frozen student assignments require placed sections")
        return (request, index) not in fixed_entries and (
            (request[0], section.semester, section.period) in fixed_slots
            or fixed_counts[index] >= capacity[rooms[section.room]]
        )

    model = cp_model.CpModel()
    by_slot: dict[tuple[str, str, str], list[cp_model.IntVar]] = defaultdict(list)
    by_section: dict[int, list[cp_model.IntVar]] = defaultdict(list)
    by_requirement: dict[tuple[str, str, bool], list[cp_model.IntVar]] = defaultdict(list)
    by_request: dict[tuple[str, str, str], list[cp_model.IntVar]] = defaultdict(list)
    by_student_course: dict[tuple[str, str], list[cp_model.IntVar]] = defaultdict(list)
    groups: list[tuple[cp_model.IntVar, tuple[tuple[tuple[str, str, str], int], ...]]] = []
    groups_by_request: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    seen_groups: set[tuple[str, tuple[int, ...]]] = set()
    section_indices = {section.section_id: index for index, section in enumerate(master.sections)}
    components = linked_section_components(offerings, master.sections)
    placed = {index for indices in sections_by_course.values() for index in indices}
    for key in candidate_ranks:
        student, semester, course = key
        for index in sections_by_course[(semester, course)]:
            section = master.sections[index]
            assert section.period is not None and section.room is not None
            if frozen is not None and conflicts_with_fixed(key, index):
                continue
            component = components.get(master.sections[index].section_id)
            if component == ():
                continue
            indices = (index,) if component is None else tuple(section_indices[sid] for sid in component)
            group_key = (student, indices)
            if (component is not None and group_key in seen_groups) or any(item not in placed for item in indices):
                continue
            entries = tuple(
                (
                    (student, master.sections[item].semester,
                     require_text(offerings[master.sections[item].offering_id], "course")),
                    item,
                )
                for item in indices
            )
            group_slots = {(master.sections[item].semester, master.sections[item].period) for item in indices}
            if len(group_slots) != len(indices) or len({entry[0] for entry in entries}) != len(entries):
                continue
            if any(request not in candidate_ranks for request, _ in entries):
                continue
            if any(not grade_allowed(student_rows[student], offerings[master.sections[item].offering_id])
                   for _, item in entries):
                continue
            is_fixed = False
            if frozen is not None:
                if any(conflicts_with_fixed(request, item) for request, item in entries):
                    continue
                fixed = [entry in fixed_entries for entry in entries]
                if any(fixed) and not all(fixed):
                    raise ValueError("Frozen linked assignments must include every linked section")
                is_fixed = all(fixed)
            if component is not None:
                seen_groups.add(group_key)
            variable = model.NewBoolVar(f"enrollment_{len(groups)}")
            if is_fixed:
                model.Add(variable == 1)
                missing_fixed.difference_update(entries)
            group_number = len(groups)
            groups.append((variable, entries))
            for group_course in {request[2] for request, _ in entries if not repeatable[request[2]]}:
                by_student_course[(student, group_course)].append(variable)
            for request, item in entries:
                section = master.sections[item]
                assert section.period is not None
                if requests.get(request) == 0:
                    by_request[request].append(variable)
                groups_by_request[request].append(group_number)
                by_slot[(student, section.semester, section.period)].append(variable)
                by_section[item].append(variable)
                rank = candidate_ranks[request]
                by_requirement[(student, section.semester, rank == 0)].append(variable)
    if missing_fixed:
        raise ValueError("Frozen student assignments are not eligible in the student model")
    for choices in by_student_course.values():
        model.AddAtMostOne(choices)
    core_vars = []
    for key, rank in requests.items():
        if rank == 0 and by_request.get(key):
            fulfilled = model.NewBoolVar(f"core_fulfilled_{len(core_vars)}")
            model.AddMaxEquality(fulfilled, by_request[key])
            core_vars.append((fulfilled, key))
    for key in preserve_core:
        if requests.get(key) != 0:
            raise ValueError("Only requested core courses can be preserved")
        model.Add(sum(by_request.get(key, ())) >= 1)
    for values in by_slot.values():
        model.AddAtMostOne(values)
    for index, values in by_section.items():
        room = master.sections[index].room
        assert room is not None
        model.Add(sum(values) <= capacity[rooms[room]])
    deficits: list[tuple[cp_model.IntVar, tuple[str, str], bool, int]] = []
    for key, (core_count, elective_count) in requirements.items():
        for core, count in ((True, core_count), (False, elective_count)):
            deficit = model.NewIntVar(0, count, f"deficit_{len(deficits)}")
            model.Add(deficit >= count - sum(by_requirement.get((*key, core), ())))
            deficits.append((deficit, key, core, count))
    del by_slot, by_section, by_requirement, by_request, by_student_course, seen_groups
    if sum(abs(weights[candidate_ranks[key]]) for _, entries in groups for key, _ in entries) >= 2**62:
        raise ValueError("Student preference weights exceed the supported optimization range")
    ordered_requests = sorted(
        candidate_ranks,
        key=lambda item: (candidate_ranks[item] != 0, item not in requests, candidate_ranks[item], item),
    )

    def complete(assignments: set[tuple[tuple[str, str, str], int]]) -> set[tuple[tuple[str, str, str], int]]:
        filled = set(assignments)
        slots = {(key[0], key[1], master.sections[index].period) for key, index in filled}
        counts = Counter(index for _, index in filled)
        fulfilled = {key for key, _ in filled}
        courses = {(key[0], key[2]) for key, _ in filled if not repeatable[key[2]]}
        selected_groups = {number for number, (_, entries) in enumerate(groups) if entries[0] in filled}

        def choose(key: tuple[str, str, str]) -> bool:
            candidates = [
                number for number in groups_by_request[key]
                if number not in selected_groups and all(
                    (repeatable[request[2]] or (request[0], request[2]) not in courses)
                    and (request[0], request[1], master.sections[index].period) not in slots
                    and master.sections[index].room is not None
                    and counts[index] < capacity[rooms[master.sections[index].room]]
                    for request, index in groups[number][1]
                )
            ]
            if not candidates:
                return False
            number = min(candidates, key=lambda item: (sum(counts[index] for _, index in groups[item][1]), item))
            selected_groups.add(number)
            for request, index in groups[number][1]:
                filled.add((request, index))
                fulfilled.add(request)
                if not repeatable[request[2]]:
                    courses.add((request[0], request[2]))
                counts[index] += 1
                slots.add((request[0], request[1], master.sections[index].period))
            return True

        for key in ordered_requests:
            if key not in fulfilled:
                choose(key)
        for key in ordered_requests:
            if repeatable.get(key[2], False):
                while choose(key):
                    pass
        return filled

    greedy = complete(fixed_entries)
    def quality(assignments: set[tuple[tuple[str, str, str], int]]) -> tuple[int, int, int]:
        counts = Counter((key[0], key[1], candidate_ranks[key] == 0) for key, _ in assignments)
        shortfall = sum(max(0, count - counts[(*key, core)]) for _, key, core, count in deficits)
        return (
            len({key for key, _ in assignments if candidate_ranks[key] == 0}),
            -shortfall,
            sum(weights[candidate_ranks[key]] for key, _ in assignments),
        )

    def hint(assignments: set[tuple[tuple[str, str, str], int]]) -> None:
        model.ClearHints()
        fulfilled = {key for key, _ in assignments}
        counts = Counter((key[0], key[1], candidate_ranks[key] == 0) for key, _ in assignments)
        for variable, entries in groups:
            model.AddHint(variable, int(entries[0] in assignments))
        for variable, key in core_vars:
            model.AddHint(variable, int(key in fulfilled))
        for variable, key, core, count in deficits:
            model.AddHint(variable, max(0, count - counts[(*key, core)]))

    core_objective = sum(variable for variable, _ in core_vars)
    deficit_objective = sum(item[0] for item in deficits)
    wish_objective = sum(
        weights[candidate_ranks[key]] * variable for variable, entries in groups for key, _ in entries
    )
    objectives = (
        ("core_requests", True, core_objective),
        ("requirement_shortfall", False, deficit_objective),
        ("wish_points", True, wish_objective),
    )
    incumbent = greedy if preserve_core.issubset({key for key, _ in greedy}) else None
    used_greedy = incumbent is not None
    found_solver_solution = False
    statuses: list[str] = []
    deadline = monotonic() + config.student_seconds
    hint(greedy)
    for index, (label, maximize, objective) in enumerate(objectives):
        remaining = deadline - monotonic()
        if remaining <= 0:
            name = "TIME_LIMIT"
            statuses.append(name)
            if phase_reports is not None:
                phase_reports.append(OptimizationPhase(f"{phase_prefix}_{label}", name))
            continue
        if index == 0 and incumbent is not None and quality(incumbent)[0] == len(core_vars):
            name = "OPTIMAL"
            value = len(core_vars)
            if phase_reports is not None:
                phase_reports.append(OptimizationPhase(f"{phase_prefix}_{label}", name, value, value))
        elif index == 1 and incumbent is not None and quality(incumbent)[1] == 0:
            name = "OPTIMAL"
            if phase_reports is not None:
                phase_reports.append(OptimizationPhase(f"{phase_prefix}_{label}", name, 0, 0))
        else:
            if maximize:
                model.Maximize(objective)
            else:
                model.Minimize(objective)
            seconds = remaining if index == 2 or incumbent is None else remaining / 2
            solver = _solver(seconds, config.seed, config.workers)
            status = solver.Solve(model)
            name = solver.StatusName(status)
            found = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
            if phase_reports is not None:
                phase_reports.append(OptimizationPhase(
                    f"{phase_prefix}_{label}", name,
                    solver.ObjectiveValue() if found else None,
                    solver.BestObjectiveBound() if found else None,
                ))
            if status == cp_model.MODEL_INVALID:
                raise ValueError(f"Invalid student assignment model: {model.Validate()}")
            if status == cp_model.INFEASIBLE:
                if index == 0 and preserve_core:
                    return master, name, False
                raise RuntimeError("Student assignment model is unexpectedly infeasible")
            if found:
                found_solver_solution = True
                selected = {entry for variable, entries in groups if solver.Value(variable) for entry in entries}
                completed = complete(selected)
                if quality(completed) > quality(selected):
                    selected = completed
                if incumbent is None or quality(selected) >= quality(incumbent):
                    incumbent = selected
                    used_greedy = False
            if incumbent is None:
                return master, name, False
        statuses.append(name)
        assert incumbent is not None
        hint(incumbent)
        model.Add(core_objective >= quality(incumbent)[0])
        if index == 1:
            model.Add(deficit_objective <= -quality(incumbent)[1])
    assert incumbent is not None
    if len(statuses) == len(objectives) and all(status == "OPTIMAL" for status in statuses):
        name = "OPTIMAL"
    elif found_solver_solution:
        name = "FEASIBLE"
    else:
        name = next((status for status in reversed(statuses) if status != "OPTIMAL"), "UNKNOWN")
    enrollment: dict[int, list[str]] = defaultdict(list)
    fulfilled: set[tuple[str, str, str]] = set()
    occupied: set[tuple[str, str, str]] = set()
    for _, entries in groups:
        for key, index in entries:
            if (key, index) in incumbent:
                enrollment[index].append(key[0])
                fulfilled.add(key)
                period = master.sections[index].period
                assert period is not None
                occupied.add((key[0], key[1], period))
    sections = tuple(replace(section, student_ids=tuple(enrollment[index])) for index, section in enumerate(master.sections))
    unmet = tuple(StudentRequest(*key) for key in requests if key not in fulfilled)
    unfilled = tuple(
        UnfilledPeriod(student, semester, period)
        for student in students for semester in semesters for period in periods
        if (student, semester, period) not in occupied
    )
    return Solution(sections, unmet, unfilled, master.teacher_blocks), name, used_greedy


def _core_bottlenecks(school: TimetableInput, solution: Solution) -> Counter[tuple[str, str, str]]:
    tables = school.tables
    offerings = {require_integer(row, "offering_id"): row for row in tables["course_offerings"]}
    students = {require_text(row, "student_id"): row for row in tables["students"]}
    requests = {
        (require_text(row, "student_id"), require_text(row, "semester"), require_text(row, "course")):
        require_integer(row, "wish_priority")
        for row in tables["student_wishes"]
    }
    sections = {section.section_id: section for section in solution.sections}
    components = linked_section_components(offerings, solution.sections)
    by_course: dict[tuple[str, str], list[Section]] = defaultdict(list)
    occupied: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    fulfilled: set[tuple[str, str, str]] = set()
    for section in solution.sections:
        offering = offerings.get(section.offering_id)
        if (offering is None or require_text(offering, "semester") != section.semester
                or section.teacher is None or section.room is None or section.period is None):
            continue
        course = require_text(offering, "course")
        by_course[(section.semester, course)].append(section)
        for student in section.student_ids:
            fulfilled.add((student, section.semester, course))
            occupied[(student, section.semester, section.period)].add(course)
    bottlenecks: Counter[tuple[str, str, str]] = Counter()
    for key, rank in requests.items():
        if rank != 0 or key in fulfilled:
            continue
        student, semester, course = key
        conflicts: set[tuple[str, str, str]] = set()
        for section in by_course[(semester, course)]:
            component = components.get(section.section_id, (section.section_id,))
            if not component:
                continue
            linked = [sections[sid] for sid in component]
            if any(
                item.teacher is None or item.room is None or item.period is None
                or (student, item.semester, require_text(offerings[item.offering_id], "course")) not in requests
                or not grade_allowed(students[student], offerings[item.offering_id])
                for item in linked
            ):
                continue
            for item in linked:
                assert item.period is not None
                target_course = require_text(offerings[item.offering_id], "course")
                for blocking_course in occupied[(student, item.semester, item.period)]:
                    if blocking_course != target_course:
                        first, second = sorted((target_course, blocking_course))
                        conflicts.add((item.semester, first, second))
        bottlenecks.update(conflicts)
    return bottlenecks


def _elective_bottlenecks(school: TimetableInput, solution: Solution) -> Counter[tuple[str, str, str]]:
    offerings = {require_integer(row, "offering_id"): row for row in school.tables["course_offerings"]}
    repeatable = course_repeatability(offerings)
    original_requests = {
        (require_text(row, "student_id"), require_text(row, "semester"), require_text(row, "course")):
        require_integer(row, "wish_priority")
        for row in school.tables["student_wishes"]
    }
    effective_requests = linked_elective_requests(offerings, course_core_types(school.tables), original_requests)
    requests: dict[tuple[str, str], list[tuple[str, int]]] = defaultdict(list)
    for (student, semester, course), rank in effective_requests.items():
        requests[(student, semester)].append((course, rank))
    sections_by_course: dict[tuple[str, str], list[Section]] = defaultdict(list)
    assigned: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for section in solution.sections:
        offering = offerings.get(section.offering_id)
        if (
            offering is None or require_text(offering, "semester") != section.semester
            or section.teacher is None or section.room is None or section.period is None
        ):
            continue
        course = require_text(offering, "course")
        sections_by_course[(section.semester, course)].append(section)
        for student in section.student_ids:
            assigned[(student, section.semester)].append((course, section.period))
    bottlenecks: Counter[tuple[str, str, str]] = Counter()
    for row in school.tables["student_semester"]:
        key = (require_text(row, "student_id"), require_text(row, "semester"))
        wishes = requests.get(key, ())
        enrolled = assigned.get(key, ())
        enrolled_courses = {course for course, _ in enrolled}
        elective_courses = {course for course, rank in wishes if rank != 0}
        if sum(course in elective_courses for course, _ in enrolled) >= require_integer(row, "elective_count"):
            continue
        conflicts: set[tuple[str, str, str]] = set()
        for course in elective_courses:
            if course in enrolled_courses and not repeatable[course]:
                continue
            for section in sections_by_course.get((key[1], course), ()):
                for blocking_course, period in enrolled:
                    if section.period == period and blocking_course != course:
                        first, second = sorted((course, blocking_course))
                        conflicts.add((key[1], first, second))
        bottlenecks.update(conflicts)
    return bottlenecks


def solve(school: TimetableInput, config: SolveConfig | None = None) -> SolveResult:
    """Find a master schedule, then prioritize core requests and student requirements."""
    started = perf_counter()
    config = config if config is not None else SolveConfig()
    initial = construct(school).solution
    construction_seconds = perf_counter() - started
    phase_reports: list[OptimizationPhase] = []
    phase_started = perf_counter()
    master, master_status = _master(school, initial, config, phase_reports=phase_reports)
    master_seconds = perf_counter() - phase_started
    phase_started = perf_counter()
    solution, student_status, used_greedy = _students(school, master, config, phase_reports=phase_reports)
    student_seconds = perf_counter() - phase_started
    offerings = {require_integer(row, "offering_id"): row for row in school.tables["course_offerings"]}
    requests = {
        (require_text(row, "student_id"), require_text(row, "semester"), require_text(row, "course")):
        require_integer(row, "wish_priority") for row in school.tables["student_wishes"]
    }

    def fulfilled_requests(candidate: Solution) -> set[tuple[str, str, str]]:
        return {
            (student, section.semester, require_text(offerings[section.offering_id], "course"))
            for section in candidate.sections
            if section.offering_id in offerings and section.teacher is not None and section.room is not None
            and section.period is not None
            for student in section.student_ids
        }

    def deficits(assessment: Evaluation) -> tuple[int, int, int]:
        if assessment.requirements is None:
            raise ValueError("Student Semester requirements are required for solving")
        return (
            assessment.requirements.missing_core_requests,
            assessment.requirements.core_shortfall,
            assessment.requirements.elective_shortfall,
        )

    assessment = evaluate(school, solution)
    baseline_assessment = evaluate(school, initial)
    missing_core, core_shortfall, elective_shortfall = deficits(assessment)
    baseline_deficits = deficits(baseline_assessment)
    quality = (
        len(assessment.violations), missing_core, core_shortfall + elective_shortfall,
        -assessment.earned_points,
    )
    baseline_quality = (
        len(baseline_assessment.violations), baseline_deficits[0],
        baseline_deficits[1] + baseline_deficits[2], -baseline_assessment.earned_points,
    )
    used_baseline = baseline_quality < quality
    if used_baseline:
        solution, assessment = initial, baseline_assessment
        missing_core, core_shortfall, elective_shortfall = baseline_deficits
        quality = baseline_quality
    feedback_started = perf_counter() if config.feedback_rounds else None
    feedback_attempts = feedback_improvements = 0
    feedback_status = "disabled" if config.feedback_rounds == 0 else "round_limit"
    feedback_deadline = monotonic() + config.feedback_seconds
    if config.feedback_rounds and assessment.violations:
        feedback_status = "master_incomplete"
    elif config.feedback_rounds and missing_core == 0 and core_shortfall == 0 and elective_shortfall == 0:
        feedback_status = "requirements_met"
    else:
        for attempt in range(config.feedback_rounds):
            remaining = feedback_deadline - monotonic()
            if remaining <= 0.1:
                feedback_status = "time_limit"
                break
            bottlenecks = _core_bottlenecks(school, solution) if missing_core else Counter()
            if not bottlenecks:
                bottlenecks = _elective_bottlenecks(school, solution)
            if not bottlenecks:
                feedback_status = "no_bottlenecks"
                break
            remaining = feedback_deadline - monotonic()
            if remaining <= 0.1:
                feedback_status = "time_limit"
                break
            round_deadline = monotonic() + remaining / (config.feedback_rounds - attempt)
            round_config = replace(
                config,
                master_seconds=max(0.001, (round_deadline - monotonic()) / 2),
                seed=(config.seed + attempt + 1) % 2**31,
                feedback_rounds=0,
            )
            protected = frozenset(key for key in fulfilled_requests(solution) if requests.get(key) == 0)
            feedback_attempts += 1
            candidate_master, next_master_status = _master(
                school, solution, round_config, feedback=bottlenecks, phase_reports=phase_reports,
                phase_prefix=f"feedback_{attempt + 1}_master",
            )
            if next_master_status not in ("OPTIMAL", "FEASIBLE"):
                feedback_status = f"master_{next_master_status.lower()}"
                continue
            remaining = round_deadline - monotonic()
            if remaining <= 0.1:
                feedback_status = "time_limit"
                break
            round_config = replace(round_config, student_seconds=remaining)
            candidate, next_student_status, next_greedy = _students(
                school, candidate_master, round_config, preserve_core=protected, phase_reports=phase_reports,
                phase_prefix=f"feedback_{attempt + 1}_student",
            )
            if next_student_status == "INFEASIBLE":
                feedback_status = "student_infeasible"
                continue
            if not protected.issubset(fulfilled_requests(candidate)):
                feedback_status = "student_no_solution"
                continue
            candidate_evaluation = evaluate(school, candidate)
            next_missing, next_core, next_elective = deficits(candidate_evaluation)
            candidate_quality = (
                len(candidate_evaluation.violations), next_missing, next_core + next_elective,
                -candidate_evaluation.earned_points,
            )
            if candidate_quality < quality:
                solution, assessment, quality = candidate, candidate_evaluation, candidate_quality
                missing_core, core_shortfall, elective_shortfall = next_missing, next_core, next_elective
                master_status, student_status, used_greedy = next_master_status, next_student_status, next_greedy
                used_baseline = False
                feedback_improvements += 1
                feedback_status = "round_limit"
                if missing_core == 0 and core_shortfall == 0 and elective_shortfall == 0:
                    feedback_status = "requirements_met"
                    break
            else:
                feedback_status = "no_improvement"
    feedback_seconds = perf_counter() - feedback_started if feedback_started is not None else None
    joint_started = perf_counter() if config.joint_seconds else None
    joint_phases: list[OptimizationPhase] = []
    used_joint = False
    joint_scope = "disabled"
    joint_attempts = joint_improvements = 0
    if config.joint_seconds:
        from timetabling.joint import select_student_neighborhood
        from timetabling.satisfaction import report_satisfaction

        def rank(candidate: Solution, candidate_assessment: Evaluation) -> tuple:
            missing, core, elective = deficits(candidate_assessment)
            report = report_satisfaction(school, candidate)
            total = 0
            for score in (report.overall, report.elective):
                if score.ideal > 0:
                    scaled = abs(score.earned) * 10000 // score.ideal
                    total += scaled if score.earned >= 0 else -scaled
            minimum = report.lowest_student_elective_percent
            average = report.mean_student_elective_percent
            fairness = (
                -(minimum if minimum is not None else 0), report.lowest_student_count,
                -(average if average is not None else 0),
            ) if config.joint_fairness else ()
            any_periods = (len(candidate.unfilled_periods),) if config.joint_fairness else ()
            return (
                len(candidate_assessment.violations), missing, core, *fairness, elective, *any_periods,
                -candidate_assessment.earned_points, -total,
            )

        deadline = monotonic() + config.joint_seconds
        rounds = config.joint_rounds if config.joint_courses else 1
        offset = 0
        for attempt in range(rounds):
            remaining = deadline - monotonic()
            if remaining <= 0.1:
                break
            selected_courses = selected_students = None
            if config.joint_courses:
                selected_courses, selected_students, offset = select_student_neighborhood(
                    school, solution, config.joint_courses, config.joint_students, offset,
                    config.joint_fairness, config.joint_resource_courses,
                )
                joint_scope = "student-centered neighborhoods"
            else:
                joint_scope = "full"
            remaining = deadline - monotonic()
            if remaining <= 0.1:
                break
            joint_config = replace(
                config, master_seconds=remaining / (rounds - attempt),
                seed=(config.seed + attempt) % 2**31, feedback_rounds=0,
            )
            phases: list[OptimizationPhase] = []
            joint_attempts += 1
            candidate, joint_status = _master(
                school, solution, joint_config, joint_phases=phases,
                joint_courses=selected_courses, joint_students=selected_students,
            )
            joint_phases.extend(replace(phase, name=f"round_{attempt + 1}_{phase.name}") for phase in phases)
            protected = {key for key in fulfilled_requests(solution) if requests.get(key) == 0}
            if (joint_status in ("OPTIMAL", "FEASIBLE") and len(phases) > 1
                    and protected.issubset(fulfilled_requests(candidate))):
                candidate_evaluation = evaluate(school, candidate)
                next_missing, next_core, next_elective = deficits(candidate_evaluation)
                candidate_rank = rank(candidate, candidate_evaluation)
                incumbent_rank = rank(solution, assessment)
                if candidate_rank < incumbent_rank:
                    solution, assessment = candidate, candidate_evaluation
                    missing_core, core_shortfall, elective_shortfall = next_missing, next_core, next_elective
                    used_baseline = used_greedy = False
                    used_joint = True
                    joint_improvements += 1
                    if config.joint_fairness:
                        offset = 0
    joint_seconds = perf_counter() - joint_started if joint_started is not None else None
    timings = SolveTimings(
        construction_seconds, master_seconds, student_seconds, feedback_seconds, joint_seconds,
        perf_counter() - started,
    )
    return SolveResult(
        solution, assessment, master_status, student_status, used_greedy, used_baseline, missing_core,
        core_shortfall, elective_shortfall, feedback_attempts, feedback_improvements, feedback_status,
        tuple(joint_phases), used_joint, joint_scope, tuple(phase_reports), timings,
        joint_attempts, joint_improvements,
    )
