**Practical Path: Building a US High-School Timetabling Tool in Python (Starting from GOAL/ITC 2011 Ideas)**

### Goal
Create a practical, scalable local-search solver for US high schools (1,000–5,000 students) that prioritizes development speed, iteration on real data, and simpler constraints than the full XHSTT/ITC 2011 model. Use the GOAL solver’s algorithmic ideas as inspiration, not as code to reuse directly.

### High-Level Architecture
1. **Data Model** (Python dataclasses or Pydantic)
   - Students, Teachers, Rooms, Courses/Sections, Time slots, Days.
   - Student choices / requests (preferred courses).
   - Hard constraints (no teacher/room/student double-booking, capacity, required meetings).
   - Soft constraints (student request satisfaction, teacher preferences, balanced loads, avoid early/late periods, etc.).
   - Support multi-stage: first create sections, then assign students, then refine.

2. **Solution Representation**
   - Assignment of events (section meetings) to times and rooms.
   - Student-to-section assignments.
   - Keep it mutable and cheap to copy or modify for local search.

3. **Evaluation Function**
   - Fast incremental evaluation (critical for performance).
   - Separate hard-constraint violations (feasibility) from soft-constraint score (quality).
   - Weighted penalties that can be tuned.

4. **Search Algorithm** (inspired by GOAL)
   - Constructive heuristic to generate an initial (possibly infeasible) solution.
   - Simulated Annealing with reheating.
   - Iterated Local Search (ILS) that perturbs and re-optimizes.
   - Multiple neighborhood moves:
     - Move a meeting to a different time/room.
     - Swap two meetings.
     - Reassign a student to a different section.
     - Change section times while preserving student assignments where possible.
   - Acceptance criteria that allow temporary worsening (SA) and restart mechanisms (ILS).

5. **Multi-Stage Approach for Scale**
   - Stage 1: Create and schedule sections (class-teacher-room-time) without individual students.
   - Stage 2: Assign students to sections (sectioning) given the fixed or semi-fixed schedule.
   - Stage 3: Local search refinement that can move both meetings and students.
   - This avoids a single giant model with every student as a variable.

### Implementation Steps
1. **Define the data structures and load sample data**
   - Create simple Python classes for the entities.
   - Write a loader that can read CSV/JSON of students, teachers, courses, requests, rooms, and times.
   - Start with a small synthetic school (200–500 students) for fast iteration.

2. **Build the evaluation function**
   - Implement hard and soft constraint checks.
   - Make it incremental where possible (only re-evaluate affected parts after a move).

3. **Implement neighborhoods and moves**
   - Start with 2–3 simple moves (move meeting, swap meetings, reassign student).
   - Ensure moves can be applied and reversed quickly.

4. **Implement the core search**
   - Initial solution constructor (greedy or random + repair).
   - Simulated Annealing loop.
   - ILS outer loop that applies a perturbation then runs SA again.
   - Parameterize temperatures, cooling, iteration limits, and weights so they can be tuned.

5. **Add multi-stage logic**
   - Separate section creation/scheduling from student assignment.
   - Allow the later stages to call the same local-search engine with different move sets.

6. **Testing and iteration**
   - Create unit tests for evaluation and moves.
   - Run on progressively larger synthetic instances.
   - Once basic behavior is solid, load real (anonymized) school data and refine constraints and weights.

7. **Output and usability**
   - Export schedules to CSV/Excel or a simple format schools can import.
   - Later add a basic UI or API if needed.

### Performance Considerations in Python
- Use efficient data structures (dicts, sets, lists of indices).
- Prefer incremental evaluation over full re-evaluation.
- Profile early; hotspots can later be accelerated with Numba if necessary.
- For 5,000 students, the multi-stage approach + local search is far more practical than a monolithic MIP.

### What to Extract from GOAL (Conceptual Only)
- Overall hybrid structure: constructive phase → SA → ILS with restarts.
- Idea of multiple neighborhood operators and adaptive or fixed selection among them.
- Separation of feasibility and quality in the objective.
- Do **not** try to port the C++ code directly. Reimplement the ideas cleanly in Python.

### Suggested Project Structure
```
timetabling/
├── data/               # sample inputs
├── models.py           # dataclasses for Student, Teacher, Section, etc.
├── evaluation.py       # constraint checking and scoring
├── moves.py            # neighborhood operators
├── search.py           # SA + ILS
├── constructive.py     # initial solution
├── main.py             # entry point
└── tests/
```

### Success Criteria for a First Version
- Can load a school’s data.
- Produces a conflict-free (or low-conflict) schedule.
- Improves student request satisfaction via local search.
- Runs in reasonable time (minutes, not hours) on a 1,000–2,000 student school.
- Easy to adjust weights and constraints without rewriting the search.

This path gives a working, testable prototype quickly while remaining extensible. Start with the data model and evaluation, then add search, then scale up.
