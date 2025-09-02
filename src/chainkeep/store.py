"""Storage back ends: a local directory (payload and JSON sidecar per set) and an in-memory fake."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Protocol

from chainkeep.catalog import BackupSet, CatalogError, parse_sets


class StoreError(Exception):
    """A storage operation failed."""


class OrphanError(StoreError):
    """A delete would leave a set without its parent."""


class Store(Protocol):
    def list_sets(self) -> list[BackupSet]: ...

    def delete(self, set_id: str) -> None: ...


class MemoryStore:
    """In-memory store. Like a repository that enforces references, it refuses orphaning deletes."""

    def __init__(self, sets: Iterable[BackupSet] = ()) -> None:
        self._sets = {s.id: s for s in sets}
        self.deletion_log: list[str] = []

    def list_sets(self) -> list[BackupSet]:
        return sorted(self._sets.values(), key=lambda s: (s.started_at, s.id))

    def delete(self, set_id: str) -> None:
        if set_id not in self._sets:
            raise StoreError(f"no such set {set_id!r}")
        children = [s.id for s in self._sets.values() if s.parent_id == set_id]
        if children:
            raise OrphanError(f"cannot delete {set_id}: {children[0]} still depends on it")
        del self._sets[set_id]
        self.deletion_log.append(set_id)


class LocalDirStore:
    """One directory, two files per set: ``<id>.bak`` (payload) and ``<id>.json`` (metadata).

    The set exists while its sidecar does. Deleting removes the payload first and the sidecar last,
    so an interrupted delete leaves a set that still lists and is deleted again by the next run.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _paths(self, set_id: str) -> tuple[Path, Path]:
        if not set_id or "/" in set_id or "\\" in set_id or set_id.startswith("."):
            raise StoreError(f"unsafe set id {set_id!r}")
        return self.root / f"{set_id}.bak", self.root / f"{set_id}.json"

    def put(self, backup: BackupSet, payload: bytes = b"") -> None:
        data, sidecar = self._paths(backup.id)
        self.root.mkdir(parents=True, exist_ok=True)
        data.write_bytes(payload)
        sidecar.write_text(json.dumps(backup.to_dict(), indent=1) + "\n", encoding="utf-8")

    def list_sets(self) -> list[BackupSet]:
        if not self.root.is_dir():
            return []
        rows = []
        for sidecar in sorted(self.root.glob("*.json")):
            try:
                rows.append(json.loads(sidecar.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError) as exc:
                raise StoreError(f"unreadable sidecar {sidecar.name}: {exc}") from exc
        try:
            sets = parse_sets(rows, source=str(self.root.name))
        except CatalogError as exc:
            raise StoreError(str(exc)) from exc
        return sorted(sets, key=lambda s: (s.started_at, s.id))

    def delete(self, set_id: str) -> None:
        data, sidecar = self._paths(set_id)
        if not sidecar.exists():
            raise StoreError(f"no such set {set_id!r}")
        data.unlink(missing_ok=True)
        sidecar.unlink()
