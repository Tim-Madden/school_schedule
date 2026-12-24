# Goal Solve

## Set up environment

```console
conda create -n goal_solve_env python=3.11 -y
conda activate goal_solve_env
conda install pandas openpyxl -y
conda install -c conda-forge pandera -y
pip install -e packages/schedule_validator --no-deps
pip install -e packages/timetabling --no-deps
```

Run `python driver.py` to read and validate the demo workbook.

The separate `school-timetabling` package provides an input adapter, solution data structures, and an evaluator.
It does not yet create schedules. For example:

```python
from timetabling import load_workbook

school = load_workbook("data/raw/demo_one_year/Demo One Year.xlsx")
print(school.tables["course_offerings"])
```

`load_workbook` raises a validation error for invalid workbooks; `school.warnings` preserves validator warnings.
The adapter snapshots validated tables as read-only rows and does not change the validator used by the website.
Run its synthetic tests with `python -m unittest discover -s packages/timetabling/tests`.

`timetabling.evaluate(school, solution)` checks section counts, capacity, double-bookings, required teacher blocks,
room unavailability, and explicitly linked offerings. Linked offerings must have matching teacher-and-period
assignments across semesters; rooms can differ. Sections are assumed to meet every school day in their assigned
period. The result lists violations and `unchecked_rules`: even when `confirmed_checks_passed` is true, the schedule
is not yet certified feasible. Student requirements are not yet checked.
