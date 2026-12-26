import unittest
from dataclasses import replace

from timetabling import Section, Solution, TimetableInput, evaluate


def school():
    return TimetableInput(
        schema="v1",
        validator_version="0.1.0",
        warnings=(),
        tables={
            "course_offerings": (
                {
                    "offering_id": 1,
                    "course": "Math",
                    "subject": "Core",
                    "same_grade_only": False,
                    "grade_level": None,
                    "is_repeatable": False,
                    "room_type": "Class",
                    "semester": "Fall",
                    "sections_min": 1,
                    "sections_max": 2,
                    "link_across_semesters": None,
                },
                {
                    "offering_id": 2,
                    "course": "Math",
                    "subject": "Core",
                    "same_grade_only": False,
                    "grade_level": None,
                    "is_repeatable": False,
                    "room_type": "Class",
                    "semester": "Spring",
                    "sections_min": 0,
                    "sections_max": 2,
                    "link_across_semesters": None,
                },
            ),
            "rooms": ({"room": "R1", "room_type": "Class"}, {"room": "R2", "room_type": "Class"}),
            "subjects": ({"subject": "Core", "is_core": True},),
            "room_types": ({"room_type": "Class", "seats_max": 2},),
            "teachers": ({"teacher": "T1", "sections_max": 3}, {"teacher": "T2", "sections_max": 3}),
            "students": ({"student_id": "S1"}, {"student_id": "S2"}, {"student_id": "S3"}),
            "periods": ({"period": "P1"}, {"period": "P2"}),
            "semesters": ({"semester": "Fall"}, {"semester": "Spring"}),
            "room_unavailability": ({"semester": "Fall", "room": "R1", "day": "Mon", "period": "P2"},),
            "teacher_period_block_preferences": (
                {"semester": "Fall", "teacher": "T1", "period": "P2", "preference_description": "Required"},
                {"semester": "Fall", "teacher": "T2", "period": "P2", "preference_description": "Dislike"},
            ),
            "teacher_course_preferences": (
                {"teacher": "T1", "course": "Math"},
                {"teacher": "T2", "course": "Math"},
                {"teacher": "T1", "course": "Algebra II"},
                {"teacher": "T2", "course": "Algebra II"},
            ),
            "teacher_room_preferences": tuple(
                {"teacher": teacher, "course": course, "room": room}
                for teacher in ("T1", "T2")
                for course in ("Math", "Algebra II")
                for room in ("R1", "R2")
            ),
            "student_wishes": tuple(
                {"student_id": student, "semester": semester, "course": "Math", "wish_priority": 0}
                for student in ("S1", "S2", "S3")
                for semester in ("Fall", "Spring")
            ),
            "wishes": (
                {"wish_priority": 0, "wish_description": "Core", "weight": 12},
                {"wish_priority": 99, "wish_description": "Any", "weight": 1},
            ),
        },
    )


def linked_school(target="Math", reciprocal=True):
    base = school()
    offerings = (
        {**base.tables["course_offerings"][0], "link_across_semesters": target},
        {
            **base.tables["course_offerings"][1],
            "course": target,
            "link_across_semesters": "Math" if reciprocal else None,
        },
    )
    return replace(base, tables={**base.tables, "course_offerings": offerings})


class EvaluationTests(unittest.TestCase):
    def test_nonrepeatable_linked_sequence_counts_as_one_enrollment(self):
        data = linked_school()
        sections = (
            Section("F1", 1, "Fall", "T1", "R1", "P1", ("S1",)),
            Section("S1", 2, "Spring", "T1", "R1", "P1", ("S1",)),
            Section("F2", 1, "Fall", "T2", "R2", "P2"),
            Section("S2", 2, "Spring", "T2", "R2", "P2"),
        )
        self.assertNotIn("nonrepeatable_course", {i.code for i in evaluate(data, Solution(sections)).violations})
        repeated = sections[:2] + tuple(replace(section, student_ids=("S1",)) for section in sections[2:])
        issue = next(i for i in evaluate(data, Solution(repeated)).violations if i.code == "nonrepeatable_course")
        self.assertEqual(set(issue.section_ids), {"F1", "S1", "F2", "S2"})

    def test_passing_checks_do_not_claim_full_feasibility(self):
        solution = Solution((Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)),))
        result = evaluate(school(), solution)
        self.assertTrue(result.confirmed_checks_passed)
        self.assertNotIn("Linked sections across semesters", result.unchecked_rules)
        self.assertIn("Student core/elective requirements", result.unchecked_rules)
        self.assertEqual(result.earned_points, 12)

    def test_detects_double_booking_and_capacity(self):
        solution = Solution(
            (
                Section("A", 1, "Fall", "T1", "R1", "P1", ("S1", "S2", "S3")),
                Section("B", 1, "Fall", "T1", "R1", "P1", ("S1",)),
            )
        )
        result = evaluate(school(), solution)
        self.assertEqual(
            {issue.code for issue in result.violations},
            {"capacity", "teacher_conflict", "room_conflict", "student_conflict", "nonrepeatable_course"},
        )
        self.assertEqual(
            next(issue.section_ids for issue in result.violations if issue.code == "student_conflict"),
            ("A", "B"),
        )

    def test_distinct_semesters_do_not_conflict(self):
        solution = Solution(
            (
                Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)),
                Section("B", 2, "Spring", "T1", "R1", "P1", ("S1",)),
            )
        )
        data = school()
        offerings = tuple({**row, "is_repeatable": True} for row in data.tables["course_offerings"])
        self.assertEqual(evaluate(replace(data, tables={**data.tables, "course_offerings": offerings}), solution).violations, ())

    def test_required_block_and_any_day_room_unavailability(self):
        solution = Solution((Section("A", 1, "Fall", "T1", "R1", "P2"),))
        self.assertEqual(
            {i.code for i in evaluate(school(), solution).violations},
            {
                "room_unavailable",
                "teacher_blocked",
            },
        )
        soft_block = Solution((Section("A", 1, "Fall", "T2", "R2", "P2"),))
        self.assertEqual(evaluate(school(), soft_block).violations, ())

    def test_section_count_checks_absent_and_excess_sections(self):
        self.assertIn("section_count", {i.code for i in evaluate(school(), Solution()).violations})
        solution = Solution(tuple(Section(str(i), 1, "Fall", "T1", "R1", "P1") for i in range(3)))
        self.assertIn("section_count", {i.code for i in evaluate(school(), solution).violations})

    def test_invalid_assignments_and_duplicates_are_reported(self):
        solution = Solution(
            (
                Section("A", 1, "Fall", None, None, None, ("S1", "S1", "missing")),
                Section("A", 99, "Spring", "nobody", "nowhere", "bad"),
            )
        )
        codes = {i.code for i in evaluate(school(), solution).violations}
        self.assertTrue(
            {
                "unplaced_section",
                "duplicate_section",
                "duplicate_student",
                "unknown_student",
                "unknown_offering",
                "unknown_teacher",
                "unknown_room",
                "unknown_period",
            }
            <= codes
        )

    def test_missing_tables_are_explicit(self):
        with self.assertRaisesRegex(ValueError, "Missing validated tables"):
            evaluate(TimetableInput("v1", "0.1", {}, ()), Solution())

    def test_linked_sections_match_by_teacher_and_period_not_order_or_room(self):
        solution = Solution(
            (
                Section("F1", 1, "Fall", "T1", "R1", "P1"),
                Section("F2", 1, "Fall", "T2", "R2", "P2"),
                Section("S2", 2, "Spring", "T2", "R1", "P2"),
                Section("S1", 2, "Spring", "T1", "R2", "P1"),
            )
        )
        self.assertEqual(evaluate(linked_school(), solution).violations, ())

    def test_linked_mismatch_and_unmatched_section_are_reported_once(self):
        for teacher, period in (("T2", "P1"), ("T1", "P2")):
            with self.subTest(teacher=teacher, period=period):
                solution = Solution(
                    (
                        Section("F1", 1, "Fall", "T1", "R1", "P1"),
                        Section("S1", 2, "Spring", teacher, "R2", period),
                    )
                )
                issues = [i for i in evaluate(linked_school(), solution).violations if i.code == "linked_sections"]
                self.assertEqual(len(issues), 1)
                self.assertEqual(set(issues[0].section_ids), {"F1", "S1"})
        unmatched = Solution((Section("F1", 1, "Fall", "T1", "R1", "P1"),))
        self.assertIn("linked_sections", {i.code for i in evaluate(linked_school(), unmatched).violations})

    def test_linked_incomplete_assignments_do_not_match(self):
        solution = Solution((Section("F1", 1, "Fall"), Section("S1", 2, "Spring")))
        self.assertIn("linked_sections", {i.code for i in evaluate(linked_school(), solution).violations})

    def test_linked_section_counts_must_match_even_with_duplicate_assignments(self):
        solution = Solution(
            (
                Section("F1", 1, "Fall", "T1", "R1", "P1"),
                Section("F2", 1, "Fall", "T1", "R2", "P1"),
                Section("S1", 2, "Spring", "T1", "R1", "P1"),
            )
        )
        self.assertIn("linked_sections", {i.code for i in evaluate(linked_school(), solution).violations})

    def test_blank_link_does_not_link_same_name(self):
        solution = Solution(
            (
                Section("F1", 1, "Fall", "T1", "R1", "P1"),
                Section("S1", 2, "Spring", "T2", "R2", "P2"),
            )
        )
        self.assertNotIn("linked_sections", {i.code for i in evaluate(school(), solution).violations})

    def test_one_way_link_can_target_another_course_name(self):
        solution = Solution(
            (
                Section("F1", 1, "Fall", "T1", "R1", "P1"),
                Section("S1", 2, "Spring", "T2", "R2", "P1"),
            )
        )
        self.assertIn(
            "linked_sections",
            {i.code for i in evaluate(linked_school("Algebra II", reciprocal=False), solution).violations},
        )


if __name__ == "__main__":
    unittest.main()
