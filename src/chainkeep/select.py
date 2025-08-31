"""Select restore points by rule.

Semantics (also described in the README):

* Only *restorable* sets are restore points. Failed and partial sets, and sets whose chain is
  broken, never count and never fill a bucket.
* ``keep_last N`` keeps the N newest restore points of a client.
* For ``daily``, ``weekly`` (ISO weeks), ``monthly`` and ``yearly`` rules, walk the client's restore
  points newest first and keep the newest point in each distinct bucket, stopping once N buckets
  have been kept. A bucket with no restore point is skipped and does not count towards N.
* Buckets are calendar periods in the policy's time zone, so a 23:30 local backup belongs to its
  local day even when UTC says tomorrow, and the repeated 01:30 on a fall-back day is one bucket.
* ``keep_within`` keeps every restore point newer than ``now - duration``.
* ``hold_tags`` keeps any set carrying one of the tags, whatever its status.

Newest first means ``(started_at, id)`` descending, so ties are broken by id and the result never
depends on input order.
"""

from __future__ import annotations

from datetime import datetime

from chainkeep.buckets import BUCKET_RULES, bucket_key
from chainkeep.catalog import BackupSet, Catalog
from chainkeep.policy import Policy

RULE_ORDER = ("last", *BUCKET_RULES, "within", "hold")


def select_points(points: list[BackupSet], policy: Policy, now: datetime) -> dict[str, list[str]]:
    """Rules by set id for one client. ``points`` are restorable sets, newest first."""
    kept: dict[str, list[str]] = {}
    tz = policy.tz

    def add(set_id: str, rule: str) -> None:
        kept.setdefault(set_id, []).append(rule)

    for point in points[: policy.keep_last]:
        add(point.id, "last")
    for rule in BUCKET_RULES:
        limit = getattr(policy, f"keep_{rule}")
        if not limit:
            continue
        seen: set[tuple[int, ...]] = set()
        for point in points:
            key = bucket_key(rule, point.started_at.astimezone(tz))
            if key in seen:
                continue
            if len(seen) == limit:
                break
            seen.add(key)
            add(point.id, rule)
    if policy.keep_within is not None:
        cutoff = now - policy.keep_within
        for point in points:
            if point.started_at >= cutoff:
                add(point.id, "within")
    return kept


def select(catalog: Catalog, policy: Policy, now: datetime) -> dict[str, tuple[str, ...]]:
    """Every set kept by a rule (or held), with the rules that kept it in canonical order."""
    chosen: dict[str, list[str]] = {}
    for client in catalog.clients():
        chosen.update(select_points(catalog.restorable_for(client), policy, now))
    if policy.hold_tags:
        wanted = set(policy.hold_tags)
        for s in catalog:
            if wanted.intersection(s.tags):
                chosen.setdefault(s.id, []).append("hold")
    return {set_id: tuple(sorted(rules, key=RULE_ORDER.index)) for set_id, rules in chosen.items()}
