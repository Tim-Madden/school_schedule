"""Precomputes mathematical dimensions, indexing, and valid assignment graphs for solvers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from schedule_validator.frames.courses_frame import CoursesFrame
from schedule_validator.frames.grade_levels_frame import GradeLevelsFrame
from schedule_validator.frames.periods_frame import PeriodsFrame
from schedule_validator.frames.room_types_frame import RoomTypesFrame
from schedule_validator.frames.rooms_frame import RoomsFrame
from schedule_validator.frames.semesters_frame import SemestersFrame
from schedule_validator.frames.students_frame import StudentsFrame
from schedule_validator.frames.subjects_frame import SubjectsFrame
from schedule_validator.frames.teachers_frame import TeachersFrame

DEFAULT_PLANNING_MIN = 1
DEFAULT_ADMIN_MIN = 0
UNBOUNDED_ROOM_TYPES = {"", "Lecture", "Standard", "General"}


@dataclass
class SolverDimensions:
    """Precomputed solver dimensions, categories, and matrices."""

    # Names & Categories
    course_names: list[str]
    grade_level_names: list[str]
    student_ids: list[str]
    semester_names: list[str]
    subject_names: list[str]
    room_types: list[str]
    grades: list[str]
    room_names: list[str]
    teacher_names: list[str]
    period_names: list[str]

    # Course dimensions
    course_sections_expected: list[int]
    course_min: list[int]
    course_max: list[int]
    course_subjects: list[str]
    course_room_types: list[str]
    course_seats_max: list[int]
    course_grade_levels: list[str]
    course_same_grade_only: list[bool]

    # Course offerings (semester scoped)
    course_offerings: pd.DataFrame
    offering_ids: list[int]
    offering_labels: list[str]
    offering_map: dict[tuple[str, str], int]

    # Room dimensions
    room_room_types: list[str]
    room_seats_max: list[int]

    # Teacher dimensions
    teacher_max: list[int]
    teacher_planning_min: list[int]
    teacher_admin_min: list[int]
    teacher_home_subject: list[str]

    # Student & Sectioning
    students_df: pd.DataFrame
    sectioning_is_core: list[bool]
    sectioning_wish_matrix: list[list[int]]

    # 1-based index mappings
    course_indices: dict[str, int]
    teacher_indices: dict[str, int]
    period_indices: dict[str, int]
    room_indices: dict[str, int]
    subject_indices: dict[str, int]
    room_type_indices: dict[str, int]

    # Derived category integer indices
    course_subject_idx: list[int]
    course_room_type_idx: list[int]
    teacher_sub_idx: list[int]

    # Bipartite validity assignment graphs
    possible_teacher_idxs: list[list[int]]
    possible_room_idxs: list[list[int]]


@dataclass
class _CourseDimensionValues:
    """Dimensions derived from course, subject, student, and room-type data."""

    course_names: list[str]
    course_sections_expected: list[int]
    course_min: list[int]
    course_max: list[int]
    course_subjects: list[str]
    course_room_types: list[str]
    course_seats_max: list[int]
    course_grade_levels: list[str]
    course_same_grade_only: list[bool]
    grades: list[str]
    sectioning_is_core: list[bool]
    sectioning_wish_matrix: list[list[int]]


@dataclass
class _RoomDimensionValues:
    """Dimensions derived from room data."""

    room_names: list[str]
    room_room_types: list[str]
    room_seats_max: list[int]


@dataclass
class _TeacherDimensionValues:
    """Dimensions derived from teacher data."""

    teacher_names: list[str]
    teacher_max: list[int]
    teacher_planning_min: list[int]
    teacher_admin_min: list[int]
    teacher_home_subject: list[str]


@dataclass
class _OfferingDimensionValues:
    """Semester-scoped course-offering metadata."""

    offering_ids: list[int]
    offering_labels: list[str]
    offering_map: dict[tuple[str, str], int]


@dataclass
class _IndexMappings:
    """One-based category indexes and their course/teacher derivatives."""

    course_indices: dict[str, int]
    teacher_indices: dict[str, int]
    period_indices: dict[str, int]
    room_indices: dict[str, int]
    subject_indices: dict[str, int]
    room_type_indices: dict[str, int]
    course_subject_idx: list[int]
    course_room_type_idx: list[int]
    teacher_sub_idx: list[int]


class SolverDimensionBuilder:
    """Extracts raw dimensions and precomputes index maps, matrices, and validity graphs."""

    def __init__(self, frames: Any) -> None:
        # Any object exposing validated input frames as attributes (e.g. ScheduleInputFrames, RuleContext).
        self.frames = frames

    def build(self) -> SolverDimensions:
        courses = self.frames.courses
        subjects = self.frames.subjects
        room_type_seats = self._room_type_seats()
        course_values = self._build_course_dimensions(courses, subjects, room_type_seats)
        room_values = self._build_room_dimensions(room_type_seats)
        teacher_values = self._build_teacher_dimensions()
        period_names = self.frames.periods.sort_values(PeriodsFrame.sort_order)[PeriodsFrame.period].tolist()
        subject_names = subjects[SubjectsFrame.subject].tolist()
        room_types = self.frames.room_types[RoomTypesFrame.room_type].tolist()
        index_mappings = self._build_index_mappings(
            course_values, room_values, teacher_values, period_names, subject_names, room_types
        )
        possible_teacher_idxs = self._possible_teacher_idxs(
            course_values.course_names, index_mappings.teacher_indices
        )
        possible_room_idxs = self._possible_room_idxs(course_values.course_room_types, room_values)
        self._validate_possible_assignments(
            course_values.course_names, course_values.course_min, possible_teacher_idxs, possible_room_idxs
        )
        return self._assemble_dimensions(
            course_values,
            room_values,
            teacher_values,
            index_mappings,
            period_names,
            subject_names,
            room_types,
            possible_teacher_idxs,
            possible_room_idxs,
        )

    def _room_type_seats(self) -> dict[str, int]:
        room_types = self.frames.room_types
        return dict(zip(room_types[RoomTypesFrame.room_type], room_types[RoomTypesFrame.seats_max], strict=True))

    def _build_course_dimensions(
        self, courses: CoursesFrame, subjects: SubjectsFrame, room_type_seats: dict[str, int]
    ) -> _CourseDimensionValues:
        course_names = courses[CoursesFrame.course].tolist()
        course_subjects = courses[CoursesFrame.subject].tolist()
        course_room_types = courses[CoursesFrame.room_type].tolist()
        course_grade_levels = courses[CoursesFrame.grade_level].fillna("").tolist()
        sectioning_is_core = self._sectioning_is_core(course_subjects, subjects)
        return _CourseDimensionValues(
            course_names=course_names,
            course_sections_expected=courses[CoursesFrame.sections_expected].tolist(),
            course_min=courses[CoursesFrame.sections_min].tolist(),
            course_max=courses[CoursesFrame.sections_max].tolist(),
            course_subjects=course_subjects,
            course_room_types=course_room_types,
            course_seats_max=[room_type_seats[room_type] for room_type in course_room_types],
            course_grade_levels=course_grade_levels,
            course_same_grade_only=courses[CoursesFrame.same_grade_only].tolist(),
            grades=list(dict.fromkeys(grade for grade in course_grade_levels if grade != "")),
            sectioning_is_core=sectioning_is_core,
            sectioning_wish_matrix=self._sectioning_wish_matrix(courses, sectioning_is_core),
        )

    @staticmethod
    def _sectioning_is_core(course_subjects: list[str], subjects: SubjectsFrame) -> list[bool]:
        subject_core_map = dict(zip(subjects[SubjectsFrame.subject], subjects[SubjectsFrame.is_core], strict=True))
        return [subject_core_map[subject] for subject in course_subjects]

    def _sectioning_wish_matrix(self, courses: CoursesFrame, sectioning_is_core: list[bool]) -> list[list[int]]:
        is_non_core = ~np.array(sectioning_is_core)
        same_grade_only = courses[CoursesFrame.same_grade_only].to_numpy(dtype=bool)
        course_grades = courses[CoursesFrame.grade_level].fillna("").astype(str).to_numpy()
        student_grades = (
            self.frames.students.drop_duplicates(StudentsFrame.student_id)[StudentsFrame.grade_level]
            .fillna("")
            .astype(str)
            .to_numpy()[:, None]
        )
        grade_mismatch = same_grade_only & (course_grades != "") & (student_grades != course_grades)
        return (is_non_core & ~grade_mismatch).astype(int).tolist()

    def _build_room_dimensions(self, room_type_seats: dict[str, int]) -> _RoomDimensionValues:
        rooms = self.frames.rooms
        room_room_types = rooms[RoomsFrame.room_type].tolist()
        return _RoomDimensionValues(
            room_names=rooms[RoomsFrame.room].tolist(),
            room_room_types=room_room_types,
            room_seats_max=[room_type_seats[room_type] for room_type in room_room_types],
        )

    def _build_teacher_dimensions(self) -> _TeacherDimensionValues:
        teachers = self.frames.teachers
        teacher_names = teachers[TeachersFrame.teacher].tolist()
        return _TeacherDimensionValues(
            teacher_names=teacher_names,
            teacher_max=teachers[TeachersFrame.sections_max].tolist(),
            teacher_planning_min=[DEFAULT_PLANNING_MIN] * len(teacher_names),
            teacher_admin_min=[DEFAULT_ADMIN_MIN] * len(teacher_names),
            teacher_home_subject=teachers[TeachersFrame.home_subject].tolist(),
        )

    @staticmethod
    def _build_index_mappings(
        course_values: _CourseDimensionValues,
        room_values: _RoomDimensionValues,
        teacher_values: _TeacherDimensionValues,
        period_names: list[str],
        subject_names: list[str],
        room_types: list[str],
    ) -> _IndexMappings:
        course_indices = {name: index for index, name in enumerate(course_values.course_names, start=1)}
        teacher_indices = {name: index for index, name in enumerate(teacher_values.teacher_names, start=1)}
        period_indices = {name: index for index, name in enumerate(period_names, start=1)}
        room_indices = {name: index for index, name in enumerate(room_values.room_names, start=1)}
        subject_indices = {name: index for index, name in enumerate(subject_names, start=1)}
        room_type_indices = {name: index for index, name in enumerate(room_types, start=1)}
        return _IndexMappings(
            course_indices=course_indices,
            teacher_indices=teacher_indices,
            period_indices=period_indices,
            room_indices=room_indices,
            subject_indices=subject_indices,
            room_type_indices=room_type_indices,
            course_subject_idx=[subject_indices[subject] for subject in course_values.course_subjects],
            course_room_type_idx=[room_type_indices[room_type] for room_type in course_values.course_room_types],
            teacher_sub_idx=[subject_indices.get(subject, 0) for subject in teacher_values.teacher_home_subject],
        )

    def _possible_teacher_idxs(self, course_names: list[str], teacher_indices: dict[str, int]) -> list[list[int]]:
        course_to_teachers: dict[str, set[int]] = {}
        for row in self.frames.teacher_course_preferences.itertuples(index=False):
            teacher_index = teacher_indices.get(row.teacher)
            if teacher_index is not None and row.teacher_course_score > 0:
                course_to_teachers.setdefault(row.course, set()).add(teacher_index)
        return [sorted(course_to_teachers.get(course, set())) for course in course_names]

    @staticmethod
    def _possible_room_idxs(course_room_types: list[str], room_values: _RoomDimensionValues) -> list[list[int]]:
        room_type_to_rooms: dict[str, list[int]] = {}
        for room_index, room_type in enumerate(room_values.room_room_types, start=1):
            if room_type:
                room_type_to_rooms.setdefault(room_type, []).append(room_index)

        all_room_indexes = list(range(1, len(room_values.room_names) + 1))
        possible_room_idxs = []
        for room_type in course_room_types:
            normalized_room_type = str(room_type).strip() if pd.notna(room_type) else ""
            if normalized_room_type in UNBOUNDED_ROOM_TYPES or normalized_room_type not in room_type_to_rooms:
                possible_room_idxs.append(all_room_indexes)
            else:
                possible_room_idxs.append(room_type_to_rooms[normalized_room_type])
        return possible_room_idxs

    def _assemble_dimensions(
        self,
        course_values: _CourseDimensionValues,
        room_values: _RoomDimensionValues,
        teacher_values: _TeacherDimensionValues,
        index_mappings: _IndexMappings,
        period_names: list[str],
        subject_names: list[str],
        room_types: list[str],
        possible_teacher_idxs: list[list[int]],
        possible_room_idxs: list[list[int]],
    ) -> SolverDimensions:
        course_offerings = self.frames.course_offerings
        offering_values = _OfferingDimensionValues(
            offering_ids=course_offerings["offering_id"].tolist(),
            offering_labels=course_offerings["offering_label"].tolist(),
            offering_map={
                (str(row[CoursesFrame.course]), str(row["semester"])): int(row["offering_id"])
                for _, row in course_offerings.iterrows()
            },
        )
        return SolverDimensions(
            course_names=course_values.course_names,
            grade_level_names=self.frames.grade_levels[GradeLevelsFrame.grade_level].tolist(),
            student_ids=self.frames.students[StudentsFrame.student_id].unique().tolist(),
            semester_names=self.frames.semesters[SemestersFrame.semester].tolist(),
            subject_names=subject_names,
            room_types=room_types,
            grades=course_values.grades,
            room_names=room_values.room_names,
            teacher_names=teacher_values.teacher_names,
            period_names=period_names,
            course_sections_expected=course_values.course_sections_expected,
            course_min=course_values.course_min,
            course_max=course_values.course_max,
            course_subjects=course_values.course_subjects,
            course_room_types=course_values.course_room_types,
            course_seats_max=course_values.course_seats_max,
            course_grade_levels=course_values.course_grade_levels,
            course_same_grade_only=course_values.course_same_grade_only,
            course_offerings=course_offerings,
            offering_ids=offering_values.offering_ids,
            offering_labels=offering_values.offering_labels,
            offering_map=offering_values.offering_map,
            room_room_types=room_values.room_room_types,
            room_seats_max=room_values.room_seats_max,
            teacher_max=teacher_values.teacher_max,
            teacher_planning_min=teacher_values.teacher_planning_min,
            teacher_admin_min=teacher_values.teacher_admin_min,
            teacher_home_subject=teacher_values.teacher_home_subject,
            students_df=self.frames.students,
            sectioning_is_core=course_values.sectioning_is_core,
            sectioning_wish_matrix=course_values.sectioning_wish_matrix,
            course_indices=index_mappings.course_indices,
            teacher_indices=index_mappings.teacher_indices,
            period_indices=index_mappings.period_indices,
            room_indices=index_mappings.room_indices,
            subject_indices=index_mappings.subject_indices,
            room_type_indices=index_mappings.room_type_indices,
            course_subject_idx=index_mappings.course_subject_idx,
            course_room_type_idx=index_mappings.course_room_type_idx,
            teacher_sub_idx=index_mappings.teacher_sub_idx,
            possible_teacher_idxs=possible_teacher_idxs,
            possible_room_idxs=possible_room_idxs,
        )

    @staticmethod
    def _validate_possible_assignments(
        course_names: list[str],
        course_min: list[int],
        possible_teacher_idxs: list[list[int]],
        possible_room_idxs: list[list[int]],
    ) -> None:
        no_teacher_courses = [
            i + 1 for i, opts in enumerate(possible_teacher_idxs) if (len(opts) == 0 and course_min[i] >= 1)
        ]
        no_room_courses = [
            i + 1 for i, opts in enumerate(possible_room_idxs) if (len(opts) == 0 and course_min[i] >= 1)
        ]
        if no_teacher_courses or no_room_courses:
            parts = []
            if no_teacher_courses:
                names = [course_names[i - 1] for i in no_teacher_courses]
                parts.append(
                    f"Courses with NO valid teachers with a positive course preference: "
                    f"{no_teacher_courses} | names: {names}"
                )
            if no_room_courses:
                names = [course_names[i - 1] for i in no_room_courses]
                parts.append(f"Courses with NO valid rooms: {no_room_courses} | names: {names}")
            raise ValueError("Data validation failed: " + " ; ".join(parts))
