"""Two-phase constraint-based scheduling with best-effort student requirements."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from math import isfinite
from time import monotonic
from typing import TYPE_CHECKING

from timetabling.construct import construct
from timetabling.evaluation import Evaluation, evaluate
from timetabling.input import TimetableInput, linked_offering_pairs, require_integer, require_text
from timetabling.linked_students import linked_section_components
from timetabling.models import Solution, StudentRequest, TeacherBlock, UnfilledPeriod

if TYPE_CHECKING:
    from ortools.sat.python import cp_model


@dataclass(frozen=True)
class SolveConfig:
    master_seconds: float = 60.0
    student_seconds: float = 30.0
    seed: int = 0
    workers: int = 8

    def __post_init__(self) -> None:
        for value in (self.master_seconds, self.student_seconds):
            if not isfinite(value) or value <= 0:
                raise ValueError("Phase time limits must be finite and positive")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int) or not 0 <= self.seed < 2**31:
            raise ValueError("seed must be an integer from 0 to 2**31 - 1")
        if isinstance(self.workers, bool) or not isinstance(self.workers, int) or self.workers < 1:
            raise ValueError("workers must be a positive integer")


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

    @property
    def checked_requirements_met(self) -> bool:
        """Confirmed checks and student deficits pass, not necessarily every school rule."""
        return (
            self.evaluation.confirmed_checks_passed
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


def _master(school: TimetableInput, initial: Solution, config: SolveConfig) -> tuple[Solution, str]:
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
        model.AddHint(mismatch, 1)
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
    if status == cp_model.MODEL_INVALID:
        raise ValueError(f"Invalid master scheduling model: {model.Validate()}")
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return initial, name
    remaining = deadline - monotonic()
    if remaining > 0.1:
        refined = _refine_master(
            school, initial, model, solver, options, unplaced, planning, mismatches, pairs,
            remaining, config.seed, config.workers,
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
    return Solution(tuple(sections), teacher_blocks=tuple(blocks)), name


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
    if not cohorts:
        return None
    core_courses = {(semester, course) for semester, courses in cohorts for course in courses}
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
    model.Maximize(sum(variable * size for variable, size in proxies))
    remaining = seconds - (monotonic() - start)
    if remaining <= 0.1:
        return None
    solver = _solver(remaining, seed, workers)
    status = solver.Solve(model)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(f"Invalid master refinement model: {model.Validate()}")
    incumbent_score = sum(cohorts[cohort] for cohort, _ in selected)
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) and sum(
        solver.Value(variable) * size for variable, size in proxies
    ) >= incumbent_score:
        return solver, solver.StatusName(status)
    return None


def _students(school: TimetableInput, master: Solution, config: SolveConfig) -> tuple[Solution, str, bool]:
    from ortools.sat.python import cp_model

    tables = school.tables
    offerings = {require_integer(row, "offering_id"): row for row in tables["course_offerings"]}
    periods = tuple(require_text(row, "period") for row in tables["periods"])
    students = tuple(require_text(row, "student_id") for row in tables["students"])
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
    sections_by_course: dict[tuple[str, str], list[int]] = defaultdict(list)
    for index, section in enumerate(master.sections):
        offering = offerings.get(section.offering_id)
        if (
            offering is not None and section.semester == require_text(offering, "semester")
            and section.period in periods and section.teacher in teachers and section.room in rooms
        ):
            sections_by_course[(section.semester, require_text(offering, "course"))].append(index)
    model = cp_model.CpModel()
    by_slot: dict[tuple[str, str, str], list[cp_model.IntVar]] = defaultdict(list)
    by_section: dict[int, list[cp_model.IntVar]] = defaultdict(list)
    by_requirement: dict[tuple[str, str, bool], list[cp_model.IntVar]] = defaultdict(list)
    by_request: dict[tuple[str, str, str], list[cp_model.IntVar]] = defaultdict(list)
    variables: list[tuple[cp_model.IntVar, tuple[str, str, str], int]] = []
    groups: list[tuple[cp_model.IntVar, tuple[tuple[tuple[str, str, str], int], ...]]] = []
    groups_by_request: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    seen_groups: set[tuple[str, tuple[int, ...]]] = set()
    core_vars = []
    section_indices = {section.section_id: index for index, section in enumerate(master.sections)}
    components = linked_section_components(offerings, master.sections)
    placed = {index for indices in sections_by_course.values() for index in indices}
    for key in requests:
        student, semester, course = key
        for index in sections_by_course[(semester, course)]:
            component = components.get(master.sections[index].section_id)
            if component == ():
                continue
            indices = (index,) if component is None else tuple(section_indices[sid] for sid in component)
            group_key = (student, indices)
            if group_key in seen_groups or any(item not in placed for item in indices):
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
            if any(request not in requests for request, _ in entries):
                continue
            seen_groups.add(group_key)
            variable = model.NewBoolVar(f"enrollment_{len(groups)}")
            group_number = len(groups)
            groups.append((variable, entries))
            for request, item in entries:
                section = master.sections[item]
                assert section.period is not None
                variables.append((variable, request, item))
                by_request[request].append(variable)
                groups_by_request[request].append(group_number)
                by_slot[(student, section.semester, section.period)].append(variable)
                by_section[item].append(variable)
                rank = requests[request]
                by_requirement[(student, section.semester, rank == 0)].append(variable)
                if rank == 0:
                    core_vars.append(variable)
    for choices in by_request.values():
        model.AddAtMostOne(choices)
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
    soft_span = 2 * sum(abs(weights[requests[key]]) for _, key, _ in variables)
    requirement_bound = sum(core + elective for core, elective in requirements.values())
    deficit_weight = soft_span + 1
    core_weight = (requirement_bound + 1) * deficit_weight
    maximum_objective = core_weight * len(core_vars) + deficit_weight * requirement_bound + soft_span
    if maximum_objective >= 2**62:
        raise ValueError("Student requirement and preference weights exceed the supported optimization range")
    model.Maximize(
        core_weight * sum(core_vars) - deficit_weight * sum(item[0] for item in deficits)
        + sum(weights[requests[key]] * variable for variable, key, _ in variables)
    )
    greedy: set[tuple[tuple[str, str, str], int]] = set()
    greedy_slots: set[tuple[str, str, str]] = set()
    greedy_counts: Counter[int] = Counter()
    greedy_fulfilled: set[tuple[str, str, str]] = set()
    for key in sorted(requests, key=lambda item: (requests[item] != 0, requests[item], item)):
        if key in greedy_fulfilled:
            continue
        candidates = [
            number for number in groups_by_request[key]
            if all(
                request not in greedy_fulfilled
                and (request[0], request[1], master.sections[index].period) not in greedy_slots
                and master.sections[index].room is not None
                and greedy_counts[index] < capacity[rooms[master.sections[index].room]]
                for request, index in groups[number][1]
            )
        ]
        if candidates:
            number = min(
                candidates,
                key=lambda item: (sum(greedy_counts[index] for _, index in groups[item][1]), item),
            )
            for request, index in groups[number][1]:
                greedy.add((request, index))
                greedy_fulfilled.add(request)
                greedy_counts[index] += 1
                period = master.sections[index].period
                assert period is not None
                greedy_slots.add((request[0], request[1], period))
    for variable, entries in groups:
        model.AddHint(variable, int(entries[0] in greedy))
    greedy_requirements = Counter(
        (key[0], key[1], requests[key] == 0) for key, _ in greedy
    )
    for variable, key, core, count in deficits:
        model.AddHint(variable, max(0, count - greedy_requirements[(*key, core)]))
    solver = _solver(config.student_seconds, config.seed, config.workers)
    status = solver.Solve(model)
    name = solver.StatusName(status)
    if status == cp_model.MODEL_INVALID:
        raise ValueError(f"Invalid student assignment model: {model.Validate()}")
    if status == cp_model.INFEASIBLE:
        raise RuntimeError("Student assignment model is unexpectedly infeasible")
    has_solution = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    if has_solution:
        selected = {(key, index) for variable, key, index in variables if solver.Value(variable)}

        def quality(assignments: set[tuple[tuple[str, str, str], int]]) -> tuple[int, int, int]:
            counts = Counter((key[0], key[1], requests[key] == 0) for key, _ in assignments)
            shortfall = sum(max(0, count - counts[(*key, core)]) for _, key, core, count in deficits)
            return (
                sum(1 for key, _ in assignments if requests[key] == 0),
                -shortfall,
                sum(weights[requests[key]] for key, _ in assignments),
            )

        if quality(greedy) > quality(selected):
            has_solution = False
    enrollment: dict[int, list[str]] = defaultdict(list)
    fulfilled: set[tuple[str, str, str]] = set()
    occupied: set[tuple[str, str, str]] = set()
    for variable, key, index in variables:
        selected = bool(solver.Value(variable)) if has_solution else (key, index) in greedy
        if selected:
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
    return Solution(sections, unmet, unfilled, master.teacher_blocks), name, not has_solution


def solve(school: TimetableInput, config: SolveConfig | None = None) -> SolveResult:
    """Find a master schedule, then prioritize core requests and student requirements."""
    config = config if config is not None else SolveConfig()
    initial = construct(school).solution
    master, master_status = _master(school, initial, config)
    solution, student_status, used_greedy = _students(school, master, config)
    offerings = {require_integer(row, "offering_id"): row for row in school.tables["course_offerings"]}
    requests = {
        (require_text(row, "student_id"), require_text(row, "semester"), require_text(row, "course")):
        require_integer(row, "wish_priority") for row in school.tables["student_wishes"]
    }
    def deficits(candidate: Solution) -> tuple[int, int, int]:
        fulfilled = {
            (student, section.semester, require_text(offerings[section.offering_id], "course"))
            for section in candidate.sections
            if section.offering_id in offerings and section.teacher is not None and section.room is not None
            and section.period is not None
            for student in section.student_ids
        }
        counts: Counter[tuple[str, str, bool]] = Counter(
            (student, semester, requests[(student, semester, course)] == 0)
            for student, semester, course in fulfilled if (student, semester, course) in requests
        )
        missing_core = sum(1 for key, rank in requests.items() if rank == 0 and key not in fulfilled)
        core_shortfall = elective_shortfall = 0
        for row in school.tables["student_semester"]:
            key = (require_text(row, "student_id"), require_text(row, "semester"))
            core_shortfall += max(0, require_integer(row, "core_count") - counts[(*key, True)])
            elective_shortfall += max(0, require_integer(row, "elective_count") - counts[(*key, False)])
        return missing_core, core_shortfall, elective_shortfall

    assessment = evaluate(school, solution)
    baseline_assessment = evaluate(school, initial)
    missing_core, core_shortfall, elective_shortfall = deficits(solution)
    baseline_deficits = deficits(initial)
    quality = (len(assessment.violations), missing_core, core_shortfall + elective_shortfall, -assessment.earned_points)
    baseline_quality = (
        len(baseline_assessment.violations), baseline_deficits[0],
        baseline_deficits[1] + baseline_deficits[2], -baseline_assessment.earned_points,
    )
    used_baseline = baseline_quality < quality
    if used_baseline:
        solution, assessment = initial, baseline_assessment
        missing_core, core_shortfall, elective_shortfall = baseline_deficits
    return SolveResult(
        solution, assessment, master_status, student_status, used_greedy, used_baseline, missing_core,
        core_shortfall, elective_shortfall,
    )
