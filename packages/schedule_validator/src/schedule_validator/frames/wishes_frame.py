import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class WishesSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Wishes specification."""

    wish_priority: Series[pa.Int64] = pa.Field(nullable=False, coerce=True)
    wish_description: Series[pa.String] = pa.Field(nullable=False, coerce=True, unique=True)
    weight: Series[pa.Int64] = pa.Field(nullable=False, coerce=True)
    wish_probability: Series[pa.Float] = pa.Field(nullable=False, coerce=True)

    class Config:
        name = "wishes"
        strict = True
        coerce = True
        unique = ["wish_priority"]

    @pa.dataframe_check(error="Wishes must contain exactly one 'Any' placeholder row")
    def check_any_placeholder(cls, df: pd.DataFrame) -> bool:
        return df["wish_description"].str.strip().str.casefold().eq("any").sum() == 1

    @pa.dataframe_check(error="'Any' placeholder must not use core wish priority 0")
    def check_any_not_core(cls, df: pd.DataFrame) -> bool:
        is_any = df["wish_description"].str.strip().str.casefold().eq("any")
        return not (is_any & df["wish_priority"].eq(0)).any()


class WishesFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - wish_priority
    - wish_description
    - weight
    - wish_probability
    """

    schema = WishesSchema
    # Field constants to avoid string typos at runtime
    wish_priority = WishesSchema.wish_priority
    wish_description = WishesSchema.wish_description
    weight = WishesSchema.weight
    wish_probability = WishesSchema.wish_probability

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "WishesFrame":
        """Validates incoming DataFrame against the schema and casts to WishesFrame."""
        validated_df = WishesSchema.validate(df)
        return cls(validated_df)
