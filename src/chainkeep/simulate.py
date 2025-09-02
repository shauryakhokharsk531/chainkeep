"""Replay a year of nightly and weekly backups, apply a policy every day, compare storage.

The schedule comes from ``chainkeep.synth`` (failures and growth, no planted cases) and is the same
for every policy given the same seed. After each day's backups the policy is planned against what
is still stored and the plan is applied. Steady-state storage is the mean stored bytes over the
last ``STEADY_DAYS`` days. That window is a convenience, not a proof of equilibrium: over 365 days
a yearly rule never fills and a 12-month rule barely does, so the figure still drifts upward.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from chainkeep.catalog import BackupSet, Catalog
from chainkeep.plan import build_plan
from chainkeep.policy import Policy
from chainkeep.synth import END_DATE, SCHEDULE_TZ, SEED, generate_catalog

STEADY_DAYS = 90


class SimulationError(ValueError):
    """The simulation cannot run with these inputs."""


@dataclass(frozen=True, slots=True)
class SimResult:
    policy: Policy
    daily_bytes: tuple[int, ...]
    final_sets: int

    @property
    def final_bytes(self) -> int:
        return self.daily_bytes[-1]

    @property
    def peak_bytes(self) -> int:
        return max(self.daily_bytes)

    @property
    def steady_bytes(self) -> int:
        window = self.daily_bytes[-STEADY_DAYS:]
        return sum(window) // len(window)


@dataclass(frozen=True, slots=True)
class Comparison:
    first: SimResult
    second: SimResult
    seed: int
    clients: int
    days: int

    @property
    def change_permille(self) -> int:
        """Steady-state storage of the second policy relative to the first, in permille."""
        return (
            (self.second.steady_bytes - self.first.steady_bytes) * 1000 // self.first.steady_bytes
        )


def _keeps_newest(policy: Policy) -> bool:
    return (
        policy.keep_last >= 1
        or policy.keep_daily >= 1
        or (policy.keep_within is not None and policy.keep_within >= timedelta(days=1))
    )


def _by_local_day(sets: list[BackupSet], tz: ZoneInfo) -> dict[date, list[BackupSet]]:
    days: dict[date, list[BackupSet]] = {}
    for s in sorted(sets, key=lambda s: (s.started_at, s.id)):
        days.setdefault(s.started_at.astimezone(tz).date(), []).append(s)
    return days


def simulate_policy(policy: Policy, schedule: list[BackupSet], end: date, days: int) -> SimResult:
    """Run one policy over a fixed backup schedule."""
    if not _keeps_newest(policy):
        raise SimulationError(
            "the policy must keep the newest backup (keep_last, keep_daily or keep_within of a day "
            "or more), otherwise the next incremental would have no base"
        )
    tz = ZoneInfo(SCHEDULE_TZ)
    arrivals = _by_local_day(schedule, tz)
    live: dict[str, BackupSet] = {}
    series: list[int] = []
    for offset in range(days):
        day = end - timedelta(days=days - 1 - offset)
        for s in arrivals.get(day, ()):
            if s.parent_id is not None and s.parent_id not in live:
                raise SimulationError(f"{s.id} arrived after its base {s.parent_id} was deleted")
            live[s.id] = s
        now = datetime.combine(day + timedelta(days=1), time(0), tzinfo=tz).astimezone(UTC)
        plan = build_plan(Catalog(live.values()), policy, now)
        for set_id in plan.delete_order:
            del live[set_id]
        series.append(sum(s.size_bytes for s in live.values()))
    return SimResult(policy, tuple(series), len(live))


def compare_policies(
    first: Policy,
    second: Policy,
    *,
    seed: int = SEED,
    clients: int = 3,
    days: int = 365,
    end: date = END_DATE,
) -> Comparison:
    """Simulate two policies on the same seeded schedule."""
    if clients < 1 or days < 1:
        raise SimulationError("clients and days must be at least 1")
    schedule = generate_catalog(
        seed=seed, clients=clients, days=days, end=end, plant=False, failures=True
    )
    return Comparison(
        simulate_policy(first, schedule, end, days),
        simulate_policy(second, schedule, end, days),
        seed,
        clients,
        days,
    )
