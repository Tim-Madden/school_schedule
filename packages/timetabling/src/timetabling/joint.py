"""Joint master and student optimization."""

from __future__ import annotations

from collections import Counter, defaultdict
from fractions import Fraction
from time import monotonic
from typing import TYPE_CHECKING

from timetabling.input import (
    course_core_types,
    course_repeatability,
    elective_targets,
    grade_allowed,
    linked_offering_pairs,
    linked_elective_requests,
    placeholder_wish,
    require_integer,
    require_text,
)
from timetabling.linked_students import linked_section_components

if TYPE_CHECKING:
    from ortools.sat.python import cp_model

    from timetabling.input import TimetableInput
    from timetabling.models import Section, Solution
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


def select_student_neighborhood(
    school: TimetableInput, initial: Solution, course_limit: int, student_limit: int, offset: int,
    fairness_first: bool = True, resource_course_limit: int = 0,
) -> tuple[frozenset[tuple[str, str]], frozenset[str], int]:
    from timetabling.satisfaction import _annual_elective_totals

    tables = school.tables
    offerings = {require_integer(row, "offering_id"): row for row in tables["course_offerings"]}
    repeatable = course_repeatability(offerings)
    weights = {require_integer(row, "wish_priority"): require_integer(row, "weight") for row in tables["wishes"]}
    requests: dict[tuple[str, str], list[tuple[str, int]]] = defaultdict(list)
    for row in tables["student_wishes"]:
        requests[(require_text(row, "student_id"), require_text(row, "semester"))].append(
            (require_text(row, "course"), require_integer(row, "wish_priority"))
        )
    sections: dict[tuple[str, str], list[Section]] = defaultdict(list)
    enrolled: dict[tuple[str, str], list[Section]] = defaultdict(list)
    for section in initial.sections:
        offering = offerings.get(section.offering_id)
        if offering is None or section.period is None or section.teacher is None or section.room is None:
            continue
        course = require_text(offering, "course")
        sections[(section.semester, course)].append(section)
        for student in section.student_ids:
            enrolled[(student, section.semester)].append(section)
    requirements = {
        (require_text(row, "student_id"), require_text(row, "semester")):
        (require_integer(row, "core_count"), require_integer(row, "elective_count"))
        for row in tables["student_semester"]
    }
    students = {require_text(row, "student_id"): row for row in tables["students"]}
    request_ranks = {
        (student, semester, course): rank
        for (student, semester), wishes in requests.items() for course, rank in wishes
    }
    core_types = course_core_types(tables)
    request_ranks = linked_elective_requests(offerings, core_types, request_ranks)
    components = linked_section_components(offerings, initial.sections)
    sections_by_id = {section.section_id: section for section in initial.sections}

    def eligible_component(student: str, section: Section) -> tuple[Section, ...]:
        component = components.get(section.section_id)
        if component == ():
            return ()
        members = tuple(sections_by_id[section_id] for section_id in component) if component else (section,)
        if any(
            item.period is None or item.teacher is None or item.room is None
            or (student, item.semester, require_text(offerings[item.offering_id], "course")) not in request_ranks
            or not grade_allowed(students[student], offerings[item.offering_id])
            for item in members
        ):
            return ()
        return members

    fulfilled: Counter[tuple[str, str, str]] = Counter()
    for (student, semester), student_sections in enrolled.items():
        for section in student_sections:
            course = require_text(offerings[section.offering_id], "course")
            key = (student, semester, course)
            if repeatable[course]:
                fulfilled[key] += 1
            else:
                fulfilled[key] = 1
    earned, ideal = _annual_elective_totals(
        elective_targets(request_ranks, core_types), weights, request_ranks, fulfilled, core_types,
    )
    priorities: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    unresolved: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
    eligible: dict[tuple[str, str, str], list[Section]] = defaultdict(list)
    for (student, semester), wishes in requests.items():
        assigned = Counter(require_text(offerings[s.offering_id], "course") for s in enrolled[(student, semester)])
        ranks = dict(wishes)
        core_count = sum(count for course, count in assigned.items() if ranks.get(course) == 0)
        elective_count = sum(count for course, count in assigned.items() if ranks.get(course) != 0)
        required_core, required_elective = requirements[(student, semester)]
        priorities[student][1] += max(0, required_core - core_count) + max(0, required_elective - elective_count)
        for course, rank in wishes:
            missing = assigned[course] == 0
            needs_repeat = repeatable[course] and (rank != 0 or core_count < required_core)
            if not missing and not needs_repeat:
                continue
            candidates = [
                section for section in sections[(semester, course)]
                if student not in section.student_ids and eligible_component(student, section)
            ]
            if not candidates:
                continue
            if rank == 0 and missing:
                priorities[student][0] += 1
            if missing:
                priorities[student][2] += weights[rank]
            unresolved[student].append((rank, semester, course))
            eligible[(student, semester, course)] = candidates
    if fairness_first:
        ranked = sorted(unresolved, key=lambda student: (
            -priorities[student][0],
            0 if ideal[student] > 0 else 1,
            Fraction(earned[student], ideal[student]) if ideal[student] > 0 else Fraction(),
            -priorities[student][1], -priorities[student][2], student,
        ))
    else:
        ranked = sorted(unresolved, key=lambda student: (*(-value for value in priorities[student]), student))
    if not ranked:
        return select_joint_courses(school, initial, course_limit), frozenset(), offset
    start = offset % len(ranked)
    count = min(student_limit, len(ranked))
    targets = [ranked[(start + index) % len(ranked)] for index in range(count)]
    selected: set[tuple[str, str]] = set()
    for student in targets:
        for _, semester, course in sorted(unresolved[student]):
            key = (semester, course)
            if len(selected) >= course_limit and key not in selected:
                continue
            selected.add(key)
            target_sections = (
                member for section in eligible[(student, semester, course)]
                for member in eligible_component(student, section)
            )
            blockers = sorted({
                (member.semester, require_text(offerings[section.offering_id], "course"))
                for member in target_sections for section in enrolled[(student, member.semester)]
                if section.period == member.period
            })
            for blocker in blockers:
                if len(selected) >= course_limit:
                    break
                selected.add(blocker)
    keys = {
        offering: (require_text(row, "semester"), require_text(row, "course"))
        for offering, row in offerings.items()
    }
    pairs = linked_offering_pairs(offerings)

    def include_linked() -> None:
        changed = True
        while changed:
            changed = False
            for left, right in pairs:
                if keys[left] in selected or keys[right] in selected:
                    before = len(selected)
                    selected.update((keys[left], keys[right]))
                    changed |= len(selected) != before

    include_linked()
    if fairness_first and resource_course_limit:
        seeds = [section for key in selected for section in sections[key]]
        teachers = {(section.semester, section.teacher) for section in seeds}
        rooms = {(section.semester, section.room) for section in seeds}
        scores: Counter[tuple[str, str]] = Counter()
        for section in initial.sections:
            if section.offering_id not in keys or section.teacher is None or section.room is None:
                continue
            key = keys[section.offering_id]
            if key not in selected:
                scores[key] += 2 * ((section.semester, section.teacher) in teachers)
                scores[key] += (section.semester, section.room) in rooms
        selected.update(key for key, score in scores.most_common(resource_course_limit) if score)
        include_linked()
    unlocked = set(targets)
    if fairness_first:
        for key in selected:
            for section in sections[key]:
                unlocked.update(section.student_ids)
    return frozenset(selected), frozenset(unlocked), offset + count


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
    selected_students: frozenset[str] | None = None,
    fairness_first: bool = True,
) -> tuple[cp_model.CpSolver, str, dict[int, list[str]]] | None:
    from ortools.sat.python import cp_model

    from timetabling.satisfaction import _annual_elective_totals, _elective_ideal_weights, report_satisfaction
    from timetabling.solve import OptimizationPhase, _solver

    deadline = monotonic() + seconds
    tables = school.tables
    offerings = {require_integer(row, "offering_id"): row for row in tables["course_offerings"]}
    requests = {
        (require_text(row, "student_id"), require_text(row, "semester"), require_text(row, "course")):
        require_integer(row, "wish_priority") for row in tables["student_wishes"]
    }
    core_types = course_core_types(tables)
    any_rank, any_weight = placeholder_wish(tables["wishes"])
    repeatable = course_repeatability(offerings)
    roots = {offering_id: offering_id for offering_id in offerings}
    for left, right in pairs:
        old, new = roots[right], roots[left]
        for offering_id, root in roots.items():
            if root == old:
                roots[offering_id] = new
    representatives: dict[tuple[int, str], int] = {}
    for offering_id, offering in offerings.items():
        key = (roots[offering_id], require_text(offering, "course"))
        representatives[key] = min(offering_id, representatives.get(key, offering_id))
    weights = {require_integer(row, "wish_priority"): require_integer(row, "weight") for row in tables["wishes"]}
    capacities = {require_text(row, "room_type"): require_integer(row, "seats_max") for row in tables["room_types"]}
    requirements = {
        (require_text(row, "student_id"), require_text(row, "semester")):
        (require_integer(row, "core_count"), require_integer(row, "elective_count"))
        for row in tables["student_semester"]
    }
    student_rows = {require_text(row, "student_id"): row for row in tables["students"]}
    initial_report = report_satisfaction(school, initial)
    initial_fulfilled = {
        (student, section.semester, require_text(offerings[section.offering_id], "course"))
        for section in initial.sections if section.offering_id in offerings and section.teacher is not None
        and section.room is not None and section.period is not None for student in section.student_ids
    }
    initial_counts = Counter(
        (student, section.semester, require_text(offerings[section.offering_id], "course"))
        for section in initial.sections if section.offering_id in offerings and section.teacher is not None
        and section.room is not None and section.period is not None for student in set(section.student_ids)
    )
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
    elective_requests = linked_elective_requests(offerings, core_types, requests)
    candidate_ranks = dict(elective_requests)
    for student, semester, course in sorted(initial_fulfilled):
        if student in student_rows and (semester, course) in core_types and not core_types[(semester, course)]:
            candidate_ranks.setdefault((student, semester, course), any_rank)
    if any_weight > 0:
        for student in student_rows:
            for semester, course in courses:
                if not core_types[(semester, course)]:
                    candidate_ranks.setdefault((student, semester, course), any_rank)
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
    by_student_course: dict[tuple[str, str], list[cp_model.IntVar]] = defaultdict(list)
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
    for key in candidate_ranks:
        if monotonic() >= deadline:
            phases.append(OptimizationPhase("joint_model", "TIME_LIMIT"))
            return None
        student, semester, course = key
        for index in courses.get((semester, course), ()):
            section = initial.sections[index]
            frozen = (
                selected_students is not None
                and (student not in selected_students
                     or (fairness_first and selected_courses is not None and (semester, course) not in selected_courses))
            )
            if frozen and student not in section.student_ids:
                continue
            if not grade_allowed(student_rows[student], offerings[section.offering_id]):
                continue
            frozen_variables = []
            for period, choices in options_by_section[index]:
                variable = model.NewBoolVar(f"joint_enrollment_{len(entries)}")
                frozen_variables.append(variable)
                model.Add(variable <= sum(choices))
                model.AddHint(variable, int(student in section.student_ids and period == section.period))
                entries.append((variable, key, index))
                by_request[key].append(variable)
                if (not repeatable[course]
                        and section.offering_id == representatives[(roots[section.offering_id], course)]):
                    by_student_course[(student, course)].append(variable)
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
            if frozen:
                model.Add(sum(frozen_variables) == 1)
    for variables in (*by_student_course.values(), *by_slot.values()):
        model.AddAtMostOne(variables)
    core_fulfilled = []
    for key, rank in requests.items():
        if rank == 0 and by_request.get(key):
            variable = model.NewBoolVar(f"joint_core_fulfilled_{len(core_fulfilled)}")
            model.AddMaxEquality(variable, by_request[key])
            model.AddHint(variable, int(key in initial_fulfilled))
            core_fulfilled.append(variable)
    if not initial_report.evaluation.violations:
        for key in initial_fulfilled:
            if requests.get(key) == 0:
                model.Add(sum(by_request.get(key, ())) >= 1)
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
                        if key[:2] == (student, semester) and (candidate_ranks[key] == 0) == core for v in variables]
            model.Add(variable >= count - sum(assigned))
            initial_count = sum(initial_counts[key] for key in candidate_ranks
                                if key[:2] == (student, semester) and (candidate_ranks[key] == 0) == core)
            model.AddHint(variable, max(0, count - initial_count))
            deficits[core].append(variable)

    targets = elective_targets(elective_requests, core_types)
    initial_earned, initial_ideal = _annual_elective_totals(
        targets, weights, elective_requests, initial_counts, core_types
    )
    elective_entries: dict[tuple[str, str], list[cp_model.IntVar]] = defaultdict(list)
    earned_entries: dict[str, list[tuple[cp_model.IntVar, int]]] = defaultdict(list)
    for variable, key, _ in entries:
        if not core_types[(key[1], key[2])] and elective_requests.get(key) != 0:
            elective_entries[key[:2]].append(variable)
            if key in elective_requests:
                earned_entries[key[0]].append((variable, weights[elective_requests[key]]))
    max_count = max([len(tables["periods"]), *targets.values()], default=0)
    ranked_weights = sorted((weight for rank, weight in weights.items() if rank != 0), reverse=True)
    per_semester_weights = _elective_ideal_weights(weights, elective_requests, core_types)
    ideal_options = {
        key: [sum(ranks[:count]) for count in range(max_count + 1)]
        for key, ranks in per_semester_weights.items()
    }
    default_ideals = [sum(ranked_weights[:count]) for count in range(max_count + 1)]
    if any(value < 0 for options in (default_ideals, *ideal_options.values()) for value in options):
        raise ValueError("Joint elective ideal weights must be nonnegative")
    max_semester_ideal = max(
        (value for options in (default_ideals, *ideal_options.values()) for value in options), default=0
    )
    max_annual_ideal = max_semester_ideal * len(tables["semesters"])
    annual_ideals: dict[str, cp_model.IntVar] = {}
    for student in student_rows:
        parts = []
        for row in tables["semesters"]:
            semester = require_text(row, "semester")
            key = (student, semester)
            variables = elective_entries[key]
            target = targets.get(key, 0)
            count = model.NewIntVar(0, max_count, f"joint_elective_count_{len(parts)}_{student}")
            model.AddMaxEquality(count, [sum(variables), target])
            ideal = model.NewIntVar(0, max_semester_ideal, f"joint_elective_ideal_{len(parts)}_{student}")
            model.AddElement(count, ideal_options.get(key, default_ideals), ideal)
            parts.append(ideal)
        total = model.NewIntVar(0, max_annual_ideal, f"joint_annual_ideal_{student}")
        model.Add(total == sum(parts))
        annual_ideals[student] = total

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
        student_score = sum(v * score for terms in earned_entries.values() for v, score in terms)
        if max_annual_ideal > 0:
            student_range = sum(abs(score) for terms in earned_entries.values() for _, score in terms) * 10000
            if student_range >= 2**62:
                raise ValueError("Joint student satisfaction exceeds the supported optimization range")
            student_ideal = model.NewIntVar(1, max(1, max_annual_ideal * len(student_rows)), "joint_student_ideal")
            model.AddMaxEquality(student_ideal, [sum(annual_ideals.values()), 1])
            student_pct = model.NewIntVar(-student_range, student_range, "joint_student_basis_points")
            model.AddDivisionEquality(student_pct, student_score * 10000, student_ideal)
            model.AddHint(student_pct, basis_points(initial_report.elective.earned, max(1, initial_report.elective.ideal)))
            balanced = student_pct + teacher_pct
        else:
            balanced = teacher_pct
        return balanced

    fairness_variables: list[cp_model.IntVar] = []
    fairness_objectives = []
    if fairness_first and max_annual_ideal > 0:
        eligible = list(student_rows)
        if eligible:
            scale = max_annual_ideal**2 + 1
            scores = []
            initial_scores = []
            maximum_bound = max(1, max(
                scale * sum(abs(weight) for _, weight in earned_entries[student]) for student in eligible
            ))
            for student in eligible:
                terms = earned_entries[student]
                bound = maximum_bound
                if bound >= 2**62:
                    raise ValueError("Joint fairness score exceeds the supported optimization range")
                denominator = model.NewIntVar(1, max_annual_ideal, f"joint_fair_ideal_{len(scores)}")
                model.AddMaxEquality(denominator, [annual_ideals[student], 1])
                raw_score = model.NewIntVar(-bound, bound, f"joint_fair_raw_score_{len(scores)}")
                model.AddDivisionEquality(raw_score, sum(variable * weight for variable, weight in terms) * scale,
                                          denominator)
                active = model.NewBoolVar(f"joint_fair_active_{len(scores)}")
                model.Add(annual_ideals[student] > 0).OnlyEnforceIf(active)
                model.Add(annual_ideals[student] == 0).OnlyEnforceIf(active.Not())
                score = model.NewIntVar(-bound, bound, f"joint_fair_score_{len(scores)}")
                model.Add(score == raw_score).OnlyEnforceIf(active)
                model.Add(score == 0).OnlyEnforceIf(active.Not())
                scores.append(score)
                if initial_ideal[student] > 0:
                    value = initial_earned[student] * scale
                    initial_scores.append((abs(value) // initial_ideal[student]) * (1 if value >= 0 else -1))
                else:
                    initial_scores.append(0)
            minimum = model.NewIntVar(-maximum_bound, maximum_bound, "joint_fair_minimum")
            model.AddMinEquality(minimum, scores)
            threshold = min(initial_scores)
            at_bottom = []
            for score in scores:
                variable = model.NewBoolVar(f"joint_fair_bottom_{len(at_bottom)}")
                model.Add(score <= threshold).OnlyEnforceIf(variable)
                model.Add(score > threshold).OnlyEnforceIf(variable.Not())
                at_bottom.append(variable)
            if maximum_bound * len(scores) >= 2**62:
                raise ValueError("Joint fairness mean exceeds the supported optimization range")
            fairness_variables.extend((*scores, minimum, *at_bottom))
            fairness_objectives = [
                ("minimum_student_elective", True, minimum),
                ("students_at_previous_minimum", False, sum(at_bottom)),
                ("mean_student_elective", True, sum(scores)),
            ]
    objectives = [
        ("core_requests", True, sum(core_fulfilled)),
        ("core_shortfall", False, sum(deficits[True])),
        *fairness_objectives,
        ("elective_shortfall", False, sum(deficits[False])),
        *([("filled_student_periods", True, sum(variable for variable, _, _ in entries))] if fairness_first else []),
        ("wish_points", True, sum(weights[candidate_ranks[key]] * variable for variable, key, _ in entries)),
        ("balanced_satisfaction_basis_points", True, None),
    ]
    solved: cp_model.CpSolver | None = None
    name = "UNKNOWN"
    initial_feasible = (
        not initial_report.evaluation.violations and initial.teacher_blocks is not None
    )
    initial_core = sum(key in initial_fulfilled for key, rank in requests.items() if rank == 0)
    initial_shortfalls = {
        core: sum(max(0, counts[0 if core else 1] - sum(
            initial_counts[key] for key, rank in candidate_ranks.items()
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
        for variable in (*teacher_indicators, *linked.values(), *core_fulfilled, *deficits[True], *deficits[False],
                         *fairness_variables):
            model.AddHint(variable, solver.Value(variable))
    if solved is None:
        return None
    enrollment: dict[int, list[str]] = defaultdict(list)
    for variable, key, index in entries:
        if solved.Value(variable):
            enrollment[index].append(key[0])
    return solved, name, enrollment
