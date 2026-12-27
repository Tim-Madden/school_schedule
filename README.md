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

Set the school and `RAW_WORKBOOK` in `config.py`, then run `python driver.py` to read and validate that workbook.

Run a two-phase solve with:

```powershell
python driver.py --solve --master-seconds 60 --student-seconds 30 --feedback-rounds 1 --feedback-seconds 30 --joint-seconds 30 --seed 0 --workers 8 --output data\solution.json
```

The master phase uses OR-Tools CP-SAT to place sections, linked offerings, and explicit teacher planning blocks.
It first minimizes unplaced sections and linked-offering mismatches, then uses remaining master time to reduce
potential core-course clashes. It assigns optional Admin blocks wherever free. The student phase assigns
requested courses and eligible unrequested electives subject to hard constraints, prioritizing the number of priority-0 core requests
fulfilled, then minimum core/elective counts, then wish points. These are separate optimization stages, with
per-stage status and bounds. A feasible student assignment may be greedily completed with additional eligible
classes before the next stage. Each later stage preserves at least the best core-request count already found; the
wish stage also preserves the best combined requirement shortfall. If a stage times out without proving optimality,
later results and bounds are conditional on that incumbent and do not prove the overall priorities optimal.
Core requests are highly prioritized rather than making it impossible to return an incomplete schedule. Required
counts are treated as minimums; additional electives can be assigned. An unrequested elective uses the positive
weight from the `Any` row of the Wishes lookup as its optimization incentive. It fills a class slot but earns
zero elective satisfaction points. A requested linked elective instead earns its choice points in each linked
semester, including when its continuation is not explicitly requested. If both semesters have different choice
ranks, the higher-ranked choice applies to both. A zero or negative `Any` weight disables automatic placeholder assignments.
Remaining empty periods are recorded separately as `Any` for counselor review.

For a lower-memory but restricted student search, add `--staged-placeholders` or set
`SolveConfig(staged_placeholders=True)`. It first schedules requested courses, then freezes those assignments
and considers eligible `Any` placements only in remaining slots. This can miss better assignments that require
moving an earlier enrollment, so `STAGED_FEASIBLE` and the staged phase bounds do not prove full-model optimality.
The option applies to fixed-master student and feedback assignments, not the joint phase; use `--joint-seconds 0`
if the joint model also exceeds available memory. Full placeholder search remains the default.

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
satisfaction. It next minimizes elective shortfalls and empty periods, maximizes wish points including placeholder
incentives, and, as a final tie-breaker, maximizes an equal-weight sum of aggregate elective and overall teacher
satisfaction, truncated to hundredths of a percentage point. Students without an elective ideal have a zero
fairness score. Existing fulfilled core requests are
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

Every completed `driver.py --solve` run is also saved automatically under `data\runs`. Input groups and run
folders start with UTC timestamps, so their names sort chronologically. A group contains `input.xlsx`,
`input-model.json`, and `input-metadata.json`; each run contains:

```text
settings.json        solver settings
master.json          sections, placements, and teacher blocks
sectioning.json      student IDs by section, unmet requests, and unfilled periods
summary.json         satisfaction percentages and annual elective histogram
summary.txt          readable executive summary and histogram
run-metadata.json    statuses, checked violations, timings, input hashes, and versions
```

Runs for the same school name, school year, and exact validated input-model hash share a group. The model hash
is SHA-256 of the stored `input-model.json` bytes; table row order is preserved, so it is an exact snapshot
comparison, not a test of mathematical equivalence. If different workbook bytes validate to the same model,
the group's `input.xlsx` remains the first workbook and each run records its own source workbook hash.
Run metadata also records the solver source hash; the installed package version is `null` when unavailable.
Directories are published only after their files have been written; an archive error is reported as an error.
The archive contains sensitive student data. `data\` is Git-ignored, but access and backups must still be secured.
The Python `solve()` API does not write files automatically.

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
Linked sections share an enrollment decision: a student must be eligible for every linked semester and is assigned
to matching sections together, or to none of them. Unrequested core courses are not assigned automatically.
A course restricts enrollment by grade only when
`same_grade_only` is true and the course specifies a grade. A non-repeatable course may be taken once per year;
a linked semester sequence counts as one enrollment. Requested repeatable courses can be taken in multiple
sections, including in the same semester. Each such section earns its wish points and counts toward the
corresponding requirement. Section minimums and maximums govern school-wide offerings, not per-student repeat caps.
The deterministic construction baseline assigns requested courses only; optimization may add placeholders.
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
Only the six largest groups are shown separately; remaining groups are combined as Other. The text table sorts
all displayed groups, including Other, by average satisfaction from highest to lowest; unavailable averages
appear last. Like the older solver,
students with no elective ideal receive a zero annual score and remain in the group averages and statistics.
`Quality` is the mean student elective score, `Fairness` is the lowest student score, and `80% Spread` shows
the 10th and 90th percentiles of student scores using linear interpolation, with the 50th percentile (median)
between the arrows. Set
`ELECTIVE_SPREAD_COVERAGE_PERCENT` in `config.py` to a number greater than 0 and at most 100 to change the
central coverage for command-line reports; the label, range endpoints, and 50th Percentile (median) round to the nearest whole
percent, with halves rounded away from zero. The structured report retains their unrounded values. For example, 50
selects the 25th and 75th percentiles. The range is centered on the median in percentile
rank, not necessarily around the numerical mean or median, and does not assume a normal distribution.
With tied scores, the displayed range can include more than the chosen percentage of students.
Python callers can set `spread_coverage_percent` on `report_satisfaction`; it defaults to 80.
The structured report also retains the aggregate
elective score and population standard deviation, which are not displayed in the text summary.

Teacher course, room, and Planning/Admin percentages total earned points divided by their ideal opportunities.
Required blocks receive 3/3 when honored and 0/3 when missing or conflicting; a selected course or room marked
Required also receives 3/3. Non-required opportunities use the highest positive non-Required lookup score as
their ideal. Negative preferences are preserved. Unplaced
sections earn no course or room points. The report uses explicit blocks and rejects legacy solutions without
them; it does not treat an empty period as Planning or Admin. These reporting points do not change the search
objective.

Core satisfaction is the share of priority-0 requests fulfilled. As in the older solver, each semester's elective
ideal sums the highest elective weights for the larger of the number of assigned electives and the number of
elective requests. Linked continuations count as elective requests in each semester. When linked choices produce
duplicate ranks in a semester, the ideal includes those additional ranked weights to avoid inflating the score.
The request count alone is capped at seven minus that semester's core requests. Priority-0 requests do not count as
electives. The annual score divides earned requested
elective points by the sum of semester ideals. Placeholder classes add to the assigned count but earn no points.
Repeated sections of a requested repeatable elective each earn
points and appear in the annual choice histogram; core satisfaction still counts distinct core requests.
The report includes the evaluator's violations,
Any record inconsistencies, and unchecked rules: a high percentage does not mean that a schedule is complete.
