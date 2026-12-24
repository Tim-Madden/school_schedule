from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from schedule_validator.semantic.master_feasibility import MASTER_RULES, MasterFeasibilityChecks

if TYPE_CHECKING:
    from schedule_validator.context import RuleContext


class CapacityFeasibilityRules:
    """Validates mathematical resource capacities, bottlenecks, and availability using vectorized checks."""

    def __init__(self, data: RuleContext) -> None:
        self.d = data

    def _get_semesters(self) -> list[str]:
        known = getattr(self.d.dims, "semester_names", []) or []
        if known:
            return [str(s) for s in known if s is not None]
        courses = getattr(self.d, "courses", None)
        if isinstance(courses, pd.DataFrame) and "semester" in courses.columns:
            return [str(s) for s in courses["semester"].dropna().unique().tolist()]
        return []

    def _get_courses_df(self) -> pd.DataFrame:
        courses = getattr(self.d, "courses", None)
        if isinstance(courses, pd.DataFrame) and not courses.empty:
            return courses
        return pd.DataFrame()

    @staticmethod
    def aggregate_demand_by_category(
        category_indices: list[int],
        demands: list[int | float],
    ) -> dict[int, int]:
        """Aggregates section demands grouped by 1-based category indices (skipping unassigned 0 index)."""
        if not category_indices or not demands:
            return {}
        cat_arr = np.asarray(category_indices, dtype=int)
        dem_arr = np.asarray(demands, dtype=int)
        valid_mask = cat_arr > 0
        if not np.any(valid_mask):
            return {}
        df = pd.DataFrame({"cat": cat_arr[valid_mask], "dem": dem_arr[valid_mask]})
        grouped = df.groupby("cat")["dem"].sum()
        return dict(zip(grouped.index.astype(int).tolist(), grouped.values.astype(int).tolist(), strict=True))

    def teacher_capacity(self) -> list[str]:
        total_teacher = sum(int(x) for x in self.d.dims.teacher_max)
        courses = self._get_courses_df()
        semesters = self._get_semesters()

        if not courses.empty and "semester" in courses.columns and semesters and "sections_min" in courses.columns:
            demands = (
                courses[courses["semester"].astype(str).isin(semesters)]
                .groupby(courses["semester"].astype(str))["sections_min"]
                .sum()
            )
            return [
                f"Semester '{sem}': Total teacher sections_max ({total_teacher}) is less than "
                f"required course sections ({int(demands.get(sem, 0))})."
                for sem in semesters
                if demands.get(sem, 0) > total_teacher
            ]

        total_min = sum(int(x) for x in self.d.dims.course_min)
        if total_teacher < total_min:
            return [
                f"Total teacher seats_max ({total_teacher}) is less than total required course sections ({total_min})."
            ]
        return []

    def room_slots(self) -> list[str]:
        n_rooms = len(self.d.dims.room_names)
        n_periods = len(self.d.dims.period_names)
        total_slots = n_rooms * max(1, n_periods)
        courses = self._get_courses_df()
        semesters = self._get_semesters()

        if not courses.empty and "semester" in courses.columns and semesters and "sections_min" in courses.columns:
            demands = (
                courses[courses["semester"].astype(str).isin(semesters)]
                .groupby(courses["semester"].astype(str))["sections_min"]
                .sum()
            )
            return [
                f"Semester '{sem}': Total required sections ({int(demands.get(sem, 0))}) exceed total "
                f"room-period slots ({n_rooms} rooms * {n_periods} periods = {total_slots})."
                for sem in semesters
                if demands.get(sem, 0) > total_slots
            ]

        total_min = sum(int(x) for x in self.d.dims.course_min)
        if total_min > total_slots:
            return [
                f"Total required sections ({total_min}) exceed total room-period slots "
                f"({n_rooms} rooms * {n_periods} periods = {total_slots})."
            ]
        return []

    def course_min_vs_room_slots(self) -> list[str]:
        n_periods = max(1, len(self.d.dims.period_names))
        c_min = np.asarray(self.d.dims.course_min, dtype=int)
        possible_rooms = getattr(self.d.dims, "possible_room_idxs", [])

        msgs: list[str] = []
        for i, mn in enumerate(c_min):
            if mn <= 0:
                continue
            rooms = possible_rooms[i] if i < len(possible_rooms) else []
            slots = len(rooms) * n_periods
            if mn > slots:
                msgs.append(
                    f"Course {i + 1} '{self.d.dims.course_names[i]}' sections_min={mn} but only "
                    f"{len(rooms)} matching room(s) * {n_periods} periods = {slots} slots"
                )
        return msgs

    def room_type_bottlenecks(self) -> list[str]:
        n_periods = len(self.d.dims.period_names)
        rt_indices = self.d.dims.room_type_indices
        room_types = self.d.dims.room_types

        # Supply per room type index
        room_rt_idxs = [rt_indices.get(r, 0) for r in self.d.dims.room_room_types]
        supply_s = pd.Series(room_rt_idxs).value_counts()
        supply_keys = supply_s.index.astype(int).tolist()
        supply_vals = supply_s.values.astype(int).tolist()
        supply: dict[int, int] = {k: v for k, v in zip(supply_keys, supply_vals, strict=True) if k > 0}

        courses = self._get_courses_df()
        semesters = self._get_semesters()
        msgs: list[str] = []

        if (
            not courses.empty
            and "semester" in courses.columns
            and semesters
            and "room_type" in courses.columns
            and "sections_min" in courses.columns
        ):
            c_df = courses.copy()
            rt_mapped = c_df["room_type"].astype(str).str.strip().map(rt_indices).fillna(0)
            c_df["rt_idx"] = rt_mapped.astype(int)
            c_df["semester_str"] = c_df["semester"].astype(str)

            for sem in semesters:
                sem_df = c_df[(c_df["semester_str"] == sem) & (c_df["rt_idx"] > 0)]
                if sem_df.empty:
                    continue
                dmd_by_rt = sem_df.groupby("rt_idx")["sections_min"].sum()
                for rt_idx_raw, dmd_raw in dmd_by_rt.items():
                    rt_idx = int(rt_idx_raw)
                    dmd = int(dmd_raw)
                    supply_count = supply.get(rt_idx, 0)
                    slots = supply_count * max(1, n_periods)
                    rt_name = room_types[rt_idx - 1] if 1 <= rt_idx <= len(room_types) else f"<unknown:{rt_idx}>"
                    if dmd > slots:
                        msgs.append(
                            f"Semester '{sem}': Room-type bottleneck: '{rt_name}' needs {dmd} sections but only "
                            f"{supply_count} room(s) * {n_periods} periods = {slots} slots available."
                        )
            return msgs

        demand = self.aggregate_demand_by_category(
            self.d.dims.course_room_type_idx,
            self.d.dims.course_min,
        )
        for rt_idx, dmd in demand.items():
            supply_count = supply.get(rt_idx, 0)
            slots = supply_count * max(1, n_periods)
            rt_name = room_types[rt_idx - 1] if 1 <= rt_idx <= len(room_types) else f"<unknown:{rt_idx}>"
            if dmd > slots:
                msgs.append(
                    f"Room-type bottleneck: '{rt_name}' needs {dmd} sections but only "
                    f"{supply_count} room(s) * {n_periods} periods = {slots} slots available."
                )
        return msgs

    def course_seat_demand(self) -> list[str]:
        requests = self.d.student_wishes.merge(
            self.d.wishes[["wish_priority", "wish_probability"]],
            on="wish_priority",
            how="left",
            validate="many_to_one",
        )
        probabilities = requests["wish_probability"]
        if probabilities.isna().any() or not np.isfinite(probabilities).all() or not probabilities.between(0, 1).all():
            raise ValueError("Each student wish must have a wish_probability between 0 and 1.")
        demand = requests.groupby(["course", "semester"], sort=False)["wish_probability"].agg(["sum", "size"])

        courses = self.d.courses
        room_seats_max = getattr(self.d.dims, "room_seats_max", [])
        possible_rooms = getattr(self.d.dims, "possible_room_idxs", [])
        global_max_room = max(room_seats_max) if room_seats_max else 0

        msgs: list[str] = []
        for i, course in enumerate(courses.itertuples(index=False)):
            key = (course.course, course.semester)
            if key not in demand.index:
                continue
            weighted = float(demand.loc[key, "sum"])
            count = int(demand.loc[key, "size"])
            room_idxs = possible_rooms[i] if i < len(possible_rooms) else []
            if room_idxs:
                max_room_cap = max((room_seats_max[r - 1] for r in room_idxs), default=0)
            else:
                max_room_cap = global_max_room
            if max_room_cap <= 0:
                continue

            sections_max = int(course.sections_max)
            seats_possible = sections_max * int(max_room_cap)

            if weighted > seats_possible and not math.isclose(weighted, seats_possible, rel_tol=0, abs_tol=1e-9):
                msgs.append(
                    f"Course {i + 1} '{course.course}' in semester '{course.semester}' has {count} student requests "
                    f"({weighted:.12g} probability-weighted seats) but at most "
                    f"{sections_max} sections * room_seats_max {max_room_cap} = {seats_possible} seats"
                )
        return msgs

    def teacher_available_slots(self) -> list[str]:
        n_periods = len(self.d.dims.period_names)
        semesters = self._get_semesters()
        courses = self._get_courses_df()

        tu = getattr(self.d, "required_teacher_period_blocks", None)
        if not isinstance(tu, pd.DataFrame) or tu.empty:
            tu = getattr(self.d, "teacher_unavailability", None)

        unavail_by_t_sem: dict[tuple[int, str], set[int]] = {}
        if isinstance(tu, pd.DataFrame) and not tu.empty:
            t_map = self.d.dims.teacher_indices
            p_map = self.d.dims.period_indices
            has_sem = "semester" in tu.columns

            tu_cleaned = tu.copy()
            tu_cleaned["ti"] = tu_cleaned["teacher"].astype(str).str.strip().map(t_map).fillna(0).astype(int)
            tu_cleaned["pi"] = tu_cleaned["period"].astype(str).str.strip().map(p_map).fillna(0).astype(int)
            tu_cleaned["sem"] = tu_cleaned["semester"].astype(str).str.strip() if has_sem else ""

            valid_tu = tu_cleaned[(tu_cleaned["ti"] > 0) & (tu_cleaned["pi"] > 0)]
            for (ti, sem), grp in valid_tu.groupby(["ti", "sem"]):
                unavail_by_t_sem[(int(ti), str(sem))] = set(grp["pi"].tolist())

        t_max_arr = np.asarray(self.d.dims.teacher_max, dtype=int)
        t_plan_arr = np.asarray(self.d.dims.teacher_planning_min, dtype=int)

        if not courses.empty and "semester" in courses.columns and semesters:
            msgs: list[str] = []
            c_df = courses.copy()
            c_df["s_min"] = c_df["sections_min"].fillna(0).astype(int)
            if "sections_expected" in c_df.columns:
                c_df["s_exp"] = c_df["sections_expected"].fillna(0).astype(int)
            else:
                c_df["s_exp"] = 0
            c_df["req"] = np.maximum(c_df["s_min"], c_df["s_exp"])

            demands_by_sem = c_df.groupby(c_df["semester"].astype(str))["req"].sum()

            for sem in semesters:
                need = int(demands_by_sem.get(sem, 0))
                usable = 0
                for i, tmax in enumerate(t_max_arr):
                    plan = int(t_plan_arr[i])
                    blocked = len(unavail_by_t_sem.get((i + 1, sem), unavail_by_t_sem.get((i + 1, ""), set())))
                    slots = max(0, min(int(tmax), n_periods - blocked - plan))
                    usable += slots

                if usable < need:
                    msgs.append(
                        f"Semester '{sem}': Teacher usable slots after unavailability + planning_min = {usable} "
                        f"< required sections {need}."
                    )
            return msgs

        unavail_by_t: dict[int, set[int]] = {}
        for (ti, _), p_set in unavail_by_t_sem.items():
            unavail_by_t.setdefault(ti, set()).update(p_set)

        usable_global = sum(
            max(0, min(int(tmax), n_periods - len(unavail_by_t.get(i + 1, set())) - int(t_plan_arr[i])))
            for i, tmax in enumerate(t_max_arr)
        )

        c_min_arr = np.asarray(self.d.dims.course_min, dtype=int)
        c_exp_arr = np.asarray(self.d.dims.course_sections_expected, dtype=int)
        need_global = int(np.maximum(c_min_arr, c_exp_arr).sum())

        if usable_global < need_global:
            return [
                (
                    "Teacher usable slots after unavailability + planning_min = "
                    f"{usable_global} < required sections {need_global}."
                )
            ]
        return []

    def teacher_block_preference_unavailability_conflicts(self) -> list[str]:
        tu = getattr(self.d, "teacher_unavailability", None)
        prefs = getattr(self.d, "teacher_period_block_preferences", None)

        if not isinstance(tu, pd.DataFrame) or tu.empty or not isinstance(prefs, pd.DataFrame) or prefs.empty:
            return []

        merge_cols = ["teacher", "period"]
        has_sem = "semester" in tu.columns and "semester" in prefs.columns
        if has_sem:
            merge_cols.append("semester")

        tu_unique = tu[merge_cols].drop_duplicates()
        conflicts_df = prefs.merge(tu_unique, on=merge_cols, how="inner")

        if conflicts_df.empty:
            return []

        reason_col = next(
            (col for col in ["block_reason", "reason", "preference"] if col in conflicts_df.columns),
            None,
        )

        msgs: list[str] = []
        for _, r in conflicts_df.iterrows():
            reason = str(r[reason_col]) if reason_col and pd.notna(r[reason_col]) else "Block Preference"
            sem_info = f" in semester '{r['semester']}'" if has_sem and pd.notna(r.get("semester")) else ""
            msgs.append(
                f"Teacher '{r['teacher']}'{sem_info} has block preference "
                f"'{reason}' for '{r['period']}', which conflicts with hard Teacher_Unavailability."
            )
        return msgs

    def check_all(self) -> list[str]:
        """Runs all capacity and feasibility checks."""
        messages = (
            self.teacher_capacity()
            + self.room_slots()
            + self.course_min_vs_room_slots()
            + self.room_type_bottlenecks()
            + self.course_seat_demand()
            + self.teacher_available_slots()
            + self.teacher_block_preference_unavailability_conflicts()
        )
        master = MasterFeasibilityChecks(self.d)
        for name, _ in MASTER_RULES:
            messages.extend(getattr(master, name)())
        return messages
