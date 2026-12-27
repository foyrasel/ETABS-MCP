"""Rows and columns, and what an AI may ask of them.

A building's results run to tens of thousands of rows, far more than a model
can read. Every table goes out through `render`: filtered, then as a sorted
page or an envelope, always saying how many rows there were.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .errors import EtabsError

DEFAULT_LIMIT = 100
MAX_LIMIT = 1000
MAX_CHARS = 45_000  # about 15,000 tokens


class Filter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str
    op: Literal["eq", "ne", "contains", "in", "gt", "gte", "lt", "lte"] = "eq"
    value: str | float | list[str | float]


class Envelope(BaseModel):
    """The largest and smallest value of each column, with the row each comes from."""

    model_config = ConfigDict(extra="forbid")
    columns: list[str] = Field(min_length=1)
    group_by: list[str] = []


class View(BaseModel):
    """Which rows and columns to return. Leave it out for the first 100 rows."""

    model_config = ConfigDict(extra="forbid")
    filters: list[Filter] = Field([], description="Rows must pass every filter.")
    envelope: Envelope | None = Field(None, description="Instead of rows, max and min per group.")
    columns: list[str] = Field([], description="Only these columns, in this order.")
    sort_by: str | None = None
    order: Literal["asc", "desc", "abs_desc"] = Field("desc", description="abs_desc: largest magnitude first.")
    limit: int = Field(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)
    offset: int = Field(0, ge=0)


@dataclass
class Table:
    title: str
    fields: list[str]
    rows: list[list[Any]]
    units: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def unit(self, i: int) -> str:
        return self.units[i] if i < len(self.units) else ""

    def index(self, name: str) -> int:
        for i, f in enumerate(self.fields):
            if f.lower() == name.strip().lower():
                return i
        raise EtabsError(f'{self.title} has no column "{name}". Its columns are: {", ".join(self.fields)}.')


def to_number(cell: Any) -> float | None:
    """A plain number, or None. "1,234" is 1234 or 1.234 by the PC's regional settings, so it isn't guessed at."""
    if isinstance(cell, bool) or cell is None:
        return None
    if isinstance(cell, str) and not re.fullmatch(r"\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s*", cell):
        return None
    try:
        n = float(cell)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def text(cell: Any) -> str:
    if cell is None:
        return ""
    if isinstance(cell, float):
        return f"{cell:.6g}"
    if isinstance(cell, (list, tuple, dict)):
        return json.dumps(cell)
    return re.sub(r"[\t\r\n]+", " ", str(cell))


def matches(cell: Any, f: Filter) -> bool:
    values = f.value if isinstance(f.value, list) else [f.value]

    def same(v: Any) -> bool:
        a, b = to_number(cell), to_number(v)
        if a is not None and b is not None:
            return a == b
        return text(cell).strip().lower() == text(v).strip().lower()

    if f.op in ("eq", "in"):
        return any(same(v) for v in values)
    if f.op == "ne":
        return not any(same(v) for v in values)
    if f.op == "contains":
        return any(text(v).lower() in text(cell).lower() for v in values)
    limit = to_number(values[0]) if values else None
    if limit is None:
        raise EtabsError(f'The filter "{f.op}" needs a number.')
    n = to_number(cell)
    if n is None:
        return False
    return {"gt": n > limit, "gte": n >= limit, "lt": n < limit, "lte": n <= limit}[f.op]


def select(table: Table, filters: list[Filter]) -> list[int]:
    """The indices of the rows that pass every filter."""
    wanted = [(table.index(f.column), f) for f in filters]
    return [r for r, row in enumerate(table.rows) if all(matches(row[i], f) for i, f in wanted)]


def _envelope(table: Table, rows: list[list[Any]], asked: Envelope) -> Table:
    values = [table.index(c) for c in asked.columns]
    groups = [table.index(c) for c in asked.group_by]
    # A bare number says nothing about where a value is, but for stations, steps and names.
    says = [
        i
        for i, f in enumerate(table.fields)
        if i not in values
        and i not in groups
        and (
            re.search(r"station|location|step|name|label|story|case|combo", f, re.I)
            or any(text(r[i]) and to_number(r[i]) is None for r in rows)
        )
    ]

    def at(row: list[Any]) -> str:
        return "; ".join(f"{table.fields[i]}={text(row[i])}" for i in says if text(row[i]))

    by_group: dict[tuple[str, ...], list[list[Any]]] = {}
    for row in rows:
        by_group.setdefault(tuple(text(row[g]) for g in groups), []).append(row)
    out: list[list[Any]] = []
    skipped = 0
    for key, members in by_group.items():
        for v in values:
            numbers = [(to_number(r[v]), r) for r in members]
            skipped += sum(1 for n, r in numbers if n is None and text(r[v]))
            found = [(n, r) for n, r in numbers if n is not None]
            if not found:
                continue
            high, low = max(found, key=lambda p: p[0]), min(found, key=lambda p: p[0])
            out.append([*key, table.fields[v], table.unit(v), high[0], at(high[1]), low[0], at(low[1])])
    notes = [*table.notes, "Each extreme is of that column alone: values on one line do not act together."]
    if skipped:
        notes.append(f"{skipped} cells were not plain numbers and were left out of the envelope.")
    names = [table.fields[g] for g in groups]
    return Table(f"{table.title}, envelope", [*names, "item", "unit", "max", "max_at", "min", "min_at"], out, [], notes)


def render(table: Table, view: View | None = None) -> str:
    view = view or View()
    matched = [table.rows[i] for i in select(table, view.filters)]
    shown = (
        _envelope(table, matched, view.envelope)
        if view.envelope
        else Table(table.title, table.fields, matched, table.units, table.notes)
    )
    rows = shown.rows
    if view.sort_by:
        i = shown.index(view.sort_by)
        numbers = [r for r in rows if to_number(r[i]) is not None]
        others = [r for r in rows if to_number(r[i]) is None]
        numbers.sort(
            key=lambda r: abs(to_number(r[i]) or 0) if view.order == "abs_desc" else to_number(r[i]) or 0,
            reverse=view.order != "asc",
        )
        others.sort(key=lambda r: text(r[i]).lower(), reverse=view.order != "asc")
        rows = numbers + others  # rows with no number go last whichever way it is sorted

    columns = [shown.index(c) for c in view.columns] or list(range(len(shown.fields)))
    lines: list[str] = []
    size = 0
    for row in rows[view.offset : view.offset + view.limit]:
        line = "\t".join(text(row[i]) for i in columns)
        size += len(line) + 1
        if size > MAX_CHARS and lines:
            break
        lines.append(line)

    end = view.offset + len(lines)
    head = [f"{shown.title}: {len(table.rows)} rows read from ETABS, {len(matched)} match the filters."]
    if not rows:
        head.append("No rows to show.")
    elif not lines:
        head.append(f"Nothing at offset {view.offset}: there are {len(rows)} rows.")
    elif view.offset or end < len(rows):
        more = (
            f". This is NOT all of them: filter, use an envelope, or continue with offset={end}"
            if end < len(rows)
            else ""
        )
        head.append(f"Showing {view.offset + 1} to {end} of {len(rows)}{more}.")
    else:
        head.append(f"Showing all {len(rows)}.")
    head += [f"Note: {n}" for n in shown.notes]
    if not lines:
        return "\n".join(head)
    header = "\t".join(shown.fields[i] + (f" [{shown.unit(i)}]" if shown.unit(i) else "") for i in columns)
    return "\n".join([*head, "", header, *lines])
