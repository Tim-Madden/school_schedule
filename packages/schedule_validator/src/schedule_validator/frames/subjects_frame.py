import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class SubjectsSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Subjects specification."""

    subject: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    is_core: Series[pa.Bool] = pa.Field(nullable=False, coerce=True)

    class Config:
        name = "subjects"
        strict = True
        coerce = True
        unique = ["subject"]


class SubjectsFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - subject
    - is_core
    """

    schema = SubjectsSchema
    # Field constants to avoid string typos at runtime
    subject = "subject"
    is_core = "is_core"

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "SubjectsFrame":
        """Validates incoming DataFrame against the schema and casts to SubjectsFrame."""
        validated_df = SubjectsSchema.validate(df)
        return cls(validated_df)
