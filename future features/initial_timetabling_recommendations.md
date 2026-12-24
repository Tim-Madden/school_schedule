# High School Timetabling Recommendations

## Competition Background
- The last major High School Timetabling competition was **ITC 2011**.
- Overall winner: **GOAL** team (Brazil).
- Approach: Hybrid local search (Simulated Annealing + Iterated Local Search) built on the Kingston High School Timetabling Engine.
- Source code: https://github.com/georgehgfonseca/itcgoal (C++, GPL-2.0, English README).

## Using the GOAL Solver
- Reasonable starting point for a scalable baseline.
- Better suited than pure MIP/optimization for larger schools (1,000–5,000 students).
- Can be adapted for simpler US high-school rules by simplifying constraints and data mapping.
- Research code (not production-ready): expect build friction and need for integration work.
- Safe to download and inspect (academic open-source, no known security issues).

## Adapting with AI
- AI can extract the core search pieces (SA + ILS, neighborhoods, evaluation) and help rewrite them for your constraints and data.
- Not fully automatic — requires clear requirements, sample data, and iteration.
- A strong coding model (GPT-4o, Claude, Grok, etc.) is sufficient; top-tier/expensive models are not required.

## Language Choice
- **Recommended: Python**
  - Fastest development and iteration for a solo developer.
  - Easiest to maintain.
  - Adequate performance for practical local-search scheduling at school scale.
  - Hotspots can be optimized later if needed.
- Rust: rebuild if necessary for bottlenecks.  not right now.

## Practical Path
1. Clone the GOAL repo.
2. Use AI to extract algorithmic ideas and reimplement the core in Python.
3. Focus on simpler US constraints and multi-stage / student-sectioning approaches for large schools.
4. Iterate and test with real school data.
5. Optimize performance only if profiling shows a need.

This gets a working, scalable prototype faster than building an optimizer from scratch.
