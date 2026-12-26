"""End-to-end tests for validate_workbook / validate_frames."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pandas as pd
import pytest

from schedule_validator import (
    MissingTableError,
    ReferentialIntegrityError,
    TableValidationError,
    __version__,
    get_schema,
    list_schemas,
    validate_frames,
    validate_workbook,
)
from schedule_validator.context import RuleContext
from schedule_validator.errors import report_to_exception
from schedule_validator.ordering import dependency_order
from schedule_validator.semantic.student_request_rules import StudentRequestRules

SPEC = get_schema("v1")



def test_valid_workbook_passes(valid_dfs, workbook_builder):
    report = validate_workbook(workbook_builder(valid_dfs))

    assert report.ok, report.to_text()
    assert report.errors == []
    assert report.schema == "v1" and report.package_version == __version__
    assert report.check("table:courses").status == "passed"
    assert report.check("table:courses").rows == 2
    assert report.check("fk:teacher_period_block_preferences.block_reason->block_reasons").status == "passed"
    assert {"courses", "course_offerings", "teachers"} <= set(report.frames)
    assert report_to_exception(report) is None


def test_missing_any_placeholder_is_reported(valid_dfs, workbook_builder):
    valid_dfs["wishes"] = valid_dfs["wishes"].loc[valid_dfs["wishes"]["wish_description"] != "Any"]
    report = validate_workbook(workbook_builder(valid_dfs), warnings=False)
    assert not report.ok
    assert "Any" in report.to_text()
    assert report.check("table:wishes").status == "failed"


def test_any_placeholder_cannot_use_core_priority(valid_dfs):
    wishes = valid_dfs["wishes"]
    wishes.loc[wishes["wish_priority"] == 0, "wish_priority"] = 8
    wishes.loc[wishes["wish_description"] == "Any", "wish_priority"] = 0
    report = validate_frames(valid_dfs, warnings=False)
    assert report.check("table:wishes").status == "failed"
    assert "placeholder must not use core wish priority" in report.to_text()


@pytest.mark.parametrize(
    ("minimum", "expected", "maximum", "valid"),
    [(0, 0, 0, True), (1, 1, 1, True), (0, 1, 0, False), (1, 1, 0, False), (2, 1, 3, False), (0, 3, 2, False)],
)
def test_course_section_bounds(valid_dfs, minimum, expected, maximum, valid):
    valid_dfs["courses"].loc[0, ["sections_min", "sections_expected", "sections_max"]] = [
        minimum, expected, maximum,
    ]
    report = validate_frames(valid_dfs, warnings=False)
    assert (report.check("table:courses").status == "passed") == valid


def test_offerings_reject_expected_above_zero_maximum(valid_dfs):
    from pandera.errors import SchemaError

    from schedule_validator.frames.course_offerings_frame import CourseOfferingsSchema

    report = validate_frames(valid_dfs, warnings=False)
    offerings = report.frames["course_offerings"].copy()
    offerings.loc[0, ["sections_min", "sections_expected", "sections_max"]] = [0, 1, 0]
    with pytest.raises(SchemaError):
        CourseOfferingsSchema.validate(offerings)


@pytest.mark.parametrize("value", [None, "FALSE", "TRUE", 1])
def test_repeatability_requires_boolean(valid_dfs, value):
    valid_dfs["courses"]["is_repeatable"] = [value, False]
    report = validate_frames(valid_dfs, warnings=False)
    assert not report.ok
    assert report.check("table:courses").status == "failed"


def test_missing_repeatability_column_is_reported(valid_dfs):
    valid_dfs["courses"] = valid_dfs["courses"].drop(columns="is_repeatable")
    report = validate_frames(valid_dfs, warnings=False)
    assert not report.ok
    assert "is_repeatable" in report.to_text()
    assert "check_repeatability_consistent" not in report.to_text()


def test_repeatability_flows_to_offerings_and_must_match_across_semesters(valid_dfs):
    valid_dfs["courses"].loc[0, "is_repeatable"] = True
    second = valid_dfs["courses"].iloc[[0]].copy()
    second["semester"] = "Spring"
    valid_dfs["courses"] = pd.concat([valid_dfs["courses"], second], ignore_index=True)
    report = validate_frames(valid_dfs, warnings=False)
    assert report.ok, report.to_text()
    assert report.frames["course_offerings"]["is_repeatable"].tolist() == [True, False, True]
    valid_dfs["courses"].loc[2, "is_repeatable"] = False
    report = validate_frames(valid_dfs, warnings=False)
    assert not report.ok
    assert report.check("table:courses").status == "failed"


@pytest.mark.parametrize(("empty_requests", "short_count"), [(False, 2), (True, 4)])
def test_core_request_summary_counts_student_semesters(valid_dfs, caplog, empty_requests, short_count):
    valid_dfs["student_semester"] = pd.DataFrame(
        [
            {"student_id": student, "semester": semester, "core_count": 1, "elective_count": 0}
            for student in ("S1001", "S1002")
            for semester in ("Fall", "Spring")
        ]
    )
    if empty_requests:
        valid_dfs["student_wishes"] = valid_dfs["student_wishes"].iloc[0:0]
    report = validate_frames(valid_dfs, warnings=False)
    assert report.ok, report.to_text()

    warnings = StudentRequestRules(RuleContext(report.frames)).warn_student_requests()

    assert len(warnings) == short_count
    assert set(warnings["semester"]) == ({"Fall", "Spring"} if empty_requests else {"Spring"})
    assert f"Student-semesters short of required core requests: {short_count} / 4" in caplog.messages


def test_core_request_summary_uses_required_wishes_not_subjects(caplog):
    courses = ["Math", "English", "Science", "History", "Study Hall", "Art"]
    wishes = pd.DataFrame(
        [
            {"student_id": student, "semester": "Fall", "course": course, "wish_priority": priority}
            for student, priorities in (("s1", [0, 0, 0, 0, 0, 1]), ("s2", [0, 0, 0, 0, 1, 1]))
            for course, priority in zip(courses, priorities, strict=True)
        ]
    )
    data = SimpleNamespace(
        student_wishes=wishes,
        students=pd.DataFrame({"student_id": ["s1", "s2", "s3"], "grade_level": ["9", "9", "9"]}),
        student_semester=pd.DataFrame(
            [
                {"student_id": "s1", "semester": "Fall", "core_count": 5, "elective_count": 1},
                {"student_id": "s1", "semester": "Fall", "core_count": 6, "elective_count": 1},
                {"student_id": "s2", "semester": "Fall", "core_count": 4, "elective_count": 3},
                {"student_id": "s3", "semester": "Fall", "core_count": 0, "elective_count": 0},
                {"student_id": "s1", "semester": "Spring", "core_count": 1, "elective_count": 0},
            ]
        ),
        dims=SimpleNamespace(
            student_ids=["s1", "s2", "s3"],
            semester_names=["Fall", "Spring"],
            course_names=courses,
            course_grade_levels=["9"] * len(courses),
            sectioning_is_core=[True, True, True, True, False, True],
        ),
    )

    warnings = StudentRequestRules(data).warn_student_requests()

    short = warnings.set_index(["student_id", "semester"])
    assert short["core_requests"].to_dict() == {("s1", "Fall"): 5, ("s2", "Fall"): 4, ("s1", "Spring"): 0}
    assert short.loc[("s1", "Fall"), "core_count"] == 6
    assert short.loc[("s2", "Fall"), "elective_requests"] == 2
    assert short.loc[("s2", "Fall"), "elective_count"] == 3
    assert "Student-semesters short of required core requests: 2 / 4" in caplog.messages
    assert "Student-semesters short of required elective requests: 1 / 4" in caplog.messages
    assert not any("Non-core requests with priority 0" in message for message in caplog.messages)


def test_student_requirement_warnings_reference_each_workbook_row(valid_dfs, workbook_builder, first_data_row):
    valid_dfs["student_semester"].loc[0, "core_count"] = 6

    report = validate_workbook(workbook_builder(valid_dfs), warnings=True)
    issues = [i for i in report.warnings if i.check_id == "warning:student_requests"]

    assert {issue.excel_row for issue in issues if issue.table == "student_semester"} == {
        first_data_row("student_semester") + i for i in range(4)
    }
    assert any("core requests 1/6" in issue.message and "elective requests 1/2" in issue.message for issue in issues)


def test_teacher_room_preferences_require_compatible_course_room_type(valid_dfs, workbook_builder, first_data_row):
    valid_dfs["rooms"].loc[1, "room_type"] = "Lecture"
    extra = valid_dfs["teacher_room_preferences"].iloc[[0]].copy()
    extra["room"] = "102"
    extra["preference_description"] = "Dislike"
    valid_dfs["teacher_room_preferences"] = pd.concat(
        [valid_dfs["teacher_room_preferences"], extra], ignore_index=True
    )

    report = validate_workbook(
        workbook_builder(valid_dfs, blank_rows_after={"teacher_room_preferences": 1}),
        warnings=False,
    )

    issues = report.issues_for("compatibility:teacher_room_preferences")
    assert len(issues) == 2
    assert {issue.excel_row for issue in issues} == {
        first_data_row("teacher_room_preferences") + 2, first_data_row("teacher_room_preferences") + 3
    }
    assert all(issue.sheet == "Teacher_Room_Preferences" and issue.column == "room" for issue in issues)
    assert all("Lecture" in issue.message and "Standard" in issue.message for issue in issues)
    assert "ENG101" in issues[0].message and "MATH101" in issues[1].message
    assert isinstance(report_to_exception(report), ReferentialIntegrityError)
    assert "incompatible room types" in str(report_to_exception(report))


def test_teacher_room_type_can_match_any_semester_offering(valid_dfs):
    valid_dfs["rooms"].loc[1, "room_type"] = "Lecture"
    spring = valid_dfs["courses"].iloc[[1]].copy()
    spring["semester"] = "Spring"
    spring["room_type"] = "Lecture"
    valid_dfs["courses"] = pd.concat([valid_dfs["courses"], spring], ignore_index=True)

    report = validate_frames(valid_dfs, warnings=False)

    assert report.ok, report.to_text()
    assert report.check("compatibility:teacher_room_preferences").status == "passed"


def test_teacher_room_type_check_skips_unknown_references(valid_dfs):
    valid_dfs["teacher_room_preferences"].loc[0, "room"] = "Missing"
    valid_dfs["teacher_room_preferences"].loc[1, "course"] = "Unknown"
    report = validate_frames(valid_dfs, warnings=False)
    assert not report.ok
    assert report.issues_for("fk:teacher_room_preferences.room->rooms")
    assert report.issues_for("fk:teacher_room_preferences.course->courses")
    assert not report.issues_for("compatibility:teacher_room_preferences")


def test_teacher_room_type_check_waits_for_invalid_dependencies(valid_dfs):
    valid_dfs["rooms"].loc[0, "room_type"] = None
    report = validate_frames(valid_dfs, warnings=False)
    check = report.check("compatibility:teacher_room_preferences")
    assert check.status == "skipped"
    assert "Rooms tab" in check.skipped_reason


def test_empty_student_semester_reports_missing_rows(valid_dfs):
    valid_dfs["student_semester"] = valid_dfs["student_semester"].iloc[0:0]
    report = validate_frames(valid_dfs, warnings=True)
    issues = report.issues_for("coverage:student_semester")
    assert len(issues) == 4
    assert all(i.severity == "error" and i.table == "student_semester" for i in issues)


@pytest.mark.parametrize("warnings,omit", [(True, ()), (False, ()), (True, ("rooms",))])
def test_workbook_progress_matches_checklist(valid_dfs, workbook_builder, warnings, omit):
    updates = []
    report = validate_workbook(
        workbook_builder(valid_dfs, omit=omit),
        warnings=warnings,
        progress=lambda completed, total: updates.append((completed, total)),
    )
    total = len(report.checklist)
    assert updates == [(completed, total) for completed in range(total + 1)]


def test_unreadable_workbook_has_no_check_progress():
    updates = []
    report = validate_workbook(b"not a workbook", progress=lambda *args: updates.append(args))
    assert not report.ok
    assert not updates


def test_schedule_long_is_not_required(valid_dfs, workbook_builder):
    assert "Schedule_Long" not in [name for name, _ in SPEC.ranges]
    assert validate_workbook(workbook_builder(valid_dfs)).ok


def test_list_and_get_schema():
    assert "v1" in [s["key"] for s in list_schemas()]
    with pytest.raises(KeyError):
        get_schema("v999")


def test_invalid_bytes_is_reported_not_raised():
    report = validate_workbook(b"this is not an xlsx file")

    assert not report.ok
    assert [c.check_id for c in report.checklist] == ["load:workbook"]
    assert report.errors[0].check == "open_workbook"


def test_missing_named_range(valid_dfs, workbook_builder):
    report = validate_workbook(workbook_builder(valid_dfs, omit=("rooms",)))

    check = report.check("table:rooms")
    assert check.status == "failed"
    assert report.issues_for("table:rooms")[0].check == "missing_range"
    # Links into rooms are skipped, not reported as cascaded failures.
    fk = next(r.check_id for r in SPEC.fk_rules if r.child == "teachers" and r.column == "home_room")
    assert report.check(fk).status == "skipped"
    assert report.check("table:teachers").status == "passed"
    assert isinstance(report_to_exception(report), TableValidationError)


def test_missing_table_in_frames(valid_dfs):
    del valid_dfs["periods"]
    report = validate_frames(valid_dfs, warnings=False)

    assert report.issues_for("table:periods")[0].check == "missing_table"
    exc = report_to_exception(report)
    assert isinstance(exc, MissingTableError)
    assert "periods" in str(exc)


def test_student_semester_named_range_is_required(valid_dfs, workbook_builder):
    report = validate_workbook(workbook_builder(valid_dfs, omit=("student_semester",)), warnings=False)
    assert report.check("table:student_semester").status == "failed"
    assert any("Student_Semester" in issue.message for issue in report.issues_for("table:student_semester"))


@pytest.mark.parametrize("column", ["student_id", "semester", "core_count", "elective_count"])
def test_student_semester_columns_are_required(valid_dfs, column):
    valid_dfs["student_semester"] = valid_dfs["student_semester"].drop(columns=[column])
    report = validate_frames(valid_dfs, warnings=False)
    assert report.check("table:student_semester").status == "failed"
    assert any(issue.column == column for issue in report.issues_for("table:student_semester"))


@pytest.mark.parametrize("value", [2.5, "invalid", None, -1])
@pytest.mark.parametrize("column", ["core_count", "elective_count"])
def test_student_semester_counts_must_be_nonnegative_integers(valid_dfs, column, value):
    valid_dfs["student_semester"][column] = valid_dfs["student_semester"][column].astype(object)
    valid_dfs["student_semester"].loc[0, column] = value
    report = validate_frames(valid_dfs, warnings=False)
    assert report.check("table:student_semester").status == "failed"


def test_student_semester_rejects_duplicate_student_semester_even_if_counts_differ(valid_dfs):
    frame = valid_dfs["student_semester"]
    valid_dfs["student_semester"] = pd.concat([frame, frame.iloc[[0]]], ignore_index=True)
    assert validate_frames(valid_dfs, warnings=False).check("table:student_semester").status == "failed"

    valid_dfs["student_semester"].loc[len(frame), "elective_count"] = 1
    assert validate_frames(valid_dfs, warnings=False).check("table:student_semester").status == "failed"


def test_student_semester_requires_every_student_and_semester(valid_dfs):
    valid_dfs["student_semester"] = valid_dfs["student_semester"].iloc[:-1]
    report = validate_frames(valid_dfs, warnings=False)
    issues = report.issues_for("coverage:student_semester")
    assert len(issues) == 1
    assert "S1002" in issues[0].message and "Spring" in issues[0].message


def test_elective_count_must_not_exceed_available_ranks(valid_dfs):
    valid_dfs["student_semester"].loc[0, "elective_count"] = 4
    report = validate_frames(valid_dfs, warnings=False)
    [issue] = report.issues_for("consistency:elective_count")
    assert issue.column == "elective_count"
    assert "exceeds the 3 available elective ranks" in issue.message


def test_elective_rank_check_accepts_duplicate_dataframe_indexes():
    from schedule_validator.frames.student_wishes_frame import StudentWishesSchema

    frame = pd.DataFrame(
        [
            {"student_id": "S1", "semester": "Fall", "course": "A", "wish_description": "Core", "wish_priority": 0},
            {"student_id": "S1", "semester": "Fall", "course": "B", "wish_description": "Core", "wish_priority": 0},
            {"student_id": "S1", "semester": "Fall", "course": "C", "wish_description": "First", "wish_priority": 1},
        ],
        index=[0, 0, 1],
    )
    StudentWishesSchema.validate(frame)


def test_elective_ranks_unique_but_core_rank_can_repeat(valid_dfs):
    wishes = valid_dfs["student_wishes"]
    duplicate_elective = wishes.iloc[[1]].copy()
    duplicate_elective["course"] = "MATH101"
    valid_dfs["student_wishes"] = pd.concat([wishes.drop(index=0), duplicate_elective], ignore_index=True)
    report = validate_frames(valid_dfs, warnings=False)
    assert report.check("table:student_wishes").status == "failed"
    wishes = wishes.copy()
    wishes.loc[1, "wish_description"] = "Required"
    valid_dfs["student_wishes"] = wishes
    assert validate_frames(valid_dfs, warnings=False).check("table:student_wishes").status == "passed"


@pytest.mark.parametrize(
    ("column", "value", "check_id"),
    [
        ("student_id", "unknown", "fk:student_semester.student_id->students"),
        ("semester", "unknown", "fk:student_semester.semester->semesters"),
    ],
)
def test_student_semester_references_existing_students_and_semesters(valid_dfs, column, value, check_id):
    valid_dfs["student_semester"].loc[0, column] = value
    report = validate_frames(valid_dfs, warnings=False)
    assert report.check(check_id).status == "failed"


def test_validate_frames_rejects_non_mapping():
    with pytest.raises(TypeError):
        validate_frames([1, 2, 3])


def test_extra_column_is_an_error(valid_dfs, workbook_builder):
    valid_dfs["rooms"]["unexpected"] = "x"
    report = validate_workbook(workbook_builder(valid_dfs))

    assert report.check("table:rooms").status == "failed"
    assert any(i.column == "unexpected" or "unexpected" in i.message for i in report.issues_for("table:rooms"))


def test_null_and_non_int_values_have_excel_rows(valid_dfs, workbook_builder, first_data_row):
    valid_dfs["courses"]["sections_max"] = valid_dfs["courses"]["sections_max"].astype(object)
    valid_dfs["courses"].loc[1, "sections_max"] = "lots"
    valid_dfs["rooms"].loc[0, "room_type"] = None
    report = validate_workbook(workbook_builder(valid_dfs))

    course_issues = report.issues_for("table:courses")
    assert any(i.column == "sections_max" and i.excel_row == first_data_row("courses") + 1 for i in course_issues)
    room_issues = report.issues_for("table:rooms")
    assert any(i.column == "room_type" and i.excel_row == first_data_row("rooms") for i in room_issues)
    assert all(i.sheet for i in course_issues + room_issues)


def test_duplicate_key(valid_dfs, workbook_builder, first_data_row):
    valid_dfs["rooms"].loc[1, "room"] = "101"
    report = validate_workbook(workbook_builder(valid_dfs))

    issues = report.issues_for("table:rooms")
    assert issues, report.to_text()
    assert {i.excel_row for i in issues if i.excel_row} >= {first_data_row("rooms") + 1}


def test_bad_lookup_value(valid_dfs, workbook_builder, first_data_row):
    valid_dfs["teacher_course_preferences"].loc[1, "preference_description"] = "Meh"
    report = validate_workbook(workbook_builder(valid_dfs))

    issues = report.issues_for("table:teacher_course_preferences")
    assert [i.check for i in issues] == ["lookup"]
    assert issues[0].value == "Meh"
    assert issues[0].excel_row == first_data_row("teacher_course_preferences") + 1
    exc = report_to_exception(report)
    assert isinstance(exc, TableValidationError)
    assert "unknown preference_description" in str(exc)


def test_fk_miss_reports_child_row(valid_dfs, workbook_builder, first_data_row):
    valid_dfs["teachers"].loc[1, "home_room"] = "999"
    report = validate_workbook(workbook_builder(valid_dfs))

    check_id = next(r.check_id for r in SPEC.fk_rules if r.child == "teachers" and r.column == "home_room")
    assert report.check(check_id).status == "failed"
    [issue] = report.issues_for(check_id)
    assert issue.value == "999" and issue.excel_row == first_data_row("teachers") + 1
    exc = report_to_exception(report)
    assert isinstance(exc, ReferentialIntegrityError)
    assert "teachers.home_room" in str(exc)
    # Tables themselves are valid, so frames are still available.
    assert "teachers" in report.frames


def test_block_reason_fk(valid_dfs, workbook_builder):
    valid_dfs["teacher_period_block_preferences"].loc[0, "block_reason"] = "Lunch duty"
    report = validate_workbook(workbook_builder(valid_dfs))

    check = report.check("fk:teacher_period_block_preferences.block_reason->block_reasons")
    assert check.status == "failed"
    assert report.issues_for(check.check_id)[0].value == "Lunch duty"


def test_fk_skipped_when_parent_table_fails(valid_dfs, workbook_builder):
    valid_dfs["rooms"]["unexpected"] = "x"
    report = validate_workbook(workbook_builder(valid_dfs))

    check_id = next(r.check_id for r in SPEC.fk_rules if r.child == "teachers" and r.column == "home_room")
    assert report.check(check_id).status == "skipped"


def test_blank_rows_keep_row_map_correct(valid_dfs, workbook_builder, first_data_row):
    valid_dfs["teachers"].loc[1, "home_room"] = "999"
    report = validate_workbook(workbook_builder(valid_dfs, blank_rows_after={"teachers": 1}))

    check_id = next(r.check_id for r in SPEC.fk_rules if r.child == "teachers" and r.column == "home_room")
    [issue] = report.issues_for(check_id)
    assert issue.excel_row == first_data_row("teachers") + 2


def test_checklist_follows_dependency_order(valid_dfs, workbook_builder):
    report = validate_workbook(workbook_builder(valid_dfs))
    table_ids = [c.check_id.removeprefix("table:") for c in report.checklist if c.group == "Tabs"]

    expected = dependency_order(SPEC.dependencies())
    assert [k for k in table_ids if k in expected] == expected
    positions = {k: i for i, k in enumerate(table_ids)}
    for child, parents in SPEC.dependencies().items():
        for parent in parents:
            assert positions[parent] < positions[child], (parent, child)
    groups = [c.group for c in report.checklist]
    assert groups.index("Links between tabs") > max(i for i, g in enumerate(groups) if g == "Tabs")


def test_dependency_order_detects_cycles():
    with pytest.raises(ValueError):
        dependency_order({"a": {"b"}, "b": {"a"}})


def test_report_serialisation(valid_dfs, workbook_builder):
    valid_dfs["teachers"].loc[1, "home_room"] = "999"
    report = validate_workbook(workbook_builder(valid_dfs))

    payload = json.loads(json.dumps(report.to_dict()))
    assert payload["ok"] is False and payload["summary"]["errors"] == len(report.errors)
    assert "frames" not in payload
    csv_text = report.to_csv()
    assert csv_text.splitlines()[0].startswith("severity,check_id,check_title")
    assert "999" in csv_text
    assert "FAILED" in report.to_text()


def test_warnings_flag_controls_solver_checks(valid_dfs, workbook_builder):
    data = workbook_builder(valid_dfs)
    with_warnings = validate_workbook(data)
    without = validate_workbook(data, warnings=False)

    assert any(c.group == "Warnings" for c in with_warnings.checklist)
    assert not any(c.group in {"Warnings", "Solver readiness"} for c in without.checklist)


def test_warnings_skipped_when_errors(valid_dfs, workbook_builder):
    valid_dfs["teachers"].loc[1, "home_room"] = "999"
    report = validate_workbook(workbook_builder(valid_dfs))

    later = [c for c in report.checklist if c.group in {"Warnings", "Solver readiness"}]
    assert later and all(c.status == "skipped" for c in later)


def test_validate_frames_matches_workbook(valid_dfs, workbook_builder):
    from_frames = validate_frames({k: v.copy() for k, v in valid_dfs.items()})
    from_book = validate_workbook(workbook_builder(valid_dfs))

    assert from_frames.ok and from_book.ok
    pd.testing.assert_frame_equal(
        from_frames.frames["teachers"].reset_index(drop=True),
        from_book.frames["teachers"].reset_index(drop=True),
        check_dtype=False,
    )
