"""Orchestrates load → lookup → schema → derived → cross-tab → solver readiness → warnings."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any, BinaryIO

import pandas as pd
import pandera.errors

from schedule_validator._version import __version__
from schedule_validator.context import RuleContext
from schedule_validator.cross_checks import (
    COVERAGE_CHECK_ID,
    ELECTIVE_COUNT_CHECK_ID,
    ROOM_TYPE_CHECK_ID,
    STUDENT_SEMESTER_CHECK_ID,
    check_elective_counts,
    check_fk,
    check_student_semesters,
    check_teacher_room_coverage,
    check_teacher_room_types,
)
from schedule_validator.dimensions.solver_dimension_builder import (
    SolverDimensionBuilder,
)
from schedule_validator.format_pandera_error import format_pandera_error
from schedule_validator.lookups import apply_lookup, legacy_unknown_message
from schedule_validator.ordering import dependency_order
from schedule_validator.pandera_issues import (
    excel_row_for,
    schema_errors_to_issues,
    stringify,
)
from schedule_validator.report import CheckStatus, Issue, ValidationReport
from schedule_validator.schemas import SchemaSpec, get_schema
from schedule_validator.semantic.capacity_feasibility_rules import (
    CapacityFeasibilityRules,
)
from schedule_validator.semantic.master_feasibility import (
    MASTER_RULES,
    MasterFeasibilityChecks,
)
from schedule_validator.semantic.student_request_rules import StudentRequestRules
from schedule_validator.workbook import read_named_ranges

logger = logging.getLogger(__name__)

GROUP_TABS = "Tabs"
GROUP_LINKS = "Links between tabs"
GROUP_SOLVER = "Solver readiness"
GROUP_WARNINGS = "Warnings"
FIX_ERRORS_FIRST = "Fix the errors above first"

CAPACITY_RULES: tuple[tuple[str, str], ...] = (
    ("teacher_capacity", "Teacher capacity vs. required sections"),
    ("room_slots", "Room-period slots vs. required sections"),
    ("course_min_vs_room_slots", "Each course fits in its possible rooms"),
    ("room_type_bottlenecks", "Room type bottlenecks"),
    ("course_seat_demand", "Seats available for student requests (wish probability: 5% = 0.05 seats)"),
    ("teacher_available_slots", "Teacher available periods"),
    ("teacher_block_preference_unavailability_conflicts", "Teacher block preference conflicts"),
)


def table_check_id(key: str) -> str:
    return f"table:{key}"


def _sort_key(issue: Issue) -> tuple[int, str]:
    return (-1 if issue.excel_row is None else issue.excel_row, issue.column or "")


class _Run:
    def __init__(
        self,
        spec: SchemaSpec,
        raw: Mapping[str, Any],
        *,
        row_maps: Mapping[str, Sequence[int]] | None,
        sheets: Mapping[str, str | None] | None,
        load_errors: Mapping[str, tuple[str, str, str]],
        warnings: bool,
        progress: Callable[[int, int], None] | None = None,
    ) -> None:
        self.spec = spec
        self.raw = raw
        self.row_maps = dict(row_maps or {})
        self.sheets = dict(sheets or {})
        self.load_errors = load_errors
        self.warnings = warnings
        self.progress = progress
        self.total_checks = 0
        self.checklist: list[CheckStatus] = []
        self.issues: list[Issue] = []
        self.frames: dict[str, pd.DataFrame] = {}
        self.usable: set[str] = set()
        self.order: list[str] = []

    # ------------------------------------------------------------------ helpers
    def _title(self, key: str) -> str:
        return self.spec.title(key)

    def _record(
        self,
        check_id: str,
        title: str,
        kind: str,
        group: str,
        issues: list[Issue],
        *,
        rows: int | None = None,
        depends_on: tuple[str, ...] = (),
        skipped_reason: str | None = None,
        detail: list[str] | None = None,
        warning_status: bool = False,
    ) -> CheckStatus:
        if skipped_reason is not None and not issues:
            status = "skipped"
        elif issues:
            status = "warning" if warning_status else "failed"
        else:
            status = "passed"
        check = CheckStatus(
            check_id=check_id,
            title=title,
            kind=kind,  # type: ignore[arg-type]
            group=group,
            status=status,  # type: ignore[arg-type]
            rows=rows,
            issue_count=len(issues),
            depends_on=depends_on,
            skipped_reason=skipped_reason if status == "skipped" else None,
            detail="\n".join(detail) if detail else None,
        )
        self.checklist.append(check)
        self.issues.extend(sorted(issues, key=_sort_key))
        if self.progress is not None:
            self.progress(len(self.checklist), self.total_checks)
        return check

    def _waiting_on(self, keys: Sequence[str]) -> str | None:
        blocked = [k for k in keys if k not in self.usable]
        if not blocked:
            return None
        return "Waiting on " + ", ".join(f"{self._title(k)} tab" for k in blocked)

    def _deps_ids(self, keys: Sequence[str]) -> tuple[str, ...]:
        return tuple(table_check_id(k) for k in dict.fromkeys(keys))

    # ------------------------------------------------------------------ stages
    def run(self) -> ValidationReport:
        deps = self.spec.dependencies()
        self.order = dependency_order(deps)
        if self.progress is not None:
            load_only = sum(
                1 for table in self.spec.tables
                if table.load_only and (table.key in self.load_errors or table.key in self.raw)
            )
            coverage = "teacher_course_preferences" in deps and "teacher_room_preferences" in deps
            room_types = all(key in deps for key in ("teacher_room_preferences", "courses", "rooms"))
            student_semesters = all(key in deps for key in ("students", "semesters", "student_semester"))
            elective_counts = all(key in deps for key in ("student_semester", "wishes"))
            self.total_checks = (
                load_only + len(self.order) + len(self.spec.fk_rules) + int(coverage) + int(room_types)
                + int(student_semesters) + int(elective_counts)
                + (len(CAPACITY_RULES) + len(MASTER_RULES) + 2 if self.warnings else 0)
            )
            self.progress(0, self.total_checks)
        for table in self.spec.tables:
            if table.load_only:
                self._load_only(table.key)
        derived = {d.key: d for d in self.spec.derived}
        for key in self.order:
            if key in derived:
                self._derived(derived[key])
            else:
                self._table(key, sorted(deps[key]))
        self._links()
        if self.warnings:
            self._solver_and_warnings()
        return ValidationReport(self.spec.key, __version__, self.checklist, self.issues, self.frames)

    def _load_error_issue(self, key: str) -> tuple[Issue, str]:
        check, message, detail = self.load_errors[key]
        table = self.spec.table(key)
        return Issue("error", table_check_id(key), key, self.sheets.get(key), None, None, check, table.named_range,
                     message), detail

    def _load_only(self, key: str) -> None:
        title = f"{self._title(key)} tab"
        if key in self.load_errors:
            issue, detail = self._load_error_issue(key)
            self._record(table_check_id(key), title, "load", GROUP_TABS, [issue], detail=[detail])
        elif key in self.raw:
            frame = self.raw[key]
            self._record(table_check_id(key), title, "load", GROUP_TABS, [],
                         rows=len(frame) if isinstance(frame, pd.DataFrame) else None)

    def _table(self, key: str, deps: list[str]) -> None:
        table = self.spec.table(key)
        check_id = table_check_id(key)
        title = f"{table.title} tab"
        sheet = self.sheets.get(key)
        row_map = self.row_maps.get(key)
        depends_on = self._deps_ids(deps)

        if key in self.load_errors:
            issue, detail = self._load_error_issue(key)
            self._record(check_id, title, "table", GROUP_TABS, [issue], depends_on=depends_on, detail=[detail])
            return

        frame = self.raw[key].reset_index(drop=True)
        issues: list[Issue] = []
        detail: list[str] = []
        waiting: str | None = None

        lookup = self.spec.lookup_for(key)
        if lookup is not None:
            lookup_frame = self.frames.get(lookup.lookup_table) if lookup.lookup_table in self.usable else None
            result = apply_lookup(frame, lookup, lookup_frame)
            frame = result.frame
            if lookup_frame is None:
                waiting = self._waiting_on([lookup.lookup_table])
            if result.score_column_supplied:
                issues.append(Issue(
                    "error", check_id, key, sheet, None, lookup.score_col, "lookup_score_supplied", None,
                    f"Remove the '{lookup.score_col}' column — enter '{lookup.description_col}' text instead; the "
                    f"score is looked up from the {self._title(lookup.lookup_table)} tab",
                ))
                detail.append(f"Table '{key}' must provide descriptions, not '{lookup.score_col}'.")
            for position, value in result.unknown_rows:
                issues.append(Issue(
                    "error", check_id, key, sheet, excel_row_for(position, row_map), lookup.description_col,
                    "lookup", stringify(value),
                    f"'{stringify(value)}' is not listed in the {self._title(lookup.lookup_table)} tab",
                ))
            if result.unknown_rows:
                detail.append(legacy_unknown_message(lookup, result.unknown_values))

        validated = None
        try:
            validated = table.frame_cls.schema.validate(frame, lazy=True)
        except (pandera.errors.SchemaErrors, pandera.errors.SchemaError) as exc:
            issues.extend(schema_errors_to_issues(
                exc, check_id=check_id, table=key, sheet=sheet, row_map=row_map, schema_cls=table.frame_cls.schema,
            ))
            detail.append(f"{format_pandera_error(key, exc)} | incoming columns={list(frame.columns)}")

        if validated is not None and table.require_rows and validated.empty:
            issues.append(Issue("error", check_id, key, sheet, None, None, "not_empty", None,
                                "This tab has no data rows"))
            detail.append(f"{key} DataFrame is empty.")

        self._record(check_id, title, "table", GROUP_TABS, issues, rows=len(frame), depends_on=depends_on,
                     skipped_reason=waiting, detail=detail)
        if validated is not None:
            self.frames[key] = table.frame_cls(validated)
            if not issues and waiting is None:
                self.usable.add(key)

    def _derived(self, derived) -> None:
        check_id = table_check_id(derived.key)
        depends_on = self._deps_ids(derived.inputs)
        waiting = self._waiting_on(derived.inputs)
        if waiting:
            self._record(check_id, derived.title, "derived", GROUP_TABS, [], depends_on=depends_on,
                         skipped_reason=waiting)
            return
        issues: list[Issue] = []
        detail: list[str] = []
        frame = None
        try:
            frame = derived.build(self.frames)
            validated = derived.frame_cls.schema.validate(frame, lazy=True)
        except (pandera.errors.SchemaErrors, pandera.errors.SchemaError) as exc:
            validated = None
            issues = schema_errors_to_issues(exc, check_id=check_id, table=derived.key, sheet=None, row_map=None,
                                             schema_cls=derived.frame_cls.schema)
            columns = list(frame.columns) if frame is not None else []
            detail.append(f"{format_pandera_error(derived.key, exc)} | incoming columns={columns}")
        except Exception as exc:  # noqa: BLE001 - surface unexpected build failures as a failed check
            validated = None
            issues = [Issue("error", check_id, derived.key, None, None, None, "build", None,
                            f"Could not build {derived.title}: {exc}")]
            detail.append(f"Failed to create validated {derived.key} table: {exc}")
        self._record(check_id, derived.title, "derived", GROUP_TABS, issues,
                     rows=None if frame is None else len(frame), depends_on=depends_on, detail=detail)
        if validated is not None:
            self.frames[derived.key] = derived.frame_cls(validated)
            if not issues:
                self.usable.add(derived.key)

    def _links(self) -> None:
        position = {key: i for i, key in enumerate(self.order)}
        rules = sorted(enumerate(self.spec.fk_rules), key=lambda pair: (position.get(pair[1].child, 0), pair[0]))
        for _, rule in rules:
            title = f"{self._title(rule.child)} → {self._title(rule.parent)} ({rule.column})"
            depends_on = self._deps_ids([rule.child, rule.parent])
            waiting = self._waiting_on([rule.child, rule.parent])
            if waiting:
                self._record(rule.check_id, title, "fk", GROUP_LINKS, [], depends_on=depends_on,
                             skipped_reason=waiting)
                continue
            issues, detail = check_fk(
                rule, self.frames[rule.child], self.frames[rule.parent], sheet=self.sheets.get(rule.child),
                row_map=self.row_maps.get(rule.child), title_of=self._title,
            )
            self._record(rule.check_id, title, "fk", GROUP_LINKS, issues, depends_on=depends_on,
                         detail=[detail] if detail else None)

        tcp, trp = "teacher_course_preferences", "teacher_room_preferences"
        if tcp in self.spec.dependencies() and trp in self.spec.dependencies():
            title = "Every teachable course has a room preference"
            depends_on = self._deps_ids([tcp, trp])
            waiting = self._waiting_on([tcp, trp])
            if waiting:
                self._record(COVERAGE_CHECK_ID, title, "fk", GROUP_LINKS, [], depends_on=depends_on,
                             skipped_reason=waiting)
            else:
                issues, detail = check_teacher_room_coverage(
                    self.frames[tcp], self.frames[trp], sheet=self.sheets.get(tcp), row_map=self.row_maps.get(tcp)
                )
                self._record(COVERAGE_CHECK_ID, title, "fk", GROUP_LINKS, issues, depends_on=depends_on,
                             detail=[detail] if detail else None)

        keys = (trp, "courses", "rooms")
        if all(key in self.spec.dependencies() for key in keys):
            title = "Teacher room preferences match course room types"
            depends_on = self._deps_ids(keys)
            waiting = self._waiting_on(keys)
            if waiting:
                self._record(ROOM_TYPE_CHECK_ID, title, "fk", GROUP_LINKS, [], depends_on=depends_on,
                             skipped_reason=waiting)
            else:
                issues, detail = check_teacher_room_types(
                    self.frames[trp], self.frames["courses"], self.frames["rooms"],
                    sheet=self.sheets.get(trp), row_map=self.row_maps.get(trp),
                )
                self._record(ROOM_TYPE_CHECK_ID, title, "fk", GROUP_LINKS, issues, depends_on=depends_on,
                             detail=[detail] if detail else None)

        keys = ("students", "semesters", "student_semester")
        if all(key in self.spec.dependencies() for key in keys):
            title = "Each student has one row per semester"
            waiting = self._waiting_on(keys)
            if waiting:
                self._record(STUDENT_SEMESTER_CHECK_ID, title, "fk", GROUP_LINKS, [],
                             depends_on=self._deps_ids(keys), skipped_reason=waiting)
            else:
                issues, detail = check_student_semesters(
                    self.frames["students"], self.frames["semesters"], self.frames["student_semester"],
                    sheet=self.sheets.get("student_semester"),
                )
                self._record(STUDENT_SEMESTER_CHECK_ID, title, "fk", GROUP_LINKS, issues,
                             depends_on=self._deps_ids(keys), detail=[detail] if detail else None)

        keys = ("student_semester", "wishes")
        if all(key in self.spec.dependencies() for key in keys):
            title = "Elective counts fit available ranks"
            waiting = self._waiting_on(keys)
            if waiting:
                self._record(ELECTIVE_COUNT_CHECK_ID, title, "fk", GROUP_LINKS, [],
                             depends_on=self._deps_ids(keys), skipped_reason=waiting)
            else:
                issues, detail = check_elective_counts(
                    self.frames["student_semester"], self.frames["wishes"], sheet=self.sheets.get("student_semester"),
                    row_map=self.row_maps.get("student_semester"),
                )
                self._record(ELECTIVE_COUNT_CHECK_ID, title, "fk", GROUP_LINKS, issues,
                             depends_on=self._deps_ids(keys), detail=[detail] if detail else None)

    def _solver_and_warnings(self) -> None:
        blocked = FIX_ERRORS_FIRST if any(i.severity == "error" for i in self.issues) else None
        assignable_id = "rule:assignable_courses"
        assignable_title = "Every course has a possible teacher and room"
        warning_checks = [(f"capacity:{name}", title) for name, title in (*CAPACITY_RULES, *MASTER_RULES)]
        warning_checks.append(("warning:student_requests", "Student course requests"))

        if blocked:
            self._record(assignable_id, assignable_title, "rule", GROUP_SOLVER, [], skipped_reason=blocked)
            for check_id, title in warning_checks:
                self._record(check_id, title, "warning", GROUP_WARNINGS, [], skipped_reason=blocked)
            return

        try:
            dims = SolverDimensionBuilder(_FrameView(self.frames)).build()
        except ValueError as exc:
            issue = Issue("error", assignable_id, None, None, None, None, "assignable_courses", None, str(exc))
            self._record(assignable_id, assignable_title, "rule", GROUP_SOLVER, [issue], detail=[str(exc)])
            for check_id, title in warning_checks:
                self._record(check_id, title, "warning", GROUP_WARNINGS, [], skipped_reason=FIX_ERRORS_FIRST)
            return
        self._record(assignable_id, assignable_title, "rule", GROUP_SOLVER, [])

        context = RuleContext(self.frames, dims)
        capacity = CapacityFeasibilityRules(context)
        master = MasterFeasibilityChecks(context)
        for rules, checks in ((capacity, CAPACITY_RULES), (master, MASTER_RULES)):
            for name, title in checks:
                check_id = f"capacity:{name}"
                try:
                    messages = getattr(rules, name)()
                except Exception as exc:  # noqa: BLE001 - a broken rule must not hide the rest of the report
                    messages = [f"This check could not run: {type(exc).__name__}: {exc}"]
                issues = [Issue("warning", check_id, None, None, None, None, name, None, m) for m in messages]
                self._record(check_id, title, "warning", GROUP_WARNINGS, issues, warning_status=True)

        check_id, title = warning_checks[-1]
        try:
            issues = self._student_request_issues(StudentRequestRules(context).warn_student_requests(), check_id)
        except Exception as exc:  # noqa: BLE001
            issues = [Issue("warning", check_id, None, None, None, None, "student_requests", None,
                            f"This check could not run: {type(exc).__name__}: {exc}")]
        self._record(check_id, title, "warning", GROUP_WARNINGS, issues, warning_status=True)

    def _student_request_issues(self, warnings_df: pd.DataFrame, check_id: str) -> list[Issue]:
        if warnings_df is None or warnings_df.empty:
            return []
        wishes = self.frames["student_wishes"]
        wish_rows = {
            (str(s), str(sem), str(c)): pos
            for pos, (s, sem, c) in enumerate(zip(wishes["student_id"], wishes["semester"], wishes["course"],
                                                  strict=True))
        }
        students = self.frames["students"]
        student_rows = {str(s): pos for pos, s in enumerate(students["student_id"])}
        issues = []
        for record in warnings_df.to_dict("records"):
            if record.get("requirements_unavailable") is True:
                table = "student_semester"
                issues.append(Issue("warning", check_id, table, self.sheets.get(table), None, None,
                                    "student_requests", None, record["warning"]))
                continue
            sid = str(record.get("student_id"))
            course = stringify(record.get("course"))
            semester = stringify(record.get("semester")) or ""
            if course is not None:
                table = "student_wishes"
                row = excel_row_for(wish_rows.get((sid, semester, course)), self.row_maps.get(table))
                column = "course"
            elif pd.notna(record.get("requirement_row")):
                table = "student_semester"
                row = excel_row_for(int(record["requirement_row"]), self.row_maps.get(table))
                column = "student_id"
            else:
                table = "students"
                row = excel_row_for(student_rows.get(sid), self.row_maps.get(table))
                column = "student_id"
            text = str(record.get("warning", "student request warning"))
            target = f"'{course}'" if course else (f"semester {semester}" if semester else "")
            message = f"Student {sid}: {text}" + (f" ({target})" if target and target not in text else "")
            issues.append(Issue("warning", check_id, table, self.sheets.get(table), row, column, "student_requests",
                                course or sid, message))
        return issues


class _FrameView:
    """Attribute access over a dict of frames (what SolverDimensionBuilder expects)."""

    def __init__(self, frames: Mapping[str, pd.DataFrame]) -> None:
        self.__dict__.update(frames)


def _missing_table_errors(spec: SchemaSpec, dfs: Mapping[str, Any]) -> dict[str, tuple[str, str, str]]:
    errors: dict[str, tuple[str, str, str]] = {}
    for table in spec.tables:
        if table.load_only:
            continue
        value = dfs.get(table.key)
        if value is None:
            errors[table.key] = (
                "missing_table",
                f"The {table.title} tab (named range '{table.named_range}') is missing",
                f"Required table '{table.key}' is missing from input.",
            )
        elif not isinstance(value, pd.DataFrame):
            errors[table.key] = (
                "load",
                f"The {table.title} table could not be read",
                f"Table '{table.key}' must be a pandas DataFrame, got {type(value).__name__}.",
            )
    return errors


def validate_frames(
    dfs: Mapping[str, pd.DataFrame],
    schema: str = "v1",
    *,
    warnings: bool = True,
    row_maps: Mapping[str, Sequence[int]] | None = None,
    sheets: Mapping[str, str | None] | None = None,
) -> ValidationReport:
    """Validate already-loaded raw tables (keys are lower-case table names, e.g. ``"courses"``).

    ``warnings=True`` additionally builds solver dimensions and runs capacity/student-request rules.
    """
    if not isinstance(dfs, Mapping):
        raise TypeError(f"Expected a mapping of table name -> DataFrame, got {type(dfs).__name__}.")
    spec = get_schema(schema)
    return _Run(spec, dfs, row_maps=row_maps, sheets=sheets, load_errors=_missing_table_errors(spec, dfs),
                warnings=warnings).run()


def validate_workbook(
    data: bytes | bytearray | memoryview | BinaryIO,
    schema: str = "v1",
    *,
    warnings: bool = True,
    progress: Callable[[int, int], None] | None = None,
) -> ValidationReport:
    """Validate an .xlsx payload. Progress receives completed and total checklist counts after loading."""
    spec = get_schema(schema)
    read = read_named_ranges(data, spec.ranges, spec.numeric_string_columns)
    if read.fatal:
        issue = Issue("error", "load:workbook", None, None, None, None, "open_workbook", None, read.fatal)
        check = CheckStatus("load:workbook", "Open workbook", "load", GROUP_TABS, "failed", issue_count=1,
                            detail=read.fatal)
        return ValidationReport(spec.key, __version__, [check], [issue], {})

    load_errors = {
        key: ("missing_range" if detail.startswith("Valid named range not found") else "load", message, detail)
        for key, (message, detail) in read.errors.items()
    }
    raw = {key: table.frame for key, table in read.tables.items()}
    return _Run(
        spec,
        raw,
        row_maps={key: table.row_map for key, table in read.tables.items()},
        sheets={key: table.sheet for key, table in read.tables.items()},
        load_errors=load_errors,
        warnings=warnings,
        progress=progress,
    ).run()


__all__ = ["validate_frames", "validate_workbook"]
