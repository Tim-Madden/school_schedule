import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class StudentSemesterSchema(pa.DataFrameModel):
    """Student requirements for each semester."""

    student_id: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    semester: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    core_count: Series[pd.Int64Dtype] = pa.Field(ge=0, nullable=False, coerce=True)
    elective_count: Series[pd.Int64Dtype] = pa.Field(ge=0, nullable=False, coerce=True)

    class Config:
        name = "student_semester"
        strict = True
        coerce = True
        unique = ["student_id", "semester", "core_count", "elective_count"]


class StudentSemesterFrame(pd.DataFrame):
    """Validated student-semester requirements."""

    schema = StudentSemesterSchema
    student_id = StudentSemesterSchema.student_id
    semester = StudentSemesterSchema.semester
    core_count = StudentSemesterSchema.core_count
    elective_count = StudentSemesterSchema.elective_count

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "StudentSemesterFrame":
        return cls(StudentSemesterSchema.validate(df))

    @classmethod
    def empty_frame(cls) -> "StudentSemesterFrame":
        columns = ["student_id", "semester", "core_count", "elective_count"]
        return cls.create_validated_frame(pd.DataFrame(columns=columns))
