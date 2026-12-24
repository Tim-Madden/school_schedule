"""Shared, pure-Python validator for school scheduling workbooks.

Used by the desktop solver (fail-fast) and by the static website under Pyodide (report only).
"""

from schedule_validator._version import __version__
from schedule_validator.errors import (
    MissingTableError,
    ReferentialIntegrityError,
    SchedulingInputError,
    TableValidationError,
)
from schedule_validator.report import CheckStatus, Issue, ValidationReport
from schedule_validator.runner import validate_frames, validate_workbook
from schedule_validator.schemas import get_schema, list_schemas

__all__ = [
    "CheckStatus",
    "Issue",
    "MissingTableError",
    "ReferentialIntegrityError",
    "SchedulingInputError",
    "TableValidationError",
    "ValidationReport",
    "__version__",
    "get_schema",
    "list_schemas",
    "validate_frames",
    "validate_workbook",
]
