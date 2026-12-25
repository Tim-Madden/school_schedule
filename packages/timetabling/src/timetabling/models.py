"""Solution data structures; scheduling rules are not evaluated here."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class StudentRequest:
    student_id: str
    semester: str
    course: str


@dataclass(frozen=True)
class Section:
    section_id: str
    offering_id: int
    semester: str
    teacher: str | None = None
    room: str | None = None
    period: str | None = None
    student_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class UnfilledPeriod:
    student_id: str
    semester: str
    period: str
    course: Literal["Any"] = "Any"


@dataclass(frozen=True)
class TeacherBlock:
    teacher: str
    semester: str
    period: str | None
    block_reason: str


@dataclass(frozen=True)
class Solution:
    sections: tuple[Section, ...] = ()
    unmet_requests: tuple[StudentRequest, ...] = ()
    unfilled_periods: tuple[UnfilledPeriod, ...] = ()
    teacher_blocks: tuple[TeacherBlock, ...] | None = None
