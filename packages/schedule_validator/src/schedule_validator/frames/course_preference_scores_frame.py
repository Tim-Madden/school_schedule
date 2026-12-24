import pandas as pd

from schedule_validator.frames.preference_scores_frame import PreferenceScoresSchema


class CoursePreferenceScoresSchema(PreferenceScoresSchema):
    """Lookup from course preference descriptions to numeric scores."""

    class Config:
        name = "course_preference_scores"
        strict = True
        coerce = True


class CoursePreferenceScoresFrame(pd.DataFrame):
    schema = CoursePreferenceScoresSchema
    score = CoursePreferenceScoresSchema.score
    preference_description = CoursePreferenceScoresSchema.preference_description

    @classmethod
    def create_validated_frame(cls, df: pd.DataFrame) -> "CoursePreferenceScoresFrame":
        return cls(CoursePreferenceScoresSchema.validate(df))
