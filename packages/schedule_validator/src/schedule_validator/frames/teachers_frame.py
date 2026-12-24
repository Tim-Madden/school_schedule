import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class TeachersSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Teachers specification."""

    teacher: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    # nullable because some teachers may not have a home grade (e.g., Theatre)
    home_grade: Series[pa.String] = pa.Field(nullable=True, coerce=True)
    home_subject: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    home_room: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    sections_max: Series[pa.Int64] = pa.Field(ge=0, nullable=False, coerce=True)

    class Config:
        name = "teachers"
        strict = True
        coerce = True
        unique = ["teacher"]

    @pa.dataframe_check
    def check_active_teachers_have_subject(cls, df: pd.DataFrame) -> Series[bool]:
        """Ensures teachers with positive sections_max have a non-empty home_subject."""
        is_active = df["sections_max"] > 0
        has_subject = df["home_subject"].notna() & (df["home_subject"].astype(str).str.strip() != "")
        return ~is_active | has_subject

    @pa.dataframe_check
    def check_case_insensitive_unique_teacher(cls, df: pd.DataFrame) -> bool:
        """Ensures teacher names are unique ignoring casing and whitespace."""
        cleaned = df["teacher"].astype(str).str.strip().str.lower()
        return not cleaned.duplicated().any()


class TeachersFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - teacher
    - home_grade
    - home_subject
    - home_room
    - sections_max
    """

    schema = TeachersSchema
    # Field constants to avoid string typos at runtime
    teacher = TeachersSchema.teacher
    home_grade = TeachersSchema.home_grade
    home_subject = TeachersSchema.home_subject
    home_room = TeachersSchema.home_room
    sections_max = TeachersSchema.sections_max

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "TeachersFrame":
        """Validates incoming DataFrame against the schema and casts to TeachersFrame."""
        validated_df = TeachersSchema.validate(df)
        return cls(validated_df)
