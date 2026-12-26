import random
import unittest
from collections import Counter
from dataclasses import replace

from test_construct import small_school
from test_evaluation import linked_school, school
from timetabling import Section, Solution, StudentRequest, TimetableState, UnfilledPeriod, construct, evaluate


class MoveTests(unittest.TestCase):
    def assert_matches_full(self, state, data):
        incremental = state.evaluation
        full = evaluate(data, state.solution)
        self.assertEqual(Counter(incremental.violations), Counter(full.violations))
        self.assertEqual(incremental.earned_points, full.earned_points)
        self.assertEqual(incremental.unchecked_rules, full.unchecked_rules)
        self.assertEqual(Counter(incremental.record_issues), Counter(full.record_issues))
        self.assertEqual(incremental.requirements, full.requirements)

    def test_placeholder_assignment_updates_incremental_evaluation_and_undo(self):
        data = small_school()
        data = replace(data, tables={
            **data.tables,
            "student_semester": tuple(
                {"student_id": student, "semester": semester, "core_count": 0,
                 "elective_count": int(student == "S2" and semester == "Fall")}
                for student in ("S1", "S2") for semester in ("Fall", "Spring")
            ),
        })
        initial = Solution((Section("B", 2, "Fall", "T2", "R2", "P2"),))
        state = TimetableState(data, initial)
        token = state.assign_student("S2", "B")
        self.assertEqual(state.evaluation.earned_points, 1)
        self.assertEqual(state.evaluation.requirements.elective_shortfall, 0)
        self.assert_matches_full(state, data)
        state.undo(token)
        self.assertEqual(state.solution, initial)
        self.assert_matches_full(state, data)

    def test_repeatable_assignment_scores_each_section_and_undoes(self):
        data = school()
        offerings = tuple({**row, "is_repeatable": True} for row in data.tables["course_offerings"])
        data = replace(data, tables={**data.tables, "course_offerings": offerings})
        initial = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)),
            Section("B", 1, "Fall", "T2", "R2", "P2"),
        ))
        state = TimetableState(data, initial)
        token = state.assign_student("S1", "B")
        self.assertEqual(state.evaluation.earned_points, 24)
        self.assert_matches_full(state, data)
        with self.assertRaisesRegex(ValueError, "already enrolled"):
            state.assign_student("S1", "B")
        state.undo(token)
        self.assertEqual(state.solution, initial)
        self.assert_matches_full(state, data)

    def test_move_updates_conflicts_and_unfilled_and_undo_restores(self):
        data = small_school()
        initial = construct(data).solution
        state = TimetableState(data, initial)
        first, second = initial.sections
        token = state.move_section(second.section_id, period=first.period)
        self.assertIn("student_conflict", {issue.code for issue in state.evaluation.violations})
        self.assertEqual(len(state.solution.unfilled_periods), len(initial.unfilled_periods) + 1)
        self.assert_matches_full(state, data)
        state.undo(token)
        self.assertEqual(state.solution, initial)
        self.assert_matches_full(state, data)

    def test_student_reassignment_and_nested_undo(self):
        data = school()
        initial = Solution(
            (Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)), Section("B", 1, "Fall", "T2", "R2", "P2", ("S2",)))
        )
        state = TimetableState(data, initial)
        one = state.reassign_student("S1", "A", "B")
        self.assertEqual(state.evaluation.earned_points, 24)
        self.assert_matches_full(state, data)
        after_one = state.solution
        two = state.change_teacher("B", "T1")
        self.assertIn("teacher_blocked", {issue.code for issue in state.evaluation.violations})
        self.assert_matches_full(state, data)
        with self.assertRaisesRegex(ValueError, "reverse order"):
            state.undo(one)
        state.undo(two)
        self.assertEqual(state.solution, after_one)
        state.undo(one)
        self.assertEqual(state.solution, initial)
        self.assert_matches_full(state, data)

    def test_linked_offerings_and_duplicate_request_score(self):
        data = linked_school()
        initial = Solution(
            (
                Section("F1", 1, "Fall", "T1", "R1", "P1", ("S1",)),
                Section("F2", 1, "Fall", "T2", "R2", "P2", ("S1",)),
                Section("S1", 2, "Spring", "T1", "R2", "P1"),
            )
        )
        state = TimetableState(data, initial)
        self.assertEqual(state.evaluation.earned_points, 12)
        token = state.swap_sections("F1", "F2")
        self.assert_matches_full(state, data)
        state.undo(token)
        token = state.change_teacher("S1", "T2")
        self.assertIn("linked_sections", {issue.code for issue in state.evaluation.violations})
        self.assert_matches_full(state, data)
        state.accept(token)
        with self.assertRaises(ValueError):
            state.undo(token)
        self.assert_matches_full(state, data)

    def test_invalid_moves_leave_state_unchanged(self):
        data = small_school()
        initial = construct(data).solution
        state = TimetableState(data, initial)
        first, second = initial.sections
        for operation in (
            lambda: state.move_section(first.section_id, period="missing"),
            lambda: state.change_teacher(first.section_id, "missing"),
            lambda: state.swap_sections(first.section_id, first.section_id),
            lambda: state.reassign_student("S1", first.section_id, second.section_id),
        ):
            with self.assertRaises(ValueError):
                operation()
            self.assertEqual(state.solution, initial)
            self.assert_matches_full(state, data)

    def test_interleaved_records_preserve_exact_order_on_undo(self):
        data = school()
        initial = Solution(
            (Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)),),
            (
                StudentRequest("S1", "Fall", "Math"),
                StudentRequest("S2", "Fall", "Math"),
                StudentRequest("S1", "Fall", "Math"),
            ),
            (
                UnfilledPeriod("S1", "Fall", "P2"),
                UnfilledPeriod("S2", "Fall", "P1"),
                UnfilledPeriod("S1", "Fall", "P1"),
            ),
        )
        state = TimetableState(data, initial)
        self.assertEqual(state.solution, initial)
        token = state.move_section("A", period="P2")
        state.undo(token)
        self.assertEqual(state.solution, initial)

    def test_completing_a_section_updates_unmet_request_and_points(self):
        data = school()
        initial = Solution(
            (Section("A", 1, "Fall", "T1", None, "P1", ("S1",)),),
            (StudentRequest("S1", "Fall", "Math"),),
            (UnfilledPeriod("S1", "Fall", "P1"), UnfilledPeriod("S1", "Fall", "P2")),
        )
        state = TimetableState(data, initial)
        self.assertEqual(state.evaluation.earned_points, 0)
        token = state.move_section("A", room="R1")
        self.assertEqual(state.solution.unmet_requests, ())
        self.assertEqual(state.solution.unfilled_periods, (UnfilledPeriod("S1", "Fall", "P2"),))
        self.assertEqual(state.evaluation.earned_points, 12)
        self.assert_matches_full(state, data)
        state.undo(token)
        self.assertEqual(state.solution, initial)
        self.assert_matches_full(state, data)

    def test_randomized_moves_match_full_recomputation(self):
        data = linked_school()
        initial = Solution(
            (
                Section("F1", 1, "Fall", "T1", "R1", "P1", ("S1",)),
                Section("F2", 1, "Fall", "T2", "R2", "P2", ("S2",)),
                Section("S1", 2, "Spring", "T1", "R1", "P1", ("S1",)),
            )
        )
        state = TimetableState(data, initial)
        rng = random.Random(938)
        for _ in range(400):
            before = state.solution
            section = rng.choice(before.sections)
            operation = rng.randrange(4)
            try:
                if operation == 0:
                    token = state.move_section(
                        section.section_id, period=rng.choice(("P1", "P2")), room=rng.choice(("R1", "R2"))
                    )
                elif operation == 1:
                    token = state.change_teacher(section.section_id, rng.choice(("T1", "T2")))
                elif operation == 2:
                    token = state.swap_sections("F1", "F2")
                else:
                    source, target = rng.sample(("F1", "F2"), 2)
                    token = state.reassign_student(rng.choice(("S1", "S2")), source, target)
            except ValueError:
                self.assertEqual(state.solution, before)
                continue
            self.assert_matches_full(state, data)
            if rng.randrange(2):
                state.accept(token)
            else:
                state.undo(token)
                self.assertEqual(state.solution, before)
                self.assert_matches_full(state, data)


if __name__ == "__main__":
    unittest.main()
