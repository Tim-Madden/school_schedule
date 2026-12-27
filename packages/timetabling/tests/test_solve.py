import unittest
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import patch

from ortools.sat.python import cp_model
from test_construct import small_school
from test_satisfaction import reporting_school
from timetabling import (
    Section,
    Solution,
    SolveConfig,
    TeacherBlock,
    TimetableState,
    UnfilledPeriod,
    construct,
    evaluate,
    report_satisfaction,
    solve,
)
from timetabling.solve import _elective_bottlenecks, _master, _students


def core_conflict():
    school = school_with_requirements()
    school = replace(school, tables={
        **school.tables,
        "students": ({"student_id": "S1"},),
        "student_semester": (
            {"student_id": "S1", "semester": "Fall", "core_count": 2, "elective_count": 0},
            {"student_id": "S1", "semester": "Spring", "core_count": 0, "elective_count": 0},
        ),
        "student_wishes": tuple(
            {**row, "wish_priority": 0} for row in school.tables["student_wishes"] if row["student_id"] == "S1"
        ),
    })
    master = Solution(
        (Section("A", 1, "Fall", "T1", "R1", "P1"), Section("B", 2, "Fall", "T2", "R2", "P1")),
        teacher_blocks=planning(),
    )
    return school, master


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


def repeatable_school():
    school = reporting_school()
    a, b = school.tables["course_offerings"]
    return replace(school, tables={
        **school.tables,
        "students": ({"student_id": "S1"},),
        "student_semester": (
            {"student_id": "S1", "semester": "Fall", "core_count": 1, "elective_count": 2},
            {"student_id": "S1", "semester": "Spring", "core_count": 0, "elective_count": 0},
        ),
        "student_wishes": tuple(row for row in school.tables["student_wishes"] if row["student_id"] == "S1"),
        "teachers": tuple({**row, "sections_max": 2} for row in school.tables["teachers"]),
        "course_offerings": (a, {**b, "is_repeatable": True, "sections_min": 2, "sections_expected": 2,
                                  "sections_max": 2}),
    })


def neighborhood_school():
    school = reporting_school()
    return replace(school, tables={
        **school.tables,
        "students": ({"student_id": "S1"}, {"student_id": "S2"}),
        "student_semester": tuple(
            {"student_id": student, "semester": semester, "core_count": int(semester == "Fall"),
             "elective_count": int(semester == "Fall")}
            for student in ("S1", "S2") for semester in ("Fall", "Spring")
        ),
        "student_wishes": tuple(
            {"student_id": student, "semester": "Fall", "course": course, "wish_priority": priority}
            for student in ("S1", "S2") for course, priority in (("A", 0), ("B", 1))
        ),
        "room_types": ({"room_type": "Class", "seats_max": 2},),
    })


class SolveTests(unittest.TestCase):
    def test_placeholder_weight_comes_from_any_lookup(self):
        school = school_with_requirements()
        school = replace(school, tables={
            **school.tables,
            "student_wishes": (
                {"student_id": "S1", "semester": "Fall", "course": "B", "wish_priority": 1},
            ),
            "student_semester": tuple(
                {"student_id": student, "semester": semester, "core_count": 0,
                 "elective_count": int(semester == "Fall")}
                for student in ("S1", "S2") for semester in ("Fall", "Spring")
            ),
        })
        master = Solution((Section("B", 2, "Fall", "T2", "R2", "P2"),), teacher_blocks=planning())
        assigned, _, _ = _students(school, master, SolveConfig(student_seconds=5, workers=1))
        self.assertEqual(assigned.sections[0].student_ids, ("S1",))
        wishes = tuple(
            {**row, "weight": 7} if row["wish_description"] == "Any" else row
            for row in school.tables["wishes"]
        )
        assigned, _, _ = _students(
            replace(school, tables={**school.tables, "wishes": wishes}), master,
            SolveConfig(student_seconds=5, workers=1),
        )
        self.assertEqual(assigned.sections[0].student_ids, ("S2",))

    def test_placeholder_respects_grade_restrictions(self):
        school = school_with_requirements()
        a, b = school.tables["course_offerings"]
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1", "grade_level": "10"}, {"student_id": "S2", "grade_level": "9"}),
            "course_offerings": (a, {**b, "same_grade_only": True, "grade_level": "9"}),
            "student_wishes": (
                {"student_id": "S1", "semester": "Fall", "course": "B", "wish_priority": 1},
            ),
            "student_semester": tuple(
                {"student_id": student, "semester": semester, "core_count": 0,
                 "elective_count": int(semester == "Fall")}
                for student in ("S1", "S2") for semester in ("Fall", "Spring")
            ),
        })
        master = Solution((Section("B", 2, "Fall", "T2", "R2", "P2"),), teacher_blocks=planning())
        assigned, _, _ = _students(school, master, SolveConfig(student_seconds=5, workers=1))
        self.assertEqual(assigned.sections[0].student_ids, ("S2",))
        self.assertNotIn("student_grade_restricted", {v.code for v in evaluate(school, assigned).violations})

    def test_linked_unrequested_elective_is_filled_in_both_semesters(self):
        school = reporting_school()
        elective = {**school.tables["course_offerings"][1], "link_across_semesters": "B"}
        spring = {**elective, "offering_id": 3, "semester": "Spring"}
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"},),
            "student_wishes": (),
            "student_semester": tuple(
                {"student_id": "S1", "semester": semester, "core_count": 0, "elective_count": 1}
                for semester in ("Fall", "Spring")
            ),
            "course_offerings": (elective, spring),
        })
        master = Solution((
            Section("Fall", 2, "Fall", "T2", "R2", "P2"),
            Section("Spring", 3, "Spring", "T2", "R2", "P2"),
        ), teacher_blocks=planning())
        assigned, _, _ = _students(school, master, SolveConfig(student_seconds=5, workers=1))
        self.assertEqual([section.student_ids for section in assigned.sections], [("S1",), ("S1",)])
        self.assertEqual(evaluate(school, assigned).violations, ())
        self.assertEqual(evaluate(school, assigned).requirements.elective_shortfall, 0)
        self.assertEqual(report_satisfaction(school, assigned).elective.earned, 0)

    def test_linked_requested_elective_does_not_depend_on_any_weight(self):
        school = school_with_requirements()
        elective = {**school.tables["course_offerings"][1], "link_across_semesters": "B"}
        spring = {**elective, "offering_id": 3, "semester": "Spring"}
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"},),
            "student_wishes": (
                {"student_id": "S1", "semester": "Fall", "course": "B", "wish_priority": 1},
            ),
            "student_semester": tuple(
                {"student_id": "S1", "semester": semester, "core_count": 0, "elective_count": 1}
                for semester in ("Fall", "Spring")
            ),
            "course_offerings": (elective, spring),
            "wishes": tuple(
                {**row, "weight": 0} if row["wish_description"] == "Any" else row
                for row in school.tables["wishes"]
            ),
        })
        master = Solution((
            Section("Fall", 2, "Fall", "T2", "R2", "P2"),
            Section("Spring", 3, "Spring", "T2", "R2", "P2"),
        ), teacher_blocks=planning())
        assigned, _, _ = _students(school, master, SolveConfig(student_seconds=5, workers=1))
        self.assertEqual([section.student_ids for section in assigned.sections], [("S1",), ("S1",)])
        self.assertEqual(evaluate(school, assigned).earned_points, 6)

    def test_staged_placeholders_preserve_requests_and_linked_slots(self):
        school = reporting_school()
        elective = school.tables["course_offerings"][1]
        fall = {**elective, "offering_id": 3, "course": "C", "link_across_semesters": "C"}
        spring = {**fall, "offering_id": 4, "semester": "Spring"}
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"},),
            "student_semester": tuple(
                {"student_id": "S1", "semester": semester, "core_count": 0, "elective_count": 1}
                for semester in ("Fall", "Spring")
            ),
            "student_wishes": (
                {"student_id": "S1", "semester": "Fall", "course": "B", "wish_priority": 1},
            ),
            "course_offerings": (elective, fall, spring),
            "teacher_course_preferences": school.tables["teacher_course_preferences"] + (
                {"teacher": "T1", "course": "C", "teacher_course_score": 0, "preference_description": "Neutral"},
            ),
            "teacher_room_preferences": school.tables["teacher_room_preferences"] + (
                {"teacher": "T1", "course": "C", "room": "R1", "room_score": 0, "preference_description": "Neutral"},
            ),
        })
        for blocked in (False, True):
            with self.subTest(blocked=blocked):
                period = "P1" if blocked else "P2"
                master = Solution((
                    Section("B", 2, "Fall", "T2", "R2", "P1"),
                    Section("C-fall", 3, "Fall", "T1", "R1", period),
                    Section("C-spring", 4, "Spring", "T1", "R1", period),
                ), teacher_blocks=planning())
                phases = []
                assigned, status, _ = _students(
                    school, master, SolveConfig(student_seconds=10, workers=1, staged_placeholders=True),
                    phase_reports=phases,
                )
                self.assertEqual(status, "STAGED_FEASIBLE")
                self.assertEqual(assigned.sections[0].student_ids, ("S1",))
                expected = () if blocked else ("S1",)
                self.assertEqual(assigned.sections[1].student_ids, expected)
                self.assertEqual(assigned.sections[2].student_ids, expected)
                self.assertEqual(evaluate(school, assigned).violations, ())
                self.assertTrue(any(phase.name.startswith("student_requested_") for phase in phases))
                self.assertTrue(any(phase.name.startswith("student_placeholders_") for phase in phases))

    def test_staged_placeholder_failure_retains_requested_solution(self):
        school = school_with_requirements()
        master = Solution((Section("B", 2, "Fall", "T2", "R2", "P2"),), teacher_blocks=planning())
        requested = replace(
            master, sections=(replace(master.sections[0], student_ids=("S1",)),),
            unfilled_periods=(UnfilledPeriod("S1", "Fall", "P1"),),
        )
        with patch("timetabling.solve._students_once", side_effect=[
            (requested, "OPTIMAL", False), (master, "UNKNOWN", False),
        ]):
            result, status, _ = _students(
                school, master, SolveConfig(student_seconds=10, workers=1, staged_placeholders=True),
            )
        self.assertIs(result, requested)
        self.assertEqual(status, "STAGED_FEASIBLE")

    def test_staged_placeholder_respects_frozen_section_capacity(self):
        school = reporting_school()
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"}, {"student_id": "S2"}),
            "course_offerings": (school.tables["course_offerings"][1],),
            "room_types": ({"room_type": "Class", "seats_max": 1},),
            "student_wishes": (
                {"student_id": "S1", "semester": "Fall", "course": "B", "wish_priority": 1},
            ),
            "student_semester": tuple(
                {"student_id": student, "semester": semester, "core_count": 0, "elective_count": 1}
                for student in ("S1", "S2") for semester in ("Fall", "Spring")
            ),
        })
        master = Solution((Section("B", 2, "Fall", "T2", "R2", "P2"),), teacher_blocks=planning())
        assigned, status, _ = _students(
            school, master, SolveConfig(student_seconds=5, workers=1, staged_placeholders=True),
        )
        self.assertEqual(status, "STAGED_FEASIBLE")
        self.assertEqual(assigned.sections[0].student_ids, ("S1",))
        self.assertEqual(evaluate(school, assigned).violations, ())

    def test_staging_bypassed_when_disabled_or_any_has_no_weight(self):
        school = reporting_school()
        master = Solution(())
        zero_wishes = tuple(
            {**row, "weight": 0} if row["wish_description"] == "Any" else row
            for row in school.tables["wishes"]
        )
        cases = (
            (school, SolveConfig()),
            (replace(school, tables={**school.tables, "wishes": zero_wishes}),
             SolveConfig(staged_placeholders=True)),
        )
        for case_school, config in cases:
            with self.subTest(staged=config.staged_placeholders):
                with patch("timetabling.solve._students_once", return_value=(master, "OPTIMAL", False)) as once:
                    self.assertEqual(_students(case_school, master, config), (master, "OPTIMAL", False))
                self.assertEqual(once.call_count, 1)
                self.assertNotIn("include_placeholders", once.call_args.kwargs)

    def test_staged_timeout_retains_requested_solution(self):
        school = reporting_school()
        master = Solution((), unfilled_periods=(UnfilledPeriod("S1", "Fall", "P1"),))
        phases = []
        with (
            patch("timetabling.solve._students_once", return_value=(master, "OPTIMAL", False)) as once,
            patch("timetabling.solve.monotonic", side_effect=(0, 10)),
        ):
            result, status, _ = _students(
                school, master, SolveConfig(student_seconds=5, staged_placeholders=True), phase_reports=phases,
            )
        self.assertIs(result, master)
        self.assertEqual(status, "STAGED_FEASIBLE")
        self.assertEqual([(phase.name, phase.status) for phase in phases], [("student_placeholders", "TIME_LIMIT")])
        self.assertEqual(once.call_count, 1)

    def test_joint_retains_existing_students_and_adds_placeholder(self):
        school = neighborhood_school()
        school = replace(school, tables={
            **school.tables,
            "student_wishes": tuple(
                row for row in school.tables["student_wishes"]
                if not (row["student_id"] == "S2" and row["course"] == "B")
            ),
        })
        initial = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1", ("S1", "S2")),
            Section("B", 2, "Fall", "T2", "R2", "P2", ("S1",)),
        ), teacher_blocks=planning())
        phases = []
        improved, status = _master(
            school, initial, SolveConfig(master_seconds=10, workers=1), joint_phases=phases,
            joint_courses=frozenset({("Fall", "B")}), joint_students=frozenset({"S2"}),
        )
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(set(improved.sections[1].student_ids), {"S1", "S2"})
        report = report_satisfaction(school, improved)
        self.assertEqual(report.evaluation.violations, ())
        self.assertEqual(report.evaluation.requirements.elective_shortfall, 0)
        self.assertEqual(report.elective.earned, 3)
        self.assertEqual(report.elective.ideal, 6)

    def test_joint_retains_frozen_placeholder_when_any_weight_is_zero(self):
        school = neighborhood_school()
        school = replace(school, tables={
            **school.tables,
            "student_wishes": tuple(
                row for row in school.tables["student_wishes"]
                if not (row["student_id"] == "S2" and row["course"] == "B")
            ),
            "wishes": tuple(
                {**row, "weight": 0} if row["wish_description"] == "Any" else row
                for row in school.tables["wishes"]
            ),
        })
        initial = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1", ("S1", "S2")),
            Section("B", 2, "Fall", "T2", "R2", "P2", ("S2",)),
        ), teacher_blocks=planning())
        phases = []
        improved, status = _master(
            school, initial, SolveConfig(master_seconds=10, workers=1), joint_phases=phases,
            joint_courses=frozenset({("Fall", "B")}), joint_students=frozenset({"S1"}),
        )
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(set(improved.sections[1].student_ids), {"S1", "S2"})
        self.assertEqual(evaluate(school, improved).violations, ())

    def test_joint_fairness_uses_denominator_after_extra_placeholder(self):
        school = neighborhood_school()
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"},),
            "student_semester": tuple(
                row for row in school.tables["student_semester"] if row["student_id"] == "S1"
            ),
            "student_wishes": tuple(
                row for row in school.tables["student_wishes"] if row["student_id"] == "S1"
            ),
        })
        a, b = school.tables["course_offerings"]
        filler = {**b, "offering_id": 3, "course": "C"}
        school = replace(school, tables={
            **school.tables, "course_offerings": (a, b, filler),
            "teacher_course_preferences": school.tables["teacher_course_preferences"] + (
                {"teacher": "T2", "course": "C", "teacher_course_score": 0, "preference_description": "Neutral"},
            ),
            "teacher_room_preferences": school.tables["teacher_room_preferences"] + (
                {"teacher": "T2", "course": "C", "room": "R2", "room_score": 0, "preference_description": "Neutral"},
            ),
            "teachers": tuple({**row, "sections_max": 2} for row in school.tables["teachers"]),
        })
        initial = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)),
            Section("B", 2, "Fall", "T2", "R2", "P2", ("S1",)),
            Section("C", 3, "Fall", "T2", "R2", "P3"),
        ), teacher_blocks=planning())
        result, status = _master(
            school, initial, SolveConfig(master_seconds=10, workers=1), joint_phases=[],
            joint_courses=frozenset(),
        )
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(result.sections[2].student_ids, ())
        self.assertEqual(report_satisfaction(school, result).lowest_student_elective_percent, 100)

    def test_joint_fairness_uses_expanded_ideal_for_linked_choices(self):
        school = neighborhood_school()
        elective = {**school.tables["course_offerings"][1], "link_across_semesters": "B"}
        spring = {**elective, "offering_id": 3, "semester": "Spring"}
        other = {**elective, "offering_id": 4, "course": "C", "semester": "Spring",
                 "link_across_semesters": None}
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"},),
            "student_semester": (
                {"student_id": "S1", "semester": "Fall", "core_count": 0, "elective_count": 1},
                {"student_id": "S1", "semester": "Spring", "core_count": 0, "elective_count": 2},
            ),
            "student_wishes": (
                {"student_id": "S1", "semester": "Fall", "course": "B", "wish_priority": 1},
                {"student_id": "S1", "semester": "Spring", "course": "C", "wish_priority": 1},
            ),
            "course_offerings": (elective, spring, other),
            "teacher_course_preferences": school.tables["teacher_course_preferences"] + (
                {"teacher": "T1", "course": "C", "teacher_course_score": 0, "preference_description": "Neutral"},
            ),
            "teacher_room_preferences": school.tables["teacher_room_preferences"] + (
                {"teacher": "T1", "course": "C", "room": "R1", "room_score": 0, "preference_description": "Neutral"},
            ),
        })
        initial = Solution((
            Section("B-fall", 2, "Fall", "T2", "R2", "P2", ("S1",)),
            Section("B-spring", 3, "Spring", "T2", "R2", "P2", ("S1",)),
            Section("C", 4, "Spring", "T1", "R1", "P1", ("S1",)),
        ), teacher_blocks=planning())
        phases = []
        result, status = _master(
            school, initial, SolveConfig(master_seconds=10, workers=1), joint_phases=phases,
            joint_courses=frozenset(), joint_students=frozenset({"S1"}),
        )
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(report_satisfaction(school, result).lowest_student_elective_percent, 100)
        minimum = next(phase for phase in phases if phase.name == "minimum_student_elective")
        self.assertEqual(minimum.objective, 325)

    def test_fairness_breaks_bottom_ties_even_when_mean_falls(self):
        from timetabling.joint import select_student_neighborhood

        school = neighborhood_school()
        a, b = school.tables["course_offerings"]
        c = {**b, "offering_id": 3, "course": "C"}
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"}, {"student_id": "S2"}, {"student_id": "S3"}),
            "student_semester": tuple(
                {"student_id": student, "semester": semester, "core_count": 0,
                 "elective_count": int(semester == "Fall")}
                for student in ("S1", "S2", "S3") for semester in ("Fall", "Spring")
            ),
            "student_wishes": tuple(
                {"student_id": student, "semester": "Fall", "course": course, "wish_priority": priority}
                for student, course, priority in (
                    ("S1", "A", 1), ("S1", "B", 3), ("S2", "A", 2), ("S2", "B", 4),
                    ("S3", "A", 3), ("S3", "C", 4),
                )
            ),
            "wishes": tuple(
                {"wish_priority": rank, "weight": weight, "wish_probability": 1.0,
                 "wish_description": str(rank)}
                for rank, weight in ((0, 100), (1, 12), (2, 10), (3, 5), (4, 4))
            ) + ({"wish_priority": 99, "wish_description": "Any", "weight": 1, "wish_probability": 0.0},),
            "course_offerings": ({**a, "subject": "Elective"}, b, c),
            "room_types": ({"room_type": "Class", "seats_max": 1},),
            "rooms": school.tables["rooms"] + ({"room": "R3", "room_type": "Class"},),
            "teachers": school.tables["teachers"] + ({"teacher": "T3", "sections_max": 1},),
            "teacher_course_preferences": school.tables["teacher_course_preferences"] + (
                {"teacher": "T3", "course": "C", "teacher_course_score": 0, "preference_description": "Neutral"},
            ),
            "teacher_room_preferences": school.tables["teacher_room_preferences"] + (
                {"teacher": "T3", "course": "C", "room": "R3", "room_score": 0,
                 "preference_description": "Neutral"},
            ),
        })
        blocks = planning() + tuple(TeacherBlock("T3", sem, "P7", "Planning") for sem in ("Fall", "Spring"))
        initial = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)),
            Section("B", 2, "Fall", "T2", "R2", "P2", ("S2",)),
            Section("C", 3, "Fall", "T3", "R3", "P3", ("S3",)),
        ), teacher_blocks=blocks)
        selected, students, _ = select_student_neighborhood(school, initial, 1, 1, 0)
        self.assertEqual(selected, frozenset({("Fall", "A")}))
        self.assertIn("S2", students)
        before = report_satisfaction(school, initial)
        self.assertEqual(before.lowest_student_count, 2)
        phases = []
        improved, status = _master(
            school, initial, SolveConfig(master_seconds=10, workers=1), joint_phases=phases,
            joint_courses=frozenset({("Fall", "A"), ("Fall", "B")}), joint_students=frozenset({"S1", "S2"}),
        )
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        after = report_satisfaction(school, improved)
        self.assertEqual(improved.sections[0].student_ids, ("S2",))
        self.assertEqual(improved.sections[1].student_ids, ("S1",))
        self.assertEqual(improved.sections[2].student_ids, ("S3",))
        self.assertEqual(after.lowest_student_elective_percent, before.lowest_student_elective_percent)
        self.assertEqual(after.lowest_student_count, 1)
        self.assertLess(after.mean_student_elective_percent, before.mean_student_elective_percent)
        self.assertEqual(after.evaluation.violations, ())

        def master_phase(_school, _initial, _config, **kwargs):
            if kwargs.get("joint_phases") is not None:
                kwargs["joint_phases"].extend(phases)
                return improved, "OPTIMAL"
            return initial, "FEASIBLE"

        with (
            patch("timetabling.solve.construct", return_value=SimpleNamespace(solution=initial)),
            patch("timetabling.solve._master", side_effect=master_phase),
            patch("timetabling.solve._students", return_value=(initial, "FEASIBLE", False)),
        ):
            result = solve(school, SolveConfig(
                master_seconds=5, student_seconds=5, feedback_rounds=0, joint_seconds=10, joint_courses=0,
            ))
        self.assertTrue(result.used_joint)
        self.assertEqual(report_satisfaction(school, result.solution).lowest_student_count, 1)

        balanced, _ = _master(
            school, initial, SolveConfig(master_seconds=10, workers=1, joint_fairness=False), joint_phases=[],
            joint_courses=frozenset(), joint_students=frozenset({"S1", "S2"}),
        )
        self.assertEqual(balanced.sections[0].student_ids, ("S1",))
        self.assertEqual(balanced.sections[1].student_ids, ("S2",))

    def test_student_neighborhood_targets_unmet_course_and_blocker_and_rotates(self):
        from timetabling.joint import select_student_neighborhood

        school = neighborhood_school()
        initial = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1", ("S1", "S2")),
            Section("B", 2, "Fall", "T2", "R2", "P1"),
        ), teacher_blocks=planning())
        courses, students, offset = select_student_neighborhood(school, initial, 2, 1, 0)
        self.assertEqual(courses, frozenset({("Fall", "A"), ("Fall", "B")}))
        self.assertEqual(students, frozenset({"S1", "S2"}))
        self.assertEqual(offset, 1)
        self.assertEqual(select_student_neighborhood(school, initial, 2, 1, offset)[2], 2)

        fall_a, fall_b = school.tables["course_offerings"]
        fall_b = {**fall_b, "link_across_semesters": "B"}
        spring_b = {**fall_b, "offering_id": 3, "semester": "Spring"}
        linked_school = replace(school, tables={
            **school.tables, "course_offerings": (fall_a, fall_b, spring_b),
            "student_wishes": school.tables["student_wishes"] + tuple(
                {"student_id": student, "semester": "Spring", "course": "B", "wish_priority": 1}
                for student in ("S1", "S2")
            ),
        })
        linked_initial = replace(
            initial, sections=initial.sections + (Section("B-spring", 3, "Spring", "T2", "R2", "P1"),),
        )
        courses, _, _ = select_student_neighborhood(linked_school, linked_initial, 2, 1, 0)
        self.assertIn(("Spring", "B"), courses)

    def test_student_neighborhood_includes_linked_partner_of_requested_elective(self):
        from timetabling.joint import select_student_neighborhood

        school = neighborhood_school()
        a, b = school.tables["course_offerings"]
        b = {**b, "link_across_semesters": "B"}
        spring_b = {**b, "offering_id": 3, "semester": "Spring"}
        c = {**a, "offering_id": 4, "course": "C"}
        school = replace(school, tables={
            **school.tables, "course_offerings": (a, b, spring_b, c),
            "student_wishes": school.tables["student_wishes"] + (
                {"student_id": "S1", "semester": "Fall", "course": "C", "wish_priority": 2},
            ),
        })
        initial = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1", ("S1", "S2")),
            Section("B-fall", 2, "Fall", "T2", "R2", "P2"),
            Section("B-spring", 3, "Spring", "T2", "R2", "P2"),
            Section("C", 4, "Fall", "T2", "R2", "P1"),
        ), teacher_blocks=planning())
        courses, targets, _ = select_student_neighborhood(school, initial, 2, 1, 0)
        self.assertEqual(targets, frozenset({"S1"}))
        self.assertEqual(courses, frozenset({("Fall", "B"), ("Spring", "B"), ("Fall", "C")}))

    def test_resource_neighborhood_adds_related_courses_and_their_students(self):
        from timetabling.joint import select_student_neighborhood

        school = neighborhood_school()
        a, b = school.tables["course_offerings"]
        c = {**b, "offering_id": 3, "course": "C", "link_across_semesters": "C"}
        spring_c = {**c, "offering_id": 4, "semester": "Spring"}
        unrelated = {**b, "offering_id": 5, "course": "D"}
        school = replace(school, tables={
            **school.tables, "course_offerings": (a, b, c, spring_c, unrelated),
        })
        initial = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1", ("S1", "S2")),
            Section("B", 2, "Fall", "T2", "R2", "P1"),
            Section("C", 3, "Fall", "T2", "R3", "P2", ("S2",)),
            Section("C-spring", 4, "Spring", "T2", "R3", "P2", ("S2",)),
            Section("D", 5, "Fall", "T3", "R4", "P2"),
        ), teacher_blocks=planning())
        courses, students, _ = select_student_neighborhood(school, initial, 1, 1, 0, True, 1)
        self.assertEqual(courses, frozenset({("Fall", "B"), ("Fall", "C"), ("Spring", "C")}))
        self.assertEqual(students, frozenset({"S1", "S2"}))
        balanced, _, _ = select_student_neighborhood(school, initial, 1, 1, 0, False, 1)
        self.assertEqual(balanced, frozenset({("Fall", "B")}))

    def test_joint_repairs_target_student_and_freezes_other_enrollments(self):
        school = neighborhood_school()
        initial = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)),
            Section("B", 2, "Fall", "T2", "R2", "P1", ("S2",)),
        ), teacher_blocks=planning())
        phases = []
        result, status = _master(
            school, initial, SolveConfig(master_seconds=10, workers=1),
            joint_phases=phases, joint_courses=frozenset({("Fall", "B")}),
            joint_students=frozenset({"S1"}),
        )
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(result.sections[0].student_ids, ("S1",))
        self.assertEqual(result.sections[0].period, "P1")
        self.assertEqual(set(result.sections[1].student_ids), {"S1", "S2"})
        self.assertNotEqual(result.sections[1].period, "P1")
        self.assertEqual(evaluate(school, result).violations, ())
        self.assertEqual(evaluate(school, result).record_issues, ())

    def test_fairness_first_can_preserve_filled_slots_with_placeholders(self):
        school = neighborhood_school()
        a, b = school.tables["course_offerings"]
        c = {**b, "offering_id": 3, "course": "C"}
        school = replace(school, tables={
            **school.tables,
            "student_semester": tuple(
                {"student_id": student, "semester": semester, "core_count": 0,
                 "elective_count": 2 if semester == "Fall" else 0}
                for student in ("S1", "S2") for semester in ("Fall", "Spring")
            ),
            "student_wishes": tuple(
                {"student_id": student, "semester": "Fall", "course": course, "wish_priority": priority}
                for student, course, priority in (("S1", "A", 1), ("S1", "C", 2), ("S2", "A", 1), ("S2", "B", 3))
            ),
            "wishes": tuple(
                {"wish_priority": rank, "weight": weight, "wish_probability": 1.0,
                 "wish_description": str(rank)}
                for rank, weight in ((0, 100), (1, 12), (2, 10), (3, 4))
            ) + ({"wish_priority": 99, "wish_description": "Any", "weight": 1, "wish_probability": 0.0},),
            "course_offerings": ({**a, "subject": "Elective"}, b, c),
            "room_types": ({"room_type": "Class", "seats_max": 1},),
            "rooms": school.tables["rooms"] + ({"room": "R3", "room_type": "Class"},),
            "teachers": school.tables["teachers"] + ({"teacher": "T3", "sections_max": 1},),
            "teacher_course_preferences": school.tables["teacher_course_preferences"] + (
                {"teacher": "T3", "course": "C", "teacher_course_score": 0, "preference_description": "Neutral"},
            ),
            "teacher_room_preferences": school.tables["teacher_room_preferences"] + (
                {"teacher": "T3", "course": "C", "room": "R3", "room_score": 0,
                 "preference_description": "Neutral"},
            ),
            "room_unavailability": tuple(
                {"semester": "Fall", "room": room, "period": f"P{period}"}
                for room, allowed in (("R1", 1), ("R2", 1), ("R3", 2))
                for period in range(1, 8) if period != allowed
            ),
        })
        blocks = planning() + tuple(TeacherBlock("T3", sem, "P7", "Planning") for sem in ("Fall", "Spring"))
        initial = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)),
            Section("B", 2, "Fall", "T2", "R2", "P1", ("S2",)),
            Section("C", 3, "Fall", "T3", "R3", "P2", ("S1",)),
        ), teacher_blocks=blocks)
        improved, status = _master(
            school, initial, SolveConfig(master_seconds=10, workers=1),
            joint_phases=[], joint_courses=frozenset({("Fall", "A"), ("Fall", "B"), ("Fall", "C")}),
        )
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        before, after = report_satisfaction(school, initial), report_satisfaction(school, improved)
        self.assertGreater(after.lowest_student_elective_percent, before.lowest_student_elective_percent)
        self.assertEqual(after.evaluation.requirements.elective_shortfall, 1)
        self.assertEqual(before.evaluation.requirements.elective_shortfall, 1)

    def test_joint_repair_preserves_linked_enrollments_for_frozen_students(self):
        school = neighborhood_school()
        a, b = school.tables["course_offerings"]
        b = {**b, "link_across_semesters": "B"}
        school = replace(school, tables={
            **school.tables,
            "course_offerings": (a, b, {**b, "offering_id": 3, "semester": "Spring"}),
            "student_wishes": school.tables["student_wishes"] + tuple(
                {"student_id": student, "semester": "Spring", "course": "B", "wish_priority": 1}
                for student in ("S1", "S2")
            ),
            "student_semester": tuple(
                {**row, "elective_count": 1} if row["semester"] == "Spring" else row
                for row in school.tables["student_semester"]
            ),
        })
        initial = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)),
            Section("B-fall", 2, "Fall", "T2", "R2", "P1", ("S2",)),
            Section("B-spring", 3, "Spring", "T2", "R2", "P1", ("S2",)),
        ), teacher_blocks=planning())
        result, status = _master(
            school, initial, SolveConfig(master_seconds=10, workers=1),
            joint_phases=[], joint_courses=frozenset({("Fall", "B"), ("Spring", "B")}),
            joint_students=frozenset({"S1"}),
        )
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(set(result.sections[1].student_ids), {"S1", "S2"})
        self.assertEqual(set(result.sections[2].student_ids), {"S1", "S2"})
        self.assertEqual(result.sections[1].period, result.sections[2].period)
        self.assertEqual(evaluate(school, result).violations, ())
        self.assertEqual(evaluate(school, result).record_issues, ())

    def test_joint_retries_another_neighborhood_after_failed_round(self):
        from timetabling.joint import select_student_neighborhood
        from timetabling.solve import OptimizationPhase

        school = neighborhood_school()
        master = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1"),
            Section("B", 2, "Fall", "T2", "R2", "P1"),
        ), teacher_blocks=planning())
        config = SolveConfig(
            master_seconds=5, student_seconds=5, feedback_rounds=0, joint_seconds=10,
            joint_rounds=2, joint_students=1, joint_courses=2, workers=1,
        )
        incumbent, _, _ = _students(school, master, config)
        joint_calls = []

        def master_phase(school, initial, config, **kwargs):
            phases = kwargs.get("joint_phases")
            if phases is None:
                return master, "FEASIBLE"
            joint_calls.append(kwargs["joint_students"])
            if len(joint_calls) == 1:
                phases.append(OptimizationPhase("placement", "UNKNOWN"))
                return initial, "JOINT_NO_SOLUTION"
            return _master(school, initial, config, **kwargs)

        with (
            patch("timetabling.solve.construct", return_value=SimpleNamespace(solution=incumbent)),
            patch("timetabling.solve._master", side_effect=master_phase),
            patch("timetabling.joint.select_student_neighborhood", wraps=select_student_neighborhood) as selection,
        ):
            result = solve(school, config)
        self.assertEqual(joint_calls, [frozenset({"S1", "S2"}), frozenset({"S1", "S2"})])
        self.assertEqual([call.args[4] for call in selection.call_args_list], [0, 1])
        self.assertEqual((result.joint_attempts, result.joint_improvements), (2, 1))
        self.assertEqual(result.elective_shortfall, 0)
        self.assertTrue(any(phase.name == "round_1_placement" for phase in result.joint_phases))
        self.assertTrue(any(phase.name == "round_2_core_requests" for phase in result.joint_phases))

    def test_student_optimization_reports_prioritized_stages(self):
        school, master = core_conflict()
        phases = []
        result, status, _ = _students(school, master, SolveConfig(student_seconds=5, workers=1), phase_reports=phases)
        self.assertEqual(status, "OPTIMAL")
        self.assertEqual([(p.name, p.status, p.objective, p.bound) for p in phases], [
            ("student_core_requests", "OPTIMAL", 1, 1),
            ("student_requirement_shortfall", "OPTIMAL", 1, 1),
            ("student_wish_points", "OPTIMAL", 12, 12),
        ])
        self.assertEqual(sum(len(section.student_ids) for section in result.sections), 1)

    def test_student_later_timeouts_retain_earlier_feasible_stage(self):
        from timetabling.solve import _solver

        school, master = core_conflict()

        class NoSolution:
            def Solve(self, _model):
                return cp_model.UNKNOWN

            def StatusName(self, _status):
                return "UNKNOWN"

        phases = []
        with patch("timetabling.solve._solver", side_effect=[_solver(5, 0, 1), NoSolution(), NoSolution()]):
            result, status, _ = _students(
                school, master, SolveConfig(student_seconds=5, workers=1), phase_reports=phases
            )
        self.assertEqual(status, "FEASIBLE")
        self.assertEqual([phase.status for phase in phases], ["OPTIMAL", "UNKNOWN", "UNKNOWN"])
        self.assertEqual(sum(len(section.student_ids) for section in result.sections), 1)
        self.assertEqual(evaluate(school, result).violations, ())

    def test_core_incumbent_is_completed_when_later_phases_time_out(self):
        from timetabling.solve import _solver

        school = school_with_requirements()
        a, b = school.tables["course_offerings"]
        school = replace(school, tables={
            **school.tables,
            "course_offerings": ({**a, "sections_max": 2}, b, {**a, "offering_id": 3, "course": "D"}),
            "student_wishes": (
                {"student_id": "S1", "semester": "Fall", "course": "A", "wish_priority": 0},
                {"student_id": "S2", "semester": "Fall", "course": "A", "wish_priority": 0},
                {"student_id": "S2", "semester": "Fall", "course": "D", "wish_priority": 0},
                {"student_id": "S1", "semester": "Fall", "course": "B", "wish_priority": 1},
            ),
        })
        master = Solution((
            Section("A1", 1, "Fall", "T1", "R1", "P2"),
            Section("A2", 1, "Fall", "T1", "R1", "P1"),
            Section("D", 3, "Fall", "T2", "R2", "P1"),
            Section("B", 2, "Fall", "T2", "R2", "P3"),
        ))

        class CoreOnly:
            def __init__(self):
                self.solver = _solver(5, 0, 1)

            def __getattr__(self, name):
                return getattr(self.solver, name)

            def Value(self, variable):
                if variable.Name() in ("enrollment_5", "enrollment_6"):
                    return 0
                return self.solver.Value(variable)

        class NoSolution:
            def Solve(self, _model):
                return cp_model.UNKNOWN

            def StatusName(self, _status):
                return "UNKNOWN"

        with patch("timetabling.solve._solver", side_effect=[CoreOnly(), NoSolution(), NoSolution()]):
            result, _, _ = _students(school, master, SolveConfig(student_seconds=5, workers=1))
        self.assertEqual(result.sections[3].student_ids, ("S1",))
        self.assertEqual(sum(len(section.student_ids) for section in result.sections[:3]), 3)

    def test_feedback_targets_missing_core_without_elective_shortfall(self):
        from timetabling.solve import _core_bottlenecks

        school, master = core_conflict()
        config = SolveConfig(
            master_seconds=5, student_seconds=5, feedback_seconds=10, feedback_rounds=1, joint_seconds=0, workers=1,
        )
        incumbent, _, _ = _students(school, master, config)
        self.assertEqual(_core_bottlenecks(school, incumbent), {("Fall", "A", "B"): 1})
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
        self.assertEqual((result.missing_core_requests, result.core_shortfall, result.elective_shortfall), (0, 0, 0))
        self.assertEqual(result.feedback_status, "requirements_met")
        self.assertEqual(result.evaluation.violations, ())

    def test_core_feedback_checks_linked_semester_and_grade(self):
        from timetabling.solve import _core_bottlenecks

        school = school_with_requirements()
        a, b = school.tables["course_offerings"]
        fall = {**a, "link_across_semesters": "A", "same_grade_only": True, "grade_level": "9"}
        spring = {**fall, "offering_id": 3, "semester": "Spring"}
        spring_b = {**b, "semester": "Spring"}
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1", "grade_level": "9"},),
            "course_offerings": (fall, spring_b, spring),
            "student_wishes": (
                {"student_id": "S1", "semester": "Fall", "course": "A", "wish_priority": 0},
                {"student_id": "S1", "semester": "Spring", "course": "A", "wish_priority": 0},
                {"student_id": "S1", "semester": "Spring", "course": "B", "wish_priority": 1},
            ),
        })
        solution = Solution((
            Section("fall", 1, "Fall", "T1", "R1", "P1"),
            Section("spring", 3, "Spring", "T1", "R1", "P1"),
            Section("blocker", 2, "Spring", "T2", "R2", "P1", ("S1",)),
        ))
        self.assertEqual(_core_bottlenecks(school, solution), {("Spring", "A", "B"): 2})
        mismatched = replace(school, tables={
            **school.tables, "course_offerings": (fall, spring_b, {**spring, "grade_level": "10"}),
        })
        self.assertEqual(_core_bottlenecks(mismatched, solution), {})
        missing_request = replace(school, tables={
            **school.tables, "student_wishes": tuple(
                row for row in school.tables["student_wishes"]
                if not (row["semester"] == "Spring" and row["course"] == "A")
            ),
        })
        self.assertEqual(_core_bottlenecks(missing_request, solution), {})

    def test_fairness_tie_prefers_fewer_any_periods(self):
        school = repeatable_school()
        a, b = school.tables["course_offerings"]
        school = replace(school, tables={
            **school.tables,
            "course_offerings": (
                {**a, "is_repeatable": True, "sections_min": 2, "sections_expected": 2, "sections_max": 2},
                {**b, "is_repeatable": False, "sections_min": 1, "sections_expected": 1, "sections_max": 1},
            ),
            "student_semester": (
                {"student_id": "S1", "semester": "Fall", "core_count": 1, "elective_count": 1},
                {"student_id": "S1", "semester": "Spring", "core_count": 0, "elective_count": 0},
            ),
        })
        initial = Solution((
            Section("A1", 1, "Fall", "T1", "R1", "P1", ("S1",)),
            Section("A2", 1, "Fall", "T1", "R1", "P2"),
            Section("B", 2, "Fall", "T2", "R2", "P3", ("S1",)),
        ), teacher_blocks=planning())
        result, status = _master(
            school, initial, SolveConfig(master_seconds=10, workers=1),
            joint_phases=[], joint_courses=frozenset({("Fall", "A")}),
        )
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(result.sections[1].student_ids, ("S1",))
        self.assertEqual(evaluate(school, result).violations, ())

    def test_repeatable_core_does_not_displace_a_distinct_core_request(self):
        school = repeatable_school()
        a, b = school.tables["course_offerings"]
        school = replace(school, tables={
            **school.tables,
            "course_offerings": (
                {**a, "is_repeatable": True, "sections_min": 2, "sections_expected": 2, "sections_max": 2},
                {**b, "is_repeatable": False, "sections_min": 1, "sections_expected": 1, "sections_max": 1},
            ),
            "student_wishes": tuple({**row, "wish_priority": 0} for row in school.tables["student_wishes"]),
            "student_semester": (
                {"student_id": "S1", "semester": "Fall", "core_count": 2, "elective_count": 0},
                {"student_id": "S1", "semester": "Spring", "core_count": 0, "elective_count": 0},
            ),
        })
        master = Solution((
            Section("A1", 1, "Fall", "T1", "R1", "P1"),
            Section("A2", 1, "Fall", "T1", "R1", "P2"),
            Section("B", 2, "Fall", "T2", "R2", "P2"),
        ), teacher_blocks=planning())
        config = SolveConfig(master_seconds=10, student_seconds=5, workers=1)
        student_result, _, _ = _students(school, master, config)
        self.assertEqual([section.student_ids for section in student_result.sections], [("S1",), (), ("S1",)])
        phases = []
        joint, status = _master(school, master, config, joint_phases=phases, joint_courses=frozenset())
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual([section.student_ids for section in joint.sections], [("S1",), (), ("S1",)])
        self.assertEqual(next(phase.objective for phase in phases if phase.name == "core_requests"), 2)

    def test_repeatable_requested_sections_count_in_both_solvers_and_reports(self):
        school = repeatable_school()
        master = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1"),
            Section("B1", 2, "Fall", "T2", "R2", "P2"),
            Section("B2", 2, "Fall", "T2", "R2", "P3"),
        ), teacher_blocks=planning())
        config = SolveConfig(master_seconds=10, student_seconds=5, feedback_rounds=0, joint_seconds=0, workers=1)
        result, _, _ = _students(school, master, config)
        self.assertEqual([section.student_ids for section in result.sections], [("S1",), ("S1",), ("S1",)])
        staged, staged_status, _ = _students(school, master, replace(config, staged_placeholders=True))
        self.assertEqual(staged_status, "STAGED_FEASIBLE")
        self.assertEqual([section.student_ids for section in staged.sections], [("S1",), ("S1",), ("S1",)])
        self.assertEqual(evaluate(school, staged).violations, ())
        self.assertEqual(evaluate(school, result).earned_points, 18)
        report = report_satisfaction(school, result)
        self.assertEqual((report.core.earned, report.core.ideal), (1, 1))
        self.assertEqual((report.elective.earned, report.elective.ideal), (6, 5))
        self.assertIn(("1st Choice", "1st Choice"), [group.choices for group in report.annual_choices])

        joint_phases = []
        joint, status = _master(school, master, config, joint_phases=joint_phases)
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual([section.student_ids for section in joint.sections], [("S1",), ("S1",), ("S1",)])
        self.assertEqual(evaluate(school, joint).violations, ())
        joint_report = report_satisfaction(school, joint)
        expected = 10000 * joint_report.overall.earned // joint_report.overall.ideal + 12000
        self.assertEqual(joint_phases[-1].objective, expected)

        class NoSolution:
            def Solve(self, _model):
                return cp_model.UNKNOWN

            def StatusName(self, _status):
                return "UNKNOWN"

        with patch("timetabling.solve._solver", return_value=NoSolution()):
            fallback, _, used_greedy = _students(school, master, config)
        self.assertTrue(used_greedy)
        self.assertEqual([section.student_ids for section in fallback.sections], [("S1",), ("S1",), ("S1",)])
        with patch("timetabling.solve._master", return_value=(master, "FEASIBLE")):
            solved = solve(school, config)
        self.assertEqual((solved.missing_core_requests, solved.elective_shortfall), (0, 0))
        self.assertTrue(solved.checked_requirements_met)

    def test_grade_mismatch_in_one_linked_semester_excludes_the_whole_sequence(self):
        school = repeatable_school()
        a, b = school.tables["course_offerings"]
        fall = {**a, "link_across_semesters": "A", "same_grade_only": True, "grade_level": "9"}
        spring = {**fall, "offering_id": 3, "semester": "Spring", "grade_level": "10"}
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1", "grade_level": "9"},),
            "course_offerings": (fall, b, spring),
            "student_wishes": (*school.tables["student_wishes"],
                               {"student_id": "S1", "semester": "Spring", "course": "A", "wish_priority": 0}),
            "student_semester": (
                school.tables["student_semester"][0],
                {"student_id": "S1", "semester": "Spring", "core_count": 1, "elective_count": 0},
            ),
        })
        master = Solution((
            Section("A1", 1, "Fall", "T1", "R1", "P1"),
            Section("B1", 2, "Fall", "T2", "R2", "P2"),
            Section("B2", 2, "Fall", "T2", "R2", "P3"),
            Section("A2", 3, "Spring", "T1", "R1", "P1"),
        ), teacher_blocks=planning())
        config = SolveConfig(master_seconds=10, student_seconds=5, workers=1)
        student_result, _, _ = _students(school, master, config)
        self.assertEqual((student_result.sections[0].student_ids, student_result.sections[3].student_ids), ((), ()))
        joint_result, status = _master(school, master, config, joint_phases=[])
        self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual((joint_result.sections[0].student_ids, joint_result.sections[3].student_ids), ((), ()))

    def test_nonrepeatable_unlinked_course_cannot_be_taken_in_both_semesters(self):
        school = school_with_requirements()
        a = school.tables["course_offerings"][0]
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"},),
            "course_offerings": (a, {**a, "offering_id": 3, "semester": "Spring"}),
            "student_wishes": (
                {"student_id": "S1", "semester": "Fall", "course": "A", "wish_priority": 0},
                {"student_id": "S1", "semester": "Spring", "course": "A", "wish_priority": 0},
            ),
            "student_semester": (
                {"student_id": "S1", "semester": "Fall", "core_count": 1, "elective_count": 0},
                {"student_id": "S1", "semester": "Spring", "core_count": 1, "elective_count": 0},
            ),
        })
        master = Solution((
            Section("fall", 1, "Fall", "T1", "R1", "P1"),
            Section("spring", 3, "Spring", "T1", "R1", "P1"),
        ), teacher_blocks=planning())
        assigned, _, _ = _students(school, master, SolveConfig(student_seconds=5, workers=1))
        self.assertEqual(sum("S1" in section.student_ids for section in assigned.sections), 1)
        self.assertEqual(evaluate(school, assigned).violations, ())
        baseline = construct(school).solution
        self.assertEqual(sum("S1" in section.student_ids for section in baseline.sections), 1)
        self.assertNotIn("nonrepeatable_course", {issue.code for issue in evaluate(school, baseline).violations})

    def test_unrequested_repeatable_course_fills_empty_period(self):
        school = repeatable_school()
        a, b = school.tables["course_offerings"]
        filler = {**b, "offering_id": 3, "course": "Library", "sections_min": 1,
                  "sections_expected": 1, "sections_max": 1}
        school = replace(school, tables={**school.tables, "course_offerings": (a, b, filler)})
        master = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1"),
            Section("B1", 2, "Fall", "T2", "R2", "P2"),
            Section("B2", 2, "Fall", "T2", "R2", "P3"),
            Section("Library", 3, "Fall", "T2", "R2", "P4"),
        ), teacher_blocks=planning())
        assigned, _, _ = _students(school, master, SolveConfig(student_seconds=5, workers=1))
        self.assertEqual(assigned.sections[3].student_ids, ("S1",))
        self.assertNotIn(UnfilledPeriod("S1", "Fall", "P4"), assigned.unfilled_periods)

    def test_any_records_and_requirement_shortfalls_are_independently_reported(self):
        school = school_with_requirements()
        solution = construct(school).solution
        assessment = evaluate(school, solution)
        self.assertEqual(assessment.record_issues, ())
        assert assessment.requirements is not None
        self.assertEqual((assessment.requirements.missing_core_requests, assessment.requirements.core_shortfall), (1, 1))
        self.assertNotIn("Student core/elective requirements", assessment.unchecked_rules)
        first = solution.unfilled_periods[0]
        occupied = next(section for section in solution.sections if section.student_ids)
        assert occupied.period is not None
        bad = replace(solution, unfilled_periods=(
            *solution.unfilled_periods[1:], solution.unfilled_periods[1],
            UnfilledPeriod(occupied.student_ids[0], occupied.semester, occupied.period),
        ))
        self.assertEqual(
            {issue.code for issue in evaluate(school, bad).record_issues},
            {"missing_any_record", "duplicate_any_record", "extra_any_record"},
        )
        self.assertNotEqual(first, solution.unfilled_periods[1])

    def test_grade_restrictions_apply_to_construction_and_student_solver(self):
        school = school_with_requirements()
        a, b = school.tables["course_offerings"]
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1", "grade_level": "9"}, {"student_id": "S2", "grade_level": "10"}),
            "course_offerings": (
                {**a, "same_grade_only": True, "grade_level": "9"},
                {**b, "same_grade_only": True, "grade_level": None},
            ),
        })
        built = construct(school).solution
        self.assertEqual(next(section for section in built.sections if section.offering_id == 1).student_ids, ("S1",))
        master = Solution((
            Section("A", 1, "Fall", "T1", "R1", "P1"),
            Section("B", 2, "Fall", "T2", "R2", "P2"),
        ))
        result, _, _ = _students(school, master, SolveConfig(student_seconds=5, workers=1))
        self.assertEqual(result.sections[0].student_ids, ("S1",))
        self.assertEqual(result.sections[1].student_ids, ("S1",))
        invalid = replace(master, sections=(replace(master.sections[0], student_ids=("S2",)), master.sections[1]))
        self.assertIn("student_grade_restricted", {issue.code for issue in evaluate(school, invalid).violations})

        unrestricted = replace(school, tables={
            **school.tables,
            "course_offerings": ({**a, "same_grade_only": False, "grade_level": "9"}, b),
        })
        allowed, _, _ = _students(unrestricted, master, SolveConfig(student_seconds=5, workers=1))
        self.assertEqual(len(allowed.sections[0].student_ids), 1)
        self.assertNotIn("student_grade_restricted", {
            issue.code for issue in evaluate(unrestricted, invalid).violations
        })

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
            "wishes": school.tables["wishes"],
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
            "placement", "core_requests", "core_shortfall",
            "minimum_student_elective", "students_at_previous_minimum", "mean_student_elective",
            "elective_shortfall", "filled_student_periods", "wish_points", "balanced_satisfaction_basis_points",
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

        one_student = replace(multi_school, tables={
            **multi_school.tables,
            "students": ({"student_id": "S1"},),
            "student_wishes": tuple(row for row in multi_school.tables["student_wishes"] if row["student_id"] == "S1"),
            "student_semester": tuple(row for row in multi_school.tables["student_semester"]
                                      if row["student_id"] == "S1"),
        })
        separated = replace(multi_initial, sections=tuple(
            replace(section, period="P2") if section.teacher == "T2" else section
            for section in multi_initial.sections
        ))
        assigned, _, _ = _students(one_student, separated, SolveConfig(student_seconds=5, workers=1))
        self.assertEqual([sum("S1" in section.student_ids for section in assigned.sections[i:i + 2])
                          for i in (0, 2)], [1, 1])
        one_joint, _ = _master(
            one_student, separated, SolveConfig(master_seconds=10, workers=1), joint_phases=[]
        )
        self.assertEqual([sum("S1" in section.student_ids for section in one_joint.sections[i:i + 2])
                          for i in (0, 2)], [1, 1])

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
        self.assertEqual(protected_result.sections[1].student_ids, ("S2",))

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
                       {"joint_courses": -1}, {"joint_courses": True},
                       {"joint_resource_courses": -1}, {"joint_resource_courses": True},
                       {"joint_rounds": 0}, {"joint_rounds": True}, {"joint_students": 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                SolveConfig(**kwargs)
        with self.assertRaises(TypeError):
            SolveConfig(staged_placeholders=1)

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
                school.tables["wishes"][2],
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
            "student_semester": tuple(row for row in school.tables["student_semester"] if row["semester"] == "Fall"),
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
