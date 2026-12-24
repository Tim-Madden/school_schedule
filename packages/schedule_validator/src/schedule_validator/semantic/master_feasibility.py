"""Fast necessary-condition checks for the fixed-section 1c master schedule."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING

import pandas as pd

if TYPE_CHECKING:
    from schedule_validator.context import RuleContext

MASTER_RULES: tuple[tuple[str, str], ...] = (
    ("room_type_capacity", "1c room-type availability"),
    ("shared_room_period_capacity", "1c shared preferred-room availability"),
    ("teacher_assignment_capacity", "1c eligible-teacher capacity"),
    ("offerings_without_willing_teachers", "1c offerings without a willing teacher"),
    ("offering_teacher_capacity", "1c individual offering teacher capacity"),
    ("offering_teacher_room_periods", "1c teacher-room-period compatibility"),
    ("offering_room_capacity", "1c individual offering room capacity"),
    ("linked_section_counts", "1c linked offering section counts"),
)


@dataclass
class _Edge:
    target: int
    reverse: int
    capacity: int


def _teacher_flow(
    demands: list[int], eligible: list[list[int]], capacities: list[int]
) -> tuple[int, list[int], list[int]]:
    """Maximum assignment and its source-side min cut, without a solver dependency."""
    n_offerings = len(demands)
    teacher_start = 1 + n_offerings
    sink = teacher_start + len(capacities)
    graph: list[list[_Edge]] = [[] for _ in range(sink + 1)]

    def add_edge(source: int, target: int, capacity: int) -> None:
        graph[source].append(_Edge(target, len(graph[target]), capacity))
        graph[target].append(_Edge(source, len(graph[source]) - 1, 0))

    unlimited = sum(demands) + 1
    for i, demand in enumerate(demands):
        add_edge(0, i + 1, demand)
        for teacher in eligible[i]:
            add_edge(i + 1, teacher_start + teacher, unlimited)
    for i, capacity in enumerate(capacities):
        add_edge(teacher_start + i, sink, capacity)

    def send(level: list[int], current: list[int]) -> int:
        nodes = [0]
        path: list[tuple[int, int]] = []
        while nodes:
            node = nodes[-1]
            if node == sink:
                amount = min(graph[source][index].capacity for source, index in path)
                for source, index in path:
                    edge = graph[source][index]
                    edge.capacity -= amount
                    graph[edge.target][edge.reverse].capacity += amount
                return amount
            while current[node] < len(graph[node]):
                edge = graph[node][current[node]]
                if edge.capacity > 0 and level[edge.target] == level[node] + 1:
                    path.append((node, current[node]))
                    nodes.append(edge.target)
                    break
                current[node] += 1
            else:
                nodes.pop()
                if path:
                    parent, _ = path.pop()
                    current[parent] += 1
        return 0

    total = 0
    while True:
        level = [-1] * len(graph)
        level[0] = 0
        queue = deque([0])
        while queue:
            node = queue.popleft()
            for edge in graph[node]:
                if edge.capacity > 0 and level[edge.target] < 0:
                    level[edge.target] = level[node] + 1
                    queue.append(edge.target)
        if level[sink] < 0:
            return total, [i for i in range(n_offerings) if level[i + 1] >= 0], [
                i for i in range(len(capacities)) if level[teacher_start + i] >= 0
            ]

        current = [0] * len(graph)
        while pushed := send(level, current):
            total += pushed


class MasterFeasibilityChecks:
    """Conservative checks matching the hard-section-count, room-assignment 1c configuration."""

    def __init__(self, data: RuleContext) -> None:
        self.d = data
        self.offerings = data.dims.course_offerings.reset_index(drop=True)
        self.periods = set(map(str, data.dims.period_names))
        self.teachers = list(map(str, data.dims.teacher_names))
        self.rooms = list(map(str, data.dims.room_names))
        self.room_types = list(map(str, data.dims.room_room_types))

    @cached_property
    def _eligible_teachers(self) -> dict[str, list[int]]:
        indexes = {name: i for i, name in enumerate(self.teachers)}
        result: dict[str, list[int]] = defaultdict(list)
        for row in self.d.teacher_course_preferences.itertuples(index=False):
            if row.teacher_course_score > 0 and str(row.teacher) in indexes:
                result[str(row.course)].append(indexes[str(row.teacher)])
        return dict(result)

    @cached_property
    def _blocked_teachers(self) -> dict[tuple[str, str], set[str]]:
        result: dict[tuple[str, str], set[str]] = defaultdict(set)
        for row in self.d.teacher_period_block_preferences.itertuples(index=False):
            if str(row.preference_description).strip().casefold() == "required":
                result[(str(row.semester), str(row.teacher))].add(str(row.period))
        return dict(result)

    @cached_property
    def _blocked_rooms(self) -> dict[tuple[str, str], set[str]]:
        result: dict[tuple[str, str], set[str]] = defaultdict(set)
        for row in self.d.room_unavailability.itertuples(index=False):
            result[(str(row.semester), str(row.room))].add(str(row.period))
        return dict(result)

    @cached_property
    def _eligible_rooms_by_teacher(self) -> set[tuple[str, str, str]]:
        return {
            (str(row.teacher), str(row.course), str(row.room))
            for row in self.d.teacher_room_preferences.itertuples(index=False)
            if row.room_score > 0
        }

    def _teacher_periods(self, semester: str, teacher: int) -> set[str]:
        return self.periods - self._blocked_teachers.get((semester, self.teachers[teacher]), set())

    def _teacher_capacity(self, semester: str, teacher: int) -> int:
        available = self._teacher_periods(semester, teacher)
        # A required block can serve as the model's planning period; otherwise one available period is needed.
        planning = 1 if len(available) == len(self.periods) else 0
        return max(0, min(int(self.d.dims.teacher_max[teacher]), len(available) - planning))

    @cached_property
    def _rooms_by_type(self) -> dict[str, list[int]]:
        result: dict[str, list[int]] = defaultdict(list)
        for i, room_type in enumerate(self.room_types):
            result[room_type].append(i)
        return dict(result)

    def _matching_rooms(self, room_type: str) -> list[int]:
        return self._rooms_by_type.get(room_type, [])

    def _room_periods(self, semester: str, room: int) -> set[str]:
        return self.periods - self._blocked_rooms.get((semester, self.rooms[room]), set())

    def room_type_capacity(self) -> list[str]:
        messages = []
        for (semester, room_type), group in self.offerings.groupby(["semester", "room_type"], sort=False):
            semester, room_type = str(semester), str(room_type)
            rooms = self._matching_rooms(room_type)
            if not rooms:
                continue
            demand = int(group["sections_expected"].sum())
            slots = sum(len(self._room_periods(semester, r)) for r in rooms)
            if demand > slots:
                messages.append(
                    f"Semester '{semester}': 1c fixes {demand} '{room_type}' sections but "
                    f"{len(rooms)} matching room(s) have only {slots} available room-period slots."
                )
        return messages

    def shared_room_period_capacity(self) -> list[str]:
        """Find fixed sections competing for too few compatible room-period slots."""
        messages = []
        for (semester, room_type), group in self.offerings.groupby(["semester", "room_type"], sort=False):
            semester, room_type = str(semester), str(room_type)
            rooms = self._matching_rooms(room_type)
            if not rooms:
                # The master model permits room 0 when there are no matching rooms.
                continue
            slots = [(room, period) for room in rooms for period in sorted(self._room_periods(semester, room))]
            slot_index = {slot: index for index, slot in enumerate(slots)}
            rows = list(group.itertuples(index=False))
            demands = [int(row.sections_expected) for row in rows]
            eligible = []
            for row in rows:
                course = str(row.course)
                compatible_slots: set[int] = set()
                for teacher in self._eligible_teachers.get(course, []):
                    for room in rooms:
                        if (self.teachers[teacher], course, self.rooms[room]) not in self._eligible_rooms_by_teacher:
                            continue
                        for period in self._teacher_periods(semester, teacher) & self._room_periods(semester, room):
                            compatible_slots.add(slot_index[room, period])
                eligible.append(sorted(compatible_slots))

            assigned, deficient_offerings, deficient_slots = _teacher_flow(demands, eligible, [1] * len(slots))
            if assigned < sum(demands):
                need = sum(demands[i] for i in deficient_offerings)
                capacity = len(deficient_slots)
                courses = ", ".join(sorted({str(rows[i].course) for i in deficient_offerings}))
                preferred_rooms = ", ".join(sorted({self.rooms[slots[i][0]] for i in deficient_slots})) or "none"
                messages.append(
                    f"Semester '{semester}': {need} fixed '{room_type}' sections share only {capacity} "
                    f"available room-period slots (shortfall {need - capacity}) with current positive "
                    f"teacher-course and teacher-room preferences. Courses: {courses}. "
                    f"Compatible rooms: {preferred_rooms}. Consider positive room preferences for other matching rooms."
                )
        return messages

    def teacher_assignment_capacity(self) -> list[str]:
        messages = []
        for semester, group in self.offerings.groupby("semester", sort=False):
            semester = str(semester)
            rows = list(group.itertuples(index=False))
            demands = [int(row.sections_expected) for row in rows]
            eligible = [self._eligible_teachers.get(str(row.course), []) for row in rows]
            capacities = [self._teacher_capacity(semester, t) for t in range(len(self.teachers))]
            assigned, deficient_offerings, deficient_teachers = _teacher_flow(demands, eligible, capacities)
            if assigned < sum(demands):
                need = sum(demands[i] for i in deficient_offerings)
                capacity = sum(capacities[i] for i in deficient_teachers)
                courses = ", ".join(sorted({str(rows[i].course) for i in deficient_offerings}))
                teachers = ", ".join(self.teachers[i] for i in deficient_teachers) or "none"
                messages.append(
                    f"Semester '{semester}': {need} fixed sections need the same "
                    f"{len(deficient_teachers)} eligible teacher(s), with capacity {capacity} "
                    f"(shortfall {need - capacity}). Courses: {courses}. Eligible teachers: {teachers}."
                )
        return messages

    def offerings_without_willing_teachers(self) -> list[str]:
        return [
            f"Semester '{row.semester}': '{row.course}' has {row.sections_expected} fixed sections "
            "but no teacher with a positive course preference."
            for row in self.offerings.itertuples(index=False)
            if int(row.sections_expected) > 0 and not self._eligible_teachers.get(str(row.course))
        ]

    def offering_teacher_capacity(self) -> list[str]:
        messages = []
        for row in self.offerings.itertuples(index=False):
            semester, course, need = str(row.semester), str(row.course), int(row.sections_expected)
            eligible = self._eligible_teachers.get(course, [])
            if need <= 0 or not eligible:
                continue
            capacity = sum(self._teacher_capacity(semester, t) for t in eligible)
            if need > capacity:
                messages.append(
                    f"Semester '{semester}': '{course}' needs {need} fixed sections but its "
                    f"{len(eligible)} eligible teacher(s) can teach at most {capacity}."
                )
        return messages

    def offering_teacher_room_periods(self) -> list[str]:
        messages = []
        for row in self.offerings.itertuples(index=False):
            semester, course, need = str(row.semester), str(row.course), int(row.sections_expected)
            if need <= 0:
                continue
            rooms = self._matching_rooms(str(row.room_type))
            if not rooms:
                messages.append(
                    f"Semester '{semester}': '{course}' has no matching '{row.room_type}' room; "
                    "the master model permits it to be scheduled without a room."
                )
                continue
            eligible = self._eligible_teachers.get(course, [])
            if not eligible:
                continue
            if not any(
                (self.teachers[t], course, self.rooms[r]) in self._eligible_rooms_by_teacher
                and self._teacher_periods(semester, t) & self._room_periods(semester, r)
                for t in eligible
                for r in rooms
            ):
                messages.append(
                    f"Semester '{semester}': '{course}' has no positive teacher-room preference "
                    "with a period when both are available."
                )
        return messages

    def offering_room_capacity(self) -> list[str]:
        messages = []
        for row in self.offerings.itertuples(index=False):
            semester, course, need = str(row.semester), str(row.course), int(row.sections_expected)
            rooms = self._matching_rooms(str(row.room_type))
            if need <= 0 or not rooms:
                continue
            slots = sum(len(self._room_periods(semester, r)) for r in rooms)
            if need > slots:
                messages.append(
                    f"Semester '{semester}': '{course}' needs {need} fixed sections but its matching "
                    f"rooms have only {slots} available room-period slots."
                )
        return messages

    def linked_section_counts(self) -> list[str]:
        rows = list(self.offerings.itertuples(index=False))
        max_expected = max((int(row.sections_expected) for row in rows), default=0)
        seen: set[tuple[int, int]] = set()
        messages = []
        by_course: dict[str, list[int]] = defaultdict(list)
        for i, row in enumerate(rows):
            by_course[str(row.course)].append(i)
        for i, left in enumerate(rows):
            link = left.link_across_semesters
            if pd.isna(link) or str(link).strip().lower() in {"", "nan", "none", "<na>"}:
                continue
            for j in by_course.get(str(link).strip(), []):
                right = rows[j]
                if str(left.semester) == str(right.semester):
                    continue
                key = (min(i, j), max(i, j))
                if key in seen:
                    continue
                seen.add(key)
                linked = min(int(left.sections_max), int(right.sections_max), max_expected)
                a, b = int(left.sections_expected), int(right.sections_expected)
                if a != b and linked > min(a, b):
                    messages.append(
                        f"Linked offerings '{left.course}' ({left.semester}) and '{right.course}' "
                        f"({right.semester}) have {a} and {b} fixed sections, but {linked} sections are linked."
                    )
        return messages
