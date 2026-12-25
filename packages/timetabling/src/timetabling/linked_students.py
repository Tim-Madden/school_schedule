"""Match sections of linked offerings for consistent student enrollment."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence

from timetabling.input import Row, linked_offering_pairs
from timetabling.models import Section


def linked_section_components(offerings: Mapping[int, Row], sections: Sequence[Section]) -> dict[str, tuple[str, ...]]:
    partners: dict[int, set[int]] = defaultdict(set)
    for left, right in linked_offering_pairs(offerings):
        partners[left].add(right)
        partners[right].add(left)
    groups: dict[tuple[int, str, str], list[Section]] = defaultdict(list)
    linked = [section for section in sections if section.offering_id in partners]
    for section in linked:
        if section.teacher is not None and section.period is not None:
            groups[(section.offering_id, section.teacher, section.period)].append(section)
    neighbors: dict[str, set[str]] = defaultdict(set)
    invalid: set[str] = set()
    for section in linked:
        if section.teacher is None or section.period is None:
            invalid.add(section.section_id)
            continue
        own = groups[(section.offering_id, section.teacher, section.period)]
        if len(own) != 1:
            invalid.add(section.section_id)
        for offering in partners[section.offering_id]:
            matches = groups.get((offering, section.teacher, section.period), [])
            if len(matches) != 1:
                invalid.add(section.section_id)
            else:
                neighbors[section.section_id].add(matches[0].section_id)
    result: dict[str, tuple[str, ...]] = {}
    for section in linked:
        if section.section_id in result:
            continue
        todo = [section.section_id]
        component: set[str] = set()
        while todo:
            current = todo.pop()
            if current not in component:
                component.add(current)
                todo.extend(neighbors[current] - component)
        value = () if component & invalid else tuple(sorted(component))
        for section_id in component:
            result[section_id] = value
    return result
