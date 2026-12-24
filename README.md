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

The separate `school-timetabling` package provides an input adapter and solution data structures. It does not yet
create schedules. For example:

```python
from timetabling import load_workbook

school = load_workbook("data/raw/demo_one_year/Demo One Year.xlsx")
print(school.tables["course_offerings"])
```

`load_workbook` raises a validation error for invalid workbooks; `school.warnings` preserves validator warnings.
The adapter snapshots validated tables as read-only rows and does not change the validator used by the website.
Run its synthetic tests with `python -m unittest discover -s packages/timetabling/tests`.
