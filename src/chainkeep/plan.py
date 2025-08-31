"""The retention plan: what is kept and why, and the leaves-first order to delete the rest."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from chainkeep.catalog import BackupSet, Catalog, Issue
from chainkeep.closure import Keep, close
from chainkeep.policy import Policy
from chainkeep.select import select
from chainkeep.store import OrphanError, Store


@dataclass(frozen=True, slots=True)
class ClientPlan:
    client: str
    kept: tuple[Keep, ...]
    deleted: tuple[str, ...]
    bytes_before: int
    bytes_after: int

    @property
    def rule_kept(self) -> tuple[Keep, ...]:
        return tuple(k for k in self.kept if not k.dependency_only)

    @property
    def dependency_only(self) -> tuple[Keep, ...]:
        return tuple(k for k in self.kept if k.dependency_only)

    @property
    def dependency_bytes(self) -> int:
        return sum(k.size_bytes for k in self.dependency_only)

    @property
    def held(self) -> tuple[Keep, ...]:
        return tuple(k for k in self.kept if k.held)


@dataclass(frozen=True, slots=True)
class Plan:
    policy: Policy
    now: datetime
    clients: tuple[ClientPlan, ...]
    delete_order: tuple[str, ...]
    issues: tuple[Issue, ...]

    @property
    def bytes_before(self) -> int:
        return sum(c.bytes_before for c in self.clients)

    @property
    def bytes_after(self) -> int:
        return sum(c.bytes_after for c in self.clients)

    @property
    def kept_ids(self) -> frozenset[str]:
        return frozenset(k.id for c in self.clients for k in c.kept)

    def to_dict(self) -> dict[str, Any]:
        return {
            "now": self.now.isoformat().replace("+00:00", "Z"),
            "policy": self.policy.describe(),
            "bytes_before": self.bytes_before,
            "bytes_after": self.bytes_after,
            "clients": [
                {
                    "client": c.client,
                    "bytes_before": c.bytes_before,
                    "bytes_after": c.bytes_after,
                    "kept": [
                        {
                            "id": k.id,
                            "rules": list(k.rules),
                            "dependency_only": k.dependency_only,
                            "needed_by": k.needed_by,
                            "size_bytes": k.size_bytes,
                        }
                        for k in c.kept
                    ],
                    "deleted": list(c.deleted),
                }
                for c in self.clients
            ],
            "delete_order": list(self.delete_order),
            "issues": [
                {"set_id": i.set_id, "reason": i.reason, "detail": i.detail} for i in self.issues
            ],
        }


def order_deletes(catalog: Catalog, ids: list[str]) -> tuple[str, ...]:
    """Deepest sets first, so a child is always deleted before its parent.

    In an acyclic catalog a parent is exactly one level shallower than its child, so sorting by
    depth descending is a valid leaves-first order; ties are broken by time and id to keep the
    order total and stable. Members of a parent cycle share one depth and every member has a
    dependent, so no leaves-first order exists for them: ``apply_plan`` refuses such a plan.
    """
    return tuple(sorted(ids, key=lambda i: (-catalog.depth(i), catalog.get(i).started_at, i)))


def build_plan(catalog: Catalog, policy: Policy, now: datetime) -> Plan:
    keeps = close(catalog, select(catalog, policy, now))
    deleted = [s.id for s in catalog if s.id not in keeps]
    order = order_deletes(catalog, deleted)
    position = {set_id: n for n, set_id in enumerate(order)}
    clients: list[ClientPlan] = []
    for client in catalog.clients():
        sets = catalog.for_client(client)
        kept = tuple(keeps[s.id] for s in sets if s.id in keeps)
        gone = sorted((s.id for s in sets if s.id not in keeps), key=position.__getitem__)
        clients.append(
            ClientPlan(
                client=client,
                kept=kept,
                deleted=tuple(gone),
                bytes_before=sum(s.size_bytes for s in sets),
                bytes_after=sum(k.size_bytes for k in kept),
            )
        )
    return Plan(policy, now, tuple(clients), order, catalog.issues)


@dataclass(frozen=True, slots=True)
class ApplyResult:
    deleted: tuple[str, ...]
    already_gone: tuple[str, ...]
    bytes_freed: int


def _check_order(
    order: tuple[str, ...], present: dict[str, BackupSet], dependents: Counter[str]
) -> None:
    """Dry-run the delete order and raise OrphanError at the first delete that would be refused."""
    for set_id in order:
        target = present.pop(set_id, None)
        if target is None:
            continue
        if dependents[set_id]:
            raise OrphanError(
                f"refusing to delete {set_id}: {dependents[set_id]} dependent set(s) remain"
            )
        if target.parent_id is not None:
            dependents[target.parent_id] -= 1


def apply_plan(plan: Plan, store: Store) -> ApplyResult:
    """Delete the plan's sets from a store in plan order.

    The store is read once. A set that is already gone is skipped, which makes a rerun a no-op, and
    a delete is refused if any set still in the store names the target as its parent. The whole
    order is checked against the listing first, so a refusal (for example a parent cycle, where
    every member has a dependent) raises ``OrphanError`` before anything is deleted.
    """
    present = {s.id: s for s in store.list_sets()}
    dependents = Counter(s.parent_id for s in present.values() if s.parent_id is not None)
    _check_order(plan.delete_order, dict(present), Counter(dependents))
    deleted: list[str] = []
    gone: list[str] = []
    freed = 0
    for set_id in plan.delete_order:
        target = present.get(set_id)
        if target is None:
            gone.append(set_id)
            continue
        if dependents[set_id]:
            raise OrphanError(
                f"refusing to delete {set_id}: {dependents[set_id]} dependent set(s) remain"
            )
        store.delete(set_id)
        del present[set_id]
        if target.parent_id is not None:
            dependents[target.parent_id] -= 1
        deleted.append(set_id)
        freed += target.size_bytes
    return ApplyResult(tuple(deleted), tuple(gone), freed)
