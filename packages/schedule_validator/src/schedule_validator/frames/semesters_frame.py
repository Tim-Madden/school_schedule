import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class SemestersSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Semesters lookup table."""

    semester: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    semester_description: Series[pa.String] = pa.Field(nullable=True, coerce=True)

    class Config:
        name = "semesters"
        strict = True
        coerce = True
        unique = ["semester"]

    @pa.dataframe_check
    def check_not_empty(cls, df: pd.DataFrame) -> bool:
        """Ensures at least one semester is defined."""
        return len(df) > 0


class SemestersFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - semester
    - semester_description
    """

    schema = SemestersSchema

    # Field string constants to avoid runtime typos
    semester = "semester"
    semester_description = "semester_description"

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "SemestersFrame":
        """Validates incoming DataFrame against the schema and casts to SemestersFrame."""
        validated_df = SemestersSchema.validate(df)
        return cls(validated_df)


def main():
    sample = pd.DataFrame(
        [
            {"semester": "Fall", "semester_description": "Fall semester"},
            {"semester": "Spring", "semester_description": "Spring semester"},
        ]
    )

    frame = SemestersFrame(sample)
    print(frame)


if __name__ == "__main__":
    main()
