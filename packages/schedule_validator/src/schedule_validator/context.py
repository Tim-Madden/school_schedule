"""Minimal stand-in for the desktop InputDataModel so semantic rules run inside the package."""

from __future__ import annotations

from collections.abc import Mapping

import pandas as pd

from schedule_validator.dimensions.solver_dimension_builder import SolverDimensionBuilder, SolverDimensions


class RuleContext:
    """Exposes validated frames as attributes plus ``dims`` (what the capacity/student rules read)."""

    teacher_unavailability = None

    def __init__(self, frames: Mapping[str, pd.DataFrame], dims: SolverDimensions | None = None) -> None:
        for name, frame in frames.items():
            setattr(self, name, frame)
        self.dims = dims if dims is not None else SolverDimensionBuilder(self).build()

    @property
    def required_teacher_period_blocks(self) -> pd.DataFrame:
        prefs = self.teacher_period_block_preferences
        return prefs.loc[prefs["preference_description"].astype(str).str.strip().str.casefold() == "required"]


__all__ = ["RuleContext"]
