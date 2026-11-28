"""Reconstruct the state of an object at a given backup point: the last full copy plus the incrementals after it."""

from __future__ import annotations

import csv
import io
from typing import Callable, Iterator

from . import paths
from .backup import list_runs
from .services import Services

Row = dict[str, str]
Predicate = Callable[[Row], bool]


class SnapshotError(RuntimeError):
    pass


class _ChunkReader(io.RawIOBase):
    """Expose an iterator of byte chunks as a readable stream, so csv can parse quoted multi-line values."""

    def __init__(self, chunks: Iterator[bytes]):
        self._chunks = iter(chunks)
        self._buffer = b""

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while not self._buffer:
            try:
                self._buffer = next(self._chunks)
            except StopIteration:
                return 0
        n = min(len(b), len(self._buffer))
        b[:n] = self._buffer[:n]
        self._buffer = self._buffer[n:]
        return n


def read_csv(svc: Services, path: str) -> Iterator[Row]:
    raw = io.BufferedReader(_ChunkReader(svc.target.open_stream(path)), buffer_size=1024 * 1024)
    text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
    yield from csv.DictReader(text)


def object_chain(svc: Services, obj: str, snapshot_run_id: str) -> list[str]:
    """Run ids to replay for an object, oldest first, ending at or before the snapshot."""
    chain: list[str] = []
    for run in reversed(list_runs(svc)):
        run_id = run["RowKey"]
        if run_id > snapshot_run_id:
            continue
        row = svc.store.get("runobjects", run_id, obj)
        if not row or row.get("status") != "ok":
            continue
        chain.append(run_id)
        if row.get("full"):
            return list(reversed(chain))
    raise SnapshotError(f"No full backup of {obj} exists at or before {snapshot_run_id}")


def object_schema_at(svc: Services, obj: str, chain: list[str]) -> dict:
    return svc.target.get_json(paths.schema(chain[-1], obj))


def iter_run_rows(svc: Services, run_id: str, obj: str) -> Iterator[Row]:
    for path in sorted(svc.target.list(paths.data_prefix(run_id, obj))):
        yield from read_csv(svc, path)


def scan_state(svc: Services, chain: list[str], obj: str, predicate: Predicate) -> dict[str, Row]:
    """Replay the chain and keep the latest version of every matching, not-deleted record."""
    state: dict[str, Row] = {}
    for run_id in chain:
        for row in iter_run_rows(svc, run_id, obj):
            rid = row.get("Id")
            if not rid:
                continue
            if (row.get("IsDeleted") or "").lower() == "true" or not predicate(row):
                state.pop(rid, None)
            else:
                state[rid] = row
    return state


# ------------------------------------------------------------- filters
NUMERIC_TYPES = {"int", "double", "currency", "percent"}


def build_predicate(filter_spec: dict | None, schema: dict) -> Predicate:
    """filter_spec: {"ids": [...], "conditions": [{"field", "op", "value"}], "match": "all"|"any"}"""
    filter_spec = filter_spec or {}
    ids = {i.strip() for i in filter_spec.get("ids") or [] if i and i.strip()}
    ids15 = {i[:15] for i in ids}
    types = {f["name"]: f["type"] for f in schema["fields"]}
    conditions = filter_spec.get("conditions") or []
    match_any = (filter_spec.get("match") or "all") == "any"
    for c in conditions:
        if c.get("field") not in types:
            raise ValueError(f"Unknown field in filter: {c.get('field')}")

    def check(row: Row, cond: dict) -> bool:
        field, op, expected = cond["field"], cond.get("op", "eq"), cond.get("value")
        actual = row.get(field, "") or ""
        if op == "blank":
            return actual == ""
        if op == "notblank":
            return actual != ""
        if op == "in":
            options = expected if isinstance(expected, list) else str(expected).split(",")
            return actual in [str(o).strip() for o in options]
        expected = "" if expected is None else str(expected)
        if op == "contains":
            return expected.lower() in actual.lower()
        if op == "starts":
            return actual.lower().startswith(expected.lower())
        if types.get(field) in NUMERIC_TYPES and actual != "" and expected != "":
            a, e = float(actual), float(expected)
        elif types.get(field) == "boolean":
            a, e = actual.lower(), expected.lower()
        else:
            a, e = actual, expected
        return {"eq": a == e, "ne": a != e, "gt": a > e, "gte": a >= e, "lt": a < e, "lte": a <= e}[op]

    def predicate(row: Row) -> bool:
        if ids:
            rid = row.get("Id", "")
            if rid not in ids and rid[:15] not in ids15:
                return False
        if not conditions:
            return True
        results = (check(row, c) for c in conditions)
        return any(results) if match_any else all(results)

    return predicate
