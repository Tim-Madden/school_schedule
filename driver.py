import sys

from schedule_validator import validate_workbook

import config


def test_input_model():
    workbook = config.RAW_SCHOOL_DIR / "Demo One Year.xlsx"
    return validate_workbook(workbook.read_bytes())


if __name__ == "__main__":
    config.setup_logging(config.PROGRESS)  # logging.DEBUG
    report = test_input_model()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    if not report.ok:
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(errors="replace")
        print(report.to_text(), end="", file=sys.stderr)

    for name, df in report.frames.items():
        print(f"\n{name}")
        print(df.dtypes.to_string())

    raise SystemExit(0 if report.ok else 1)
