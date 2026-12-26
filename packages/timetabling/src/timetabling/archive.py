"""Persist validated input snapshots and completed solve results."""

from __future__ import annotations

import hashlib
import json
import platform
import re
import tempfile
from dataclasses import asdict, fields
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from timetabling.input import TimetableInput
from timetabling.satisfaction import SatisfactionReport
from timetabling.solve import SolveConfig, SolveResult


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _write_json(path: Path, value: object) -> None:
    path.write_bytes(_json_bytes(value))


def _stamp(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H-%M-%S-%fZ")


def _label(value: str) -> str:
    label = re.sub(r"[^A-Za-z0-9_-]+", "-", value).strip("-_")
    if not label:
        raise ValueError("Archive school name and year must contain a letter or digit")
    return label


def _version(distribution: str) -> str | None:
    try:
        return version(distribution)
    except PackageNotFoundError:
        return None


def _solver_source_hash() -> str:
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        content = path.read_bytes()
        digest.update(path.name.encode("utf-8") + b"\0")
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()


def archive_run(
    root: Path,
    school: TimetableInput,
    result: SolveResult,
    summary: SatisfactionReport,
    config: SolveConfig,
    *,
    workbook: bytes,
    workbook_name: str,
    school_name: str,
    school_year: str,
) -> Path:
    """Write a completed run and return its directory; never replace an existing run."""
    label = f"{_label(school_name)}-{_label(school_year)}"
    model = {
        "format_version": 1,
        "schema": school.schema,
        "tables": {name: [dict(row) for row in rows] for name, rows in school.tables.items()},
    }
    model_bytes = _json_bytes(model)
    model_hash = hashlib.sha256(model_bytes).hexdigest()
    workbook_hash = hashlib.sha256(workbook).hexdigest()
    root.mkdir(parents=True, exist_ok=True)
    group = None
    for candidate in sorted(root.iterdir()):
        metadata_path = candidate / "input-metadata.json"
        if not candidate.is_dir() or candidate.name.startswith(".pending-") or not metadata_path.is_file():
            continue
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if (metadata["school_name"], metadata["school_year"], metadata["model_sha256"]) != (
            school_name, school_year, model_hash,
        ):
            continue
        if hashlib.sha256((candidate / "input-model.json").read_bytes()).hexdigest() != model_hash:
            raise ValueError(f"Archived input model does not match its hash: {candidate}")
        group = candidate
        break

    now = datetime.now(timezone.utc)
    run_name = f"{_stamp(now)}-run"
    solution = result.solution
    master = {
        "format_version": 1,
        "sections": [
            {field.name: getattr(section, field.name) for field in fields(section) if field.name != "student_ids"}
            for section in solution.sections
        ],
        "teacher_blocks": None if solution.teacher_blocks is None else [asdict(block) for block in solution.teacher_blocks],
    }
    sectioning = {
        "format_version": 1,
        "assignments": [
            {"section_id": section.section_id, "student_ids": section.student_ids} for section in solution.sections
        ],
        "unmet_requests": [asdict(request) for request in solution.unmet_requests],
        "unfilled_periods": [asdict(period) for period in solution.unfilled_periods],
    }
    summary_data = asdict(summary)
    for name in ("overall", "course", "room", "plan_admin", "core", "elective"):
        summary_data[name]["percent"] = getattr(summary, name).percent
    result_data = {
        field.name: getattr(result, field.name)
        for field in fields(result)
        if field.name not in ("solution", "evaluation", "joint_phases", "phase_reports", "timings")
    }
    result_data["joint_phases"] = [asdict(phase) for phase in result.joint_phases]
    result_data["phase_reports"] = [asdict(phase) for phase in result.phase_reports]
    result_data["timings"] = None if result.timings is None else asdict(result.timings)
    run_metadata = {
        "format_version": 1,
        "created_at_utc": now.isoformat(),
        "model_sha256": model_hash,
        "source_workbook_name": workbook_name,
        "source_workbook_sha256": workbook_hash,
        "python_version": platform.python_version(),
        "timetabling_version": _version("school-timetabling"),
        "timetabling_source_sha256": _solver_source_hash(),
        "ortools_version": _version("ortools"),
        "validator_version": school.validator_version,
        "validation_warnings": [warning.to_dict() for warning in school.warnings],
        "checked_requirements_met": result.checked_requirements_met,
        "result": result_data,
        "evaluation": asdict(result.evaluation),
    }

    def write_run(directory: Path) -> None:
        directory.mkdir()
        _write_json(directory / "settings.json", asdict(config))
        _write_json(directory / "master.json", master)
        _write_json(directory / "sectioning.json", sectioning)
        _write_json(directory / "summary.json", summary_data)
        (directory / "summary.txt").write_text(summary.to_text() + "\n", encoding="utf-8")
        _write_json(directory / "run-metadata.json", run_metadata)

    if group is not None:
        with tempfile.TemporaryDirectory(prefix=".pending-", dir=group) as temporary:
            staged = Path(temporary) / run_name
            write_run(staged)
            destination = group / run_name
            staged.rename(destination)
        return destination

    group_name = f"{_stamp(now)}-{label}"
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=root) as temporary:
        staged_group = Path(temporary) / group_name
        staged_group.mkdir()
        (staged_group / "input-model.json").write_bytes(model_bytes)
        (staged_group / "input.xlsx").write_bytes(workbook)
        _write_json(staged_group / "input-metadata.json", {
            "format_version": 1,
            "created_at_utc": now.isoformat(),
            "school_name": school_name,
            "school_year": school_year,
            "model_sha256": model_hash,
            "snapshot_workbook_name": workbook_name,
            "snapshot_workbook_sha256": workbook_hash,
        })
        write_run(staged_group / run_name)
        destination = root / group_name
        staged_group.rename(destination)
    return destination / run_name
