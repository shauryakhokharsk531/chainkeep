"""Small builders shared by the tests."""

from __future__ import annotations

from datetime import datetime

from chainkeep.catalog import BackupSet, Kind, Status


def at(text: str) -> datetime:
    return datetime.fromisoformat(text)


def make(
    set_id: str,
    *,
    client: str = "c1",
    kind: str = "incremental",
    parent: str | None = None,
    when: str = "2026-01-05T01:00:00+00:00",
    size: int = 10,
    status: str = "ok",
    tags: tuple[str, ...] = (),
) -> BackupSet:
    return BackupSet(
        id=set_id,
        client=client,
        kind=Kind(kind),
        parent_id=parent,
        started_at=at(when),
        size_bytes=size,
        status=Status(status),
        tags=tags,
    )
