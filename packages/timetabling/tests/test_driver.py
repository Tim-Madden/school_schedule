import io
import runpy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, sentinel

import config
from driver import test_input_model as validate_input_model
from test_satisfaction import reporting_school
from timetabling import SolveResult, construct, evaluate


class DriverInputTests(unittest.TestCase):
    def test_reads_the_configured_workbook(self):
        with tempfile.TemporaryDirectory() as temporary:
            workbook = Path(temporary) / "school.xlsx"
            workbook.write_bytes(b"configured workbook")
            with (
                patch.object(config, "RAW_WORKBOOK", workbook),
                patch("schedule_validator.validate_workbook", return_value=sentinel.report) as validate,
            ):
                self.assertIs(validate_input_model(), sentinel.report)
            validate.assert_called_once_with(b"configured workbook")

    def test_reuses_already_read_workbook_bytes(self):
        with patch("schedule_validator.validate_workbook", return_value=sentinel.report) as validate:
            self.assertIs(validate_input_model(b"snapshot"), sentinel.report)
        validate.assert_called_once_with(b"snapshot")

    def test_solve_archives_the_configured_spread(self):
        school = reporting_school()
        solution = construct(school).solution
        result = SolveResult(solution, evaluate(school, solution), "OPTIMAL", "FEASIBLE", False, False, 0, 0, 0)
        with tempfile.TemporaryDirectory() as temporary:
            workbook = Path(temporary) / "school.xlsx"
            workbook.write_bytes(b"workbook")
            with (
                patch.object(config, "RAW_WORKBOOK", workbook),
                patch.object(config, "ELECTIVE_SPREAD_COVERAGE_PERCENT", 50),
                patch.object(config, "setup_logging"),
                patch("sys.argv", ["driver.py", "--solve"]),
                patch("sys.stdout", new_callable=io.StringIO),
                patch("schedule_validator.validate_workbook", return_value=SimpleNamespace(ok=True)),
                patch("timetabling.from_report", return_value=school),
                patch("timetabling.solve", return_value=result),
                patch("timetabling.archive.archive_run", return_value=Path(temporary)) as archive,
                self.assertRaises(SystemExit),
            ):
                runpy.run_path(str(Path(__file__).resolve().parents[3] / "driver.py"), run_name="__main__")
            summary = archive.call_args.args[3]
            self.assertEqual(summary.elective_spread_coverage_percent, 50)
            self.assertIn("50% Spread:", summary.to_text())

    def test_invalid_spread_is_rejected_before_solving(self):
        with tempfile.TemporaryDirectory() as temporary:
            workbook = Path(temporary) / "school.xlsx"
            workbook.write_bytes(b"workbook")
            with (
                patch.object(config, "RAW_WORKBOOK", workbook),
                patch.object(config, "ELECTIVE_SPREAD_COVERAGE_PERCENT", 101),
                patch.object(config, "setup_logging"),
                patch("sys.argv", ["driver.py", "--solve"]),
                patch("sys.stderr", new_callable=io.StringIO),
                patch("schedule_validator.validate_workbook", return_value=SimpleNamespace(ok=True)),
                patch("timetabling.solve") as solve,
                self.assertRaises(SystemExit) as exit_error,
            ):
                runpy.run_path(str(Path(__file__).resolve().parents[3] / "driver.py"), run_name="__main__")
            self.assertEqual(exit_error.exception.code, 2)
            solve.assert_not_called()

    def test_staged_placeholder_flag_reaches_solver(self):
        school = reporting_school()
        solution = construct(school).solution
        result = SolveResult(solution, evaluate(school, solution), "OPTIMAL", "FEASIBLE", False, False, 0, 0, 0)
        with tempfile.TemporaryDirectory() as temporary:
            workbook = Path(temporary) / "school.xlsx"
            workbook.write_bytes(b"workbook")
            with (
                patch.object(config, "RAW_WORKBOOK", workbook),
                patch.object(config, "setup_logging"),
                patch("sys.argv", ["driver.py", "--solve", "--staged-placeholders"]),
                patch("sys.stdout", new_callable=io.StringIO),
                patch("schedule_validator.validate_workbook", return_value=SimpleNamespace(ok=True)),
                patch("timetabling.from_report", return_value=school),
                patch("timetabling.solve", return_value=result) as solve,
                patch("timetabling.archive.archive_run", return_value=Path(temporary)),
                self.assertRaises(SystemExit),
            ):
                runpy.run_path(str(Path(__file__).resolve().parents[3] / "driver.py"), run_name="__main__")
            self.assertTrue(solve.call_args.args[1].staged_placeholders)


if __name__ == "__main__":
    unittest.main()
