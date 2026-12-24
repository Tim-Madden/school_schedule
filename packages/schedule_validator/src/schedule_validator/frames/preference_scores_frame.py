import pandas as pd
import pandera.pandas as pa
from pandera.typing import Series


class PreferenceScoresSchema(pa.DataFrameModel):
    """Lookup from preference descriptions to numeric scores."""

    score: Series[pa.Int64] = pa.Field(nullable=False, coerce=True, unique=True)
    preference_description: Series[pa.String] = pa.Field(nullable=False, coerce=True, unique=True)

    class Config:
        name = "preference_scores"
        strict = True
        coerce = True


class PreferenceScoresFrame(pd.DataFrame):
    schema = PreferenceScoresSchema
    score = PreferenceScoresSchema.score
    preference_description = PreferenceScoresSchema.preference_description

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "PreferenceScoresFrame":
        return cls(PreferenceScoresSchema.validate(df))
