import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from ortools.sat.python import cp_model
from test_construct import small_school
from timetabling import Section, Solution, SolveConfig, TeacherBlock, TimetableState, construct, evaluate, solve
from timetabling.solve import _elective_bottlenecks, _master, _students


def school_with_requirements():
    school = small_school()
    requirements = tuple(
        {"student_id": student, "semester": semester, "core_count": core, "elective_count": elective}
        for student, semester, core, elective in (
            ("S1", "Fall", 1, 1), ("S1", "Spring", 0, 0),
            ("S2", "Fall", 1, 0), ("S2", "Spring", 0, 0),
        )
    )
    return replace(school, tables={**school.tables, "student_semester": requirements})


def planning(period="P7"):
    return tuple(
        TeacherBlock(teacher, semester, period, "Planning")
        for teacher in ("T1", "T2") for semester in ("Fall", "Spring")
    )


class SolveTests(unittest.TestCase):
    def test_feedback_spreads_elective_and_preserves_linked_core(self):
        school = school_with_requirements()
        fall = {**school.tables["course_offerings"][0], "link_across_semesters": "A"}
        spring = {**fall, "offering_id": 3, "semester": "Spring"}
        tables = {
            **school.tables,
            "students": ({"student_id": "S1"},),
            "student_semester": (
                {"student_id": "S1", "semester": "Fall", "core_count": 1, "elective_count": 1},
                {"student_id": "S1", "semester": "Spring", "core_count": 1, "elective_count": 0},
            ),
            "student_wishes": tuple(r for r in school.tables["student_wishes"] if r["student_id"] == "S1") + (
                {"student_id": "S1", "semester": "Spring", "course": "A", "wish_priority": 0},
            ),
            "course_offerings": (fall, school.tables["course_offerings"][1], spring),
        }
        school = replace(school, tables=tables)
        master = Solution(
            (
                Section("fall", 1, "Fall", "T1", "R1", "P1"),
                Section("elective", 2, "Fall", "T2", "R2", "P1"),
                Section("spring", 3, "Spring", "T1", "R1", "P1"),
            ),
            teacher_blocks=planning(),
        )
        config = SolveConfig(master_seconds=5, student_seconds=5, feedback_seconds=5, workers=1)
        incumbent, _, _ = _students(school, master, config)
        self.assertEqual(_elective_bottlenecks(school, incumbent), {("Fall", "A", "B"): 1})
        duplicate = replace(incumbent.sections[1], section_id="duplicate")
        repeated_sections = replace(incumbent, sections=incumbent.sections + (duplicate,))
        self.assertEqual(_elective_bottlenecks(school, repeated_sections), {("Fall", "A", "B"): 1})
        calls = 0

        def master_phase(school, initial, config, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return master, "FEASIBLE"
            return _master(school, initial, config, **kwargs)

        with (
            patch("timetabling.solve.construct", return_value=SimpleNamespace(solution=incumbent)),
            patch("timetabling.solve._master", side_effect=master_phase),
        ):
            result = solve(school, config)
        self.assertEqual((result.feedback_attempts, result.feedback_improvements), (1, 1))
        self.assertEqual(result.feedback_status, "requirements_met")
        self.assertEqual((result.missing_core_requests, result.elective_shortfall), (0, 0))
        self.assertEqual(evaluate(school, result.solution).violations, ())
        fall_section, elective, spring_section = result.solution.sections
        self.assertEqual(fall_section.student_ids, ("S1",))
        self.assertEqual(spring_section.student_ids, ("S1",))
        self.assertEqual(elective.student_ids, ("S1",))
        self.assertNotEqual(fall_section.period, elective.period)

    def test_feedback_discards_trial_losing_a_fulfilled_core(self):
        school = school_with_requirements()
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"},),
            "student_semester": tuple(r for r in school.tables["student_semester"] if r["student_id"] == "S1"),
            "student_wishes": tuple(r for r in school.tables["student_wishes"] if r["student_id"] == "S1"),
        })
        master = Solution(
            (Section("A", 1, "Fall", "T1", "R1", "P1"), Section("B", 2, "Fall", "T2", "R2", "P1")),
            teacher_blocks=planning(),
        )
        config = SolveConfig(master_seconds=5, student_seconds=5, feedback_seconds=5)
        incumbent, _, _ = _students(school, master, config)
        student_calls = []

        def student_phase(school, candidate, config, **kwargs):
            student_calls.append(kwargs)
            if kwargs:
                return candidate, "UNKNOWN", False
            return _students(school, candidate, config)

        with (
            patch("timetabling.solve.construct", return_value=SimpleNamespace(solution=incumbent)),
            patch("timetabling.solve._master", return_value=(master, "FEASIBLE")),
            patch("timetabling.solve._students", side_effect=student_phase),
        ):
            result = solve(school, config)
        self.assertEqual(result.solution, incumbent)
        self.assertEqual((result.feedback_attempts, result.feedback_improvements), (1, 0))
        self.assertEqual(result.feedback_status, "student_no_solution")
        self.assertEqual(student_calls[-1]["preserve_core"], frozenset({("S1", "Fall", "A")}))

    def test_preserved_core_constraints_reject_infeasible_and_timeout_trials(self):
        school = school_with_requirements()
        master = Solution(
            (Section("A", 1, "Fall", "T1", "R1", "P1"), Section("B", 2, "Fall", "T2", "R2", "P2")),
            teacher_blocks=planning(),
        )
        protected = frozenset({("S1", "Fall", "A"), ("S2", "Fall", "A")})
        result, status, _ = _students(school, master, SolveConfig(), preserve_core=protected)
        self.assertEqual(status, "INFEASIBLE")
        self.assertEqual(result, master)

        class NoSolution:
            def Solve(self, _model):
                return cp_model.UNKNOWN

            def StatusName(self, _status):
                return "UNKNOWN"

        with patch("timetabling.solve._solver", return_value=NoSolution()):
            result, status, _ = _students(school, master, SolveConfig(), preserve_core=protected)
        self.assertEqual(status, "UNKNOWN")
        self.assertEqual(result, master)

    def test_feedback_configuration_validation(self):
        for kwargs in ({"feedback_rounds": -1}, {"feedback_rounds": True}, {"feedback_seconds": 0},
                       {"feedback_seconds": float("inf")}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                SolveConfig(**kwargs)

    def test_master_places_linked_sections_and_moves_planning(self):
        school = school_with_requirements()
        fall = {**school.tables["course_offerings"][0], "link_across_semesters": "A"}
        spring = {**fall, "offering_id": 3, "semester": "Spring"}
        tables = {
            **school.tables,
            "course_offerings": (fall, school.tables["course_offerings"][1], spring),
            "periods": ({"period": "P1", "sort_order": 1}, {"period": "P2", "sort_order": 2}),
            "teacher_period_block_preferences": (),
            "room_unavailability": (
                {"room": "R1", "semester": "Fall", "period": "P2"},
                {"room": "R1", "semester": "Spring", "period": "P2"},
            ),
        }
        school = replace(school, tables=tables)
        initial = Solution(
            (Section("A1", 1, "Fall"), Section("B1", 2, "Fall"), Section("A2", 3, "Spring")),
            teacher_blocks=planning("P1"),
        )
        result, status = _master(school, initial, SolveConfig(master_seconds=5, student_seconds=5))
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        first, _, second = result.sections
        self.assertEqual((first.teacher, first.period), ("T1", "P1"))
        self.assertEqual((second.teacher, second.period), ("T1", "P1"))
        self.assertIn(TeacherBlock("T1", "Fall", "P2", "Planning"), result.teacher_blocks)
        self.assertEqual(evaluate(school, result).violations, ())

    def test_student_phase_prioritizes_core_even_with_higher_elective_weight(self):
        school = school_with_requirements()
        tables = {
            **school.tables,
            "students": ({"student_id": "S1"},),
            "student_semester": tuple(r for r in school.tables["student_semester"] if r["student_id"] == "S1"),
            "student_wishes": tuple(r for r in school.tables["student_wishes"] if r["student_id"] == "S1"),
            "wishes": (
                {**school.tables["wishes"][0], "weight": 0},
                {**school.tables["wishes"][1], "weight": 100},
            ),
        }
        school = replace(school, tables=tables)
        master = Solution(
            (Section("A", 1, "Fall", "T1", "R1", "P1"), Section("B", 2, "Fall", "T2", "R2", "P1")),
            teacher_blocks=planning(),
        )
        result, status, used_greedy = _students(school, master, SolveConfig(master_seconds=5, student_seconds=5))
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertFalse(used_greedy)
        self.assertEqual(result.sections[0].student_ids, ("S1",))
        self.assertEqual(result.sections[1].student_ids, ())
        self.assertEqual([(r.student_id, r.course) for r in result.unmet_requests], [("S1", "B")])

    def test_master_prioritizes_shared_core_request_patterns(self):
        school = school_with_requirements()
        third = {**school.tables["course_offerings"][0], "offering_id": 3, "course": "C"}
        tables = {
            **school.tables,
            "course_offerings": (*school.tables["course_offerings"], third),
            "semesters": ({"semester": "Fall"},),
            "periods": tuple({"period": f"P{i}", "sort_order": i} for i in range(1, 4)),
            "teachers": tuple({"teacher": f"T{i}", "sections_max": 1} for i in range(1, 4)),
            "rooms": tuple({"room": f"R{i}", "room_type": "Class"} for i in range(1, 4)),
            "teacher_course_preferences": tuple(
                {"teacher": f"T{i}", "course": course, "teacher_course_score": 1}
                for i, course in enumerate(("A", "B", "C"), 1)
            ),
            "teacher_room_preferences": tuple(
                {"teacher": f"T{i}", "course": course, "room": f"R{i}", "room_score": 1}
                for i, course in enumerate(("A", "B", "C"), 1)
            ),
            "teacher_period_block_preferences": tuple(
                {
                    "teacher": f"T{i}", "semester": "Fall", "period": "P3", "block_reason": "Planning",
                    "preference_description": "Required", "teacher_period_block_score": 0,
                }
                for i in range(1, 4)
            ),
            "student_wishes": tuple(
                {"student_id": student, "semester": "Fall", "course": course, "wish_priority": 0}
                for student, courses in (("S1", "AB"), ("S2", "AB"), ("S3", "AB"), ("S4", "AC"), ("S5", "BC"))
                for course in courses
            ),
        }
        school = replace(school, tables=tables)
        initial = Solution(
            tuple(Section(course, i, "Fall", f"T{i}", f"R{i}", "P1") for i, course in enumerate(("A", "B", "C"), 1)),
            teacher_blocks=tuple(TeacherBlock(f"T{i}", "Fall", "P3", "Planning") for i in range(1, 4)),
        )
        result, status = _master(school, initial, SolveConfig(master_seconds=5, student_seconds=5, workers=1))
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertNotEqual(result.sections[0].period, result.sections[1].period)
        self.assertEqual(evaluate(school, result).violations, ())

    def test_impossible_core_requirements_return_partial_solution_and_deficits(self):
        school = school_with_requirements()
        result = solve(school, SolveConfig(master_seconds=5, student_seconds=5))
        self.assertEqual(result.evaluation.violations, ())
        self.assertEqual(result.missing_core_requests, 1)
        self.assertEqual(result.core_shortfall, 1)
        self.assertFalse(result.checked_requirements_met)
        self.assertTrue(result.solution.unfilled_periods)
        self.assertEqual(result.evaluation, evaluate(school, result.solution))

    def test_linked_student_assignments_require_both_requests(self):
        school = school_with_requirements()
        fall = {**school.tables["course_offerings"][0], "link_across_semesters": "A"}
        spring = {**fall, "offering_id": 3, "semester": "Spring"}
        tables = {
            **school.tables,
            "course_offerings": (fall, school.tables["course_offerings"][1], spring),
            "student_wishes": school.tables["student_wishes"] + (
                {"student_id": "S1", "semester": "Spring", "course": "A", "wish_priority": 0},
            ),
        }
        school = replace(school, tables=tables)
        master = Solution(
            (
                Section("fall", 1, "Fall", "T1", "R1", "P1"),
                Section("spring", 3, "Spring", "T1", "R1", "P1"),
                Section("elective", 2, "Fall", "T2", "R2", "P2"),
            ),
            teacher_blocks=planning(),
        )
        result, status, _ = _students(school, master, SolveConfig(master_seconds=5, student_seconds=5))
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(result.sections[0].student_ids, ("S1",))
        self.assertEqual(result.sections[1].student_ids, ("S1",))
        self.assertIn(("S2", "A"), [(request.student_id, request.course) for request in result.unmet_requests])
        self.assertEqual(evaluate(school, result).violations, ())

        state = TimetableState(school, result)
        token = state.remove_student("S1", "spring")
        self.assertIn("linked_student_enrollment", {issue.code for issue in state.evaluation.violations})
        self.assertCountEqual(state.evaluation.violations, evaluate(school, state.solution).violations)
        state.undo(token)
        self.assertEqual(state.solution, result)

        baseline = construct(school).solution
        self.assertNotIn("linked_student_enrollment", {issue.code for issue in evaluate(school, baseline).violations})

    def test_unmatched_linked_sections_cannot_enroll_students(self):
        school = school_with_requirements()
        fall = {**school.tables["course_offerings"][0], "link_across_semesters": "A"}
        spring = {**fall, "offering_id": 3, "semester": "Spring"}
        school = replace(school, tables={**school.tables, "course_offerings": (fall, spring)})
        master = Solution(
            (Section("fall", 1, "Fall", "T1", "R1", "P1"), Section("spring", 3, "Spring")),
            teacher_blocks=planning(),
        )
        result, _, _ = _students(school, master, SolveConfig(master_seconds=5, student_seconds=5))
        self.assertEqual(result.sections[0].student_ids, ())
        self.assertTrue(result.unmet_requests)

    def test_student_timeout_retains_greedy_partial_solution(self):
        school = school_with_requirements()
        master = Solution(
            (Section("A", 1, "Fall", "T1", "R1", "P1"), Section("B", 2, "Fall", "T2", "R2", "P2")),
            teacher_blocks=planning(),
        )

        class NoSolution:
            def Solve(self, _model):
                return cp_model.UNKNOWN

            def StatusName(self, _status):
                return "UNKNOWN"

        with patch("timetabling.solve._solver", return_value=NoSolution()):
            result, status, used_greedy = _students(school, master, SolveConfig())
        self.assertEqual(status, "UNKNOWN")
        self.assertTrue(used_greedy)
        self.assertEqual(len(result.sections[0].student_ids), 1)
        self.assertTrue(result.unmet_requests)
        self.assertTrue(result.unfilled_periods)

    def test_retains_better_initial_student_assignment(self):
        school = school_with_requirements()
        tables = {
            **school.tables,
            "students": ({"student_id": "S1"},),
            "student_semester": tuple(r for r in school.tables["student_semester"] if r["student_id"] == "S1"),
            "student_wishes": tuple(r for r in school.tables["student_wishes"] if r["student_id"] == "S1"),
        }
        school = replace(school, tables=tables)
        bad_master = Solution(
            (Section("A", 1, "Fall", "T1", "R1", "P1"), Section("B", 2, "Fall", "T2", "R2", "P1")),
            teacher_blocks=planning(),
        )
        with patch("timetabling.solve._master", return_value=(bad_master, "FEASIBLE")):
            result = solve(school, SolveConfig(master_seconds=5, student_seconds=5))
        self.assertTrue(result.used_baseline)
        self.assertTrue(result.checked_requirements_met)
        self.assertEqual((result.missing_core_requests, result.elective_shortfall), (0, 0))


if __name__ == "__main__":
    unittest.main()
