"""Backup catalog: the set model, JSON/CSV loading and chain validation.

A *set* is one backup run. Fulls stand alone, an incremental depends on its parent (the set it was
taken against), and a differential depends on a full. A set is *restorable* only when it finished
``ok`` and every ancestor up to the root full exists, is ``ok`` and is itself restorable. A child of
a failed or partial set is therefore unrestorable, and so is the rest of that chain.
"""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]*$")
_CSV_FIELDS = ("id", "client", "kind", "parent_id", "started_at", "size_bytes", "status", "tags")

# Reasons a set is not restorable: "failed" and "partial" are statuses, the rest are defects.
REASON_FAILED = "failed"
REASON_PARTIAL = "partial"
REASON_UNKNOWN_PARENT = "unknown_parent"
REASON_NO_PARENT = "no_parent"
REASON_CROSS_CLIENT = "cross_client_parent"
REASON_DIFF_PARENT = "differential_parent_not_full"
REASON_CYCLE = "cycle"
REASON_BROKEN_CHAIN = "broken_chain"
_STATUS_REASONS = frozenset({REASON_FAILED, REASON_PARTIAL})


class CatalogError(ValueError):
    """The catalog file or its contents cannot be used."""


class Kind(StrEnum):
    FULL = "full"
    INCREMENTAL = "incremental"
    DIFFERENTIAL = "differential"


class Status(StrEnum):
    OK = "ok"
    FAILED = "failed"
    PARTIAL = "partial"


@dataclass(frozen=True, slots=True, kw_only=True)
class BackupSet:
    id: str
    client: str
    kind: Kind
    parent_id: str | None = None
    started_at: datetime
    size_bytes: int
    status: Status = Status.OK
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _ID_PATTERN.match(self.id):
            raise ValueError(f"invalid set id {self.id!r}")
        if not self.client:
            raise ValueError(f"set {self.id}: client is empty")
        object.__setattr__(self, "kind", Kind(self.kind))
        object.__setattr__(self, "status", Status(self.status))
        if self.started_at.tzinfo is None:
            raise ValueError(f"set {self.id}: started_at must carry a UTC offset")
        object.__setattr__(self, "started_at", self.started_at.astimezone(UTC))
        if isinstance(self.size_bytes, bool) or not isinstance(self.size_bytes, int):
            raise ValueError(f"set {self.id}: size_bytes must be an integer")
        if self.size_bytes < 0:
            raise ValueError(f"set {self.id}: size_bytes is negative")
        if self.parent_id is not None and not self.parent_id:
            raise ValueError(f"set {self.id}: parent_id is empty")
        if self.kind is Kind.FULL and self.parent_id is not None:
            raise ValueError(f"set {self.id}: a full has no parent")
        object.__setattr__(self, "tags", tuple(sorted(set(self.tags))))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "client": self.client,
            "kind": self.kind.value,
            "parent_id": self.parent_id,
            "started_at": self.started_at.isoformat().replace("+00:00", "Z"),
            "size_bytes": self.size_bytes,
            "status": self.status.value,
            "tags": list(self.tags),
        }

    @classmethod
    def from_mapping(cls, row: dict[str, Any]) -> BackupSet:
        required = ("id", "client", "kind", "started_at", "size_bytes")
        missing = [k for k in required if row.get(k) in (None, "")]
        if missing:
            raise ValueError(f"missing {', '.join(missing)}")
        try:
            started = datetime.fromisoformat(str(row["started_at"]).strip())
        except ValueError as exc:
            raise ValueError(f"started_at is not ISO 8601: {row['started_at']!r}") from exc
        raw_size = row["size_bytes"]
        try:
            size = int(raw_size) if not isinstance(raw_size, bool) else raw_size
        except (TypeError, ValueError) as exc:
            raise ValueError(f"size_bytes is not an integer: {raw_size!r}") from exc
        tags = row.get("tags") or ()
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(";") if t.strip()]
        parent = row.get("parent_id") or None
        status = (row.get("status") or "ok").strip()
        return cls(
            id=str(row["id"]).strip(),
            client=str(row["client"]).strip(),
            kind=Kind(str(row["kind"]).strip()),
            parent_id=str(parent).strip() if parent else None,
            started_at=started,
            size_bytes=size,
            status=Status(status),
            tags=tuple(str(t) for t in tags),
        )


@dataclass(frozen=True, slots=True)
class Issue:
    """A defect in the catalog that makes a set unrestorable."""

    set_id: str
    reason: str
    detail: str


class Catalog:
    """An immutable collection of sets with chain validation done up front."""

    def __init__(self, sets: Iterable[BackupSet]) -> None:
        self._sets: dict[str, BackupSet] = {}
        for s in sets:
            if s.id in self._sets:
                raise CatalogError(f"duplicate set id {s.id!r}")
            self._sets[s.id] = s
        self._ordered = tuple(sorted(self._sets.values(), key=lambda s: (s.started_at, s.id)))
        children: dict[str, list[str]] = {}
        by_client: dict[str, list[BackupSet]] = {}
        for s in self._ordered:
            by_client.setdefault(s.client, []).append(s)
            if s.parent_id is not None:
                children.setdefault(s.parent_id, []).append(s.id)
        self._children = {k: tuple(v) for k, v in children.items()}
        self._by_client = by_client
        self._reasons = self._resolve()
        self._depth: dict[str, int] = {}

    # -- access -----------------------------------------------------------------------------
    def __len__(self) -> int:
        return len(self._sets)

    def __iter__(self) -> Iterator[BackupSet]:
        return iter(self._ordered)

    def __contains__(self, set_id: object) -> bool:
        return set_id in self._sets

    def get(self, set_id: str) -> BackupSet:
        return self._sets[set_id]

    def clients(self) -> list[str]:
        return sorted(self._by_client)

    def for_client(self, client: str) -> list[BackupSet]:
        """Sets of one client, oldest first."""
        return list(self._by_client.get(client, ()))

    def children(self, set_id: str) -> tuple[str, ...]:
        return self._children.get(set_id, ())

    def total_bytes(self) -> int:
        return sum(s.size_bytes for s in self._ordered)

    # -- restorability ----------------------------------------------------------------------
    def reason(self, set_id: str) -> str | None:
        """Why a set is not restorable, or None when it is."""
        return self._reasons[set_id]

    def is_restorable(self, set_id: str) -> bool:
        return self._reasons[set_id] is None

    def restorable_for(self, client: str) -> list[BackupSet]:
        """Restorable sets of one client, newest first (ties broken by id, descending)."""
        points = [s for s in self._by_client.get(client, ()) if self._reasons[s.id] is None]
        points.sort(key=lambda s: (s.started_at, s.id), reverse=True)
        return points

    @property
    def issues(self) -> tuple[Issue, ...]:
        """Catalog defects (not plain failed/partial runs), ordered by set id."""
        found: list[Issue] = []
        for set_id in sorted(self._sets):
            reason = self._reasons[set_id]
            if reason is None or reason in _STATUS_REASONS:
                continue
            found.append(Issue(set_id, reason, self._detail(self._sets[set_id], reason)))
        return tuple(found)

    def chain(self, set_id: str) -> tuple[BackupSet, ...]:
        """The set followed by its ancestors up to the root, stopping at a missing parent."""
        out: list[BackupSet] = []
        seen: set[str] = set()
        current: str | None = set_id
        while current is not None and current in self._sets and current not in seen:
            seen.add(current)
            node = self._sets[current]
            out.append(node)
            current = node.parent_id
        return tuple(out)

    def depth(self, set_id: str) -> int:
        """Length of the chain from this set to its root (a lone full has depth 1)."""
        cached = self._depth.get(set_id)
        if cached is None:
            cached = len(self.chain(set_id))
            self._depth[set_id] = cached
        return cached

    # -- internals --------------------------------------------------------------------------
    def _own_reason(self, s: BackupSet) -> str | None:
        if s.status is Status.FAILED:
            return REASON_FAILED
        if s.status is Status.PARTIAL:
            return REASON_PARTIAL
        if s.kind is Kind.FULL:
            return None
        if s.parent_id is None:
            return REASON_NO_PARENT
        parent = self._sets.get(s.parent_id)
        if parent is None:
            return REASON_UNKNOWN_PARENT
        if parent.client != s.client:
            return REASON_CROSS_CLIENT
        if s.kind is Kind.DIFFERENTIAL and parent.kind is not Kind.FULL:
            return REASON_DIFF_PARENT
        return None

    def _resolve(self) -> dict[str, str | None]:
        reasons: dict[str, str | None] = {}
        for start in sorted(self._sets):
            if start in reasons:
                continue
            stack: list[str] = []
            seen: set[str] = set()
            cycle: set[str] = set()
            current = start
            terminal: str | None
            while True:
                if current in reasons:
                    terminal = reasons[current]
                    break
                if current in seen:
                    cycle = set(stack[stack.index(current) :])
                    terminal = REASON_CYCLE
                    break
                seen.add(current)
                stack.append(current)
                node = self._sets[current]
                own = self._own_reason(node)
                if own is not None:
                    reasons[current] = own
                    stack.pop()
                    terminal = own
                    break
                if node.kind is Kind.FULL:
                    reasons[current] = None
                    stack.pop()
                    terminal = None
                    break
                assert node.parent_id is not None
                current = node.parent_id
            for node_id in reversed(stack):
                if terminal is None:
                    reasons[node_id] = None
                elif node_id in cycle:
                    reasons[node_id] = REASON_CYCLE
                else:
                    reasons[node_id] = REASON_BROKEN_CHAIN
        return reasons

    def _detail(self, s: BackupSet, reason: str) -> str:
        if reason == REASON_UNKNOWN_PARENT:
            return f"parent {s.parent_id} is not in the catalog"
        if reason == REASON_NO_PARENT:
            return f"{s.kind.value} set has no parent_id"
        if reason == REASON_CROSS_CLIENT:
            return f"parent {s.parent_id} belongs to another client"
        if reason == REASON_DIFF_PARENT:
            return f"differential parent {s.parent_id} is not a full"
        if reason == REASON_CYCLE:
            return "the set is part of a parent cycle"
        parent_reason = self._reasons.get(s.parent_id or "")
        return f"depends on {s.parent_id}, which is not restorable ({parent_reason})"


# -- loading and dumping --------------------------------------------------------------------------
def parse_sets(rows: Iterable[dict[str, Any]], *, source: str = "catalog") -> list[BackupSet]:
    sets: list[BackupSet] = []
    for number, row in enumerate(rows, start=1):
        try:
            sets.append(BackupSet.from_mapping(row))
        except ValueError as exc:
            raise CatalogError(f"{source}: entry {number}: {exc}") from exc
    return sets


def load_catalog(path: str | Path) -> Catalog:
    """Load a catalog from a ``.json`` (list, or ``{"sets": [...]}``) or ``.csv`` file."""
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise CatalogError(f"cannot read {target}: {exc.strerror or exc}") from exc
    suffix = target.suffix.lower()
    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise CatalogError(f"{target}: invalid JSON: {exc}") from exc
        if isinstance(data, dict):
            data = data.get("sets")
        if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
            raise CatalogError(f"{target}: expected a list of set objects or {{'sets': [...]}}")
        return Catalog(parse_sets(data, source=target.name))
    if suffix == ".csv":
        reader = csv.DictReader(text.splitlines())
        absent = [
            f
            for f in ("id", "client", "kind", "started_at", "size_bytes")
            if f not in (reader.fieldnames or [])
        ]
        if absent:
            raise CatalogError(f"{target}: missing column(s) {', '.join(absent)}")
        return Catalog(parse_sets(list(reader), source=target.name))
    raise CatalogError(f"{target}: unsupported catalog format {suffix!r} (use .json or .csv)")


def dump_json(sets: Iterable[BackupSet], path: str | Path) -> None:
    ordered = sorted(sets, key=lambda s: (s.client, s.started_at, s.id))
    Path(path).write_text(json.dumps([s.to_dict() for s in ordered], indent=1) + "\n")


def dump_csv(sets: Iterable[BackupSet], path: str | Path) -> None:
    ordered = sorted(sets, key=lambda s: (s.client, s.started_at, s.id))
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_CSV_FIELDS, lineterminator="\n")
        writer.writeheader()
        for s in ordered:
            row = s.to_dict()
            row["parent_id"] = s.parent_id or ""
            row["tags"] = ";".join(s.tags)
            writer.writerow(row)
