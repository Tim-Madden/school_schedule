import unittest
from dataclasses import replace
from random import Random
from unittest.mock import Mock, patch

from test_construct import small_school
from timetabling import (
    SearchConfig,
    Section,
    Solution,
    StudentRequest,
    TeacherBlock,
    TimetableState,
    UnfilledPeriod,
    construct,
    evaluate,
    search,
)
from timetabling.search import _SearchData


def planning(school):
    return tuple(
        TeacherBlock(teacher["teacher"], semester["semester"], "P7", "Planning")
        for teacher in school.tables["teachers"]
        for semester in school.tables["semesters"]
    )


def fixture():
    school = small_school()
    tables = dict(school.tables)
    tables["students"] = ({"student_id": "S1"},)
    tables["student_wishes"] = tuple(row for row in tables["student_wishes"] if row["student_id"] == "S1")
    tables["teachers"] = ({"teacher": "T1", "sections_max": 2}, {"teacher": "T2", "sections_max": 2})
    tables["teacher_course_preferences"] += ({"teacher": "T2", "course": "A", "teacher_course_score": 5},)
    tables["teacher_room_preferences"] += ({"teacher": "T2", "course": "A", "room": "R1", "room_score": 0},)
    school = replace(school, tables=tables)
    solution = Solution(
        (Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)), Section("B", 2, "Fall", "T2", "R2", "P2")),
        (StudentRequest("S1", "Fall", "B"),),
        teacher_blocks=planning(school),
    )
    return school, solution


class SearchTests(unittest.TestCase):
    def test_search_proposes_unrequested_elective(self):
        school, initial = fixture()
        school = replace(school, tables={
            **school.tables,
            "student_wishes": tuple(row for row in school.tables["student_wishes"] if row["course"] != "B"),
        })
        state = TimetableState(school, initial)
        rng = Mock()
        rng.choice.side_effect = ("B", "S1")
        rng.randrange.side_effect = (3, 0)
        token = _SearchData(school, initial).propose(state, rng)
        self.assertIsNotNone(token)
        self.assertEqual(state.section("B").student_ids, ("S1",))
        self.assertEqual(state.evaluation.earned_points, 13)
        self.assertEqual(state.evaluation, evaluate(school, state.solution))
        state.undo(token)
        self.assertEqual(state.solution, initial)

    def test_search_can_add_a_second_repeatable_section(self):
        school, initial = fixture()
        a, b = school.tables["course_offerings"]
        school = replace(school, tables={
            **school.tables,
            "course_offerings": ({**a, "is_repeatable": True, "sections_max": 2}, b),
        })
        initial = replace(initial, sections=(*initial.sections, Section("A2", 1, "Fall", "T2", "R1", "P3")))
        state = TimetableState(school, initial)
        rng = Mock()
        rng.choice.side_effect = ("B", ("S1", "Fall", "A"), "A2")
        rng.randrange.return_value = 3
        token = _SearchData(school, initial).propose(state, rng)
        self.assertIsNotNone(token)
        self.assertEqual(state.section("A2").student_ids, ("S1",))
        self.assertEqual(state.evaluation.earned_points, 24)

    def test_new_student_moves_are_reversible_and_update_evaluation(self):
        school, initial = fixture()
        state = TimetableState(school, initial)
        token = state.assign_student("S1", "B")
        self.assertEqual(state.evaluation.earned_points, 15)
        self.assertEqual(state.solution.unmet_requests, ())
        self.assertEqual(state.evaluation, evaluate(school, state.solution))
        state.undo(token)
        self.assertEqual(state.solution, initial)
        token = state.change_student_course("S1", "A", "B")
        self.assertEqual(state.evaluation.earned_points, 3)
        self.assertEqual(state.evaluation, evaluate(school, state.solution))
        state.undo(token)
        self.assertEqual(state.solution, initial)
        token = state.remove_student("S1", "A")
        self.assertEqual(state.evaluation.earned_points, 0)
        state.undo(token)
        self.assertEqual(state.solution, initial)
        with self.assertRaises(ValueError):
            state.assign_student("S1", "A")
        self.assertEqual(state.solution, initial)

    def test_partial_section_remains_any_until_fully_placed(self):
        school, _ = fixture()
        initial = Solution(
            (Section("A", 1, "Fall", "T1", None, None, ("S1",)),),
            (StudentRequest("S1", "Fall", "A"),),
        )
        state = TimetableState(school, initial)
        token = state.move_section("A", period="P1")
        self.assertIn(UnfilledPeriod("S1", "Fall", "P1"), state.solution.unfilled_periods)
        self.assertEqual(state.evaluation.earned_points, 0)
        state.undo(token)
        self.assertEqual(state.solution, initial)

    def test_randomized_student_moves_match_full_evaluation_and_records(self):
        school = small_school()
        state = TimetableState(school, construct(school).solution)
        rng = Random(412)
        offering_course = {row["offering_id"]: row["course"] for row in school.tables["course_offerings"]}
        for _ in range(250):
            previous = state.solution
            student = rng.choice(("S1", "S2"))
            operation = rng.randrange(3)
            try:
                if operation == 0:
                    token = state.assign_student(student, rng.choice(("1-1", "2-1")))
                elif operation == 1:
                    token = state.remove_student(student, rng.choice(("1-1", "2-1")))
                else:
                    source, target = rng.sample(("1-1", "2-1"), 2)
                    token = state.change_student_course(student, source, target)
            except ValueError:
                self.assertEqual(state.solution, previous)
                continue
            solution = state.solution
            full = evaluate(school, solution)
            self.assertCountEqual(state.evaluation.violations, full.violations)
            self.assertEqual(state.evaluation.earned_points, full.earned_points)
            enrolled = {
                (student_id, section.semester, offering_course[section.offering_id])
                for section in solution.sections
                for student_id in section.student_ids
            }
            expected_unmet = {
                StudentRequest(row["student_id"], row["semester"], row["course"])
                for row in school.tables["student_wishes"]
                if (row["student_id"], row["semester"], row["course"]) not in enrolled
            }
            self.assertEqual(set(solution.unmet_requests), expected_unmet)
            expected_unfilled = {
                UnfilledPeriod(student_row["student_id"], semester_row["semester"], period_row["period"])
                for student_row in school.tables["students"]
                for semester_row in school.tables["semesters"]
                for period_row in school.tables["periods"]
                if not any(
                    student_row["student_id"] in section.student_ids
                    and section.semester == semester_row["semester"]
                    and section.period == period_row["period"]
                    for section in solution.sections
                )
            }
            self.assertEqual(set(solution.unfilled_periods), expected_unfilled)
            if rng.randrange(2):
                state.accept(token)
            else:
                state.undo(token)
                self.assertEqual(state.solution, previous)

    def test_search_fulfills_an_unmet_request_and_returns_best(self):
        school, initial = fixture()
        for algorithm in ("descent", "annealing", "ils", "annealing_ils"):
            with self.subTest(algorithm=algorithm):
                config = SearchConfig(algorithm=algorithm, seed=7, max_iterations=300, time_limit_seconds=None)
                result = search(school, initial, config)
                self.assertEqual(result.evaluation.earned_points, 15)
                self.assertEqual(result.evaluation.violations, ())
                self.assertEqual(result.evaluation.earned_points, evaluate(school, result.solution).earned_points)
                self.assertEqual(result, search(school, initial, config))

    def test_teacher_weight_controls_the_tradeoff(self):
        school, initial = fixture()
        zero = search(
            school, initial, SearchConfig(seed=13, max_iterations=300, time_limit_seconds=None, teacher_weight=0)
        )
        weighted = search(
            school, initial, SearchConfig(seed=13, max_iterations=300, time_limit_seconds=None, teacher_weight=1)
        )
        self.assertEqual(zero.evaluation.earned_points, 15)
        self.assertEqual(weighted.evaluation.earned_points, 15)
        self.assertGreater(weighted.teacher_points, zero.teacher_points)
        self.assertEqual(weighted.soft_score, weighted.evaluation.earned_points + weighted.teacher_points)

    def test_weight_can_trade_student_points_for_teacher_points(self):
        school, _ = fixture()
        tables = dict(school.tables)
        third = {**tables["course_offerings"][0], "offering_id": 3, "course": "C"}
        tables["course_offerings"] += (third,)
        tables["teachers"] += ({"teacher": "T3", "sections_max": 2},)
        tables["teacher_course_preferences"] += (
            {"teacher": "T3", "course": "B", "teacher_course_score": 0},
            {"teacher": "T2", "course": "C", "teacher_course_score": 0},
        )
        tables["teacher_room_preferences"] += (
            {"teacher": "T3", "course": "B", "room": "R2", "room_score": 0},
            {"teacher": "T2", "course": "C", "room": "R2", "room_score": 0},
        )
        school = replace(school, tables=tables)
        initial = Solution(
            (
                Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)),
                Section("B", 2, "Fall", "T3", "R2", "P2", ("S1",)),
                Section("C", 3, "Fall", "T2", "R2", "P1"),
            ),
            teacher_blocks=planning(school),
        )

        def run(weight):
            moves = iter(
                (
                    lambda state: state.change_teacher("A", "T2"),
                    lambda state: state.remove_student("S1", "B"),
                    lambda state: state.move_section("A", period="P2"),
                    lambda state: state.change_teacher("A", "T2"),
                )
            )
            with patch("timetabling.search._SearchData.propose", side_effect=lambda state, _: next(moves)(state)):
                return search(
                    school,
                    initial,
                    SearchConfig(
                        algorithm="ils",
                        teacher_weight=weight,
                        max_iterations=4,
                        time_limit_seconds=None,
                        stagnation_limit=1,
                        perturbation_steps=3,
                    ),
                )

        students_first, teachers_first = run(0), run(10)
        self.assertEqual(students_first.evaluation.violations, ())
        self.assertEqual(teachers_first.evaluation.violations, ())
        self.assertGreater(students_first.evaluation.earned_points, teachers_first.evaluation.earned_points)
        self.assertGreater(teachers_first.teacher_points, students_first.teacher_points)

    def test_hard_violations_always_outrank_teacher_points(self):
        school, initial = fixture()
        tables = {
            **school.tables,
            "periods": ({"period": "P1", "sort_order": 1}, {"period": "P7", "sort_order": 7}),
            "students": (),
            "student_wishes": (),
        }
        school = replace(school, tables=tables)
        initial = Solution(
            (Section("A", 1, "Fall", "T1", "R1", "P1"), Section("B", 2, "Fall", "T2", "R2", "P1")),
            teacher_blocks=planning(school),
        )
        result = search(
            school,
            initial,
            SearchConfig(
                algorithm="ils",
                seed=3,
                max_iterations=300,
                time_limit_seconds=None,
                teacher_weight=10000,
                stagnation_limit=2,
            ),
        )
        self.assertEqual(result.evaluation.violations, ())
        self.assertEqual(result.solution.sections[0].teacher, "T1")

    def test_empty_neighborhood_and_invalid_config(self):
        school, _ = fixture()
        result = search(
            school, Solution(teacher_blocks=planning(school)), SearchConfig(max_iterations=20, time_limit_seconds=None)
        )
        self.assertEqual(result.iterations, 0)
        self.assertEqual(result.termination, "no_sampled_move")
        for kwargs in (
            {"max_iterations": -1},
            {"teacher_weight": -1},
            {"temperature": 0},
            {"cooling": 0},
            {"time_limit_seconds": 0},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                SearchConfig(**kwargs)

    def test_annealing_handles_zero_soft_score(self):
        school, initial = fixture()
        tables = {**school.tables, "students": (), "student_wishes": ()}
        tables["teacher_course_preferences"] = tuple(
            {**row, "teacher_course_score": 0} for row in tables["teacher_course_preferences"]
        )
        tables["teacher_room_preferences"] = tuple(
            {**row, "room_score": 0} for row in tables["teacher_room_preferences"]
        )
        school = replace(school, tables=tables)
        initial = Solution(
            tuple(replace(section, student_ids=()) for section in initial.sections), teacher_blocks=planning(school)
        )
        result = search(
            school, initial, SearchConfig(algorithm="annealing", max_iterations=50, time_limit_seconds=None)
        )
        self.assertEqual(result.soft_score, 0)
        self.assertEqual(result.evaluation.violations, ())


if __name__ == "__main__":
    unittest.main()
