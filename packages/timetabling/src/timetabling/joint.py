"""Joint master and student optimization."""

from __future__ import annotations

from collections import Counter, defaultdict
from time import monotonic
from typing import TYPE_CHECKING

from timetabling.input import linked_offering_pairs, require_integer, require_text

if TYPE_CHECKING:
    from ortools.sat.python import cp_model

    from timetabling.input import TimetableInput
    from timetabling.models import Solution
    from timetabling.solve import OptimizationPhase


def select_joint_courses(school: TimetableInput, initial: Solution, limit: int) -> frozenset[tuple[str, str]]:
    from timetabling.solve import _elective_bottlenecks

    tables = school.tables
    offerings = {require_integer(row, "offering_id"): row for row in tables["course_offerings"]}
    keys = {
        offering: (require_text(row, "semester"), require_text(row, "course"))
        for offering, row in offerings.items()
    }
    demand: Counter[tuple[str, str]] = Counter()
    for (semester, first, second), count in _elective_bottlenecks(school, initial).items():
        demand[(semester, first)] += count
        demand[(semester, second)] += count
    course_scores = {
        (require_text(row, "teacher"), require_text(row, "course")): require_integer(row, "teacher_course_score")
        for row in tables["teacher_course_preferences"]
    }
    room_scores = {
        (require_text(row, "teacher"), require_text(row, "course"), require_text(row, "room")):
        require_integer(row, "room_score") for row in tables["teacher_room_preferences"]
    }
    opportunity: Counter[tuple[str, str]] = Counter()
    for section in initial.sections:
        if section.offering_id not in keys:
            continue
        key = keys[section.offering_id]
        course = key[1]
        current = 0
        if section.teacher is not None and section.room is not None:
            current = course_scores.get((section.teacher, course), 0) + room_scores.get(
                (section.teacher, course, section.room), 0
            )
        best = max(
            (course_scores[(teacher, candidate)] + score for (teacher, candidate, _), score in room_scores.items()
             if candidate == course and (teacher, candidate) in course_scores),
            default=current,
        )
        opportunity[key] += max(0, best - current)
    ranked = sorted(set(keys.values()), key=lambda key: (-demand[key], -opportunity[key], key))
    selected = set(ranked[:limit])
    pairs = linked_offering_pairs(offerings)
    changed = True
    while changed:
        changed = False
        for left, right in pairs:
            if keys[left] in selected or keys[right] in selected:
                before = len(selected)
                selected.update((keys[left], keys[right]))
                changed |= len(selected) != before
    return frozenset(selected)


def refine_joint(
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
    phases: list[OptimizationPhase],
    selected_courses: frozenset[tuple[str, str]] | None,
) -> tuple[cp_model.CpSolver, str, dict[int, list[str]]] | None:
    from ortools.sat.python import cp_model

    from timetabling.satisfaction import report_satisfaction
    from timetabling.solve import OptimizationPhase, _solver

    deadline = monotonic() + seconds
    tables = school.tables
    offerings = {require_integer(row, "offering_id"): row for row in tables["course_offerings"]}
    requests = {
        (require_text(row, "student_id"), require_text(row, "semester"), require_text(row, "course")):
        require_integer(row, "wish_priority") for row in tables["student_wishes"]
    }
    weights = {require_integer(row, "wish_priority"): require_integer(row, "weight") for row in tables["wishes"]}
    capacities = {require_text(row, "room_type"): require_integer(row, "seats_max") for row in tables["room_types"]}
    requirements = {
        (require_text(row, "student_id"), require_text(row, "semester")):
        (require_integer(row, "core_count"), require_integer(row, "elective_count"))
        for row in tables["student_semester"]
    }
    initial_report = report_satisfaction(school, initial)
    initial_fulfilled = {
        (student, section.semester, require_text(offerings[section.offering_id], "course"))
        for section in initial.sections if section.offering_id in offerings and section.teacher is not None
        and section.room is not None and section.period is not None for student in section.student_ids
    }
    cost = (len(pairs) + 1) * sum(unplaced) + sum(mismatches)
    model.Add(cost <= (len(pairs) + 1) * sum(incumbent.Value(v) for v in unplaced)
              + sum(incumbent.Value(v) for v in mismatches))
    section_options: dict[tuple[int, str], list[cp_model.IntVar]] = defaultdict(list)
    teacher_options: dict[tuple[int, str, str], list[cp_model.IntVar]] = defaultdict(list)
    courses: dict[tuple[str, str], list[int]] = defaultdict(list)
    linked_ids = {offering for pair in linked_offering_pairs(offerings) for offering in pair}
    for index, (section, choices) in enumerate(zip(initial.sections, options, strict=True)):
        if section.offering_id not in offerings:
            continue
        offering = offerings[section.offering_id]
        course_key = (section.semester, require_text(offering, "course"))
        courses[course_key].append(index)
        allowed = choices
        if selected_courses is not None and course_key not in selected_courses:
            allowed = [
                (variable, teacher, room, period) for variable, teacher, room, period in choices
                if (teacher, room, period) == (section.teacher, section.room, section.period)
            ]
            if allowed:
                model.Add(allowed[0][0] == 1)
            else:
                model.Add(unplaced[index] == 1)
        for variable, teacher, _, period in allowed:
            section_options[(index, period)].append(variable)
            if section.offering_id in linked_ids:
                teacher_options[(index, teacher, period)].append(variable)
    options_by_section: dict[int, list[tuple[str, list[cp_model.IntVar]]]] = defaultdict(list)
    for (index, period), choices in section_options.items():
        options_by_section[index].append((period, choices))
    teachers_by_section_period: dict[tuple[int, str], list[tuple[str, cp_model.IntVar]]] = defaultdict(list)
    teacher_indicators: list[cp_model.IntVar] = []
    for (index, teacher, period), choices in teacher_options.items():
        if len(choices) == 1:
            indicator = choices[0]
        else:
            indicator = model.NewBoolVar(f"joint_section_teacher_{index}_{len(teachers_by_section_period)}")
            model.Add(indicator == sum(choices))
            section = initial.sections[index]
            model.AddHint(indicator, int(section.teacher == teacher and section.period == period))
            teacher_indicators.append(indicator)
        teachers_by_section_period[(index, period)].append((teacher, indicator))
    by_request: dict[tuple[str, str, str], list[cp_model.IntVar]] = defaultdict(list)
    by_slot: dict[tuple[str, str, str], list[cp_model.IntVar]] = defaultdict(list)
    by_section: dict[int, list[cp_model.IntVar]] = defaultdict(list)
    linked: dict[tuple[str, int, str, str], cp_model.IntVar] = {}
    linked_enrollments: dict[tuple[str, int, str], list[cp_model.IntVar]] = defaultdict(list)
    linked_teachers: dict[tuple[str, int, str], list[cp_model.IntVar]] = defaultdict(list)
    initial_linked = {
        (student, section.offering_id, section.teacher, section.period)
        for section in initial.sections if section.offering_id in linked_ids
        for student in section.student_ids
    }
    entries: list[tuple[cp_model.IntVar, tuple[str, str, str], int]] = []
    for key in requests:
        if monotonic() >= deadline:
            phases.append(OptimizationPhase("joint_model", "TIME_LIMIT"))
            return None
        student, semester, course = key
        for index in courses.get((semester, course), ()):
            section = initial.sections[index]
            for period, choices in options_by_section[index]:
                variable = model.NewBoolVar(f"joint_enrollment_{len(entries)}")
                model.Add(variable <= sum(choices))
                model.AddHint(variable, int(student in section.student_ids and period == section.period))
                entries.append((variable, key, index))
                by_request[key].append(variable)
                by_slot[(student, semester, period)].append(variable)
                by_section[index].append(variable)
                if section.offering_id in linked_ids:
                    slot = (student, section.offering_id, period)
                    linked_enrollments[slot].append(variable)
                    for teacher, indicator in teachers_by_section_period[(index, period)]:
                        link_key = (student, section.offering_id, teacher, period)
                        if link_key not in linked:
                            linked[link_key] = model.NewBoolVar(f"joint_linked_{len(linked)}")
                            model.AddHint(linked[link_key], int(link_key in initial_linked))
                            linked_teachers[slot].append(linked[link_key])
                        model.Add(variable <= linked[link_key]).OnlyEnforceIf(indicator)
    for variables in (*by_request.values(), *by_slot.values()):
        model.AddAtMostOne(variables)
    if not initial_report.evaluation.violations:
        for key in initial_fulfilled:
            if requests.get(key) == 0:
                model.Add(sum(by_request.get(key, ())) == 1)
    for index, variables in by_section.items():
        offering = offerings[initial.sections[index].offering_id]
        model.Add(sum(variables) <= capacities[require_text(offering, "room_type")])
    for key, variables in linked_enrollments.items():
        model.Add(sum(variables) == sum(linked_teachers[key]))
    linked_keys = set(linked)
    for left, right in pairs:
        keys = {(student, teacher, period) for student, offering, teacher, period in linked_keys
                if offering in (left, right)}
        for student, teacher, period in keys:
            model.Add(linked.get((student, left, teacher, period), 0)
                      == linked.get((student, right, teacher, period), 0))
    deficits: dict[bool, list[cp_model.IntVar]] = {True: [], False: []}
    for (student, semester), counts in requirements.items():
        for core, count in zip((True, False), counts, strict=True):
            variable = model.NewIntVar(0, count, f"joint_deficit_{student}_{semester}_{core}")
            assigned = [v for key, variables in by_request.items()
                        if key[:2] == (student, semester) and (requests[key] == 0) == core for v in variables]
            model.Add(variable >= count - sum(assigned))
            initial_count = sum(key in initial_fulfilled for key in requests
                                if key[:2] == (student, semester) and (requests[key] == 0) == core)
            model.AddHint(variable, max(0, count - initial_count))
            deficits[core].append(variable)

    def balanced_objective():
        def description(row) -> str:
            value = row.get("preference_description")
            return value.strip().casefold() if isinstance(value, str) else ""

        course_scores = {
            (require_text(row, "teacher"), require_text(row, "course")):
            (3 if description(row) == "required" else require_integer(row, "teacher_course_score"), description(row))
            for row in tables["teacher_course_preferences"]
        }
        room_scores = {
            (require_text(row, "teacher"), require_text(row, "course"), require_text(row, "room")):
            (3 if description(row) == "required" else require_integer(row, "room_score"), description(row))
            for row in tables["teacher_room_preferences"]
        }
        def maximum(table: str) -> int:
            values = [require_integer(row, "score") for row in tables[table]
                      if description(row) != "required" and require_integer(row, "score") > 0]
            if not values:
                raise ValueError(f"{table} must include a positive non-required preference score")
            return max(values)

        course_max, preference_max = maximum("course_preference_scores"), maximum("preference_scores")
        earned_terms: list[tuple[cp_model.IntVar, int]] = []
        ideal_terms: list[tuple[cp_model.IntVar, int]] = []
        ideal_ranges: list[tuple[int, int]] = []
        ideal_constant = len(initial.sections) * (course_max + preference_max)
        teacher_slots: dict[tuple[str, str, str], list[cp_model.IntVar]] = defaultdict(list)
        for section, choices in zip(initial.sections, options, strict=True):
            offering = offerings.get(section.offering_id)
            if offering is None:
                continue
            course = require_text(offering, "course")
            changes = [0]
            for variable, teacher, room, period in choices:
                teacher_slots[(section.semester, teacher, period)].append(variable)
                course_score, course_desc = course_scores[(teacher, course)]
                room_score, room_desc = room_scores[(teacher, course, room)]
                earned_terms.append((variable, course_score + room_score))
                change = ((3 - course_max if course_desc == "required" else 0)
                          + (3 - preference_max if room_desc == "required" else 0))
                ideal_terms.append((variable, change))
                changes.append(change)
            ideal_ranges.append((min(changes), max(changes)))
        required = [row for row in tables["teacher_period_block_preferences"] if description(row) == "required"]
        required_slots = {(require_text(row, "semester"), require_text(row, "teacher"), require_text(row, "period"))
                          for row in required}
        required_planning = {(require_text(row, "semester"), require_text(row, "teacher")) for row in required
                             if require_text(row, "block_reason").strip().casefold() == "planning"}
        earned_constant = 3 * len(required)
        ideal_constant += 3 * len(required)
        ideal_constant += preference_max * len({(semester, teacher) for semester, teacher, _ in planning}
                                               - required_planning)
        for row in tables["teacher_period_block_preferences"]:
            if description(row) == "required":
                continue
            semester, teacher, period = (require_text(row, "semester"), require_text(row, "teacher"),
                                         require_text(row, "period"))
            reason = require_text(row, "block_reason").strip().casefold()
            score = require_integer(row, "teacher_period_block_score")
            slot = (semester, teacher, period)
            if reason == "planning" and (semester, teacher) not in required_planning and slot in planning:
                earned_terms.append((planning[slot], score))
            elif reason == "admin":
                ideal_constant += preference_max
                if slot not in required_slots:
                    free = model.NewBoolVar(f"joint_admin_{len(earned_terms)}")
                    model.Add(free + planning.get(slot, 0) + sum(teacher_slots.get(slot, ())) == 1)
                    occupied = any(section.semester == semester and section.teacher == teacher and section.period == period
                                   for section in initial.sections)
                    occupied |= any(block.semester == semester and block.teacher == teacher and block.period == period
                                    and block.block_reason.strip().casefold() == "planning"
                                    for block in initial.teacher_blocks or ())
                    model.AddHint(free, int(not occupied))
                    earned_terms.append((free, score))
        teacher_earned = earned_constant + sum(v * score for v, score in earned_terms)
        min_ideal = ideal_constant + sum(low for low, _ in ideal_ranges)
        max_ideal = ideal_constant + sum(high for _, high in ideal_ranges)
        if min_ideal <= 0:
            raise ValueError("Joint teacher satisfaction requires a positive ideal score")
        teacher_ideal = model.NewIntVar(min_ideal, max_ideal, "joint_teacher_ideal")
        model.Add(teacher_ideal == ideal_constant + sum(v * score for v, score in ideal_terms))
        model.AddHint(teacher_ideal, initial_report.overall.ideal)
        teacher_range = (abs(earned_constant) + sum(abs(score) for _, score in earned_terms)) * 10000
        if teacher_range >= 2**62:
            raise ValueError("Joint teacher satisfaction exceeds the supported optimization range")
        teacher_pct = model.NewIntVar(-teacher_range, teacher_range, "joint_teacher_basis_points")
        model.AddDivisionEquality(teacher_pct, teacher_earned * 10000, teacher_ideal)
        def basis_points(earned: int, ideal: int) -> int:
            scaled = abs(earned) * 10000 // ideal
            return scaled if earned >= 0 else -scaled

        model.AddHint(teacher_pct, basis_points(initial_report.overall.earned, initial_report.overall.ideal))
        ranks = sorted(rank for rank in weights if rank != 0)
        student_ideal = sum(sum(weights[rank] for rank in ranks[:count]) for _, count in requirements.values())
        elective_entries = [(v, weights[requests[key]]) for v, key, _ in entries if requests[key] != 0]
        student_score = sum(v * score for v, score in elective_entries)
        if student_ideal > 0:
            student_range = sum(abs(score) for _, score in elective_entries) * 10000
            if student_range >= 2**62:
                raise ValueError("Joint student satisfaction exceeds the supported optimization range")
            student_pct = model.NewIntVar(-student_range, student_range, "joint_student_basis_points")
            model.AddDivisionEquality(student_pct, student_score * 10000, student_ideal)
            model.AddHint(student_pct, basis_points(initial_report.elective.earned, student_ideal))
            balanced = student_pct + teacher_pct
        else:
            balanced = teacher_pct
        return balanced

    objectives = (
        ("core_requests", True, sum(v for v, key, _ in entries if requests[key] == 0)),
        ("core_shortfall", False, sum(deficits[True])),
        ("elective_shortfall", False, sum(deficits[False])),
        ("balanced_satisfaction_basis_points", True, None),
    )
    solved: cp_model.CpSolver | None = None
    name = "UNKNOWN"
    initial_enrollment_count = sum(len(section.student_ids) for section in initial.sections)
    initial_feasible = (
        not initial_report.evaluation.violations and initial.teacher_blocks is not None
        and len(initial_fulfilled) == initial_enrollment_count and initial_fulfilled <= requests.keys()
    )
    initial_core = sum(key in initial_fulfilled for key, rank in requests.items() if rank == 0)
    initial_shortfalls = {
        core: sum(max(0, counts[0 if core else 1] - sum(
            key in initial_fulfilled for key, rank in requests.items()
            if key[:2] == student_semester and (rank == 0) == core
        )) for student_semester, counts in requirements.items())
        for core in (True, False)
    }
    for index, (label, maximize, objective) in enumerate(objectives):
        if objective is None:
            objective = balanced_objective()
        remaining = deadline - monotonic()
        if remaining <= 0.1:
            phases.append(OptimizationPhase(label, "TIME_LIMIT"))
            break
        trivial_value = None
        if initial_feasible and solved is None:
            if label == "core_requests" and initial_core == sum(rank == 0 for rank in requests.values()):
                trivial_value = initial_core
            elif ((label == "core_shortfall" and initial_shortfalls[True] == 0)
                  or (label == "elective_shortfall" and initial_shortfalls[False] == 0)):
                trivial_value = 0
        if trivial_value is not None:
            model.Add(objective == trivial_value)
            phases.append(OptimizationPhase(label, "OPTIMAL", float(trivial_value), float(trivial_value)))
            continue
        if maximize:
            model.Maximize(objective)
        else:
            model.Minimize(objective)
        solver = _solver(remaining / (len(objectives) - index), seed, workers)
        status = solver.Solve(model)
        phase_status = solver.StatusName(status)
        if status == cp_model.MODEL_INVALID:
            raise ValueError(f"Invalid joint scheduling model: {model.Validate()}")
        found = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
        objective_value = solver.Value(objective) if found else None
        phases.append(OptimizationPhase(label, phase_status, objective_value,
                                        solver.BestObjectiveBound() if found else None))
        if not found:
            break
        solved = solver
        name = phase_status
        assert objective_value is not None
        model.Add(objective == objective_value)
        model.ClearHints()
        for choices in options:
            for variable, _, _, _ in choices:
                model.AddHint(variable, solver.Value(variable))
        for variable in (*unplaced, *planning.values(), *mismatches):
            model.AddHint(variable, solver.Value(variable))
        for variable, _, _ in entries:
            model.AddHint(variable, solver.Value(variable))
        for variable in (*teacher_indicators, *linked.values(), *deficits[True], *deficits[False]):
            model.AddHint(variable, solver.Value(variable))
    if solved is None:
        return None
    enrollment: dict[int, list[str]] = defaultdict(list)
    for variable, key, index in entries:
        if solved.Value(variable):
            enrollment[index].append(key[0])
    return solved, name, enrollment
