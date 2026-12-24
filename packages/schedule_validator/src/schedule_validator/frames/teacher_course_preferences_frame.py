import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class TeacherCoursePreferencesSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Teacher Course Preferences specification."""

    teacher: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    course: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    preference_description: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    teacher_course_score: Series[pa.Int64] = pa.Field(nullable=False, coerce=True)

    class Config:
        name = "teacher_course_preferences"
        strict = True
        coerce = True
        unique = ["teacher", "course"]


class TeacherCoursePreferencesFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - teacher
    - course
    - preference_description
    - teacher_course_score
    """

    schema = TeacherCoursePreferencesSchema
    # Field constants to avoid string typos at runtime
    teacher = TeacherCoursePreferencesSchema.teacher
    course = TeacherCoursePreferencesSchema.course
    preference_description = TeacherCoursePreferencesSchema.preference_description
    teacher_course_score = TeacherCoursePreferencesSchema.teacher_course_score

    @classmethod
    def validate_descriptions(cls, descriptions: pd.Series, allowed: pd.Series) -> pd.Series:
        """Validate descriptions against the current course preference lookup."""
        return pa.SeriesSchema(
            pa.String,
            checks=pa.Check.isin(allowed.tolist()),
            nullable=False,
            coerce=True,
            name=cls.preference_description,
        ).validate(descriptions)

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "TeacherCoursePreferencesFrame":
        """Validates incoming DataFrame against the schema and casts to TeacherCoursePreferencesFrame."""
        validated_df = TeacherCoursePreferencesSchema.validate(df)
        return cls(validated_df)
