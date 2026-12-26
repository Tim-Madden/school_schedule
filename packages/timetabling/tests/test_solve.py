import unittest
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import patch

from ortools.sat.python import cp_model
from test_construct import small_school
from timetabling import (
    Section,
    Solution,
    SolveConfig,
    TeacherBlock,
    TimetableState,
    construct,
    evaluate,
    report_satisfaction,
    solve,
)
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
    def test_solve_reports_wall_clock_breakdown_and_disabled_phases(self):
        config = SolveConfig(master_seconds=5, student_seconds=5, feedback_rounds=0, joint_seconds=0)
        with patch("timetabling.solve.perf_counter", side_effect=(100, 102, 105, 108, 109, 113, 120)):
            result = solve(school_with_requirements(), config)
        self.assertEqual(asdict(result)["timings"], {
            "construction_seconds": 2,
            "master_seconds": 3,
            "student_seconds": 4,
            "feedback_seconds": None,
            "joint_seconds": None,
            "total_seconds": 20,
        })
        assert result.timings is not None
        self.assertEqual(result, replace(result, timings=replace(result.timings, total_seconds=21)))

    def test_joint_optimizes_students_and_teacher_preferences(self):
        school = school_with_requirements()
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"},),
            "student_semester": tuple(r for r in school.tables["student_semester"] if r["student_id"] == "S1"),
            "student_wishes": tuple(r for r in school.tables["student_wishes"] if r["student_id"] == "S1"),
            "wishes": tuple({**r, "wish_description": str(r["wish_priority"])} for r in school.tables["wishes"]),
            "teacher_course_preferences": tuple(
                {"teacher": teacher, "course": course, "teacher_course_score": score, "preference_description": "Ideal"}
                for teacher, course, score in (("T1", "A", 3), ("T2", "A", 1), ("T1", "B", 1), ("T2", "B", 3))
            ),
            "teacher_room_preferences": tuple(
                {"teacher": teacher, "course": course, "room": room, "room_score": 2,
                 "preference_description": "Ideal"}
                for teacher in ("T1", "T2") for course in ("A", "B") for room in ("R1", "R2")
            ),
            "course_preference_scores": ({"score": 3, "preference_description": "Ideal"},),
            "preference_scores": ({"score": 2, "preference_description": "Ideal"},),
        })
        initial = Solution(
            (Section("A", 1, "Fall", "T1", "R1", "P1"), Section("B", 2, "Fall", "T2", "R2", "P1")),
            teacher_blocks=planning(),
        )
        phases = []
        result, status = _master(school, initial, SolveConfig(master_seconds=10, workers=1), joint_phases=phases)
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(evaluate(school, result).violations, ())
        self.assertEqual([section.student_ids for section in result.sections], [("S1",), ("S1",)])
        self.assertEqual([section.teacher for section in result.sections], ["T1", "T2"])
        self.assertNotEqual(result.sections[0].period, result.sections[1].period)
        self.assertEqual([phase.name for phase in phases], [
            "placement", "core_requests", "core_shortfall", "elective_shortfall",
            "balanced_satisfaction_basis_points",
        ])
        self.assertTrue(all(phase.status == "OPTIMAL" for phase in phases))
        report = report_satisfaction(school, result)
        expected = 10000 * report.overall.earned // report.overall.ideal + 10000 * report.elective.earned // report.elective.ideal
        self.assertEqual(phases[-1].objective, expected)
        self.assertEqual(phases[-1].bound, expected)
        local_phases = []
        local_result, _ = _master(
            school, initial, SolveConfig(master_seconds=10, workers=1),
            joint_phases=local_phases, joint_courses=frozenset({("Fall", "B")}),
        )
        self.assertEqual(
            (local_result.sections[0].teacher, local_result.sections[0].room, local_result.sections[0].period),
            ("T1", "R1", "P1"),
        )
        self.assertEqual(local_result.sections[1].student_ids, ("S1",))

        config = SolveConfig(
            master_seconds=5, student_seconds=5, feedback_rounds=0, joint_seconds=10, joint_courses=0, workers=1,
        )
        incumbent, _, _ = _students(school, initial, config)

        def master_phase(school, candidate, config, **kwargs):
            if kwargs.get("joint_phases") is not None:
                return _master(school, candidate, config, **kwargs)
            return initial, "FEASIBLE"

        with (
            patch("timetabling.solve.construct", return_value=SimpleNamespace(solution=incumbent)),
            patch("timetabling.solve._master", side_effect=master_phase),
        ):
            solved = solve(school, config)
        self.assertTrue(solved.used_joint)
        self.assertEqual(solved.joint_scope, "full")
        self.assertEqual((solved.missing_core_requests, solved.elective_shortfall), (0, 0))
        self.assertTrue(solved.phase_reports)
        assert solved.timings is not None
        self.assertIsNone(solved.timings.feedback_seconds)
        self.assertIsNotNone(solved.timings.joint_seconds)
        self.assertGreaterEqual(solved.timings.total_seconds, solved.timings.master_seconds)

        fall = {**school.tables["course_offerings"][0], "link_across_semesters": "A"}
        spring = {**fall, "offering_id": 3, "semester": "Spring"}
        linked_school = replace(school, tables={
            **school.tables,
            "course_offerings": (fall, school.tables["course_offerings"][1], spring),
            "student_wishes": (*school.tables["student_wishes"],
                               {"student_id": "S1", "semester": "Spring", "course": "A", "wish_priority": 0}),
            "student_semester": (
                school.tables["student_semester"][0],
                {"student_id": "S1", "semester": "Spring", "core_count": 1, "elective_count": 0},
            ),
        })
        linked_initial = replace(
            initial,
            sections=(*initial.sections, Section("spring", 3, "Spring", "T1", "R1", "P1")),
        )
        linked_phases = []
        linked_result, status = _master(
            linked_school, linked_initial, SolveConfig(master_seconds=10, workers=1), joint_phases=linked_phases
        )
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(evaluate(linked_school, linked_result).violations, ())
        fall_section, _, spring_section = linked_result.sections
        self.assertEqual((fall_section.teacher, fall_section.period), (spring_section.teacher, spring_section.period))
        self.assertEqual((fall_section.student_ids, spring_section.student_ids), (("S1",), ("S1",)))

        two_sections = {**fall, "sections_min": 2, "sections_expected": 2, "sections_max": 2}
        two_spring = {**two_sections, "offering_id": 3, "semester": "Spring"}
        multi_school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"}, {"student_id": "S2"}),
            "course_offerings": (two_sections, two_spring),
            "student_wishes": tuple(
                {"student_id": student, "semester": semester, "course": "A", "wish_priority": 0}
                for student in ("S1", "S2") for semester in ("Fall", "Spring")
            ),
            "student_semester": tuple(
                {"student_id": student, "semester": semester, "core_count": 1, "elective_count": 0}
                for student in ("S1", "S2") for semester in ("Fall", "Spring")
            ),
        })
        multi_initial = Solution(tuple(
            Section(f"{semester}-{teacher}", offering, semester, teacher, room, "P1")
            for semester, offering in (("Fall", 1), ("Spring", 3))
            for teacher, room in (("T1", "R1"), ("T2", "R2"))
        ), teacher_blocks=planning())
        multi_result, _ = _master(
            multi_school, multi_initial, SolveConfig(master_seconds=10, workers=1), joint_phases=[]
        )
        self.assertEqual(evaluate(multi_school, multi_result).violations, ())
        for fall_section in multi_result.sections[:2]:
            matching = next(section for section in multi_result.sections[2:]
                            if (section.teacher, section.period) == (fall_section.teacher, fall_section.period))
            self.assertEqual(fall_section.student_ids, matching.student_ids)
            self.assertEqual(len(fall_section.student_ids), 1)

        protected_school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"}, {"student_id": "S2"}),
            "student_semester": school_with_requirements().tables["student_semester"],
            "student_wishes": (*school.tables["student_wishes"],
                               {"student_id": "S2", "semester": "Fall", "course": "A", "wish_priority": 0}),
        })
        protected_initial, _, _ = _students(
            protected_school, initial, SolveConfig(), preserve_core=frozenset({("S1", "Fall", "A")})
        )
        self.assertEqual(protected_initial.sections[0].student_ids, ("S1",))
        protected_result, _ = _master(
            protected_school, protected_initial, SolveConfig(master_seconds=10, workers=1),
            joint_phases=[], joint_courses=frozenset(),
        )
        self.assertEqual(protected_result.sections[0].student_ids, ("S1",))
        self.assertEqual(protected_result.sections[1].student_ids, ())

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
        config = SolveConfig(master_seconds=5, student_seconds=5, feedback_seconds=5, workers=1, joint_seconds=0)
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
        assert result.timings is not None
        self.assertIsNotNone(result.timings.feedback_seconds)
        self.assertIsNone(result.timings.joint_seconds)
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
        config = SolveConfig(master_seconds=5, student_seconds=5, feedback_seconds=5, joint_seconds=0)
        incumbent, _, _ = _students(school, master, config)
        student_calls = []

        def student_phase(school, candidate, config, **kwargs):
            student_calls.append(kwargs)
            if "preserve_core" in kwargs:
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
                       {"feedback_seconds": float("inf")}, {"joint_seconds": -1}, {"joint_seconds": float("nan")},
                       {"joint_courses": -1}, {"joint_courses": True}):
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
        result = solve(school, SolveConfig(master_seconds=5, student_seconds=5, joint_seconds=0))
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
            result = solve(school, SolveConfig(master_seconds=5, student_seconds=5, joint_seconds=0))
        self.assertTrue(result.used_baseline)
        self.assertTrue(result.checked_requirements_met)
        self.assertEqual((result.missing_core_requests, result.elective_shortfall), (0, 0))


if __name__ == "__main__":
    unittest.main()
