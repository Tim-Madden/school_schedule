"""Necessary-condition checks for the 1c master scheduler."""

from itertools import product
from types import SimpleNamespace

import pandas as pd
import pytest

from schedule_validator import validate_frames
from schedule_validator.semantic.master_feasibility import MASTER_RULES, MasterFeasibilityChecks, _teacher_flow


def _checks(
    offerings,
    preferences,
    *,
    teacher_max=(2, 2),
    rooms=(("R1", "Lab"), ("R2", "Lab")),
    periods=("P1", "P2", "P3"),
    teacher_blocks=(),
    room_blocks=(),
    room_preferences=None,
):
    offerings_frame = pd.DataFrame(
        offerings, columns=["course", "semester", "room_type", "sections_expected", "sections_max",
                            "link_across_semesters"]
    )
    teacher_frame = pd.DataFrame(preferences, columns=["teacher", "course", "teacher_course_score"])
    if room_preferences is None:
        room_preferences = [
            (teacher, course, room, 1)
            for teacher, course, score in preferences
            for room, _ in rooms
        ]
    dims = SimpleNamespace(
        course_offerings=offerings_frame,
        period_names=list(periods),
        teacher_names=[f"T{i + 1}" for i in range(len(teacher_max))],
        teacher_max=list(teacher_max),
        room_names=[room for room, _ in rooms],
        room_room_types=[kind for _, kind in rooms],
    )
    return MasterFeasibilityChecks(
        SimpleNamespace(
            dims=dims,
            teacher_course_preferences=teacher_frame,
            teacher_room_preferences=pd.DataFrame(
                room_preferences, columns=["teacher", "course", "room", "room_score"]
            ),
            teacher_period_block_preferences=pd.DataFrame(
                teacher_blocks, columns=["teacher", "semester", "period", "preference_description"]
            ),
            room_unavailability=pd.DataFrame(room_blocks, columns=["room", "semester", "period"]),
        )
    )


def test_room_type_capacity_uses_expected_sections_and_available_slots():
    checks = _checks(
        [("A", "Fall", "Lab", 6, 6, None), ("B", "Spring", "Lab", 6, 6, None)],
        [("T1", "A", 1), ("T1", "B", 1)],
        room_blocks=[("R1", "Fall", "P1"), ("R1", "Fall", "P1")],
    )
    messages = checks.room_type_capacity()
    assert len(messages) == 1
    assert "'Fall'" in messages[0] and "6 'Lab' sections" in messages[0]
    assert "5 available room-period slots" in messages[0]


def test_shared_preferred_room_bottleneck_and_added_room_preference():
    kwargs = {
        "offerings": [
            ("A", "Fall", "Lab", 2, 2, None),
            ("B", "Fall", "Lab", 2, 2, None),
            ("A", "Spring", "Lab", 2, 2, None),
            ("B", "Spring", "Lab", 2, 2, None),
        ],
        "preferences": [("T1", "A", 1), ("T2", "B", 1)],
        "room_blocks": [("R1", "Fall", "P1")],
    }
    room_preferences = [("T1", "A", "R1", 1), ("T2", "B", "R1", 1)]
    checks = _checks(**kwargs, room_preferences=room_preferences)

    assert checks.room_type_capacity() == []
    assert checks.teacher_assignment_capacity() == []
    messages = checks.shared_room_period_capacity()
    assert len(messages) == 2
    assert "'Fall'" in messages[0] and "4 fixed 'Lab' sections share only 2" in messages[0]
    assert "shortfall 2" in messages[0] and "A, B" in messages[0] and "Compatible rooms: R1" in messages[0]
    assert "'Spring'" in messages[1] and "shortfall 1" in messages[1]

    checks = _checks(**kwargs, room_preferences=[*room_preferences, ("T2", "B", "R2", 1)])
    assert checks.shared_room_period_capacity() == []


def test_shared_room_capacity_includes_listed_nonpositive_preferences():
    checks = _checks(
        [("A", "Fall", "Lab", 2, 2, None)],
        [("T1", "A", 1), ("T2", "A", 0)],
        room_preferences=[("T1", "A", "R1", 1), ("T1", "A", "R2", 0), ("T2", "A", "R2", 1)],
        teacher_blocks=[("T1", "Fall", "P1", "Required")],
        room_blocks=[("R1", "Fall", "P2"), ("R1", "Fall", "P2")],
    )
    assert checks.shared_room_period_capacity() == []


def test_teacher_assignment_finds_shared_eligibility_bottleneck():
    checks = _checks(
        [("A", "Fall", "Lab", 2, 2, None), ("B", "Fall", "Lab", 2, 2, None)],
        [("T1", "A", 1), ("T1", "B", 1)],
    )
    message = checks.teacher_assignment_capacity()[0]
    assert "4 fixed sections" in message and "capacity 2 (shortfall 2)" in message
    assert "A, B" in message and "T1" in message
    assert checks.offering_teacher_capacity() == []


def test_teacher_flow_can_reassign_and_reuses_capacity_per_semester():
    checks = _checks(
        [("A", "Fall", "Lab", 2, 2, None), ("B", "Fall", "Lab", 2, 2, None),
         ("A", "Spring", "Lab", 2, 2, None)],
        [("T1", "A", 1), ("T2", "A", 1), ("T1", "B", 1)],
    )
    assert checks.teacher_assignment_capacity() == []


def test_teacher_flow_matches_exhaustive_small_assignments():
    for demands in product(range(3), repeat=2):
        for masks in product(range(4), repeat=2):
            eligible = [[teacher for teacher in range(2) if mask & (1 << teacher)] for mask in masks]
            for capacities in product(range(3), repeat=2):
                units = [eligible[i] for i, count in enumerate(demands) for _ in range(count)]
                best = 0
                for assignment in product(*[[-1, *options] for options in units]):
                    if all(assignment.count(t) <= capacities[t] for t in range(2)):
                        best = max(best, sum(t >= 0 for t in assignment))
                actual, cut_offerings, cut_teachers = _teacher_flow(list(demands), eligible, list(capacities))
                assert actual == best
                if actual < sum(demands):
                    assert sum(demands[i] for i in cut_offerings) - sum(
                        capacities[i] for i in cut_teachers
                    ) == sum(demands) - actual
                    assert all(t in cut_teachers for i in cut_offerings for t in eligible[i])


def test_offering_with_zero_course_preference_is_eligible():
    checks = _checks(
        [("A", "Fall", "Lab", 1, 1, None), ("B", "Fall", "Lab", 0, 0, None)],
        [("T1", "A", 0)],
    )
    messages = checks.offerings_without_willing_teachers()
    assert messages == []


def test_offering_teacher_capacity_accounts_for_planning_and_required_blocks():
    checks = _checks(
        [("A", "Fall", "Lab", 3, 3, None)],
        [("T1", "A", 1)],
        teacher_max=(3,),
        teacher_blocks=[("T1", "Fall", "P1", "Required")],
    )
    assert "at most 2" in checks.offering_teacher_capacity()[0]
    assert checks._teacher_capacity("Fall", 0) == 2


def test_teacher_room_period_requires_listed_room_and_common_availability():
    checks = _checks(
        [("A", "Fall", "Lab", 1, 1, None)],
        [("T1", "A", 1)],
        rooms=(("R1", "Lab"),),
        teacher_blocks=[("T1", "Fall", "P1", "Required"), ("T1", "Fall", "P2", "Required")],
        room_blocks=[("R1", "Fall", "P3")],
    )
    assert len(checks.offering_teacher_room_periods()) == 1
    checks = _checks(
        [("A", "Fall", "Lab", 1, 1, None)], [("T1", "A", 1)],
        rooms=(("R1", "Lab"),), room_preferences=[("T1", "A", "R1", 0)],
    )
    assert checks.offering_teacher_room_periods() == []


def test_offering_room_capacity_accounts_for_room_unavailability():
    checks = _checks(
        [("A", "Fall", "Lab", 3, 3, None)],
        [("T1", "A", 1)],
        rooms=(("R1", "Lab"),),
        room_blocks=[("R1", "Fall", "P1")],
    )
    assert "only 2 available room-period slots" in checks.offering_room_capacity()[0]


def test_no_matching_room_is_reported_without_claiming_master_infeasibility():
    checks = _checks(
        [("A", "Fall", "Other", 1, 1, None)],
        [("T1", "A", 1)],
    )
    assert checks.room_type_capacity() == []
    assert checks.offering_room_capacity() == []
    assert checks.shared_room_period_capacity() == []
    assert "permits it to be scheduled without a room" in checks.offering_teacher_room_periods()[0]


def test_linked_fixed_section_count_mismatch_only_when_link_reaches_extra_section():
    checks = _checks(
        [("A", "Fall", "Lab", 1, 3, "B"), ("B", "Spring", "Lab", 2, 3, None)],
        [("T1", "A", 1), ("T1", "B", 1)],
    )
    assert "1 and 2 fixed sections, but 2 sections are linked" in checks.linked_section_counts()[0]
    checks = _checks(
        [("A", "Fall", "Lab", 1, 1, "B"), ("B", "Spring", "Lab", 2, 2, None)],
        [("T1", "A", 1), ("T1", "B", 1)],
    )
    assert checks.linked_section_counts() == []


def test_new_checks_appear_as_warnings_and_can_be_disabled(valid_dfs):
    report = validate_frames(valid_dfs)
    for name, _ in MASTER_RULES:
        check = report.check(f"capacity:{name}")
        assert check is not None
        assert all("This check could not run" not in issue.message for issue in report.issues_for(check.check_id))
    assert report.check("capacity:teacher_assignment_capacity").status == "warning"
    assert all(issue.severity == "warning" for issue in report.issues_for("capacity:teacher_assignment_capacity"))
    assert validate_frames(valid_dfs, warnings=False).check("capacity:teacher_assignment_capacity") is None


def test_shared_room_capacity_is_reported_as_warning(valid_dfs):
    valid_dfs["teacher_room_preferences"].loc[:, "room"] = "101"
    report = validate_frames(valid_dfs)
    check = report.check("capacity:shared_room_period_capacity")
    assert check.status == "warning"
    issues = report.issues_for(check.check_id)
    assert len(issues) == 1
    assert issues[0].severity == "warning"
    assert "shortfall 3" in issues[0].message
    assert validate_frames(valid_dfs, warnings=False).check(check.check_id) is None


def test_qualified_teachers_need_not_match_their_home_subject(valid_dfs):
    valid_dfs["teachers"].loc[:, "home_subject"] = "English"
    report = validate_frames(valid_dfs)
    assert report.ok, report.to_text()
    assert report.check("rule:assignable_courses").status == "passed"
    assert report.check("capacity:subject_capacity") is None
    assert not report.issues_for("capacity:offerings_without_willing_teachers")


@pytest.mark.parametrize("preference", ["Dislike", "Neutral"])
def test_listed_teacher_is_eligible_regardless_of_preference_score(valid_dfs, preference):
    valid_dfs["teacher_course_preferences"].loc[
        valid_dfs["teacher_course_preferences"]["course"] == "MATH101", "preference_description"
    ] = preference
    report = validate_frames(valid_dfs)
    assert report.check("rule:assignable_courses").status == "passed"


def test_nonpositive_course_preference_still_requires_a_listed_room(valid_dfs):
    valid_dfs["teacher_course_preferences"].loc[0, "preference_description"] = "Dislike"
    valid_dfs["teacher_room_preferences"] = valid_dfs["teacher_room_preferences"].iloc[1:].copy()
    report = validate_frames(valid_dfs, warnings=False)
    assert report.check("coverage:teacher_room_preferences").status == "failed"
