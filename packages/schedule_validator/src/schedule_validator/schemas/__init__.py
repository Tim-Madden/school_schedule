"""Registry of workbook template versions."""

from __future__ import annotations

from schedule_validator.schemas.spec import DerivedSpec, FkRule, LookupSpec, SchemaSpec, TableSpec
from schedule_validator.schemas.v1 import V1

SCHEMAS: dict[str, SchemaSpec] = {V1.key: V1}
DEFAULT_SCHEMA = next(key for key, spec in SCHEMAS.items() if spec.default)


def get_schema(key: str | None = None) -> SchemaSpec:
    """Return the spec for ``key`` (default when None). Unknown keys are a programmer error."""
    key = key or DEFAULT_SCHEMA
    if key not in SCHEMAS:
        raise KeyError(f"Unknown schema {key!r}; available: {sorted(SCHEMAS)}")
    return SCHEMAS[key]


def list_schemas() -> list[dict[str, object]]:
    return [{"key": s.key, "label": s.label, "default": s.default} for s in SCHEMAS.values()]


__all__ = [
    "DEFAULT_SCHEMA",
    "SCHEMAS",
    "DerivedSpec",
    "FkRule",
    "LookupSpec",
    "SchemaSpec",
    "TableSpec",
    "get_schema",
    "list_schemas",
]
