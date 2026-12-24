import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
from schedule_validator import ValidationReport
from schedule_validator.errors import SchedulingInputError
from timetabling import Section, Solution, StudentRequest, from_report, load_workbook


class InputAdapterTests(unittest.TestCase):
    def test_copies_all_rows_and_normalizes_nullable_scalars(self):
        requirements = pd.DataFrame(
            [
                {"student_id": "S1", "semester": "Fall", "core_count": 5},
                {"student_id": "S1", "semester": "Fall", "core_count": 4},
            ]
        )
        report = ValidationReport(
            schema="v1",
            package_version="0.1.0",
            checklist=[],
            issues=[],
            frames={
                "student_semester": requirements,
                "course_offerings": pd.DataFrame(
                    [
                        {
                            "offering_id": np.int64(1),
                            "is_repeatable": np.bool_(False),
                            "grade_level": pd.NA,
                        }
                    ]
                ),
            },
        )

        model = from_report(report)
        requirements.loc[0, "core_count"] = 0

        self.assertEqual([row["core_count"] for row in model.tables["student_semester"]], [5, 4])
        self.assertEqual(
            dict(model.tables["course_offerings"][0]),
            {"offering_id": 1, "is_repeatable": False, "grade_level": None},
        )
        with self.assertRaises(TypeError):
            model.tables["student_semester"][0]["core_count"] = 0
        with self.assertRaises(TypeError):
            model.tables["new"] = ()

    def test_invalid_workbook_is_not_adapted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.xlsx"
            path.write_bytes(b"not an Excel workbook")
            with self.assertRaisesRegex(SchedulingInputError, "could not be opened"):
                load_workbook(path)


class SolutionModelTests(unittest.TestCase):
    def test_represents_partial_section_and_unmet_request(self):
        request = StudentRequest("S1", "Fall", "MATH")
        section = Section("MATH-1", offering_id=1, semester="Fall", student_ids=("S1",))
        solution = Solution(sections=(section,), unmet_requests=(request,))

        self.assertIsNone(solution.sections[0].period)
        self.assertEqual(solution.sections[0].student_ids, ("S1",))
        self.assertEqual(solution.unmet_requests, (request,))


if __name__ == "__main__":
    unittest.main()
