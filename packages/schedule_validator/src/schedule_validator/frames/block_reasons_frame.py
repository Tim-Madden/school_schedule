import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class BlockReasonsSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Block Reasons specification."""

    block_reason: Series[pa.String] = pa.Field(nullable=False, coerce=True, unique=True)

    class Config:
        name = "block_reasons"
        strict = True
        coerce = True
        unique = [["block_reason"]]


class BlockReasonsFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - block_reason
    """

    schema = BlockReasonsSchema
    block_reason = BlockReasonsSchema.block_reason

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "BlockReasonsFrame":
        """Validates incoming DataFrame against the schema and casts to BlockReasonsFrame."""
        validated_df = BlockReasonsSchema.validate(df)
        return cls(validated_df)
