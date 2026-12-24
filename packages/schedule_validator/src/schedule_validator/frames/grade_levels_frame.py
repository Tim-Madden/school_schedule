import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class GradeLevelsSchema(pa.DataFrameModel):
    """Pandera schema for the Grade_Levels named range. The title row is skipped on read."""

    grade_level: Series[pa.String] = pa.Field(nullable=False, coerce=True)

    class Config:
        name = "grade_levels"
        strict = True
        coerce = True
        unique = ["grade_level"]


class GradeLevelsFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - grade_level
    """

    schema = GradeLevelsSchema
    grade_level = "grade_level"

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "GradeLevelsFrame":
        """Validates incoming DataFrame against the schema and casts to GradeLevelsFrame."""
        validated_df = GradeLevelsSchema.validate(df)
        return cls(validated_df)


def main():
    test_grade_levels = pd.DataFrame(
        [
            {"grade_level": "6"},
            {"grade_level": "7"},
            {"grade_level": "8"},
        ]
    )
    grade_levels = GradeLevelsFrame.create_validated_frame(test_grade_levels)
    print(grade_levels)


if __name__ == "__main__":
    main()
