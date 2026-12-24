"""Translate description columns (e.g. "Prefer") into numeric score columns via lookup tabs."""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from schedule_validator.schemas.spec import LookupSpec


@dataclass
class LookupResult:
    frame: pd.DataFrame
    # (row position, offending description) for descriptions not found in the lookup tab
    unknown_rows: list[tuple[int, str]] = field(default_factory=list)
    score_column_supplied: bool = False
    # True when the score column holds placeholders because the lookup could not be applied
    placeholder: bool = False

    @property
    def unknown_values(self) -> list[str]:
        return list(dict.fromkeys(value for _, value in self.unknown_rows))


def apply_lookup(raw: pd.DataFrame, spec: LookupSpec, lookup_frame: pd.DataFrame | None) -> LookupResult:
    """Map ``spec.description_col`` to ``spec.score_col``. Unknown/blank descriptions get a 0 placeholder so the
    schema check that follows only reports problems that are really in the sheet."""
    frame = raw.copy()
    result = LookupResult(frame)
    if spec.score_col in frame.columns:
        result.score_column_supplied = True
        frame.drop(columns=[spec.score_col], inplace=True)

    if spec.description_col not in frame.columns or lookup_frame is None:
        frame[spec.score_col] = 0
        result.placeholder = True
        return result

    mapping = dict(
        zip(lookup_frame[spec.lookup_description_col], lookup_frame[spec.lookup_score_col], strict=True)
    )
    descriptions = frame[spec.description_col]
    scores = descriptions.map(mapping)
    # Nulls are left to the schema's not_nullable check; every other unmapped value is unknown.
    present = descriptions.notna()
    for position in [i for i, (ok, score) in enumerate(zip(present, scores.isna(), strict=True)) if ok and score]:
        result.unknown_rows.append((position, str(descriptions.iloc[position])))
    if spec.required_means_zero:
        required = descriptions.astype(str).str.strip().str.casefold() == "required"
        scores = scores.where(~(required & scores.notna()), 0)
    frame[spec.score_col] = scores.fillna(0).astype("int64")
    return result


def legacy_unknown_message(spec: LookupSpec, values: list[str]) -> str:
    return f"Table '{spec.table}' has unknown {spec.description_col} values: {values}"


__all__ = ["LookupResult", "apply_lookup", "legacy_unknown_message"]
