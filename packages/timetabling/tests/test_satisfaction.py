import unittest
from dataclasses import replace

from test_construct import small_school
from timetabling import ChoiceGroup, Section, Solution, TeacherBlock, TimetableState, construct, report_satisfaction


def reporting_school():
    school = small_school()
    tables = dict(school.tables)
    tables["students"] += ({"student_id": "S3"},)
    tables["student_semester"] = tuple(
        {"student_id": student, "semester": semester, "core_count": 0, "elective_count": count}
        for student, fall, spring in (("S1", 1, 1), ("S2", 1, 0), ("S3", 0, 0))
        for semester, count in (("Fall", fall), ("Spring", spring))
    )
    tables["wishes"] = (
        {**tables["wishes"][0], "wish_description": "Core"},
        {**tables["wishes"][1], "wish_description": "1st Choice"},
        {"wish_priority": 2, "wish_description": "2nd Choice", "weight": 2, "wish_probability": 1.0},
        tables["wishes"][2],
    )
    tables["course_preference_scores"] = (
        {"preference_description": "Dislike", "score": -1},
        {"preference_description": "Neutral", "score": 0},
        {"preference_description": "Ideal", "score": 2},
    )
    tables["preference_scores"] = tables["course_preference_scores"] + (
        {"preference_description": "Required", "score": 3},
    )
    tables["teacher_course_preferences"] = tuple(
        {**row, "preference_description": "Dislike" if row["teacher_course_score"] < 0 else "Neutral"}
        for row in tables["teacher_course_preferences"]
    )
    tables["teacher_room_preferences"] = tuple(
        {**row, "preference_description": "Dislike" if row["room_score"] < 0 else "Neutral"}
        for row in tables["teacher_room_preferences"]
    )
    return replace(school, tables=tables)


class SatisfactionTests(unittest.TestCase):
    def test_linked_choices_count_in_both_semesters_and_expand_duplicate_rank_ideal(self):
        school = reporting_school()
        elective = school.tables["course_offerings"][1]
        fall = {**elective, "link_across_semesters": "B"}
        spring = {**fall, "offering_id": 3, "semester": "Spring"}
        other = {**elective, "offering_id": 4, "course": "C", "semester": "Spring"}
        required = {**elective, "offering_id": 5, "course": "D"}
        base_requests = (
            {"student_id": "S1", "semester": "Fall", "course": "B", "wish_priority": 1},
            {"student_id": "S1", "semester": "Spring", "course": "C", "wish_priority": 1},
            {"student_id": "S1", "semester": "Fall", "course": "D", "wish_priority": 0},
        )
        solution = Solution(
            (
                Section("B-fall", 2, "Fall", "T2", "R2", "P2", ("S1",)),
                Section("B-spring", 3, "Spring", "T2", "R2", "P2", ("S1",)),
                Section("C", 4, "Spring", "T1", "R1", "P1", ("S1",)),
                Section("D", 5, "Fall", "T1", "R1", "P1", ("S1",)),
            ),
            teacher_blocks=tuple(
                TeacherBlock(teacher, semester, "P7", "Planning")
                for teacher in ("T1", "T2") for semester in ("Fall", "Spring")
            ),
        )
        for explicit_partner in (False, True):
            with self.subTest(explicit_partner=explicit_partner):
                requests = base_requests + ((
                    {"student_id": "S1", "semester": "Spring", "course": "B", "wish_priority": 2},
                ) if explicit_partner else ())
                data = replace(school, tables={
                    **school.tables,
                    "students": ({"student_id": "S1"},),
                    "student_semester": (
                        {"student_id": "S1", "semester": "Fall", "core_count": 1, "elective_count": 1},
                        {"student_id": "S1", "semester": "Spring", "core_count": 0, "elective_count": 2},
                    ),
                    "student_wishes": requests,
                    "course_offerings": (fall, spring, other, required),
                })
                report = report_satisfaction(data, solution)
                self.assertEqual((report.core.earned, report.core.ideal), (1, 1))
                self.assertEqual((report.elective.earned, report.elective.ideal), (9, 9))
                self.assertEqual(report.annual_choices[0].choices, ("1st Choice",) * 3)
                self.assertEqual(report.evaluation.earned_points, 21)
                self.assertEqual(TimetableState(data, solution).evaluation.earned_points, 21)

    def test_placeholder_counts_in_old_style_denominator_but_earns_no_satisfaction(self):
        school = reporting_school()
        elective = school.tables["course_offerings"][1]
        offerings = tuple(
            {**elective, "offering_id": index, "course": course}
            for index, course in enumerate(("B", "C", "D", "E"), start=1)
        )
        school = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"},),
            "student_semester": tuple(
                {"student_id": "S1", "semester": sem, "core_count": 0, "elective_count": 0}
                for sem in ("Fall", "Spring")
            ),
            "course_offerings": offerings,
            "student_wishes": (
                {"student_id": "S1", "semester": "Fall", "course": "B", "wish_priority": 1},
                {"student_id": "S1", "semester": "Fall", "course": "C", "wish_priority": 2},
            ),
            "wishes": (
                {"wish_priority": 0, "wish_description": "Core", "weight": 100},
                {"wish_priority": 1, "wish_description": "First", "weight": 12},
                {"wish_priority": 2, "wish_description": "Second", "weight": 10},
                {"wish_priority": 3, "wish_description": "Third", "weight": 5},
                {"wish_priority": 99, "wish_description": "Any", "weight": 1},
            ),
        })
        solution = Solution(
            tuple(Section(course, index, "Fall", "T2", "R2", f"P{index}", ("S1",))
                  for index, course in ((1, "B"), (3, "D"), (4, "E"))),
            teacher_blocks=tuple(
                TeacherBlock(teacher, semester, "P7", "Planning")
                for teacher in ("T1", "T2") for semester in ("Fall", "Spring")
            ),
        )
        report = report_satisfaction(school, solution)
        self.assertEqual((report.elective.earned, report.elective.ideal), (12, 27))
        self.assertEqual(report.annual_choices[0].choices, ("First", "Any", "Any"))
        self.assertAlmostEqual(report.lowest_student_elective_percent, 100 * 12 / 27)

    def test_required_negative_incomplete_and_student_fairness(self):
        school = reporting_school()
        preferences = tuple(
            {**row, "preference_description": "Required", "teacher_period_block_score": 0}
            if row["teacher"] == "T1" and row["semester"] == "Fall" else row
            for row in school.tables["teacher_period_block_preferences"]
        ) + tuple(
            {
                "teacher": "T1", "semester": "Fall", "period": period, "block_reason": "Admin",
                "preference_description": description, "teacher_period_block_score": score,
            }
            for period, description, score in (
                ("P2", "Required", 0), ("P3", "Dislike", -1), ("P1", "Positive", 1), ("P4", "Ideal", 2)
            )
        )
        school = replace(school, tables={**school.tables, "teacher_period_block_preferences": preferences})
        blocks = tuple(
            TeacherBlock(teacher, semester, "P7", "Planning")
            for teacher in ("T1", "T2") for semester in ("Fall", "Spring")
        ) + (
            TeacherBlock("T1", "Fall", "P2", "Admin"),
            TeacherBlock("T1", "Fall", "P3", "Admin"),
            TeacherBlock("T1", "Fall", "P4", "Admin"),
        )
        solution = Solution(
            (
                Section("A", 1, "Fall", "T1", "R1", "P1", ("S1",)),
                Section("B", 2, "Fall", "T2", "R2", "P2", ("S1",)),
            ),
            teacher_blocks=blocks,
        )
        report = report_satisfaction(school, solution)
        self.assertEqual((report.course.earned, report.course.ideal, report.course.percent), (-1, 4, -25))
        self.assertEqual((report.room.earned, report.room.ideal), (-1, 4))
        self.assertEqual((report.plan_admin.earned, report.plan_admin.ideal), (13, 18))
        self.assertEqual((report.overall.earned, report.overall.ideal), (11, 26))
        self.assertEqual((report.core.earned, report.core.ideal), (1, 2))
        self.assertEqual((report.elective.earned, report.elective.ideal), (3, 3))
        self.assertAlmostEqual(report.elective_standard_deviation, 47.1404520791)
        self.assertEqual(report.lowest_student_elective_percent, 0)
        self.assertEqual(report.no_elective_requirement_students, 2)
        self.assertEqual(sum(group.population_percent for group in report.annual_choices), 100)
        self.assertEqual(report.annual_choices[0].choices, ())
        self.assertEqual(report.annual_choices[0].average_satisfaction_percent, 0)
        self.assertIn("Quality: 33.3%", report.to_text())
        self.assertIn("Fairness: 0.0%", report.to_text())
        self.assertEqual(report.median_student_elective_percent, 0)
        self.assertIn("80% Spread: 0% --> 0% <-- 80%", report.to_text())
        rounded = replace(report, elective_spread_lower=61.4, elective_spread_upper=81.8)
        self.assertIn("80% Spread: 61% --> 0% <-- 82%", rounded.to_text())
        negative = replace(report, elective_spread_lower=-2.5, elective_spread_upper=-0.1)
        self.assertIn("80% Spread: -3% --> 0% <-- 0%", negative.to_text())
        narrower = report_satisfaction(school, solution, spread_coverage_percent=50)
        self.assertIn("50% Spread: 0% --> 0% <-- 50%", narrower.to_text())
        full = report_satisfaction(school, solution, spread_coverage_percent=100)
        self.assertIn("100% Spread: 0% --> 0% <-- 100%", full.to_text())
        fractional = report_satisfaction(school, solution, spread_coverage_percent=80.5)
        self.assertIn("81% Spread: 0% --> 0% <-- 81%", fractional.to_text())
        self.assertNotIn("Elective Course Satisfaction:", report.to_text())
        self.assertIn("1st Choice", report.to_text())
        self.assertIn("Checked hard violations", report.to_text())

        missing_required = replace(solution, teacher_blocks=tuple(block for block in blocks if block.period != "P2"))
        missing_report = report_satisfaction(school, missing_required)
        self.assertEqual((missing_report.plan_admin.earned, missing_report.plan_admin.ideal), (10, 18))
        self.assertTrue(missing_report.evaluation.violations)

        unplaced = replace(solution, sections=(replace(solution.sections[0], period=None), solution.sections[1]))
        report = report_satisfaction(school, unplaced)
        self.assertEqual(report.course.earned, 0)
        self.assertEqual(report.core.earned, 0)
        self.assertTrue(report.evaluation.violations)

    def test_histogram_shows_six_groups_then_other(self):
        school = reporting_school()
        students = tuple({"student_id": f"S{i}"} for i in range(8))
        tables = dict(school.tables)
        tables["students"] = students
        tables["student_semester"] = tuple(
            {"student_id": student["student_id"], "semester": semester, "core_count": 0,
             "elective_count": int(semester == "Fall")}
            for student in students for semester in ("Fall", "Spring")
        )
        tables["wishes"] = tuple(
            {"wish_priority": rank, "wish_description": f"Choice {rank}", "weight": 13 - rank}
            for rank in range(1, 8)
        ) + ({"wish_priority": 99, "wish_description": "Any", "weight": 1},)
        tables["course_offerings"] = tuple(
            {**tables["course_offerings"][1], "offering_id": rank, "course": f"C{rank}"}
            for rank in range(1, 8)
        )
        tables["student_wishes"] = tuple(
            {"student_id": f"S{rank}", "semester": "Fall", "course": f"C{rank}", "wish_priority": rank}
            for rank in range(1, 8)
        )
        sections = tuple(
            Section(f"C{rank}", rank, "Fall", "T1", "R1", f"P{rank}", (f"S{rank}",))
            for rank in range(1, 8)
        )
        blocks = tuple(
            TeacherBlock(teacher, semester, "P7", "Planning")
            for teacher in ("T1", "T2") for semester in ("Fall", "Spring")
        )
        report = report_satisfaction(replace(school, tables=tables), Solution(sections, teacher_blocks=blocks))
        self.assertEqual(len(report.annual_choices), 7)
        self.assertIsNone(report.annual_choices[-1].choices)
        self.assertEqual(report.annual_choices[-1].students, 2)
        self.assertEqual(report.annual_choices[-1].population_percent, 25)
        self.assertAlmostEqual(report.annual_choices[-1].average_satisfaction_percent, 100 * 6.5 / 12)
        self.assertAlmostEqual(report.median_student_elective_percent, 100 * 8.5 / 12)
        self.assertIn("--> 71% <--", report.to_text())
        lines = report.to_text().splitlines()
        histogram_lines = []
        for group in report.annual_choices:
            label = ", ".join(group.choices) if group.choices is not None else "Other"
            if not label:
                label = "No electives received"
            histogram_lines.append(next(line for line in lines if line.endswith("  " + label)))
        self.assertEqual(len({line.index("#") for line in histogram_lines}), 1)
        self.assertEqual(len({line.rindex("  ") for line in histogram_lines}), 1)
        labels = ["Choice 1", "Choice 2", "Choice 3", "Choice 4", "Choice 5", "Other", "No electives received"]
        positions = [next(index for index, line in enumerate(lines) if line.endswith("  " + label)) for label in labels]
        self.assertEqual(positions, sorted(positions))

        with_missing_average = replace(report, annual_choices=(
            ChoiceGroup(("Missing",), 1, 25, None),
            ChoiceGroup(("Negative",), 1, 25, -5),
            ChoiceGroup(("Zero",), 1, 25, 0),
        ))
        text = with_missing_average.to_text()
        self.assertLess(text.index("  Zero"), text.index("  Negative"))
        self.assertLess(text.index("  Negative"), text.index("  Missing"))

    def test_students_without_electives_have_zero_fairness_scores(self):
        school = reporting_school()
        requirements = tuple({**row, "elective_count": 0} for row in school.tables["student_semester"])
        school = replace(school, tables={
            **school.tables, "student_semester": requirements,
            "student_wishes": tuple(row for row in school.tables["student_wishes"] if row["wish_priority"] == 0),
        })
        report = report_satisfaction(school, construct(school).solution)
        self.assertIsNone(report.elective.percent)
        self.assertEqual(report.elective_standard_deviation, 0)
        self.assertIn("80% Spread: 0% --> 0% <-- 0%", report.to_text())
        self.assertEqual(report.lowest_student_elective_percent, 0)
        self.assertEqual(report.no_elective_requirement_students, 3)
        self.assertTrue(all(group.average_satisfaction_percent == 0 for group in report.annual_choices))

    def test_spread_for_empty_and_single_student_populations(self):
        school = reporting_school()
        empty = replace(school, tables={
            **school.tables, "students": (), "student_semester": (), "student_wishes": (),
        })
        report = report_satisfaction(empty, Solution(teacher_blocks=()))
        self.assertIn("80% Spread: N/A --> N/A <-- N/A", report.to_text())
        self.assertIsNone(report.elective_spread_lower)
        self.assertIsNone(report.elective_spread_upper)

        one = replace(school, tables={
            **school.tables,
            "students": ({"student_id": "S1"},),
            "student_semester": tuple(row for row in school.tables["student_semester"] if row["student_id"] == "S1"),
            "student_wishes": tuple(row for row in school.tables["student_wishes"] if row["student_id"] == "S1"),
        })
        report = report_satisfaction(one, construct(one).solution)
        self.assertEqual(report.elective_spread_lower, report.mean_student_elective_percent)
        self.assertEqual(report.elective_spread_upper, report.mean_student_elective_percent)
        self.assertEqual(report.median_student_elective_percent, report.mean_student_elective_percent)

    def test_invalid_spread_coverage_is_rejected(self):
        school = reporting_school()
        solution = construct(school).solution
        for value in (0, -1, 101, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "spread coverage"):
                report_satisfaction(school, solution, spread_coverage_percent=value)
        with self.assertRaisesRegex(TypeError, "spread coverage"):
            report_satisfaction(school, solution, spread_coverage_percent=True)

    def test_histogram_combines_and_sorts_choices_across_semesters(self):
        school = reporting_school()
        offering = {**school.tables["course_offerings"][1], "offering_id": 3, "semester": "Spring"}
        request = {"student_id": "S1", "semester": "Spring", "course": "B", "wish_priority": 2}
        school = replace(
            school,
            tables={
                **school.tables,
                "course_offerings": school.tables["course_offerings"] + (offering,),
                "student_wishes": school.tables["student_wishes"] + (request,),
            },
        )
        blocks = tuple(
            TeacherBlock(teacher, semester, "P7", "Planning")
            for teacher in ("T1", "T2") for semester in ("Fall", "Spring")
        )
        solution = Solution(
            (
                Section("spring", 3, "Spring", "T2", "R2", "P1", ("S1",)),
                Section("fall", 2, "Fall", "T2", "R2", "P1", ("S1",)),
            ),
            teacher_blocks=blocks,
        )
        report = report_satisfaction(school, solution)
        group = next(group for group in report.annual_choices if group.choices == ("1st Choice", "2nd Choice"))
        self.assertEqual(group.students, 1)
        self.assertAlmostEqual(group.average_satisfaction_percent, 100 * 5 / 6)

    def test_selected_required_room_scores_three_out_of_three(self):
        school = reporting_school()
        rooms = (
            {**school.tables["teacher_room_preferences"][0], "preference_description": "Required", "room_score": 3},
            school.tables["teacher_room_preferences"][1],
        )
        school = replace(school, tables={**school.tables, "teacher_room_preferences": rooms})
        report = report_satisfaction(school, construct(school).solution)
        self.assertEqual((report.room.earned, report.room.ideal), (3, 5))

    def test_rejects_missing_blocks_and_incomplete_requirements(self):
        school = reporting_school()
        with self.assertRaisesRegex(ValueError, "explicit teacher blocks"):
            report_satisfaction(school, Solution())
        incomplete = replace(school, tables={**school.tables, "student_semester": school.tables["student_semester"][:-1]})
        with self.assertRaisesRegex(ValueError, "exactly one row"):
            report_satisfaction(incomplete, construct(school).solution)


if __name__ == "__main__":
    unittest.main()
