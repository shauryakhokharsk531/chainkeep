"""Coverage: are the promises in the policy actually met by what is in the catalog?

Two checks per client:

* the worst gap between restorable points over the last 30 days, and
* for each calendar rule, how many of the last N *complete* buckets hold a restorable point.

The bucket containing ``now`` is still filling, so it is not counted. Buckets older than the
client's first set in the catalog are not counted either, because nothing could have existed then;
the report says how many of the N requested buckets the history covers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from chainkeep.buckets import BUCKET_RULES, bucket_key, bucket_label, previous_buckets
from chainkeep.catalog import Catalog
from chainkeep.policy import Policy

GAP_WINDOW = timedelta(days=30)


@dataclass(frozen=True, slots=True)
class RuleCoverage:
    rule: str
    requested: int
    expected: int
    covered: int
    empty: tuple[str, ...]

    @property
    def met(self) -> bool:
        return not self.empty

    def message(self) -> str:
        text = f"{self.rule} {self.covered} of {self.expected}"
        if self.empty:
            verb = "has" if len(self.empty) == 1 else "have"
            text += f": {_join(self.empty)} {verb} no restorable backup"
        if self.expected < self.requested:
            text += f" (history covers {self.expected} of {self.requested} requested)"
        return text


@dataclass(frozen=True, slots=True)
class ClientCoverage:
    client: str
    worst_gap: timedelta | None
    rules: tuple[RuleCoverage, ...]

    @property
    def unmet(self) -> tuple[RuleCoverage, ...]:
        return tuple(r for r in self.rules if not r.met)


def _join(items: tuple[str, ...]) -> str:
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


def worst_gap(
    points: list[datetime], now: datetime, window: timedelta = GAP_WINDOW
) -> timedelta | None:
    """Longest stretch inside ``[now - window, now]`` with no restorable point.

    ``points`` are restorable start times, oldest first. The stretch after the last point runs to
    ``now``. The stretch before the first point is ignored, since nothing existed yet. None when
    there is no restorable point at all.
    """
    seen = [p for p in points if p <= now]
    if not seen:
        return None
    start = now - window
    worst = timedelta(0)
    for left, right in zip(seen, [*seen[1:], now], strict=True):
        if right <= start:
            continue
        worst = max(worst, right - max(left, start))
    return worst


def coverage(
    catalog: Catalog, policy: Policy, now: datetime, *, window: timedelta = GAP_WINDOW
) -> list[ClientCoverage]:
    tz = policy.tz
    now_local = now.astimezone(tz)
    report: list[ClientCoverage] = []
    for client in catalog.clients():
        history_start = catalog.for_client(client)[0].started_at.astimezone(tz)
        points = catalog.restorable_for(client)
        rules: list[RuleCoverage] = []
        for rule in BUCKET_RULES:
            requested = getattr(policy, f"keep_{rule}")
            if not requested:
                continue
            first_key = bucket_key(rule, history_start)
            expected = [k for k in previous_buckets(rule, now_local, requested) if k >= first_key]
            held = {bucket_key(rule, p.started_at.astimezone(tz)) for p in points}
            empty = tuple(bucket_label(rule, k) for k in reversed(expected) if k not in held)
            rules.append(
                RuleCoverage(rule, requested, len(expected), len(expected) - len(empty), empty)
            )
        gap = worst_gap([p.started_at for p in reversed(points)], now, window)
        report.append(ClientCoverage(client, gap, tuple(rules)))
    return report
