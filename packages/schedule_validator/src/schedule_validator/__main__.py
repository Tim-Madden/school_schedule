"""Command line: ``python -m schedule_validator workbook.xlsx [--schema v1] [--csv out.csv] [--json out.json]``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from schedule_validator import __version__, list_schemas, validate_workbook


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="schedule_validator", description="Validate a scheduling workbook.")
    parser.add_argument("workbook", type=Path, help="Path to the .xlsx workbook")
    parser.add_argument("--schema", default=None, choices=[s["key"] for s in list_schemas()])
    parser.add_argument("--csv", type=Path, help="Write all issues to this CSV file")
    parser.add_argument("--json", type=Path, help="Write the full report to this JSON file")
    parser.add_argument("--no-warnings", action="store_true", help="Skip solver-readiness and warning rules")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)

    kwargs = {"warnings": not args.no_warnings}
    if args.schema:
        kwargs["schema"] = args.schema
    report = validate_workbook(args.workbook.read_bytes(), **kwargs)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # status icons on legacy Windows consoles
    sys.stdout.write(report.to_text())
    if args.csv:
        args.csv.write_text(report.to_csv(), encoding="utf-8", newline="")
    if args.json:
        args.json.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
