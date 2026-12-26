# Plan 1: School timetabling with local search

## Goal and scope

Build an independently implemented Python timetabler using the validated workbook described in
[schema_temp.md](schema_temp.md). The first target is a school with 200 or more students and seven daily periods.
Schedule each semester, assign students, and improve request satisfaction while reporting all unmet requirements.
Scale beyond this target only after measuring the first implementation.

The approach follows [practical_prompt_timetabling.md](practical_prompt_timetabling.md): construct a solution,
then use simulated annealing and iterated local search. It does not promise optimality or prove infeasibility.

## Source review and licensing boundary

The local GOAL source was examined for this plan. Its top-level [LICENSE](../itcgoal-master/LICENSE) contains GPL
version 2 text; individual bundled KHE files, including
[khe_transaction.c](../itcgoal-master/stt_heur/stt_heur/khe/khe_transaction.c), carry GPL version 3-or-later
notices. The project's [license](../LICENSE.txt) is proprietary. The exact rights and obligations depend on the
relevant components and use; obtain appropriate legal review before copying, translating, linking, or distributing
GOAL or KHE code. This plan uses general algorithmic ideas only: **do not port or copy source, tests, or
implementation-specific expressions**. Write and test the Python solver independently.

### Relevant GOAL concepts

| Source reference | Observed idea | Independent Python application |
| --- | --- | --- |
| [main.cpp](../itcgoal-master/stt_heur/stt_heur/main.cpp) | Calls simulated annealing, followed by ILS. It reads an existing archive solution; the general construction call is commented out. | Build our own initial solution from the workbook; benchmark annealing and ILS separately and together. |
| [heuristics.cpp](../itcgoal-master/stt_heur/stt_heur/heuristics.cpp), `generateNeighbor` | Selects among meeting swaps, time changes, resource moves, and other neighborhoods. | Begin with section-period/room moves, section swaps, and student reassignments; add teacher reassignment where useful. |
| [heuristics.cpp](../itcgoal-master/stt_heur/stt_heur/heuristics.cpp), `simulatedAnnealing` | Tries reversible changes, can accept worsening moves, cools and reheats, and retains a best solution. | Implement a separately designed annealer with safe score handling, deterministic seeds, bounded runtime, and a best-feasible snapshot. |
| [heuristics.cpp](../itcgoal-master/stt_heur/stt_heur/heuristics.cpp), `ils` and `descent` | Perturbs a solution, applies local descent, and returns to a best-known solution when no improvement is found. | After the baseline works, independently implement perturb-and-repair, followed by descent; compare it with annealing under the same time budget. |
| [heuristics.cpp](../itcgoal-master/stt_heur/stt_heur/heuristics.cpp), `isBetterSolution` | Compares hard cost before soft cost. | Rank candidate best solutions lexicographically by hard violations and then soft penalty. Never let a soft gain hide a hard violation. |
| [khe_transaction.c](../itcgoal-master/stt_heur/stt_heur/khe/khe_transaction.c) and [khe_monitor.c](../itcgoal-master/stt_heur/stt_heur/khe/khe_monitor.c) | KHE provides transactions and cost-monitor infrastructure to support trial changes and evaluation. | Independently implement small reversible moves and affected-resource counters, validated against a full recomputation. |
| [heuristics.cpp](../itcgoal-master/stt_heur/stt_heur/heuristics.cpp), `generateConflictsGraph` | Explores a multi-meeting neighborhood involving two time slots and shared resources. | Defer a two-period conflict-chain move until simple moves and correctness tests are stable; include student conflicts as well as teacher/room conflicts. |

Do not treat the source as a tested blueprint or reuse its numeric parameters. In particular, its ILS uses descent
after perturbation rather than calling the annealer inside every iteration; the resource-permutation branch is
disabled, and the annealing normalization can encounter a zero denominator. The move-list allocation logic also
needs scrutiny before any performance conclusion. Student course-request sectioning is a separate requirement that
must be designed for our data, not assumed to be provided by the GOAL search.

For conflict handling, the inspected GOAL search scores actual solution changes using KHE hard and soft constraint
costs. Its two-period conflict graph connects meetings sharing an assigned resource and tries moves through that
graph; it is not the same as a probability-based course-request conflict matrix. The inspected entry point starts
from an existing archive solution. The reviewed search path does not show a lift-based course-ranking measure;
this is not evidence that lift is inferior or that all GOAL-related code was examined.

## Decisions needed before implementing school rules

Record each decision and its examples in a small set of synthetic test cases:

1. **Calendar:** confirmed: every section meets every school day in the same period, and a room unavailable on any
   day is unavailable for that period. Multi-period or alternating-day courses are not yet represented.
2. **Teacher availability:** confirmed: `Required` period blocks are hard; a teacher-course row grants eligibility
   regardless of score, and only listed teacher-course-room combinations are allowed. `sections_max` applies per
   semester. Each teacher has exactly one Planning block per semester, which a required Planning block can satisfy;
   assign optional Admin preferences when their periods are free.
3. **Course and section rules:** confirmed: `sections_min <= sections_expected <= sections_max`, and section
   counts outside those bounds are hard violations. Explicitly linked offerings must have matching teacher and period
   combinations, but can have different rooms. Restrict grades only when `same_grade_only` is true and a course
   grade is present. Non-repeatable courses may be taken once per student-year, counting a linked sequence once;
   requested repeatable courses may be taken in multiple sections, with points and requirement credit per section.
4. **Student requirements:** confirmed: students may take courses they requested; lower wish priority comes first,
   points come from the wish weight, and each unfilled period is `Any` for counselor review. Every student has a
   schedule in every semester and exactly one requirement row per student-semester. Linked sections must enroll
   the same students across semesters, and students must request every linked semester. Core requests are highly
   prioritized, and core/elective counts are treated as minimums; incomplete solutions remain available.
5. **Optimization policy:** confirmed initial experiment: rank fewer checked hard violations first, then maximize
   student wish points plus a configurable multiplier times teacher course and room preference points. Required
   constraints earn no soft bonus. The multiplier's default is provisional and its unnormalized scale must be
   evaluated. Soft period-block scoring and final behavior when no complete schedule is found remain undecided.

Treat the remaining decisions as unresolved, not as implementation defaults.

## Data integration

1. Read the workbook with the existing `schedule_validator.validate_workbook` API; stop on validation errors and
   display its report. Use validated `report.frames`, not a second workbook parser.
2. Build an immutable input model and compact indexes:
   - `periods` ordered by `sort_order`, with seven periods for the target school; `semesters` partition the schedule.
   - `course_offerings`, keyed by offering and semester, provide section bounds, subject, grade and room-type data.
   - `rooms` and `room_types.seats_max` provide room compatibility and capacity.
   - `teachers`, teacher-course/room preferences, and period-block preferences supply workloads and candidate
     assignments, according to the agreed policy.
   - `students`, `student_wishes`, `wishes`, and `student_semester` supply enrollment, priorities, and requirements.
     Use the product of two wish probabilities to estimate pairwise conflict volume, not as an actual assignment
     or as the earned point score.
   - Map day-specific `room_unavailability` only after the calendar policy is settled.
3. Reuse the validator's readiness checks and, where its assumptions match the chosen rules, its
   [SolverDimensionBuilder](../packages/schedule_validator/src/schedule_validator/dimensions/solver_dimension_builder.py).
   Verify semantics before reuse; do not assume a readiness warning proves feasibility or infeasibility.
4. Precompute eligible candidates and demand estimates, without excluding choices based on unconfirmed assumptions.
   Fail with a specific explanation for input that the agreed v1 model cannot represent.

### Future experiment: lift-based conflict ranking

The previous project has a lift calculator and a repel ranking under
`E:\school-demo-1\src\master_sched\conflicts\repel_score`. Lift compares estimated joint request volume with the
volume expected from marginal course demand; the repel score also uses conflict volume and section-count
tightness. Keep the current probability-product conflict volume as the baseline, and test lift alone and as part of
a combined ranking rather than assuming either is better. Treat wish probabilities as rough estimates, not
observed request outcomes, and do not treat these rankings as hard constraints or final solution scores.

Use the same synthetic and appropriately anonymized datasets, construction settings, seeds, and search time limits
for each variant. Compare confirmed hard violations, unfilled `Any` periods, fulfilled request weights and counts
by priority, and runtime, both immediately after construction and after the same improvement search. Include
low-demand and sparse pairs, lift near one, zero demand or sections, and courses with many sections; the earlier
repel implementation can give a near-zero score at lift one despite meaningful conflict volume and can divide by
zero for zero sections. Record results before choosing a ranking.

## Solution and scoring

Represent a solution as stable section IDs linked to an offering, semester, teacher, room, period, and enrolled
students; record unplaced sections and unfulfilled student requests. Maintain indexed occupancy by semester/period
for teachers, rooms, and students, plus enrollment counts. Keep a reproducible snapshot of the best solution.

Implement a simple **independent full evaluator first**. It must report individual violations and aggregate:

- **Hard:** unplaced required sections, teacher/room/student conflicts, room capacities and unavailable rooms,
  section-count bounds, and other rules confirmed as hard. Enforce teacher workload and student requirements only
  under the agreed interpretation.
- **Soft:** unmet requests by priority, teacher course/room/period preferences, and other agreed quality measures.
  Keep the components visible instead of reporting only one opaque number.

Compare best solutions by `(hard violations, soft penalty)`. During optimization, either forbid increasing hard
violations after feasibility or use an explicitly bounded two-phase policy that may explore infeasible states while
retaining the best feasible solution separately. Define and test the acceptance rule; avoid arbitrary hard/soft
weights that could trade a hard violation for a soft improvement.

## Implementation milestones

### 1. Baseline construction

- Create sections from each offering's expected count, respecting confirmed limits.
- Place the most constrained sections first: fewest eligible teacher/room/period combinations, then high demand.
- Assign students to compatible sections, prioritizing the agreed mandatory requests and scarce choices.
- Report all unplaced sections and requests; do not silently discard them. Validate the output using the full
  evaluator. A constructed schedule can be incomplete, but must be labeled accordingly.

### 2. Reversible moves and incremental evaluation

- Implement move/undo for moving a section to a different period or room, swapping sections, changing a teacher,
  and reassigning a student between sections. Reject invalid or impossible moves explicitly.
- Update only the affected occupancy, capacity, and score contributions. Avoid materializing all possible
  section-pair or student-section combinations; sample candidates from compact indexes.
- Test that applying and undoing every move restores assignments, indexes, and score. On randomized synthetic
  instances, compare incremental scores with a full recomputation after accepted and rejected moves.

### 3. Search and repair

- Implement a deterministic seeded local-descent baseline with an iteration and wall-clock limit.
- Add simulated annealing with configurable initial temperature, cooling, reheating, and a documented acceptance
  rule. Handle zero score and empty neighborhoods safely.
- Add an ILS loop that perturbs the incumbent, repairs/refines it using descent, and retains the best result.
  Measure annealing, ILS, and their combination rather than assuming any one wins.
- Include student reassignment in later-stage refinement so an otherwise sound section timetable can improve
  request fulfillment. Add conflict-chain moves only if profiling and experiments justify them.

### 4. Output and usability

- Export a section schedule with section ID, semester, course, teacher, room, and period, plus student-to-section
  assignments and unmet requests. Include any day/meeting pattern only once its meaning is specified.
- Include status, detailed hard violations, quality metrics, seed, settings, input identifier, and elapsed time.
  Exit unsuccessfully or use an explicit incomplete status when a feasible schedule was not found.
- Treat student-level output as sensitive: keep local, restrict access, and use synthetic or anonymized data in
  shared reports and tests.

## Verification and performance gates

1. **Known small cases:** fully feasible school, room/teacher/student collision, insufficient capacity, unavailable
   room, unplaced offering, missing/extra requests, and semester separation. Add cases for each agreed school rule.
2. **Evaluator consistency:** independent full evaluation agrees with incremental results and output validation;
   apply/undo restores complete state, including indexes, across repeated randomized sequences.
3. **Search behavior:** fixed seed and iteration budget reproduce results; empty neighborhoods terminate; best
   feasible solutions are not lost; impossible cases report remaining violations without claiming proof.
4. **Target benchmark:** use a reproducible synthetic and an appropriately anonymized representative dataset with
   200+ students and seven periods. Record section count, student requests, teacher/room count, feasibility, request
   fulfillment, runtime, memory, and seed. Compare construction alone, descent, annealing, and ILS under equal
   time limits across several seeds.
5. **Acceptance:** on agreed feasible fixtures, output has zero hard violations under the independent evaluator.
   Report request fulfillment as a percentage with its denominator and compare against construction-only results.
   Agree a time budget and quality target after measuring the baseline; do not assert a minutes-level guarantee
   without measurements. Reassess before expanding to 1,000 or more students.

## Suggested implementation order

`input/model -> full evaluator -> constructor -> move/undo -> incremental evaluation -> descent -> annealing ->
ILS -> exports and benchmarks`. Keep source under a focused `timetabling` package and put synthetic tests alongside
the new solver. Add features only when the agreed school rules and measurements require them.


I want to keep the input data model its own package so I can provide it in a webpage I already have working


## Are there electives that link across semesters
- do I need a flag for "must have same time, teacher, students"
- if they link across semesters how do I value the choice?