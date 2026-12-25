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

The separate `school-timetabling` package provides an input adapter, a baseline constructor, and an evaluator.
For example:

```python
from timetabling import construct, load_workbook

school = load_workbook("data/raw/demo_one_year/Demo One Year.xlsx")
result = construct(school)
print("Points:", result.evaluation.earned_points)
print("Hard violations:", len(result.evaluation.violations))
print("Unfilled periods:", len(result.solution.unfilled_periods))
```

`load_workbook` raises a validation error for invalid workbooks; `school.warnings` preserves validator warnings.
The adapter snapshots validated tables as read-only rows and does not change the validator used by the website.
Run its synthetic tests with `python -m unittest discover -s packages/timetabling/tests`.

The constructor uses `sections_expected`, listed teacher-course and teacher-room records (regardless of score),
and weighted pairwise wish probabilities to spread conflicting courses. It assigns requested courses in priority
order, records unmet wishes, and marks each unfilled student period as `Any` for counselor review. These are
best-effort assignments, not an optimal schedule.

`timetabling.evaluate(school, solution)` checks section counts, eligibility, workload, capacity, double-bookings,
required teacher blocks, room unavailability, and linked offerings. It totals fulfilled wish weights as
`earned_points`. Linked offerings must have matching teacher-and-period assignments across semesters; rooms can
differ. Sections meet every school day in their assigned period. The result lists violations and `unchecked_rules`:
even when `confirmed_checks_passed` is true, the schedule is not yet certified feasible. Core/elective requirements
and `Any` records are not yet checked.

For trial changes, `TimetableState(school, result.solution)` keeps affected evaluations and student records
up to date. For example:

```python
from timetabling import TimetableState

state = TimetableState(school, result.solution)
section = state.solution.sections[0]
trial = state.move_section(section.section_id, period="Period 2")  # use a period from the workbook
print(state.evaluation.violations, state.evaluation.earned_points)
state.undo(trial)  # or state.accept(trial)
```

`move_section` changes a period and/or room; `swap_sections` swaps both for two sections in the same semester;
`change_teacher` changes a teacher; and `reassign_student` moves a student between sections of the same requested
course and semester. Malformed moves are rejected, but valid trial moves can create hard violations: inspect
`state.evaluation` before accepting them. Undo nested moves in reverse order; accepting requires only one
outstanding move. Violation order can differ from `evaluate`, and its list of unchecked rules still applies.

Try a seeded search from a constructed solution:

```python
from timetabling import SearchConfig, search

improved = search(school, result.solution, SearchConfig(
    algorithm="annealing", seed=7, max_iterations=1000, teacher_weight=1.0,
))
print("Hard violations:", len(improved.evaluation.violations))
print("Student points:", improved.evaluation.earned_points)
print("Teacher points:", improved.teacher_points)
print("Unfilled periods:", len(improved.solution.unfilled_periods))
```

Algorithms are `descent`, `annealing`, `ils`, and `annealing_ils`. The best solution is ranked by fewer confirmed
hard violations, then by `student points + teacher_weight * teacher points`. Teacher points sum the listed
course and room preference scores for each fully placed section; an unlisted pairing contributes no preference
points and is reported as a hard violation. Required constraints earn no bonus. Soft teacher period-block
preferences are not yet scored; required blocks remain hard. Teacher and student scales are not normalized:
`teacher_weight=0` ignores teacher preferences, while larger values permit larger student/teacher tradeoffs.
A higher point total can leave more periods unfilled, so inspect both measures.

The initial solution is retained unless search improves that ranking. Annealing does not accept additional hard
violations; ILS perturbations may temporarily introduce them, but the returned best solution does not sacrifice
hard violations for soft points. The iteration and wall-clock limits bound search; a time limit can be exceeded by
initialization or an individual move. A fixed seed and iteration budget are reproducible when the time limit does
not intervene. `no_sampled_move` means sampling found no move, not that no move exists. These heuristics do not
prove optimality or feasibility, and all evaluator `unchecked_rules` still apply.
