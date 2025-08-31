"""Dependency closure: a kept set keeps every ancestor it needs to be restored."""

from __future__ import annotations

from dataclasses import dataclass

from chainkeep.catalog import Catalog


@dataclass(frozen=True, slots=True)
class Keep:
    """A set that survives the plan, and why."""

    id: str
    client: str
    size_bytes: int
    rules: tuple[str, ...]
    needed_by: str | None = None

    @property
    def dependency_only(self) -> bool:
        """Kept only because a kept set needs it, not because any rule chose it."""
        return not self.rules

    @property
    def held(self) -> bool:
        return "hold" in self.rules


def close(catalog: Catalog, selection: dict[str, tuple[str, ...]]) -> dict[str, Keep]:
    """Add the ancestors of every selected set.

    An incremental keeps its chain back to the full, a differential keeps its full. Ancestors that
    no rule chose are labelled dependency-only and record the newest selected set that needs them.
    """
    keeps: dict[str, Keep] = {}
    for set_id, rules in selection.items():
        s = catalog.get(set_id)
        keeps[set_id] = Keep(set_id, s.client, s.size_bytes, rules)
    newest_first = sorted(selection, key=lambda i: (catalog.get(i).started_at, i), reverse=True)
    for set_id in newest_first:
        for ancestor in catalog.chain(set_id)[1:]:
            if ancestor.id not in keeps:
                keeps[ancestor.id] = Keep(
                    ancestor.id, ancestor.client, ancestor.size_bytes, (), needed_by=set_id
                )
    return keeps
