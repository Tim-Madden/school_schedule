import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class RoomsSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Rooms specification."""

    room: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    room_type: Series[pa.String] = pa.Field(nullable=False, coerce=True)

    class Config:
        name = "rooms"
        strict = True
        coerce = True
        unique = ["room"]


class RoomsFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - room
    - room_type
    """

    schema = RoomsSchema
    # Field constants to avoid string typos at runtime
    room = RoomsSchema.room
    room_type = RoomsSchema.room_type

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "RoomsFrame":
        """Validates incoming DataFrame against the schema and casts to RoomsFrame."""
        validated_df = RoomsSchema.validate(df)
        return cls(validated_df)
