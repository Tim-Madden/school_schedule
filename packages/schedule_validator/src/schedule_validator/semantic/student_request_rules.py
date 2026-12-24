from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pandas as pd

if TYPE_CHECKING:
    from schedule_validator.context import RuleContext


class StudentRequestRules:
    """Validates student course requests, core/elective distribution, and grade alignment."""

    def __init__(self, data: RuleContext) -> None:
        self.d = data

    @staticmethod
    def _grades_differ(student_grade: str, course_grade: str) -> bool:
        sg = str(student_grade).strip()
        cg = str(course_grade).strip()
        if not sg or not cg or sg.lower() == "nan" or cg.lower() == "nan":
            return False
        try:
            return int(float(sg)) != int(float(cg))
        except (TypeError, ValueError):
            return sg != cg

    def _extract_students_df(self) -> pd.DataFrame:
        """Join validated student wishes to student grades."""
        return self.d.student_wishes.merge(
            self.d.students[["student_id", "grade_level"]],
            on="student_id",
            how="left",
            validate="many_to_one",
        )

    @staticmethod
    def _extract_student_grades(students: pd.DataFrame) -> dict[str, str]:
        """Extracts a map of student_id -> grade_level from the students DataFrame."""
        if "grade_level" not in students.columns or "student_id" not in students.columns:
            return {}
        grade_series = (
            students.drop_duplicates("student_id")
            .assign(student_id=lambda d: d["student_id"].astype(str).str.strip())
            .set_index("student_id")["grade_level"]
            .astype(str)
        )
        return {str(k): str(v) for k, v in grade_series.items()}

    def _collect_request_records(
        self,
        students: pd.DataFrame,
        course_grades: dict[str, str],
        student_grades: dict[str, str],
    ) -> tuple[
        list[dict[str, Any]],
        dict[tuple[str, str], set[str]],
        dict[tuple[str, str], set[str]],
        dict[str, list[dict[str, Any]]],
    ]:
        """Collect priority-zero requests and identify wrong-grade required courses."""
        df = students.copy()
        df["student_id"] = df["student_id"].astype(str).str.strip()
        df["course"] = df["course"].astype(str).str.strip()

        # Filter out empty or NaN student/course
        valid_mask = (
            (df["student_id"] != "")
            & (df["student_id"].str.lower() != "nan")
            & (df["course"] != "")
            & (df["course"].str.lower() != "nan")
        )
        df = df[valid_mask].copy()
        if df.empty:
            return [], {}, {}, {}

        # Semester column
        if "semester" in df.columns:
            df["semester"] = df["semester"].fillna("").astype(str).str.strip()
        else:
            df["semester"] = ""

        df["student_grade"] = df["student_id"].map(student_grades).fillna("").astype(str).str.strip()
        df["course_grade"] = df["course"].map(course_grades).fillna("").astype(str).str.strip()
        df["known_course"] = df["course"].isin(course_grades)

        # Build requests_by_student lookup
        cols_inspect = [
            "course",
            "semester",
            "wish_priority",
            "student_grade",
            "course_grade",
            "known_course",
        ]
        requests_by_student: dict[str, list[dict[str, Any]]] = {
            sid: grp[cols_inspect].to_dict("records") for sid, grp in df.groupby("student_id")
        }

        cores_df = df[df["wish_priority"] == 0].copy()
        cores_requested: dict[tuple[str, str], set[str]] = (
            cores_df.groupby(["student_id", "semester"])["course"].apply(set).to_dict()
        )
        electives_requested: dict[tuple[str, str], set[str]] = (
            df[df["wish_priority"] != 0].groupby(["student_id", "semester"])["course"].apply(set).to_dict()
        )

        wrong_grade_mask = [
            self._grades_differ(student_grade, course_grade)
            for student_grade, course_grade in zip(cores_df["student_grade"], cores_df["course_grade"], strict=True)
        ]
        wrong_grade_df = cores_df.loc[wrong_grade_mask].copy()
        wrong_grade_df["warning"] = "core course not in student grade"
        wrong_grade_core_rows = wrong_grade_df[
            ["student_id", "semester", "course", "wish_priority", "student_grade", "course_grade", "warning"]
        ].to_dict("records")

        return wrong_grade_core_rows, cores_requested, electives_requested, requests_by_student

    def _find_short_requirements(
        self,
        cores_requested: dict[tuple[str, str], set[str]],
        electives_requested: dict[tuple[str, str], set[str]],
    ) -> list[dict[str, Any]]:
        """Check each requirement row independently, including differing rows for the same pair."""
        short: list[dict[str, Any]] = []
        for position, row in enumerate(self.d.student_semester.itertuples(index=False)):
            sid, sem = str(row.student_id).strip(), str(row.semester).strip()
            core_count = len(cores_requested.get((sid, sem), set()))
            elective_count = len(electives_requested.get((sid, sem), set()))
            required_core, required_elective = int(row.core_count), int(row.elective_count)
            if core_count < required_core or elective_count < required_elective:
                short.append(
                    {
                        "student_id": str(row.student_id),
                        "semester": str(row.semester),
                        "requirement_row": position,
                        "core_requests": core_count,
                        "core_count": required_core,
                        "elective_requests": elective_count,
                        "elective_count": required_elective,
                        "warning": (
                            f"semester '{sem}': core requests {core_count}/{required_core}, "
                            f"elective requests {elective_count}/{required_elective}"
                        ),
                    }
                )
        return short

    def _log_student_request_warnings(
        self,
        gdf: pd.DataFrame,
        short_df: pd.DataFrame,
        wrong_grade_core_rows: list[dict[str, Any]],
        short_rows: list[dict[str, Any]],
        requests_by_student: dict[str, list[dict[str, Any]]],
    ) -> None:
        """Logs structured diagnostic summaries and a sample failed student."""
        student_semesters = len(self.d.student_semester[["student_id", "semester"]].drop_duplicates())
        logging.info("=" * 80)
        logging.warning("REQUEST WARNINGS")
        logging.info("=" * 80)

        logging.warning("Core requests outside student grade: %s", len(wrong_grade_core_rows))
        if not gdf.empty:
            logging.info("\n%s", gdf.groupby("course").size().sort_values(ascending=False).to_string())
            logging.info("examples:\n%s", gdf.head(20).to_string(index=False))

        for kind in ("core", "elective"):
            count = 0 if short_df.empty else len(
                short_df.loc[short_df[f"{kind}_requests"] < short_df[f"{kind}_count"],
                             ["student_id", "semester"]].drop_duplicates()
            )
            logging.warning("Student-semesters short of required %s requests: %s / %s", kind, count, student_semesters)
        if not short_df.empty:
            logging.info("examples:\n%s", short_df.head(20).to_string(index=False))

        self._log_sample_failed_student(
            wrong_grade_core_rows,
            short_rows,
            requests_by_student,
        )

    def _log_sample_failed_student(
        self,
        wrong_grade_core_rows: list[dict[str, Any]],
        short_rows: list[dict[str, Any]],
        requests_by_student: dict[str, list[dict[str, Any]]],
    ) -> None:
        """Logs detailed inspection for the first failed student sample."""
        sample_id: str | None = None
        sample_why = ""
        if wrong_grade_core_rows:
            sample_id = str(wrong_grade_core_rows[0]["student_id"])
            sample_why = str(wrong_grade_core_rows[0]["warning"])
        elif short_rows:
            sample_id = str(short_rows[0]["student_id"])
            sample_why = str(short_rows[0]["warning"])
        if sample_id is None:
            return

        logging.info("SAMPLE FAILED STUDENT: %s  (%s)", sample_id, sample_why)
        rows = requests_by_student.get(sample_id, [])
        if not rows:
            logging.info("(no request rows)")
            return

        logging.info("\n%s", pd.DataFrame(rows).to_string(index=False))
        n_core = sum(1 for r in rows if r["wish_priority"] == 0)
        n_wrong = sum(
            1
            for r in rows
            if r["wish_priority"] == 0 and self._grades_differ(r["student_grade"], r["course_grade"])
        )
        logging.info("core requests with priority 0: %s", n_core)
        logging.info("core wrong grade: %s", n_wrong)

    def warn_student_requests(self) -> pd.DataFrame:
        """Warn on bad student course requests and return a concatenated DataFrame of warnings."""
        students = self._extract_students_df()
        dims = self.d.dims
        course_grades = {
            name: str(g).strip() for name, g in zip(dims.course_names, dims.course_grade_levels, strict=True)
        }
        student_grades = self._extract_student_grades(students)

        (
            wrong_grade_core_rows,
            cores_requested,
            electives_requested,
            requests_by_student,
        ) = self._collect_request_records(students, course_grades, student_grades)

        if self.d.student_semester.empty:
            message = "Student_Semester has no requirements; student request counts could not be checked"
            logging.warning(message)
            unavailable = pd.DataFrame([{"warning": message, "requirements_unavailable": True}])
        else:
            unavailable = pd.DataFrame()
        short_rows = self._find_short_requirements(cores_requested, electives_requested)

        gdf = pd.DataFrame(wrong_grade_core_rows) if wrong_grade_core_rows else pd.DataFrame()
        short_df = pd.DataFrame(short_rows) if short_rows else pd.DataFrame()

        if gdf.empty and short_df.empty and unavailable.empty:
            logging.info("No student-request warnings found")
            return pd.DataFrame()

        if not gdf.empty or not short_df.empty:
            self._log_student_request_warnings(
                gdf, short_df, wrong_grade_core_rows, short_rows, requests_by_student
            )

        frames = [df for df in (gdf, short_df, unavailable) if not df.empty]
        return pd.concat(frames, ignore_index=True, sort=False)
