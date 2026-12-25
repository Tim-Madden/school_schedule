import unittest
from collections import Counter
from dataclasses import replace

from test_construct import small_school
from timetabling import Section, Solution, TeacherBlock, TimetableState, construct, evaluate


class PlanningTests(unittest.TestCase):
    def test_optional_admin_is_assigned_only_when_free(self):
        school = small_school()
        baseline = construct(school).solution
        section = next(section for section in baseline.sections if section.teacher == "T1")
        self.assertIsNotNone(section.period)
        preferences = school.tables["teacher_period_block_preferences"] + tuple(
            {
                "teacher": "T1",
                "semester": "Fall",
                "period": period,
                "block_reason": "Admin",
                "preference_description": description,
                "teacher_period_block_score": score,
            }
            for period, description, score in (
                (section.period, "Ideal", 2),
                ("P7", "Positive", 1),
                ("P6", "Dislike", -1),
            )
        )
        school = replace(school, tables={**school.tables, "teacher_period_block_preferences": preferences})
        result = construct(school)
        blocks = result.solution.teacher_blocks
        self.assertIsNotNone(blocks)
        self.assertIn(TeacherBlock("T1", "Fall", "P6", "Admin"), blocks)
        self.assertNotIn(TeacherBlock("T1", "Fall", section.period, "Admin"), blocks)
        self.assertNotIn(TeacherBlock("T1", "Fall", "P7", "Admin"), blocks)
        self.assertEqual(result.evaluation.violations, ())

    def test_constructor_reserves_planning_and_required_admin(self):
        school = small_school()
        preferences = school.tables["teacher_period_block_preferences"] + (
            {
                "teacher": "T1",
                "semester": "Fall",
                "period": "P1",
                "block_reason": "Admin",
                "preference_description": "Required",
                "teacher_period_block_score": 0,
            },
            {
                "teacher": "T2",
                "semester": "Fall",
                "period": "P6",
                "block_reason": "Planning",
                "preference_description": "Required",
                "teacher_period_block_score": 0,
            },
        )
        school = replace(school, tables={**school.tables, "teacher_period_block_preferences": preferences})
        result = construct(school)
        blocks = result.solution.teacher_blocks
        self.assertIsNotNone(blocks)
        self.assertIn(TeacherBlock("T1", "Fall", "P1", "Admin"), blocks)
        self.assertIn(TeacherBlock("T2", "Fall", "P6", "Planning"), blocks)
        self.assertEqual(len([block for block in blocks if block.block_reason == "Planning"]), 4)
        self.assertEqual(result.evaluation.violations, ())

    def test_evaluator_and_incremental_moves_detect_planning_conflict(self):
        school = small_school()
        initial = construct(school).solution
        section = initial.sections[0]
        block = next(
            b for b in initial.teacher_blocks if b.teacher == section.teacher and b.semester == section.semester
        )
        state = TimetableState(school, initial)
        token = state.move_section(section.section_id, period=block.period)
        self.assertIn("teacher_block_conflict", {issue.code for issue in state.evaluation.violations})
        self.assertEqual(Counter(state.evaluation.violations), Counter(evaluate(school, state.solution).violations))
        state.undo(token)
        self.assertEqual(state.solution, initial)

    def test_missing_and_overlapping_blocks_are_reported(self):
        school = small_school()
        section = Section("A", 1, "Fall", "T1", "R1", "P1")
        blocks = (TeacherBlock("T1", "Fall", "P1", "Planning"), TeacherBlock("T1", "Fall", "P1", "Admin"))
        result = evaluate(school, Solution((section,), teacher_blocks=blocks))
        codes = {issue.code for issue in result.violations}
        self.assertTrue({"planning_count", "teacher_block_overlap", "teacher_block_conflict"} <= codes)


if __name__ == "__main__":
    unittest.main()
