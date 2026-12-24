import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class StudentsSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Students specification."""

    student_id: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    grade_level: Series[pa.String] = pa.Field(nullable=False, coerce=True)

    class Config:
        name = "students"
        strict = True
        coerce = True
        unique = ["student_id"]


class StudentsFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - student_id
    - grade_level
    """

    schema = StudentsSchema
    # Field constants to avoid string typos at runtime
    student_id = StudentsSchema.student_id
    grade_level = StudentsSchema.grade_level

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "StudentsFrame":
        """Validates incoming DataFrame against the schema and casts to StudentsFrame."""
        validated_df = StudentsSchema.validate(df)
        return cls(validated_df)
