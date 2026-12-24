import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series

from schedule_validator.frames.courses_frame import parse_repeatable


class CourseOfferingsSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to generated Course Offerings (course, semester) rows."""

    offering_id: Series[pa.Int64] = pa.Field(nullable=False, coerce=True, ge=1)
    offering_label: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    course: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    semester: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    subject: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    is_repeatable: Series[pa.Bool] = pa.Field(nullable=False, coerce=False)
    grade_level: Series[pa.String] = pa.Field(nullable=True, coerce=True)
    same_grade_only: Series[pa.Bool] = pa.Field(nullable=False, coerce=True)
    room_type: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    sections_min: Series[pa.Int64] = pa.Field(nullable=False, coerce=True)
    sections_expected: Series[pa.Int64] = pa.Field(nullable=False, coerce=True)
    sections_max: Series[pa.Int64] = pa.Field(nullable=False, coerce=True)
    link_across_semesters: Series[pa.String] = pa.Field(nullable=True, coerce=True)

    class Config:
        name = "course_offerings"
        strict = True
        coerce = False
        unique = ["course", "semester"]

    @pa.parser("is_repeatable")
    @classmethod
    def parse_is_repeatable(cls, series: pd.Series) -> pd.Series:
        return parse_repeatable(series)

    @pa.dataframe_check
    def check_contiguous_offering_ids(cls, df: pd.DataFrame) -> bool:
        """Ensures offering IDs can be used as one-based MiniZinc array indices."""
        return df["offering_id"].tolist() == list(range(1, len(df) + 1))

    @pa.dataframe_check
    def check_expected_section_count(cls, df: pd.DataFrame) -> Series[bool]:
        """Ensures the expected section count is within the configured range."""
        return (df["sections_min"] <= df["sections_expected"]) & (
            (df["sections_expected"] <= df["sections_max"]) | (df["sections_max"] == 0)
        )


class CourseOfferingsFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - offering_id
    - offering_label
    - course
    - semester
    - subject
    - is_repeatable
    - grade_level
    - same_grade_only
    - room_type
    - sections_min
    - sections_expected
    - sections_max
    - link_across_semesters
    """

    schema = CourseOfferingsSchema

    # Field constants
    offering_id = "offering_id"
    offering_label = "offering_label"
    course = "course"
    semester = "semester"
    subject = "subject"
    is_repeatable = "is_repeatable"
    grade_level = "grade_level"
    same_grade_only = "same_grade_only"
    room_type = "room_type"
    sections_min = "sections_min"
    sections_expected = "sections_expected"
    sections_max = "sections_max"
    link_across_semesters = "link_across_semesters"

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "CourseOfferingsFrame":
        validated = CourseOfferingsSchema.validate(df)
        return cls(validated)


def main():

    sample = pd.DataFrame(
        [
            {
                "offering_id": 1,
                "offering_label": "MATH101 [Fall]",
                "course": "MATH101",
                "semester": "Fall",
                "subject": "Math",
                "is_repeatable": False,
                "grade_level": "9",
                "same_grade_only": False,
                "room_type": "Standard",
                "sections_min": 1,
                "sections_expected": 2,
                "sections_max": 3,
                "link_across_semesters": None,
            }
        ]
    )
    f = CourseOfferingsFrame(sample)
    print(f)


if __name__ == "__main__":
    main()
