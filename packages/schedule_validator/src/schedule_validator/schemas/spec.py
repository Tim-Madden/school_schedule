"""Declarative description of a workbook template version."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import pandas as pd


@dataclass(frozen=True)
class TableSpec:
    key: str
    named_range: str
    skip_rows: int
    frame_cls: type[pd.DataFrame] | None
    title: str
    # load_only tables must exist in the workbook but have no schema (e.g. School_IDs).
    load_only: bool = False
    require_rows: bool = False


@dataclass(frozen=True)
class LookupSpec:
    """``table.description_col`` is translated into ``table.score_col`` via ``lookup_table``."""

    table: str
    description_col: str
    score_col: str
    lookup_table: str
    lookup_description_col: str
    lookup_score_col: str
    required_means_zero: bool = False


@dataclass(frozen=True)
class FkRule:
    child: str
    column: str
    parent: str
    parent_column: str | None = None
    allow_blank: bool = False

    @property
    def parent_col(self) -> str:
        return self.parent_column or self.column

    @property
    def check_id(self) -> str:
        target = self.parent if self.parent_col == self.column else f"{self.parent}.{self.parent_col}"
        return f"fk:{self.child}.{self.column}->{target}"


@dataclass(frozen=True)
class DerivedSpec:
    key: str
    title: str
    frame_cls: type[pd.DataFrame]
    inputs: tuple[str, ...]
    build: Callable[[dict[str, pd.DataFrame]], pd.DataFrame]


@dataclass(frozen=True)
class SchemaSpec:
    key: str
    label: str
    tables: tuple[TableSpec, ...]
    lookups: tuple[LookupSpec, ...]
    fk_rules: tuple[FkRule, ...]
    derived: tuple[DerivedSpec, ...] = ()
    numeric_string_columns: tuple[str, ...] = ()
    default: bool = False
    extra: dict[str, object] = field(default_factory=dict)

    def table(self, key: str) -> TableSpec:
        return next(t for t in self.tables if t.key == key)

    def lookup_for(self, table: str) -> LookupSpec | None:
        return next((lk for lk in self.lookups if lk.table == table), None)

    @property
    def ranges(self) -> list[tuple[str, int]]:
        return [(t.named_range, t.skip_rows) for t in self.tables]

    def title(self, key: str) -> str:
        for t in self.tables:
            if t.key == key:
                return t.title
        for d in self.derived:
            if d.key == key:
                return d.title
        return key

    def dependencies(self) -> dict[str, set[str]]:
        """Ordering edges: FK parents, lookup tables, and derived inputs (self-references ignored)."""
        deps: dict[str, set[str]] = {t.key: set() for t in self.tables if not t.load_only}
        for d in self.derived:
            deps[d.key] = set(d.inputs)
        for lk in self.lookups:
            deps[lk.table].add(lk.lookup_table)
        for rule in self.fk_rules:
            if rule.child != rule.parent:
                deps[rule.child].add(rule.parent)
        return deps
