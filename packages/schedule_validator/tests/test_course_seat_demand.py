"""Tests for probability-weighted seat demand."""

from types import SimpleNamespace

import pandas as pd
import pytest

from schedule_validator import validate_frames
from schedule_validator.semantic.capacity_feasibility_rules import CapacityFeasibilityRules


def _rules(requests, *, courses=None, probabilities=None, seats=1):
    courses = courses or [
        {"course": "Art", "semester": "Fall", "sections_max": 1},
    ]
    probabilities = probabilities or [
        {"wish_priority": 0, "wish_probability": 1.0},
        {"wish_priority": 1, "wish_probability": 0.75},
        {"wish_priority": 4, "wish_probability": 0.05},
    ]
    context = SimpleNamespace(
        courses=pd.DataFrame(courses),
        student_wishes=pd.DataFrame(requests, columns=["student_id", "course", "semester", "wish_priority"]),
        wishes=pd.DataFrame(probabilities),
        dims=SimpleNamespace(room_seats_max=[seats], possible_room_idxs=[[1] for _ in courses]),
    )
    return CapacityFeasibilityRules(context)


def test_weighted_requests_use_priorities_and_ignore_nonrequesting_students():
    rules = _rules(
        [
            ("S1", "Art", "Fall", 1),
            ("S2", "Art", "Fall", 4),
            ("S3", "Art", "Fall", 4),
            ("S4", "Art", "Fall", 4),
            ("S5", "Art", "Fall", 4),
        ]
    )
    assert rules.course_seat_demand() == []


def test_weighted_demand_over_capacity_reports_raw_and_weighted_requests():
    rules = _rules(
        [("S1", "Art", "Fall", 0), ("S2", "Art", "Fall", 4)]
    )
    assert rules.course_seat_demand() == [
        "Course 1 'Art' in semester 'Fall' has 2 student requests "
        "(1.05 probability-weighted seats) but at most 1 sections * room_seats_max 1 = 1 seats"
    ]


def test_exact_capacity_does_not_warn_from_floating_point_error():
    requests = [(f"S{i}", "Art", "Fall", 4) for i in range(20)]
    assert _rules(requests).course_seat_demand() == []


def test_no_wishes_produces_no_demand():
    assert _rules([]).course_seat_demand() == []


def test_courses_are_checked_per_semester_including_required_wishes():
    rules = _rules(
        [
            ("S1", "Art", "Fall", 0),
            ("S2", "Art", "Fall", 4),
            ("S1", "Art", "Spring", 0),
        ],
        courses=[
            {"course": "Art", "semester": "Fall", "sections_max": 1},
            {"course": "Art", "semester": "Spring", "sections_max": 1},
        ],
    )
    messages = rules.course_seat_demand()
    assert len(messages) == 1
    assert "semester 'Fall'" in messages[0]
    assert "1.05 probability-weighted seats" in messages[0]


def test_zero_sections_provides_no_seats():
    rules = _rules(
        [("S1", "Art", "Fall", 0)],
        courses=[{"course": "Art", "semester": "Fall", "sections_max": 0}],
    )
    assert "0 sections * room_seats_max 1 = 0 seats" in rules.course_seat_demand()[0]


@pytest.mark.parametrize("probability", [None, -0.1, 1.1, float("inf")])
def test_invalid_probability_is_not_silently_counted(probability):
    rules = _rules(
        [("S1", "Art", "Fall", 4)],
        probabilities=[{"wish_priority": 4, "wish_probability": probability}],
    )
    with pytest.raises(ValueError, match="wish_probability between 0 and 1"):
        rules.course_seat_demand()


def test_validator_checklist_explains_weighting_and_reports_real_wishes(valid_dfs):
    valid_dfs["room_types"].loc[valid_dfs["room_types"]["room_type"] == "Standard", "seats_max"] = 1
    valid_dfs["courses"].loc[valid_dfs["courses"]["course"] == "MATH101", "sections_expected"] = 1
    valid_dfs["courses"].loc[valid_dfs["courses"]["course"] == "MATH101", "sections_max"] = 1

    report = validate_frames(valid_dfs)
    check = report.check("capacity:course_seat_demand")
    assert report.ok, report.to_text()
    assert "wish probability: 5% = 0.05 seats" in check.title
    assert check.status == "warning"
    assert any("MATH101" in issue.message and "1.75 probability-weighted seats" in issue.message
               for issue in report.issues_for(check.check_id))


def test_validator_surfaces_invalid_probability(valid_dfs):
    valid_dfs["wishes"].loc[valid_dfs["wishes"]["wish_priority"] == 1, "wish_probability"] = 1.5
    report = validate_frames(valid_dfs)
    messages = [issue.message for issue in report.issues_for("capacity:course_seat_demand")]
    assert len(messages) == 1
    assert "This check could not run" in messages[0]
    assert "wish_probability between 0 and 1" in messages[0]
