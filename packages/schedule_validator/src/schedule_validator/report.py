"""Report model returned by every validation entry point."""

from __future__ import annotations

import csv
import io
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

import pandas as pd

Severity = Literal["error", "warning"]
CheckKind = Literal["load", "table", "derived", "fk", "rule", "warning"]
CheckState = Literal["passed", "failed", "warning", "skipped"]

STATUS_ICONS: dict[str, str] = {"passed": "✅", "failed": "❌", "warning": "⚠", "skipped": "⏭"}
CSV_COLUMNS = [
    "severity", "check_id", "check_title", "table", "sheet", "excel_row", "column", "check", "value", "message",
]


@dataclass(frozen=True)
class Issue:
    """One problem found in the workbook, located as precisely as possible."""

    severity: Severity
    check_id: str
    table: str | None
    sheet: str | None
    excel_row: int | None
    column: str | None
    check: str
    value: str | None
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CheckStatus:
    """One row of the checklist shown to the user."""

    check_id: str
    title: str
    kind: CheckKind
    group: str
    status: CheckState
    rows: int | None = None
    issue_count: int = 0
    depends_on: tuple[str, ...] = ()
    skipped_reason: str | None = None
    # Technical one-line-per-problem text used by the desktop app's exception messages.
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["depends_on"] = list(self.depends_on)
        data.pop("detail", None)
        return data


@dataclass
class ValidationReport:
    """Checklist + issues for one validation run. Validated frames are kept for desktop reuse."""

    schema: str
    package_version: str
    checklist: list[CheckStatus]
    issues: list[Issue]
    frames: dict[str, pd.DataFrame] = field(default_factory=dict, repr=False)

    @property
    def ok(self) -> bool:
        """True when there are no error-severity issues and no failed checks."""
        return not self.errors and not any(c.status == "failed" for c in self.checklist)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    def check(self, check_id: str) -> CheckStatus | None:
        return next((c for c in self.checklist if c.check_id == check_id), None)

    def issues_for(self, check_id: str) -> list[Issue]:
        return [i for i in self.issues if i.check_id == check_id]

    def summary(self) -> dict[str, int]:
        counts = {state: 0 for state in STATUS_ICONS}
        for c in self.checklist:
            counts[c.status] += 1
        counts["errors"] = len(self.errors)
        counts["warnings"] = len(self.warnings)
        return counts

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe representation (frames excluded)."""
        return {
            "schema": self.schema,
            "package_version": self.package_version,
            "ok": self.ok,
            "summary": self.summary(),
            "checklist": [c.to_dict() for c in self.checklist],
            "issues": [i.to_dict() for i in self.issues],
        }

    def to_csv(self) -> str:
        titles = {c.check_id: c.title for c in self.checklist}
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for issue in self.issues:
            row = issue.to_dict()
            row["check_title"] = titles.get(issue.check_id, "")
            writer.writerow({k: "" if row.get(k) is None else row[k] for k in CSV_COLUMNS})
        return buffer.getvalue()

    def to_text(self) -> str:
        s = self.summary()
        lines = [
            f"Schedule workbook validation (schema {self.schema}, validator {self.package_version})",
            "Result: " + ("PASSED" if self.ok else "FAILED"),
            f"{s['passed']} passed, {s['failed']} failed, {s['warning']} with warnings, {s['skipped']} skipped; "
            f"{s['errors']} error(s), {s['warnings']} warning(s)",
            "",
        ]
        group = None
        for c in self.checklist:
            if c.group != group:
                group = c.group
                lines.append(f"== {group} ==")
            suffix = f" — {c.skipped_reason}" if c.status == "skipped" and c.skipped_reason else ""
            count = f" ({c.issue_count} issue(s))" if c.issue_count else ""
            lines.append(f"{STATUS_ICONS[c.status]} {c.title}{count}{suffix}")
            for issue in self.issues_for(c.check_id):
                lines.append("    - " + format_issue_location(issue) + issue.message)
        return "\n".join(lines) + "\n"


def format_issue_location(issue: Issue) -> str:
    parts = []
    if issue.sheet:
        parts.append(f"tab '{issue.sheet}'")
    if issue.excel_row is not None:
        parts.append(f"row {issue.excel_row}")
    if issue.column:
        parts.append(f"column '{issue.column}'")
    location = ", ".join(parts)
    value = f" [value: {issue.value}]" if issue.value not in (None, "") else ""
    return (f"{location}{value}: " if location or value else "")


__all__ = ["CheckStatus", "Issue", "ValidationReport", "format_issue_location"]
