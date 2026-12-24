"""Exceptions raised by callers that want fail-fast behaviour (the desktop app).

The validator itself never raises on bad data; it returns a ValidationReport. These classes let callers
convert a failed report into a single exception while keeping the historic exception hierarchy.
"""


class SchedulingInputError(Exception):
    """Base exception for scheduling input ingestion and validation failures."""


class MissingTableError(SchedulingInputError, KeyError):
    """Raised when a required table is missing from input data."""

    def __str__(self) -> str:
        # KeyError.__str__ quotes/reprs the message; keep it readable.
        return str(self.args[0]) if self.args else ""


class TableValidationError(SchedulingInputError, ValueError):
    """Raised when a table fails Pandera schema, type, or lookup validation."""


class ReferentialIntegrityError(SchedulingInputError, ValueError):
    """Raised when cross-table referential integrity validation fails."""


def report_to_exception(report) -> SchedulingInputError | None:
    """Build one aggregated exception for a failed ValidationReport (None when the report is ok).

    Precedence: MissingTableError > TableValidationError > ReferentialIntegrityError.
    """
    if report.ok:
        return None
    failed = [c for c in report.checklist if c.status == "failed"]
    lines = [c.detail or f"{c.title}: {c.issue_count} problem(s)" for c in failed]
    summary = report.summary()
    footer = (
        f"\n[{summary['passed']} checks passed, {summary['failed']} failed, {summary['skipped']} skipped; "
        f"failed: {', '.join(c.check_id for c in failed)}]"
    )
    if any(i.check == "missing_table" for i in report.errors):
        return MissingTableError("Input validation failed:\n  - " + "\n  - ".join(lines) + footer)
    if all(c.kind == "fk" for c in failed):
        return ReferentialIntegrityError(
            "Referential integrity validation failed:\n  - " + "\n  - ".join(lines) + footer
        )
    return TableValidationError("Input validation failed:\n  - " + "\n  - ".join(lines) + footer)


__all__ = [
    "MissingTableError",
    "ReferentialIntegrityError",
    "SchedulingInputError",
    "TableValidationError",
    "report_to_exception",
]
