import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


def parse_repeatable(series: pd.Series) -> pd.Series:
    """Convert actual booleans without treating nonempty strings as true."""
    if series.map(pd.api.types.is_bool).all():
        return series.astype(bool)
    return series


class CoursesSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Courses specification."""

    course: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    subject: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    is_repeatable: Series[pa.Bool] = pa.Field(nullable=False, coerce=False)
    # nullable because some courses may not have a specific grade level
    grade_level: Series[pa.String] = pa.Field(nullable=True, coerce=True)
    same_grade_only: Series[pa.Bool] = pa.Field(nullable=False, coerce=True)
    room_type: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    sections_min: Series[pa.Int64] = pa.Field(ge=0, nullable=False, coerce=True)
    sections_expected: Series[pa.Int64] = pa.Field(ge=0, nullable=False, coerce=True)
    sections_max: Series[pa.Int64] = pa.Field(ge=0, nullable=False, coerce=True)
    semester: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    link_across_semesters: Series[pa.String] = pa.Field(nullable=True, coerce=True)

    class Config:
        name = "courses"
        strict = True
        coerce = False
        unique = ["course", "semester"]

    @pa.parser("is_repeatable")
    @classmethod
    def parse_is_repeatable(cls, series: pd.Series) -> pd.Series:
        return parse_repeatable(series)

    @pa.dataframe_check
    def check_repeatability_consistent(cls, df: pd.DataFrame) -> Series[bool]:
        if not {"course", "is_repeatable"}.issubset(df.columns):
            return pd.Series(True, index=df.index)
        return df.groupby("course")["is_repeatable"].transform("nunique").eq(1)

    @pa.dataframe_check
    def check_min_le_max(cls, df: pd.DataFrame) -> Series[bool]:
        """Ensures sections_min <= sections_max unless sections_max is 0 (uncapped/disabled)."""
        return (df["sections_min"] <= df["sections_max"]) | (df["sections_max"] == 0)

    @pa.dataframe_check
    def check_expected_section_count(cls, df: pd.DataFrame) -> Series[bool]:
        """Ensures the expected section count is within the configured range."""
        return (df["sections_min"] <= df["sections_expected"]) & (
            (df["sections_expected"] <= df["sections_max"]) | (df["sections_max"] == 0)
        )

    @pa.dataframe_check
    def check_linked_courses_different_semester(cls, df: pd.DataFrame) -> Series[bool]:
        """Ensures linked courses exist in at least one different semester than the source course row."""
        links = df.dropna(subset=["link_across_semesters"])
        if links.empty:
            return pd.Series(True, index=df.index)

        # Build a mapping from course name to set of semesters it is offered in
        course_semesters: dict[str, set[str]] = {}
        for _, row in df.iterrows():
            c = str(row["course"]).strip()
            s = str(row["semester"]).strip()
            course_semesters.setdefault(c, set()).add(s)

        def _is_valid_link(row: pd.Series) -> bool:
            link = row["link_across_semesters"]
            if pd.isna(link) or str(link).strip() == "":
                return True
            target_course = str(link).strip()
            current_sem = str(row["semester"]).strip()
            # The target course must exist in at least one semester other than current_sem
            other_sems = course_semesters.get(target_course, set()) - {current_sem}
            return len(other_sems) > 0

        return df.apply(_is_valid_link, axis=1)


class CoursesFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - course
    - subject
    - is_repeatable
    - grade_level
    - same_grade_only
    - room_type
    - sections_min
    - sections_expected
    - sections_max
    - semester
    - link_across_semesters
    """

    schema = CoursesSchema
    # Field string constants to avoid runtime typos
    course = "course"
    subject = "subject"
    is_repeatable = "is_repeatable"
    grade_level = "grade_level"
    same_grade_only = "same_grade_only"
    room_type = "room_type"
    sections_min = "sections_min"
    sections_expected = "sections_expected"
    sections_max = "sections_max"
    semester = "semester"
    link_across_semesters = "link_across_semesters"

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "CoursesFrame":
        """Validates incoming DataFrame against the schema and casts to CoursesFrame."""
        validated_df = CoursesSchema.validate(df)
        return cls(validated_df)


def main():

    test_courses = pd.DataFrame(
        [
            {
                "course": "MATH101",
                "subject": "Math",
                "is_repeatable": False,
                "grade_level": "9",
                "same_grade_only": False,
                "room_type": "Lecture",
                "sections_min": 1,
                "sections_expected": 2,
                "sections_max": 3,
                "semester": "Fall",
                "link_across_semesters": None,
            },
            {
                "course": "ENG_6",
                "subject": "English",
                "is_repeatable": False,
                "grade_level": "6",
                "same_grade_only": True,
                "room_type": "Lecture",
                "sections_min": 1,
                "sections_expected": 1,
                "sections_max": 1,
                "semester": "Spring",
                "link_across_semesters": None,
            },
        ]
    )

    courses = CoursesFrame(test_courses)
    print(courses)


if __name__ == "__main__":
    main()
