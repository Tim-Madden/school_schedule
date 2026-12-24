import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class PeriodsSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Periods specification."""

    period: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    sort_order: Series[pa.Int64] = pa.Field(nullable=False, coerce=True)

    class Config:
        name = "periods"
        strict = True
        coerce = True
        unique = ["period"]

    @pa.dataframe_check
    def check_not_empty(cls, df: pd.DataFrame) -> bool:
        """Ensures at least one period is defined."""
        return len(df) > 0


class PeriodsFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - period
    - sort_order
    """

    schema = PeriodsSchema
    # Field constants to avoid string typos at runtime
    period = PeriodsSchema.period
    sort_order = PeriodsSchema.sort_order

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "PeriodsFrame":
        """Validates incoming DataFrame against the schema and casts to PeriodsFrame."""
        validated_df = PeriodsSchema.validate(df)
        return cls(validated_df)
