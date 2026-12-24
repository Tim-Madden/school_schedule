"""Lookup-skip behaviour and the command line entry point."""

from __future__ import annotations

import json

from schedule_validator import validate_workbook
from schedule_validator.__main__ import main


def test_tables_wait_on_broken_lookup(valid_dfs, workbook_builder):
    valid_dfs["preference_scores"].loc[1, "preference_description"] = "Dislike"  # duplicate key
    report = validate_workbook(workbook_builder(valid_dfs))

    assert report.check("table:preference_scores").status == "failed"
    waiting = report.check("table:teacher_room_preferences")
    assert waiting.status == "skipped"
    assert "Waiting on" in waiting.skipped_reason
    assert report.issues_for("table:teacher_room_preferences") == []


def test_score_column_must_not_be_supplied(valid_dfs, workbook_builder):
    valid_dfs["teacher_course_preferences"]["teacher_course_score"] = 2
    report = validate_workbook(workbook_builder(valid_dfs))

    checks = [i.check for i in report.issues_for("table:teacher_course_preferences")]
    assert "lookup_score_supplied" in checks


def test_capacity_shortfall_is_a_warning_not_an_error(valid_dfs, workbook_builder):
    valid_dfs["teachers"]["sections_max"] = 1
    for column in ("sections_min", "sections_expected", "sections_max"):
        valid_dfs["courses"][column] = 3
    report = validate_workbook(workbook_builder(valid_dfs))

    assert report.ok
    assert report.check("capacity:teacher_capacity").status == "warning"
    assert all(i.severity == "warning" for i in report.issues_for("capacity:teacher_capacity"))
    assert report.summary()["warnings"] >= 1


def test_cli_writes_reports(tmp_path, valid_dfs, workbook_builder, capsys):
    valid_dfs["teachers"].loc[1, "home_room"] = "999"
    book = tmp_path / "book.xlsx"
    book.write_bytes(workbook_builder(valid_dfs))

    code = main([str(book), "--csv", str(tmp_path / "out.csv"), "--json", str(tmp_path / "out.json")])

    assert code == 1
    assert "FAILED" in capsys.readouterr().out
    assert json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["ok"] is False
    assert "999" in (tmp_path / "out.csv").read_text(encoding="utf-8")


def test_cli_passes_valid_workbook(tmp_path, valid_dfs, workbook_builder):
    book = tmp_path / "book.xlsx"
    book.write_bytes(workbook_builder(valid_dfs))

    assert main([str(book), "--no-warnings"]) == 0
