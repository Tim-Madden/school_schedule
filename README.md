# Goal Solve

## Set up environment

```console
conda create -n goal_solve_env python=3.11 -y
conda activate goal_solve_env
conda install pandas openpyxl -y
conda install -c conda-forge pandera -y
pip install -e packages/schedule_validator --no-deps
pip install -e packages/timetabling
```

Run `python driver.py` to read and validate the demo workbook.

Run a two-phase solve with:

```powershell
python driver.py --solve --master-seconds 60 --student-seconds 30 --feedback-rounds 1 --feedback-seconds 30 --joint-seconds 30 --seed 0 --workers 8 --output data\solution.json
```

The master phase uses OR-Tools CP-SAT to place sections, linked offerings, and explicit teacher planning blocks.
It first minimizes unplaced sections and linked-offering mismatches, then uses remaining master time to reduce
potential core-course clashes. It assigns optional Admin blocks wherever free. The student phase assigns
requested courses subject to period and room-capacity limits, prioritizing the number of priority-0 core requests
fulfilled, then minimum core/elective counts, then wish points. These are separate optimization stages, with
per-stage status and bounds. Each later stage preserves at least the best core-request count already found; the
wish stage also preserves the best combined requirement shortfall. If a stage times out without proving optimality,
later results and bounds are conditional on that incumbent and do not prove the overall priorities optimal.
Core requests are highly prioritized rather than making it impossible to return an incomplete schedule. Required
counts are treated as minimums; additional requested electives can be assigned. Empty periods remain `Any` for
counselor review.

When core requests or student requirements remain unmet, the optional feedback phase uses aggregate course-period
conflicts to try a revised master schedule and student assignment. It targets missing core requests first when
their eligible sections have conflicts, then elective shortfalls when no such core conflicts are found. Linked
core courses are considered across their semesters. Previously fulfilled core requests are protected, and only
a strictly better checked result is retained. It cannot resolve every shortfall, such as a lack of capacity.
`--feedback-rounds 0` disables this phase; `--feedback-seconds` is a shared budget for all feedback rounds.
The reported feedback status and counts indicate why it stopped and whether a trial was retained.

The joint phase models section placements and actual student assignments together. After placement, it
prioritizes fulfilled core requests and core shortfalls. It then maximizes the lowest annual student elective
satisfaction, minimizes the number at or below the previous minimum, and maximizes mean annual student
satisfaction. It next minimizes elective shortfalls and `Any` periods and, as a final tie-breaker, maximizes an equal-weight sum of
aggregate elective and overall teacher satisfaction, truncated to hundredths of a percentage point. Students
without an elective ideal are excluded from the fairness objectives. Existing fulfilled core requests are
protected; linked student enrollments remain together. A trial is retained only if it improves these priorities.
`--joint-balanced-only` selects the previous aggregate-only policy for comparison.

By default, the joint phase tries up to three student-centered neighborhoods within the shared `--joint-seconds`
budget. Each targets up to 20 students with unmet requests or requirements and moves up to six course-semesters,
including requested courses and their blockers. Linked offerings are added as needed, so the actual count can be
larger. Other placements and other students' enrollments stay fixed. Rounds rotate through affected students and
retain only an improving solution. Students enrolled in selected courses are also unlocked so they can be
reassigned within the selected courses; their other enrollments stay fixed. `--joint-rounds`, `--joint-students`,
and `--joint-courses` set the round, initial target-student, and course limits.
In fairness mode, `--joint-resource-courses 10` additionally unlocks up to ten course-semesters sharing
teachers or rooms with the selected courses, plus their linked partners. Their students are also unlocked.
This optional larger neighborhood can improve fairness but takes longer and can worsen other metrics.
`--joint-courses 0` runs one unrestricted joint solve, and `--joint-seconds 0` disables joint optimization.
Unrestricted models can be much larger and may not find an improvement within the time budget.
The selection prioritizes missing core requests and low annual elective satisfaction. Elective shortfalls,
the number of `Any` periods, and teacher satisfaction can worsen when a higher-priority metric improves.

The command reports objective values and bounds for the individual solver trials; unavailable values are shown as
`None`. These numbers describe the stated model and objective, not necessarily the returned solution if a
baseline or greedy fallback was retained. Later joint phases fix the best value found for each earlier priority;
their bounds are conditional on those values, the placement objective, protected core requests, and any
neighborhood restriction. An `OPTIMAL` status therefore does not prove that the entire school schedule is
globally optimal. The combined satisfaction objective is the sum of the two percentages in hundredths of a
percentage point: for example, 17000 represents 85% + 85%.
The fairness phase objectives use an instance-dependent integer scale; their raw values are not percentages.
Minimum-score comparisons distinguish the represented individual ratios exactly; the mean objective uses the
sum of scaled integer ratios and can differ slightly from the unrounded mean.

The command reports checked violations, missing core requests, requirement shortfalls, unfilled periods, Any record inconsistencies, phase
statuses, satisfaction, and unchecked rules. Exit code 0 means the currently checked constraints and student
requirements are met and Any records are consistent; 2 means the returned best-effort schedule is incomplete;
1 indicates an input or dependency error. This is not a certificate of full feasibility: the listed
`unchecked_rules` still apply. A timeout or incomplete result does not prove infeasibility.
`--output` is optional and writes a new JSON file, including the complete section assignments, student IDs,
unmet requests, teacher blocks, metrics, and solver settings. It will not overwrite an existing file. Treat this
file as sensitive student data and store it securely; do not commit it. The example uses the Git-ignored data folder.

Time budgets limit solver search and master model construction, not workbook validation or all preprocessing;
individual model-building or evaluation steps can overrun a phase or feedback deadline.
Wall-clock timings report baseline construction, the initial master and student phases, feedback, joint
optimization, and total solve time (including evaluation and other overhead). Disabled phases are shown as
disabled and recorded as `null` in the output JSON. `SolveResult.timings` exposes these values in seconds;
the JSON export includes them. The command also prints elapsed time from its main entry through report
generation and output, including imports, workbook validation, and JSON writing, but excluding Python startup.
Increase them when needed; no minimum runtime or solution quality is guaranteed. Phase statuses describe the
constraint solver's result. If it finds no student assignment within its budget, a deterministic greedy
assignment is returned instead; the better baseline is retained if the new result is worse. Core-clash estimates
group students with identical core requests, while student assignments use sparse eligible student-section pairs.
Linked sections share an enrollment decision: a student must request every linked semester and is assigned to
matching sections together, or to none of them.
Students may enroll only in requested courses. A course restricts enrollment by grade only when
`same_grade_only` is true and the course specifies a grade. A non-repeatable course may be taken once per year;
a linked semester sequence counts as one enrollment. Requested repeatable courses can be taken in multiple
sections, including in the same semester. Each such section earns its wish points and counts toward the
corresponding requirement. Section minimums and maximums govern school-wide offerings, not per-student repeat caps.
Unrequested fillers are not assigned automatically; counselors can address `Any` periods.
With multiple workers, a fixed seed does not guarantee identical results. The Python API provides the same result:

```python
from timetabling import SolveConfig, load_workbook, solve

school = load_workbook(r"data\raw\demo_one_year\Demo One Year.xlsx")
result = solve(school, SolveConfig(master_seconds=60, student_seconds=30, seed=0))
print(result.checked_requirements_met, result.missing_core_requests, result.elective_shortfall)
```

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
and weighted pairwise wish probabilities to spread conflicting courses. It reserves one explicit Planning block
per teacher and semester and all Required blocks, then assigns each optional Admin preference when its period
is free. It assigns requested courses in priority order, records unmet wishes, and marks each unfilled student
period as `Any` for counselor review. These are best-effort assignments, not an optimal schedule.

`timetabling.evaluate(school, solution)` checks section counts, teacher, room and student eligibility, course
repeatability, workload, capacity, double-bookings, required teacher blocks, explicit planning assignments, room
unavailability, and linked offerings. It totals fulfilled wish weights as `earned_points`. Linked offerings must
have matching teacher-and-period assignments across semesters; rooms can differ. Sections meet every school day
in their assigned period.

The evaluator reports missing, duplicate, and extra `Any` records separately in `record_issues`; an accurately
recorded unfilled period is not a hard violation. When student-semester requirements are available,
`requirements` reports missing core requests and core/elective shortfalls. Shortfalls do not prevent returning an
incomplete schedule. `confirmed_checks_passed` reflects hard violations only, not record issues or shortfalls;
inspect all these fields and `unchecked_rules` before treating a schedule as complete.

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
preferences are not scored in search; required blocks remain hard. Explicit Planning and Admin blocks are fixed
during search, so later moves do not add, remove, or relocate optional Admin assignments. Teacher and student scales are not normalized:
`teacher_weight=0` ignores teacher preferences, while larger values permit larger student/teacher tradeoffs.
A higher point total can leave more periods unfilled, so inspect both measures.

The initial solution is retained unless search improves that ranking. Annealing does not accept additional hard
violations; ILS perturbations may temporarily introduce them, but the returned best solution does not sacrifice
hard violations for soft points. The iteration and wall-clock limits bound search; a time limit can be exceeded by
initialization or an individual move. A fixed seed and iteration budget are reproducible when the time limit does
not intervene. `no_sampled_move` means sampling found no move, not that no move exists. These heuristics do not
prove optimality or feasibility, and all evaluator `unchecked_rules` still apply.

## Satisfaction report

After constructing or searching a solution, display aggregate metrics and an annual elective histogram:

```python
from timetabling import report_satisfaction

report = report_satisfaction(school, improved.solution)  # or result.solution
print(report.to_text())
```

The report also exposes structured values, including `annual_choices` for a UI. Each group lists its sorted annual
choice descriptions, student count, percentage of all students, and average annual elective satisfaction.
Only the six largest groups are shown separately; remaining groups are combined as Other. Students with no
required annual electives remain in the population, but are excluded from the group averages, minimum, and
population standard deviation. Those statistics are N/A when no students have an elective requirement.
The standard deviation is displayed with a percent sign and measures the spread of students' satisfaction
percentages, not a relative percentage change.

Teacher course, room, and Planning/Admin percentages total earned points divided by their ideal opportunities.
Required blocks receive 3/3 when honored and 0/3 when missing or conflicting; a selected course or room marked
Required also receives 3/3. Non-required opportunities use the highest positive non-Required lookup score as
their ideal. Negative preferences are preserved. Unplaced
sections earn no course or room points. The report uses explicit blocks and rejects legacy solutions without
them; it does not treat an empty period as Planning or Admin. These reporting points do not change the search
objective.

Core satisfaction is the share of priority-0 requests fulfilled. Elective satisfaction is earned elective wish
weight divided by the sum of the highest-ranked elective weights for each student-semester's required elective
count. It includes assigned requested electives beyond that count, so a percentage can exceed 100%; unusual
weight orderings can also produce this result. Repeated sections of a requested repeatable elective each earn
points and appear in the annual choice histogram; core satisfaction still counts distinct core requests.
A required elective count must have a positive ideal point total. The report includes the evaluator's violations,
Any record inconsistencies, and unchecked rules: a high percentage does not mean that a schedule is complete.
