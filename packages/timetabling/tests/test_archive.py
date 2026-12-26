import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_satisfaction import reporting_school
from timetabling import SolveConfig, SolveResult, construct, evaluate, report_satisfaction
from timetabling.archive import archive_run


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.school = reporting_school()
        solution = construct(self.school).solution
        evaluation = evaluate(self.school, solution)
        self.result = SolveResult(solution, evaluation, "OPTIMAL", "FEASIBLE", False, False, 0, 0, 0)
        self.summary = report_satisfaction(self.school, solution)
        self.config = SolveConfig()

    def save(self, root, *, school=None, workbook=b"workbook"):
        return archive_run(
            root, school or self.school, self.result, self.summary, self.config,
            workbook=workbook, workbook_name="school.xlsx", school_name="Test High School", school_year="2027-2028",
        )

    def test_round_trip_and_group_reuse(self):
        self.summary = report_satisfaction(self.school, self.result.solution, spread_coverage_percent=50)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self.save(root)
            second = self.save(root, workbook=b"same model, different workbook bytes")
            self.assertEqual(first.parent, second.parent)
            self.assertEqual(sorted((first.name, second.name)), [first.name, second.name])

            model_path = first.parent / "input-model.json"
            model = json.loads(model_path.read_text(encoding="utf-8"))
            metadata = json.loads((first.parent / "input-metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["model_sha256"], hashlib.sha256(model_path.read_bytes()).hexdigest())
            self.assertEqual(model["tables"]["students"], list(self.school.tables["students"]))
            self.assertEqual((first.parent / "input.xlsx").read_bytes(), b"workbook")

            master = json.loads((first / "master.json").read_text(encoding="utf-8"))
            sectioning = json.loads((first / "sectioning.json").read_text(encoding="utf-8"))
            self.assertTrue(all("student_ids" not in section for section in master["sections"]))
            assignments = {item["section_id"]: item["student_ids"] for item in sectioning["assignments"]}
            for section in self.result.solution.sections:
                self.assertEqual(assignments[section.section_id], list(section.student_ids))
            self.assertEqual(sectioning["unmet_requests"][0]["student_id"], "S2")
            summary = json.loads((first / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["elective"]["percent"], self.summary.elective.percent)
            self.assertEqual(summary["elective_spread_lower"], self.summary.elective_spread_lower)
            self.assertEqual(summary["elective_spread_upper"], self.summary.elective_spread_upper)
            self.assertEqual(summary["elective_spread_coverage_percent"], 50)
            self.assertEqual(summary["median_student_elective_percent"], self.summary.median_student_elective_percent)
            self.assertEqual(summary["annual_choices"][0]["students"], self.summary.annual_choices[0].students)
            self.assertIn("Student Annual Elective Satisfaction (", (first / "summary.txt").read_text(encoding="utf-8"))
            run = json.loads((second / "run-metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(run["source_workbook_sha256"], hashlib.sha256(b"same model, different workbook bytes").hexdigest())
            self.assertEqual(run["model_sha256"], metadata["model_sha256"])
            self.assertEqual(len(run["timetabling_source_sha256"]), 64)
            self.assertEqual(json.loads((first / "settings.json").read_text(encoding="utf-8"))["workers"], 8)

    def test_changed_input_creates_new_group_and_corruption_is_reported(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self.save(root)
            changed = replace(self.school, tables={**self.school.tables, "students": ({"student_id": "different"},)})
            second = self.save(root, school=changed)
            self.assertNotEqual(first.parent, second.parent)
            (first.parent / "input-model.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not match its hash"):
                self.save(root)

    def test_failed_write_does_not_publish_partial_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self.save(root)
            with patch("timetabling.archive._write_json", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    self.save(root)
            self.assertEqual([path.name for path in first.parent.iterdir() if path.is_dir()], [first.name])


if __name__ == "__main__":
    unittest.main()
