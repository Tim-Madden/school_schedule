"""Reversible timetable edits and affected-resource evaluation."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from typing import Generic, TypeVar

from timetabling.evaluation import (
    Evaluation,
    Violation,
    _any_record_issues,
    _block_conflict,
    _EvaluationContext,
    _linked_student_violations,
    _repeatability_violations,
    _requirement_summary,
    evaluate,
)
from timetabling.input import TimetableInput, linked_offering_pairs, require_text
from timetabling.models import Section, Solution, StudentRequest, UnfilledPeriod

OccupancyKey = tuple[str, str, str, str]
StudentKey = tuple[str, str]
RequestKey = tuple[str, str, str]
Record = TypeVar("Record", StudentRequest, UnfilledPeriod)


@dataclass(frozen=True)
class _RecordGroup(Generic[Record]):
    records: tuple[Record, ...]
    order: tuple[int, ...]


@dataclass(frozen=True)
class _Undo:
    sections: tuple[Section, ...]
    unmet: tuple[tuple[StudentKey, _RecordGroup[StudentRequest] | None], ...]
    unfilled: tuple[tuple[StudentKey, _RecordGroup[UnfilledPeriod] | None], ...]


class TimetableState:
    """Mutable search state. Trial moves may create violations; inspect evaluation before accepting."""

    def __init__(self, school: TimetableInput, solution: Solution) -> None:
        self._context = _EvaluationContext(school)
        self._sections = {section.section_id: section for section in solution.sections}
        self._teacher_blocks = solution.teacher_blocks
        self._block_keys = {
            (block.semester, block.teacher, block.period)
            for block in solution.teacher_blocks or ()
            if block.period is not None
        }
        if len(self._sections) != len(solution.sections):
            raise ValueError("Section IDs must be unique for reversible moves")
        self._order = {section.section_id: i for i, section in enumerate(solution.sections)}
        self._periods = tuple(require_text(row, "period") for row in school.tables["periods"])
        self._unmet = self._group_records(solution.unmet_requests)
        self._unfilled = self._group_records(solution.unfilled_periods)
        self._next_unmet = len(solution.unmet_requests)
        self._next_unfilled = len(solution.unfilled_periods)
        self._requests_by_student: dict[StudentKey, list[RequestKey]] = defaultdict(list)
        for key in self._context.requests:
            self._requests_by_student[key[:2]].append(key)
        self._occupancy: dict[OccupancyKey, set[str]] = defaultdict(set)
        self._loads: dict[tuple[str, str], set[str]] = defaultdict(set)
        self._enrollments: dict[StudentKey, set[str]] = defaultdict(set)
        self._offerings: dict[int, set[str]] = defaultdict(set)
        self._request_counts: Counter[RequestKey] = Counter()
        self._points = 0
        self._local: dict[str, tuple[Violation, ...]] = {}
        self._conflicts: dict[OccupancyKey, Violation] = {}
        self._workloads: dict[tuple[str, str], Violation] = {}
        self._linked: dict[tuple[int, int], Violation] = {}
        self._linked_students: dict[tuple[int, int], tuple[Violation, ...]] = {}
        self._pairs = linked_offering_pairs(self._context.offerings)
        self._pairs_by_offering: dict[int, set[tuple[int, int]]] = defaultdict(set)
        for pair in self._pairs:
            for offering in pair:
                self._pairs_by_offering[offering].add(pair)
        initial_evaluation = evaluate(school, solution)
        static_codes = {
            "section_count",
            "unknown_teacher_block",
            "unplaced_teacher_block",
            "teacher_block_overlap",
            "planning_count",
            "missing_required_block",
        }
        self._static = tuple(issue for issue in initial_evaluation.violations if issue.code in static_codes)
        self._unchecked = initial_evaluation.unchecked_rules
        self._history: list[_Undo] = []
        for section in solution.sections:
            self._index(section, True)
            self._local[section.section_id] = self._section_violations(section)
        self._refresh(set(self._occupancy), set(self._loads), set(self._pairs))

    def _section_violations(self, section: Section) -> tuple[Violation, ...]:
        return self._context.evaluate(Solution((section,)), aggregate=False).violations + _block_conflict(
            section, self._block_keys, self._context.blocked_teachers
        )

    @staticmethod
    def _group_records(records: tuple[Record, ...]) -> dict[StudentKey, _RecordGroup[Record]]:
        groups: dict[StudentKey, list[tuple[int, Record]]] = {}
        for position, record in enumerate(records):
            key = (record.student_id, record.semester)
            groups.setdefault(key, []).append((position, record))
        return {
            key: _RecordGroup(tuple(record for _, record in group), tuple(position for position, _ in group))
            for key, group in groups.items()
        }

    @staticmethod
    def _records(groups: dict[StudentKey, _RecordGroup[Record]]) -> tuple[Record, ...]:
        positioned = [
            (position, record)
            for group in groups.values()
            for position, record in zip(group.order, group.records, strict=True)
        ]
        return tuple(record for _, record in sorted(positioned, key=lambda item: item[0]))

    def _occupancy_keys(self, section: Section) -> set[OccupancyKey]:
        context = self._context
        if section.semester not in context.semesters or section.period not in context.periods:
            return set()
        period = section.period
        assert period is not None
        keys: set[OccupancyKey] = set()
        if section.teacher in context.teacher_limits:
            assert section.teacher is not None
            keys.add(("teacher", section.semester, period, section.teacher))
        if section.room in context.rooms:
            assert section.room is not None
            keys.add(("room", section.semester, period, section.room))
        keys.update(
            ("student", section.semester, period, student)
            for student in section.student_ids
            if student in context.students
        )
        return keys

    def _load_key(self, section: Section) -> tuple[str, str] | None:
        if section.semester in self._context.semesters and section.teacher in self._context.teacher_limits:
            assert section.teacher is not None
            return (section.semester, section.teacher)
        return None

    def _scored_requests(self, section: Section) -> set[RequestKey]:
        context = self._context
        offering = context.offerings.get(section.offering_id)
        if (
            offering is None
            or section.semester != require_text(offering, "semester")
            or section.period not in context.periods
            or section.teacher not in context.teacher_limits
            or section.room not in context.rooms
        ):
            return set()
        course = require_text(offering, "course")
        return {
            (student, section.semester, course)
            for student in section.student_ids
            if student in context.students and (
                (student, section.semester, course) in context.requests
                or not context.core_types[(section.semester, course)]
            )
        }

    def _index(self, section: Section, add: bool) -> None:
        sid = section.section_id
        keys = self._occupancy_keys(section)
        load = self._load_key(section)
        offering = self._context.offerings.get(section.offering_id)
        collections = [(self._occupancy, key) for key in keys]
        if load is not None:
            collections.append((self._loads, load))
        if offering is not None and section.semester == require_text(offering, "semester"):
            collections.append((self._offerings, section.offering_id))
        collections.extend((self._enrollments, (student, section.semester)) for student in set(section.student_ids))
        for index, key in collections:
            if add:
                index[key].add(sid)
            else:
                index[key].remove(sid)
                if not index[key]:
                    del index[key]
        for key in self._scored_requests(section):
            previous = self._request_counts[key]
            self._request_counts[key] += 1 if add else -1
            weight = self._context.wish_points[self._context.scored_ranks.get(key, self._context.any_priority)]
            if add and (previous == 0 or self._context.repeatable[key[2]]):
                self._points += weight
            elif not add and (previous == 1 or self._context.repeatable[key[2]]):
                self._points -= weight
            if not self._request_counts[key]:
                del self._request_counts[key]

    def _refresh(self, occupancy: set[OccupancyKey], loads: set[tuple[str, str]], pairs: set[tuple[int, int]]) -> None:
        for key in sorted(occupancy):
            self._conflicts.pop(key, None)
            section_ids = self._occupancy.get(key, set())
            if len(section_ids) > 1:
                kind, semester, period, resource = key
                self._conflicts[key] = Violation(
                    f"{kind}_conflict",
                    f"{kind.title()} {resource!r} is double-booked in {semester!r}, period {period!r}.",
                    tuple(sorted(section_ids, key=self._order.__getitem__)),
                )
        for key in sorted(loads):
            self._workloads.pop(key, None)
            semester, teacher = key
            count = len(self._loads.get(key, set()))
            limit = self._context.teacher_limits[teacher]
            if count > limit:
                self._workloads[key] = Violation(
                    "teacher_workload", f"Teacher {teacher!r} has {count} sections in {semester!r}; limit {limit}."
                )
        for pair in sorted(pairs):
            self._linked.pop(pair, None)
            left, right = (
                [self._sections[sid] for sid in sorted(self._offerings.get(oid, set()), key=self._order.__getitem__)]
                for oid in pair
            )
            a = Counter((s.teacher, s.period) for s in left if s.teacher is not None and s.period is not None)
            b = Counter((s.teacher, s.period) for s in right if s.teacher is not None and s.period is not None)
            if a != b or sum(a.values()) != len(left) or sum(b.values()) != len(right):
                self._linked[pair] = Violation(
                    "linked_sections",
                    f"Linked offerings {pair[0]} and {pair[1]} must have matching teachers and periods.",
                    tuple(s.section_id for s in (*left, *right)),
                )
            self._linked_students[pair] = _linked_student_violations(left, right)

    def _update_records(self, students: set[StudentKey]) -> None:
        for key in sorted(students):
            student, semester = key
            if student not in self._context.students or semester not in self._context.semesters:
                continue
            unmet = tuple(
                StudentRequest(*request)
                for request in self._requests_by_student.get(key, ())
                if request not in self._request_counts
            )
            self._unmet[key] = _RecordGroup(unmet, tuple(range(self._next_unmet, self._next_unmet + len(unmet))))
            self._next_unmet += len(unmet)
            occupied = {
                self._sections[sid].period
                for sid in self._enrollments.get(key, ())
                if self._sections[sid].period in self._context.periods
                and self._sections[sid].teacher in self._context.teacher_limits
                and self._sections[sid].room in self._context.rooms
            }
            unfilled = tuple(
                UnfilledPeriod(student, semester, period) for period in self._periods if period not in occupied
            )
            self._unfilled[key] = _RecordGroup(
                unfilled, tuple(range(self._next_unfilled, self._next_unfilled + len(unfilled)))
            )
            self._next_unfilled += len(unfilled)

    def _apply(self, replacements: tuple[Section, ...], *, save: bool) -> _Undo | None:
        old = tuple(self._sections[section.section_id] for section in replacements)
        students = {(student, section.semester) for section in (*old, *replacements) for student in section.student_ids}
        token = (
            _Undo(
                old,
                tuple((key, self._unmet.get(key)) for key in sorted(students)),
                tuple((key, self._unfilled.get(key)) for key in sorted(students)),
            )
            if save
            else None
        )
        occupancy = set().union(*(self._occupancy_keys(section) for section in (*old, *replacements)))
        loads = {key for section in (*old, *replacements) if (key := self._load_key(section)) is not None}
        pairs = set().union(
            *(self._pairs_by_offering.get(section.offering_id, set()) for section in (*old, *replacements))
        )
        for section in old:
            self._index(section, False)
        for section in replacements:
            self._sections[section.section_id] = section
            self._index(section, True)
            self._local[section.section_id] = self._section_violations(section)
        self._refresh(occupancy, loads, pairs)
        self._update_records(students)
        if token is not None:
            self._history.append(token)
        return token

    @property
    def solution(self) -> Solution:
        return Solution(
            tuple(self._sections.values()),
            self._records(self._unmet),
            self._records(self._unfilled),
            self._teacher_blocks,
        )

    @property
    def sections(self) -> tuple[Section, ...]:
        return tuple(self._sections.values())

    def section(self, section_id: str) -> Section:
        return self._sections[section_id]

    def student_sections(self, student: str, semester: str) -> tuple[Section, ...]:
        return tuple(
            self._sections[sid]
            for sid in sorted(self._enrollments.get((student, semester), ()), key=self._order.__getitem__)
        )

    @property
    def evaluation(self) -> Evaluation:
        violations = (
            tuple(issue for issues in self._local.values() for issue in issues)
            + tuple(self._conflicts.values())
            + tuple(self._workloads.values())
            + self._static
            + tuple(self._linked.values())
            + tuple(issue for issues in self._linked_students.values() for issue in issues)
            + _repeatability_violations(self._context, self.sections)
        )
        return Evaluation(
            violations, self._points, self._unchecked,
            _any_record_issues(self._context, self.solution),
            _requirement_summary(self._context, self._request_counts),
        )

    def move_section(self, section_id: str, *, period: str | None = None, room: str | None = None) -> _Undo:
        section = self._sections[section_id]
        if period is not None and period not in self._context.periods:
            raise ValueError(f"Unknown period {period!r}")
        if room is not None and room not in self._context.rooms:
            raise ValueError(f"Unknown room {room!r}")
        updated = replace(
            section,
            period=period if period is not None else section.period,
            room=room if room is not None else section.room,
        )
        if updated == section:
            raise ValueError("Move does not change the section")
        token = self._apply((updated,), save=True)
        assert token is not None
        return token

    def change_teacher(self, section_id: str, teacher: str) -> _Undo:
        section = self._sections[section_id]
        if teacher not in self._context.teacher_limits:
            raise ValueError(f"Unknown teacher {teacher!r}")
        if teacher == section.teacher:
            raise ValueError("Move does not change the teacher")
        token = self._apply((replace(section, teacher=teacher),), save=True)
        assert token is not None
        return token

    def swap_sections(self, first_id: str, second_id: str) -> _Undo:
        first, second = self._sections[first_id], self._sections[second_id]
        if first_id == second_id or first.semester != second.semester:
            raise ValueError("Swap requires two different sections in the same semester")
        if (
            first.period not in self._context.periods
            or second.period not in self._context.periods
            or first.room not in self._context.rooms
            or second.room not in self._context.rooms
        ):
            raise ValueError("Swap requires placed sections")
        if (first.period, first.room) == (second.period, second.room):
            raise ValueError("Swap does not change either section")
        token = self._apply(
            (
                replace(first, period=second.period, room=second.room),
                replace(second, period=first.period, room=first.room),
            ),
            save=True,
        )
        assert token is not None
        return token

    def reassign_student(self, student: str, source_id: str, target_id: str) -> _Undo:
        source, target = self._sections[source_id], self._sections[target_id]
        if source_id == target_id or source.semester != target.semester:
            raise ValueError("Reassignment requires different sections in the same semester")
        if (
            student not in self._context.students
            or source.student_ids.count(student) != 1
            or student in target.student_ids
        ):
            raise ValueError("Student must occur once in the source and not in the target")
        first = self._context.offerings.get(source.offering_id)
        second = self._context.offerings.get(target.offering_id)
        if (
            first is None
            or second is None
            or require_text(first, "semester") != source.semester
            or require_text(second, "semester") != target.semester
            or require_text(first, "course") != require_text(second, "course")
            or (
                (student, source.semester, require_text(first, "course")) not in self._context.requests
                and self._context.core_types[(source.semester, require_text(first, "course"))]
            )
        ):
            raise ValueError("Reassignment requires sections of the same eligible course")
        if (
            target.period not in self._context.periods
            or target.teacher not in self._context.teacher_limits
            or target.room not in self._context.rooms
        ):
            raise ValueError("Reassignment requires a placed target section")
        token = self._apply(
            (
                replace(source, student_ids=tuple(s for s in source.student_ids if s != student)),
                replace(target, student_ids=(*target.student_ids, student)),
            ),
            save=True,
        )
        assert token is not None
        return token

    def _validate_student_target(self, student: str, target: Section, excluding: str | None = None) -> None:
        offering = self._context.offerings.get(target.offering_id)
        if (
            student not in self._context.students
            or offering is None
            or require_text(offering, "semester") != target.semester
            or (
                (student, target.semester, require_text(offering, "course")) not in self._context.requests
                and self._context.core_types[(target.semester, require_text(offering, "course"))]
            )
        ):
            raise ValueError("Student must have requested a core target course in this semester")
        if (
            target.period not in self._context.periods
            or target.teacher not in self._context.teacher_limits
            or target.room not in self._context.rooms
        ):
            raise ValueError("Target section must be placed")
        course = require_text(offering, "course")
        if student in target.student_ids and target.section_id != excluding:
            raise ValueError("Student is already enrolled in this section")
        for section in self.student_sections(student, target.semester):
            assigned_offering = self._context.offerings.get(section.offering_id)
            if (
                section.section_id != excluding
                and assigned_offering is not None
                and require_text(assigned_offering, "course") == course
                and not self._context.repeatable[course]
            ):
                raise ValueError("Student is already enrolled in this course")

    def assign_student(self, student: str, section_id: str) -> _Undo:
        target = self._sections[section_id]
        self._validate_student_target(student, target)
        token = self._apply((replace(target, student_ids=(*target.student_ids, student)),), save=True)
        assert token is not None
        return token

    def remove_student(self, student: str, section_id: str) -> _Undo:
        source = self._sections[section_id]
        if source.student_ids.count(student) != 1:
            raise ValueError("Student must occur exactly once in the section")
        token = self._apply(
            (replace(source, student_ids=tuple(item for item in source.student_ids if item != student)),), save=True
        )
        assert token is not None
        return token

    def change_student_course(self, student: str, source_id: str, target_id: str) -> _Undo:
        source, target = self._sections[source_id], self._sections[target_id]
        if source_id == target_id or source.semester != target.semester or source.student_ids.count(student) != 1:
            raise ValueError("Course change requires distinct sections in the same semester and an enrolled student")
        self._validate_student_target(student, target, excluding=source_id)
        token = self._apply(
            (
                replace(source, student_ids=tuple(item for item in source.student_ids if item != student)),
                replace(target, student_ids=(*target.student_ids, student)),
            ),
            save=True,
        )
        assert token is not None
        return token

    def undo(self, token: _Undo) -> None:
        if not self._history or self._history[-1] is not token:
            raise ValueError("Moves must be undone in reverse order")
        self._history.pop()
        self._apply(token.sections, save=False)
        self._restore_records(self._unmet, token.unmet)
        self._restore_records(self._unfilled, token.unfilled)

    @staticmethod
    def _restore_records(
        index: dict[StudentKey, _RecordGroup[Record]],
        records: tuple[tuple[StudentKey, _RecordGroup[Record] | None], ...],
    ) -> None:
        for key, value in records:
            if value is None:
                index.pop(key, None)
            else:
                index[key] = value

    def accept(self, token: _Undo) -> None:
        if len(self._history) != 1 or self._history[-1] is not token:
            raise ValueError("Accept requires the only outstanding move")
        self._history.pop()
