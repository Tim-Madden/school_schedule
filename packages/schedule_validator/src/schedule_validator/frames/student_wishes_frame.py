import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class StudentWishesSchema(pa.DataFrameModel):
    """
    Pandera Schema corresponding to the Student Wishes specification.

    """

    student_id: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    semester: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    course: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    wish_description: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    wish_priority: Series[pa.Int64] = pa.Field(nullable=False, coerce=True)

    class Config:
        name = "student_wishes"
        strict = True
        coerce = True
        unique = ["student_id", "semester", "course"]

    @pa.dataframe_check
    def elective_ranks_unique(cls, df: pd.DataFrame) -> Series[bool]:
        duplicates = df.duplicated(["student_id", "semester", "wish_priority"], keep=False)
        return df["wish_priority"].eq(0) | ~duplicates


class StudentWishesFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - student_id
    - semester
    - course
    - wish_description
    - wish_priority
    """

    schema = StudentWishesSchema
    # Field constants to avoid string typos at runtime
    student_id = StudentWishesSchema.student_id
    semester = StudentWishesSchema.semester
    course = StudentWishesSchema.course
    wish_description = StudentWishesSchema.wish_description
    wish_priority = StudentWishesSchema.wish_priority

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "StudentWishesFrame":
        """Validates incoming DataFrame against the schema and casts to StudentWishesFrame."""
        validated_df = StudentWishesSchema.validate(df)
        return cls(validated_df)
