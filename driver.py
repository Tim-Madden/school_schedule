from time import perf_counter


def test_input_model(workbook_bytes=None):
    from schedule_validator import validate_workbook

    import config

    return validate_workbook(config.RAW_WORKBOOK.read_bytes() if workbook_bytes is None else workbook_bytes)


if __name__ == "__main__":
    command_started = perf_counter()
    import argparse
    import json
    import sys
    from dataclasses import asdict
    from pathlib import Path

    import config

    parser = argparse.ArgumentParser(description="Validate or solve the configured school workbook.")
    parser.add_argument("--solve", action="store_true", help="Run the scheduler.")
    parser.add_argument("--master-seconds", type=float, default=60.0, help="Master-schedule time budget.")
    parser.add_argument("--student-seconds", type=float, default=30.0, help="Student-assignment time budget.")
    parser.add_argument("--feedback-rounds", type=int, default=1, help="Maximum elective feedback rounds; 0 disables.")
    parser.add_argument("--feedback-seconds", type=float, default=30.0, help="Total feedback time budget.")
    parser.add_argument("--joint-seconds", type=float, default=30.0, help="Joint optimization budget; 0 disables.")
    parser.add_argument("--joint-courses", type=int, default=6, help="Neighborhood course count; 0 searches all.")
    parser.add_argument("--joint-rounds", type=int, default=3, help="Maximum joint repair rounds.")
    parser.add_argument("--joint-students", type=int, default=20, help="Target students per repair round.")
    parser.add_argument(
        "--joint-resource-courses", type=int, default=0,
        help="Additional teacher/room-sharing course-semesters in fairness neighborhoods.",
    )
    parser.add_argument(
        "--joint-balanced-only", action="store_true", help="Use the previous aggregate satisfaction policy.",
    )
    parser.add_argument("--seed", type=int, default=0, help="Solver random seed.")
    parser.add_argument("--workers", type=int, default=8, help="Number of CP-SAT workers.")
    parser.add_argument(
        "--staged-placeholders", action="store_true",
        help="Use a restricted, lower-memory placeholder search after requested courses.",
    )
    parser.add_argument("--output", type=Path, help="Write the complete solution to a new JSON file.")
    args = parser.parse_args()
    config.setup_logging(config.PROGRESS)  # logging.DEBUG
    workbook_path = config.RAW_WORKBOOK
    workbook_bytes = workbook_path.read_bytes()
    report = test_input_model(workbook_bytes)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    if not report.ok:
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(errors="replace")
        print(report.to_text(), end="", file=sys.stderr)

    if args.solve:
        if not report.ok:
            raise SystemExit(1)
        from timetabling import SolveConfig, from_report, report_satisfaction, solve
        from timetabling.archive import archive_run
        from timetabling.satisfaction import validate_spread_coverage

        try:
            solve_config = SolveConfig(
                args.master_seconds, args.student_seconds, args.seed, args.workers,
                args.feedback_rounds, args.feedback_seconds, args.joint_seconds, args.joint_courses,
                args.joint_rounds, args.joint_students, not args.joint_balanced_only,
                args.joint_resource_courses,
                staged_placeholders=args.staged_placeholders,
            )
            spread_coverage = validate_spread_coverage(config.ELECTIVE_SPREAD_COVERAGE_PERCENT)
        except (TypeError, ValueError) as exc:
            parser.error(str(exc))
        school = from_report(report)
        try:
            result = solve(school, solve_config)
        except ModuleNotFoundError as exc:
            if exc.name != "ortools":
                raise
            print(r"OR-Tools is missing; run: python -m pip install -e packages\timetabling", file=sys.stderr)
            raise SystemExit(1) from exc
        summary = report_satisfaction(school, result.solution, spread_coverage_percent=spread_coverage)
        try:
            archive = archive_run(
                config.DATA_DIR / "runs", school, result, summary, solve_config,
                workbook=workbook_bytes, workbook_name=workbook_path.name,
                school_name=config.SCHOOL_ID, school_year=config.SCHOOL_YEAR,
            )
        except (OSError, ValueError, TypeError) as exc:
            print(f"Could not archive solve: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        print(f"Run archived to {archive}")
        if args.output is not None:
            output = {
                **asdict(result),
                "checked_requirements_met": result.checked_requirements_met,
                "config": asdict(solve_config),
            }
            try:
                with args.output.open("x", encoding="utf-8") as file:
                    json.dump(output, file, indent=2)
                    file.write("\n")
            except OSError as exc:
                print(f"Could not write solution: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc
            print(f"Solution saved to {args.output}")
        print(f"Status: {'checked requirements met' if result.checked_requirements_met else 'incomplete'}")
        print(f"Master phase: {result.master_status}; student phase: {result.student_status}")
        for phase in result.phase_reports:
            print(f"{phase.name}: {phase.status}; objective: {phase.objective}; bound: {phase.bound}")
        print(f"Joint scope: {result.joint_scope}")
        print(f"Joint attempts: {result.joint_attempts}; improvements: {result.joint_improvements}")
        for phase in result.joint_phases:
            print(f"Joint {phase.name}: {phase.status}; objective: {phase.objective}; bound: {phase.bound}")
        if result.used_joint:
            print("Returned the joint optimization result.")
        print(
            f"Feedback: {result.feedback_status}; attempts: {result.feedback_attempts}; "
            f"improvements: {result.feedback_improvements}"
        )
        if result.used_baseline:
            print("Returned the better baseline schedule.")
        elif result.used_greedy_students:
            print("Returned the greedy student assignment.")
        print(
            "Unplaced sections: "
            f"{sum(section.teacher is None or section.room is None or section.period is None for section in result.solution.sections)}"
        )
        print(f"Missing core requests: {result.missing_core_requests}")
        print(f"Core requirement shortfall: {result.core_shortfall}")
        print(f"Elective requirement shortfall: {result.elective_shortfall}")
        print(f"Unfilled Any periods: {len(result.solution.unfilled_periods)}")
        print(summary.to_text())
        if result.timings is not None:
            timings = result.timings
            print("Solver wall-clock time:")
            print(f"  Baseline construction: {timings.construction_seconds:.2f} s")
            print(f"  Initial master schedule: {timings.master_seconds:.2f} s")
            print(f"  Initial student assignment: {timings.student_seconds:.2f} s")
            for label, seconds in (("Feedback", timings.feedback_seconds), ("Joint optimization", timings.joint_seconds)):
                print(f"  {label}: {f'{seconds:.2f} s' if seconds is not None else 'disabled'}")
            print(f"  Total solve (including evaluation and overhead): {timings.total_seconds:.2f} s")
        print(f"Command wall-clock time from script entry: {perf_counter() - command_started:.2f} s")
        raise SystemExit(0 if result.checked_requirements_met else 2)

    for name, df in report.frames.items():
        print(f"\n{name}")
        print(df.dtypes.to_string())

    raise SystemExit(0 if report.ok else 1)
