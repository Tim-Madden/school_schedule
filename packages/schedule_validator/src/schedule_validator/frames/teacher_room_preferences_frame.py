import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class TeacherRoomPreferencesSchema(pa.DataFrameModel):
    """Pandera Schema corresponding to the Teacher Room Preferences specification."""

    teacher: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    course: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    room: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    preference_description: Series[pa.String] = pa.Field(nullable=False, coerce=True)
    room_score: Series[pa.Int64] = pa.Field(nullable=False, coerce=True)

    class Config:
        name = "teacher_room_preferences"
        strict = True
        coerce = True
        unique = ["teacher", "course", "room"]


class TeacherRoomPreferencesFrame(pd.DataFrame):
    """Type-safe DataFrame wrapper with built-in Pandera validation and field constants.

    - teacher
    - course
    - room
    - preference_description
    - room_score
    """

    schema = TeacherRoomPreferencesSchema
    # Field constants to avoid string typos at runtime
    teacher = TeacherRoomPreferencesSchema.teacher
    course = TeacherRoomPreferencesSchema.course
    room = TeacherRoomPreferencesSchema.room
    preference_description = TeacherRoomPreferencesSchema.preference_description
    room_score = TeacherRoomPreferencesSchema.room_score

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "TeacherRoomPreferencesFrame":
        """Validates incoming DataFrame against the schema and casts to TeacherRoomPreferencesFrame."""
        validated_df = TeacherRoomPreferencesSchema.validate(df)
        return cls(validated_df)
