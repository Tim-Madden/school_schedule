import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class RoomTypesSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Room Types specification."""

    room_type: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    seats_max: Series[pa.Int64] = pa.Field(nullable=False, coerce=True)

    class Config:
        name = "room_types"
        strict = True
        coerce = True
        unique = ["room_type"]


class RoomTypesFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - room_type
    - seats_max
    """

    schema = RoomTypesSchema
    # Field constants to avoid string typos at runtime
    room_type = RoomTypesSchema.room_type
    seats_max = RoomTypesSchema.seats_max

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "RoomTypesFrame":
        """Validates incoming DataFrame against the schema and casts to RoomTypesFrame."""
        validated_df = RoomTypesSchema.validate(df)
        return cls(validated_df)
