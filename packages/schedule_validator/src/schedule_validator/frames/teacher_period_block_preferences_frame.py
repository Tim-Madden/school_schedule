import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class TeacherPeriodBlockPreferencesSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Teacher Period Block Preferences specification."""

    teacher: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    block_reason: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    semester: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    period: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    preference_description: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    teacher_period_block_score: Series[pa.Int64] = pa.Field(nullable=False, coerce=True)

    class Config:
        name = "teacher_period_block_preferences"
        strict = True
        coerce = True
        unique = [["teacher", "semester", "period"]]


class TeacherPeriodBlockPreferencesFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - teacher
    - block_reason
    - semester
    - period
    - preference_description
    - teacher_period_block_score
    """

    schema = TeacherPeriodBlockPreferencesSchema
    # Field constants to avoid string typos at runtime
    teacher = TeacherPeriodBlockPreferencesSchema.teacher
    block_reason = TeacherPeriodBlockPreferencesSchema.block_reason
    semester = TeacherPeriodBlockPreferencesSchema.semester
    period = TeacherPeriodBlockPreferencesSchema.period
    preference_description = TeacherPeriodBlockPreferencesSchema.preference_description
    teacher_period_block_score = TeacherPeriodBlockPreferencesSchema.teacher_period_block_score

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "TeacherPeriodBlockPreferencesFrame":
        """Validates incoming DataFrame against the schema and casts to TeacherPeriodBlockPreferencesFrame."""
        validated_df = TeacherPeriodBlockPreferencesSchema.validate(df)
        return cls(validated_df)
