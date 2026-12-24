import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class RoomUnavailabilitySchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Room Unavailability specification."""

    room: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    semester: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    day: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    period: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    reason: Series[pa.String] = pa.Field(nullable=True, coerce=True)

    class Config:
        name = "room_unavailability"
        strict = True
        coerce = True
        unique = ["room", "semester", "day", "period"]


class RoomUnavailabilityFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - room
    - semester
    - day
    - period
    - reason
    """

    schema = RoomUnavailabilitySchema
    # Field constants to avoid string typos at runtime
    room = RoomUnavailabilitySchema.room
    semester = RoomUnavailabilitySchema.semester
    day = RoomUnavailabilitySchema.day
    period = RoomUnavailabilitySchema.period

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "RoomUnavailabilityFrame":
        """Validates incoming DataFrame against the schema and casts to RoomUnavailabilityFrame."""
        validated_df = RoomUnavailabilitySchema.validate(df)
        return cls(validated_df)
