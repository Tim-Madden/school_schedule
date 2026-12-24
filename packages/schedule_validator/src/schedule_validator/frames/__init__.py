"""Typed Pandera input frames (moved from src.data_model.frames)."""

from schedule_validator.frames.block_reasons_frame import BlockReasonsFrame
from schedule_validator.frames.course_offerings_frame import CourseOfferingsFrame
from schedule_validator.frames.course_preference_scores_frame import CoursePreferenceScoresFrame
from schedule_validator.frames.courses_frame import CoursesFrame
from schedule_validator.frames.grade_levels_frame import GradeLevelsFrame
from schedule_validator.frames.periods_frame import PeriodsFrame
from schedule_validator.frames.preference_scores_frame import PreferenceScoresFrame
from schedule_validator.frames.room_types_frame import RoomTypesFrame
from schedule_validator.frames.room_unavailability_frame import RoomUnavailabilityFrame
from schedule_validator.frames.rooms_frame import RoomsFrame
from schedule_validator.frames.semesters_frame import SemestersFrame
from schedule_validator.frames.student_semester_frame import StudentSemesterFrame
from schedule_validator.frames.student_wishes_frame import StudentWishesFrame
from schedule_validator.frames.students_frame import StudentsFrame
from schedule_validator.frames.subjects_frame import SubjectsFrame
from schedule_validator.frames.teacher_course_preferences_frame import TeacherCoursePreferencesFrame
from schedule_validator.frames.teacher_period_block_preferences_frame import TeacherPeriodBlockPreferencesFrame
from schedule_validator.frames.teacher_room_preferences_frame import TeacherRoomPreferencesFrame
from schedule_validator.frames.teachers_frame import TeachersFrame
from schedule_validator.frames.wishes_frame import WishesFrame

__all__ = [
    "BlockReasonsFrame",
    "CourseOfferingsFrame",
    "CoursePreferenceScoresFrame",
    "CoursesFrame",
    "GradeLevelsFrame",
    "PeriodsFrame",
    "PreferenceScoresFrame",
    "RoomsFrame",
    "RoomTypesFrame",
    "RoomUnavailabilityFrame",
    "SemestersFrame",
    "StudentSemesterFrame",
    "StudentsFrame",
    "StudentWishesFrame",
    "SubjectsFrame",
    "TeacherCoursePreferencesFrame",
    "TeacherPeriodBlockPreferencesFrame",
    "TeacherRoomPreferencesFrame",
    "TeachersFrame",
    "WishesFrame",
]
