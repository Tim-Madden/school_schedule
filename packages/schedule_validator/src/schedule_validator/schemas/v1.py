"""Standard workbook template, version 1."""

from __future__ import annotations

import pandas as pd

from schedule_validator.frames import (
    BlockReasonsFrame,
    CourseOfferingsFrame,
    CoursePreferenceScoresFrame,
    CoursesFrame,
    GradeLevelsFrame,
    PeriodsFrame,
    PreferenceScoresFrame,
    RoomsFrame,
    RoomTypesFrame,
    RoomUnavailabilityFrame,
    SemestersFrame,
    StudentSemesterFrame,
    StudentsFrame,
    StudentWishesFrame,
    SubjectsFrame,
    TeacherCoursePreferencesFrame,
    TeacherPeriodBlockPreferencesFrame,
    TeacherRoomPreferencesFrame,
    TeachersFrame,
    WishesFrame,
)
from schedule_validator.schemas.spec import DerivedSpec, FkRule, LookupSpec, SchemaSpec, TableSpec


def build_course_offerings(frames: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """One offering per (course, semester) row of the validated Courses tab."""
    df_off = frames["courses"].copy()
    semesters = frames.get("semesters")
    if CoursesFrame.semester not in df_off.columns:
        default_sem = semesters[SemestersFrame.semester].iat[0] if semesters is not None and len(semesters) else ""
        df_off["semester"] = default_sem
    else:
        df_off["semester"] = df_off[CoursesFrame.semester].fillna("").astype(str)
    if CoursesFrame.link_across_semesters not in df_off.columns:
        df_off[CoursesFrame.link_across_semesters] = pd.NA

    desired_cols = [
        CoursesFrame.course,
        "semester",
        CoursesFrame.subject,
        CoursesFrame.is_repeatable,
        CoursesFrame.grade_level,
        CoursesFrame.same_grade_only,
        CoursesFrame.room_type,
        CoursesFrame.sections_min,
        CoursesFrame.sections_expected,
        CoursesFrame.sections_max,
        CoursesFrame.link_across_semesters,
    ]
    for c in desired_cols:
        if c not in df_off.columns:
            df_off[c] = pd.NA

    df_off = df_off[desired_cols].reset_index(drop=True)
    df_off.insert(0, "offering_id", range(1, len(df_off) + 1))
    df_off["offering_label"] = df_off[CoursesFrame.course].astype(str) + " [" + df_off["semester"].astype(str) + "]"
    return df_off


TABLES = (
    TableSpec("block_reasons", "Block_Reasons", 1, BlockReasonsFrame, "Block Reasons"),
    TableSpec(
        "course_preference_scores",
        "Course_Preference_Scores",
        1,
        CoursePreferenceScoresFrame,
        "Course Preference Scores",
    ),
    TableSpec("courses", "Courses", 0, CoursesFrame, "Courses"),
    TableSpec("grade_levels", "Grade_Levels", 1, GradeLevelsFrame, "Grade Levels"),
    TableSpec("periods", "Periods", 1, PeriodsFrame, "Periods"),
    TableSpec("preference_scores", "Preference_Scores", 1, PreferenceScoresFrame, "Preference Scores"),
    TableSpec("room_types", "Room_Types", 1, RoomTypesFrame, "Room Types"),
    TableSpec("room_unavailability", "Room_Unavailability", 0, RoomUnavailabilityFrame, "Room Unavailability"),
    TableSpec("rooms", "Rooms", 0, RoomsFrame, "Rooms"),
    TableSpec("school_ids", "School_IDs", 1, None, "School IDs", load_only=True),
    TableSpec("semesters", "Semesters", 1, SemestersFrame, "Semesters"),
    TableSpec("student_semester", "Student_Semester", 0, StudentSemesterFrame, "Student Semester"),
    TableSpec("student_wishes", "Student_Wishes", 0, StudentWishesFrame, "Student Wishes"),
    TableSpec("students", "Students", 0, StudentsFrame, "Students"),
    TableSpec("subjects", "Subjects", 1, SubjectsFrame, "Subjects"),
    TableSpec(
        "teacher_course_preferences",
        "Teacher_Course_Preferences",
        0,
        TeacherCoursePreferencesFrame,
        "Teacher Course Preferences",
        require_rows=True,
    ),
    TableSpec(
        "teacher_period_block_preferences",
        "Teacher_Period_Block_Preferences",
        0,
        TeacherPeriodBlockPreferencesFrame,
        "Teacher Period Block Preferences",
    ),
    TableSpec(
        "teacher_room_preferences",
        "Teacher_Room_Preferences",
        0,
        TeacherRoomPreferencesFrame,
        "Teacher Room Preferences",
        require_rows=True,
    ),
    TableSpec("teachers", "Teachers", 0, TeachersFrame, "Teachers"),
    TableSpec("wishes", "Wishes", 1, WishesFrame, "Wishes"),
)

LOOKUPS = (
    LookupSpec("student_wishes", "wish_description", "wish_priority", "wishes", "wish_description", "wish_priority"),
    LookupSpec(
        "teacher_course_preferences",
        "preference_description",
        "teacher_course_score",
        "course_preference_scores",
        "preference_description",
        "score",
    ),
    LookupSpec(
        "teacher_room_preferences",
        "preference_description",
        "room_score",
        "preference_scores",
        "preference_description",
        "score",
    ),
    LookupSpec(
        "teacher_period_block_preferences",
        "preference_description",
        "teacher_period_block_score",
        "preference_scores",
        "preference_description",
        "score",
        required_means_zero=True,
    ),
)

FK_RULES = (
    # Courses
    FkRule("courses", CoursesFrame.subject, "subjects"),
    FkRule("courses", CoursesFrame.grade_level, "grade_levels"),
    FkRule("courses", CoursesFrame.room_type, "room_types"),
    FkRule("courses", CoursesFrame.link_across_semesters, "courses", CoursesFrame.course, True),
    # Rooms
    FkRule("rooms", RoomsFrame.room_type, "room_types"),
    FkRule("room_unavailability", RoomUnavailabilityFrame.room, "rooms"),
    FkRule("room_unavailability", RoomUnavailabilityFrame.period, "periods"),
    FkRule("room_unavailability", RoomUnavailabilityFrame.semester, "semesters"),
    # Students
    FkRule("students", StudentsFrame.grade_level, "grade_levels"),
    FkRule("student_semester", StudentSemesterFrame.student_id, "students"),
    FkRule("student_semester", StudentSemesterFrame.semester, "semesters"),
    FkRule("student_wishes", StudentWishesFrame.student_id, "students"),
    FkRule("student_wishes", StudentWishesFrame.course, "courses"),
    FkRule("student_wishes", StudentWishesFrame.semester, "semesters"),
    FkRule("student_wishes", StudentWishesFrame.wish_priority, "wishes"),
    # Teachers
    FkRule("teachers", TeachersFrame.home_subject, "subjects", SubjectsFrame.subject, True),
    FkRule("teachers", TeachersFrame.home_room, "rooms", RoomsFrame.room, True),
    FkRule("teachers", TeachersFrame.home_grade, "grade_levels", GradeLevelsFrame.grade_level, True),
    FkRule("teacher_course_preferences", TeacherCoursePreferencesFrame.teacher, "teachers"),
    FkRule("teacher_course_preferences", TeacherCoursePreferencesFrame.course, "courses"),
    FkRule("teacher_room_preferences", TeacherRoomPreferencesFrame.teacher, "teachers"),
    FkRule("teacher_room_preferences", TeacherRoomPreferencesFrame.course, "courses"),
    FkRule("teacher_room_preferences", TeacherRoomPreferencesFrame.room, "rooms"),
    FkRule("teacher_period_block_preferences", TeacherPeriodBlockPreferencesFrame.teacher, "teachers"),
    FkRule("teacher_period_block_preferences", TeacherPeriodBlockPreferencesFrame.period, "periods"),
    FkRule("teacher_period_block_preferences", TeacherPeriodBlockPreferencesFrame.semester, "semesters"),
    FkRule(
        "teacher_period_block_preferences",
        TeacherPeriodBlockPreferencesFrame.block_reason,
        "block_reasons",
        BlockReasonsFrame.block_reason,
        True,
    ),
)

V1 = SchemaSpec(
    key="v1",
    label="Ardent Arrow",
    tables=TABLES,
    lookups=LOOKUPS,
    fk_rules=FK_RULES,
    derived=(
        DerivedSpec(
            "course_offerings",
            "Course Offerings (built from Courses)",
            CourseOfferingsFrame,
            ("courses", "semesters"),
            build_course_offerings,
        ),
    ),
    numeric_string_columns=("grade_level", "home_grade", "semester"),
    default=True,
)
