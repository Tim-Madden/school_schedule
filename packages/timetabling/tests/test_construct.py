import unittest
from dataclasses import replace

from timetabling import Section, Solution, TimetableInput, construct, evaluate


def small_school():
    return TimetableInput(
        schema="v1",
        validator_version="0.1.0",
        warnings=(),
        tables={
            "course_offerings": (
                {
                    "offering_id": 1,
                    "course": "A",
                    "subject": "Core",
                    "same_grade_only": False,
                    "grade_level": None,
                    "is_repeatable": False,
                    "semester": "Fall",
                    "room_type": "Class",
                    "sections_min": 1,
                    "sections_expected": 1,
                    "sections_max": 1,
                    "link_across_semesters": None,
                },
                {
                    "offering_id": 2,
                    "course": "B",
                    "subject": "Elective",
                    "same_grade_only": False,
                    "grade_level": None,
                    "is_repeatable": False,
                    "semester": "Fall",
                    "room_type": "Class",
                    "sections_min": 1,
                    "sections_expected": 1,
                    "sections_max": 1,
                    "link_across_semesters": None,
                },
            ),
            "rooms": ({"room": "R1", "room_type": "Class"}, {"room": "R2", "room_type": "Class"}),
            "subjects": ({"subject": "Core", "is_core": True}, {"subject": "Elective", "is_core": False}),
            "room_types": ({"room_type": "Class", "seats_max": 1},),
            "teachers": ({"teacher": "T1", "sections_max": 1}, {"teacher": "T2", "sections_max": 1}),
            "students": ({"student_id": "S1"}, {"student_id": "S2"}),
            "periods": tuple({"period": f"P{i}", "sort_order": i} for i in range(1, 8)),
            "semesters": ({"semester": "Fall"}, {"semester": "Spring"}),
            "room_unavailability": (),
            "teacher_period_block_preferences": tuple(
                {
                    "teacher": teacher,
                    "semester": semester,
                    "period": "P7",
                    "block_reason": "Planning",
                    "preference_description": "Ideal",
                    "teacher_period_block_score": 2,
                }
                for teacher in ("T1", "T2")
                for semester in ("Fall", "Spring")
            ),
            "teacher_course_preferences": (
                {"teacher": "T1", "course": "A", "teacher_course_score": -1},
                {"teacher": "T2", "course": "B", "teacher_course_score": 0},
            ),
            "teacher_room_preferences": (
                {"teacher": "T1", "course": "A", "room": "R1", "room_score": -1},
                {"teacher": "T2", "course": "B", "room": "R2", "room_score": 0},
            ),
            "student_wishes": (
                {"student_id": "S1", "semester": "Fall", "course": "A", "wish_priority": 0},
                {"student_id": "S1", "semester": "Fall", "course": "B", "wish_priority": 1},
                {"student_id": "S2", "semester": "Fall", "course": "A", "wish_priority": 0},
            ),
            "wishes": (
                {"wish_priority": 0, "wish_description": "Core", "weight": 12, "wish_probability": 1.0},
                {"wish_priority": 1, "wish_description": "First", "weight": 3, "wish_probability": 1.0},
                {"wish_priority": 99, "wish_description": "Any", "weight": 1, "wish_probability": 0.0},
            ),
        },
    )


class ConstructorTests(unittest.TestCase):
    def test_conflict_volume_spreads_courses_and_reports_any_and_unmet(self):
        result = construct(small_school())
        sections = {section.offering_id: section for section in result.solution.sections}
        self.assertNotEqual(sections[1].period, sections[2].period)
        self.assertEqual(sections[1].teacher, "T1")
        self.assertEqual(sections[2].room, "R2")
        self.assertEqual(sections[1].student_ids, ("S1",))
        self.assertEqual(sections[2].student_ids, ("S1",))
        self.assertEqual([(r.student_id, r.course) for r in result.solution.unmet_requests], [("S2", "A")])
        self.assertEqual(result.evaluation.earned_points, 15)
        self.assertEqual(result.evaluation.violations, ())
        self.assertEqual(len(result.solution.unfilled_periods), 26)
        self.assertTrue(all(gap.course == "Any" for gap in result.solution.unfilled_periods))
        self.assertEqual(result, construct(small_school()))

    def test_zero_probability_does_not_inflate_conflict_volume(self):
        school = small_school()
        wishes = (school.tables["wishes"][0], {**school.tables["wishes"][1], "wish_probability": 0.0},
                  school.tables["wishes"][2])
        school = replace(school, tables={**school.tables, "wishes": wishes})
        result = construct(school)
        first, second = result.solution.sections
        self.assertEqual(first.period, second.period)
        self.assertEqual(first.student_ids, ("S1",))
        self.assertEqual(second.student_ids, ())
        self.assertEqual(result.evaluation.earned_points, 12)

    def test_linked_offerings_use_same_teacher_and_period(self):
        school = small_school()
        fall = {**school.tables["course_offerings"][0], "link_across_semesters": "A"}
        spring = {**fall, "offering_id": 3, "semester": "Spring"}
        school = replace(school, tables={**school.tables, "course_offerings": (fall, spring)})
        result = construct(school)
        fall_section, spring_section = result.solution.sections
        self.assertEqual((fall_section.teacher, fall_section.period), (spring_section.teacher, spring_section.period))
        self.assertEqual(result.evaluation.violations, ())

    def test_unequal_linked_counts_leave_extra_section_unplaced(self):
        school = small_school()
        fall = {
            **school.tables["course_offerings"][0],
            "link_across_semesters": "A",
            "sections_expected": 2,
            "sections_max": 2,
        }
        spring = {**fall, "offering_id": 3, "semester": "Spring", "sections_expected": 1}
        school = replace(school, tables={**school.tables, "course_offerings": (fall, spring)})
        result = construct(school)
        self.assertEqual(len(result.solution.sections), 3)
        self.assertEqual(sum(section.period is None for section in result.solution.sections), 1)
        self.assertTrue(
            {"unplaced_section", "linked_sections"} <= {issue.code for issue in result.evaluation.violations}
        )

    def test_impossible_placement_remains_visible(self):
        school = small_school()
        school = replace(school, tables={**school.tables, "teacher_room_preferences": ()})
        result = construct(school)
        self.assertTrue(all(section.period is None for section in result.solution.sections))
        self.assertIn("unplaced_section", {issue.code for issue in result.evaluation.violations})
        self.assertEqual(len(result.solution.unfilled_periods), 28)
        self.assertEqual(result.evaluation.earned_points, 0)

    def test_evaluator_checks_eligibility_and_counts_points_once(self):
        school = small_school()
        solution = Solution(
            (
                Section("A1", 1, "Fall", "T2", "R2", "P1", ("S1",)),
                Section("A2", 1, "Fall", "T2", "R2", "P2", ("S1", "S2")),
                Section("B1", 2, "Fall", "T1", "R1", "P3", ("S2",)),
            )
        )
        result = evaluate(school, solution)
        self.assertTrue(
            {"teacher_ineligible", "room_ineligible", "teacher_workload"}
            <= {issue.code for issue in result.violations}
        )
        self.assertEqual(result.earned_points, 25)

    def test_handles_210_students_and_seven_periods(self):
        school = small_school()
        students = tuple({"student_id": f"S{i:03}"} for i in range(210))
        wishes = tuple(
            {"student_id": student["student_id"], "semester": "Fall", "course": "A", "wish_priority": 0}
            for student in students
        )
        school = replace(school, tables={**school.tables, "students": students, "student_wishes": wishes})
        result = construct(school)
        self.assertEqual(len(result.solution.unfilled_periods), 210 * 2 * 7 - 1)
        self.assertEqual(len(result.solution.unmet_requests), 209)
        self.assertEqual(result.evaluation.earned_points, 12)
        self.assertEqual(result.evaluation.violations, ())


if __name__ == "__main__":
    unittest.main()
