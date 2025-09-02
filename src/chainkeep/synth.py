"""Seeded synthetic catalog: a managed service provider backing up 30 dental clinics.

Properties (all integer arithmetic, so the output is identical on every platform):

* every clinic runs at 01:00 America/Denver: a full on Sunday, an incremental on the other days;
  an incremental's parent is the most recent set that finished ``ok``;
* 3% of runs fail and 1% end partial; sizes grow by 0.2% of the base per week.

Planted cases, one clinic each, named in ``PLANTED``:

* ``failed_full``: a failed Sunday full, the following incrementals chain to the previous full;
* ``orphan``: a Saturday incremental whose parent is not in the catalog;
* ``legal_hold``: the last March 2026 set is tagged ``legal-hold``;
* ``dst``: extra runs around both 2026 clock changes, including both 01:30s of the fall-back day;
* ``offline``: no backups at all in ISO weeks 2026-W40 and 2026-W44;
* ``single_failure``: exactly one failed nightly and no other failed or partial run.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from chainkeep.catalog import BackupSet, Kind, Status

SEED = 13
CLIENT_COUNT = 30
DAYS = 400
END_DATE = date(2026, 11, 25)
SCHEDULE_TZ = "America/Denver"
RUN_TIME = time(1, 0)
FAIL_RATE = 0.03
PARTIAL_RATE = 0.01
WEEKLY_GROWTH_PERMILLE = 2  # 0.2% of the base size per week
DEMO_NOW = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)
HOLD_TAG = "legal-hold"

PLANTED = {
    "failed_full": "clinic-03",
    "orphan": "clinic-05",
    "legal_hold": "clinic-09",
    "dst": "clinic-12",
    "offline": "clinic-17",
    "single_failure": "clinic-22",
}
FAILED_FULL_DATE = date(2026, 6, 14)  # a Sunday
ORPHAN_DATE = date(2026, 8, 15)  # a Saturday
ORPHAN_PARENT = "clinic-05-missing-base"
SINGLE_FAILURE_DATE = date(2026, 11, 12)  # a Thursday
OFFLINE_WEEKS = frozenset({(2026, 40), (2026, 44)})
HOLD_MONTH = (2026, 3)


@dataclass(frozen=True, slots=True)
class _Event:
    when: datetime
    kind: Kind
    local_date: date
    tags: tuple[str, ...] = ()
    note: str = ""


def client_name(index: int) -> str:
    return f"clinic-{index:02d}"


def _local(day: date, at: time, tz: ZoneInfo, fold: int = 0) -> datetime:
    return datetime.combine(day, at, tzinfo=tz).replace(fold=fold).astimezone(UTC)


def _events(start: date, end: date, tz: ZoneInfo, *, dst_extras: bool) -> list[_Event]:
    events: list[_Event] = []
    day = start
    while day <= end:
        kind = Kind.FULL if day.weekday() == 6 else Kind.INCREMENTAL
        events.append(_Event(_local(day, RUN_TIME, tz), kind, day))
        day += timedelta(days=1)
    if dst_extras:
        extras = [
            (date(2026, 3, 7), time(23, 30), 0),  # evening before spring forward (UTC is Mar 8)
            (date(2026, 3, 8), time(3, 30), 0),  # first half hour after the clocks jump
            (date(2026, 10, 31), time(23, 30), 0),  # evening before fall back (UTC is Nov 1)
            (date(2026, 11, 1), time(1, 30), 0),  # 01:30 the first time (MDT)
            (date(2026, 11, 1), time(1, 30), 1),  # 01:30 the second time (MST)
        ]
        for day, at, fold in extras:
            if start <= day <= end:
                events.append(_Event(_local(day, at, tz, fold), Kind.INCREMENTAL, day, ("extra",)))
    events.sort(key=lambda e: e.when)
    return events


def generate_client(
    client: str,
    rng: random.Random,
    *,
    start: date,
    end: date,
    planted: str | None = None,
    failures: bool = True,
) -> list[BackupSet]:
    """One client's sets, oldest first. ``planted`` is a key of ``PLANTED`` or None."""
    tz = ZoneInfo(SCHEDULE_TZ)
    base_bytes = rng.randint(80, 400) * 10**9
    share_permille = rng.randint(10, 40)
    sets: list[BackupSet] = []
    last_ok: BackupSet | None = None
    for event in _events(start, end, tz, dst_extras=planted == "dst"):
        # Draw first so the random stream does not depend on which branch is taken below.
        roll = rng.random()
        noise = rng.randint(700, 1300)
        fail_share = rng.randint(5, 30)
        partial_share = rng.randint(30, 80)
        iso = event.local_date.isocalendar()
        if planted == "offline" and (iso[0], iso[1]) in OFFLINE_WEEKS:
            continue
        kind = event.kind
        if last_ok is None:
            kind = Kind.FULL
        weeks = (event.local_date - start).days // 7
        grown = base_bytes * (1000 + WEEKLY_GROWTH_PERMILLE * weeks) // 1000
        size = grown * noise // 1000
        if kind is not Kind.FULL:
            size = size * share_permille // 1000
        status = Status.OK
        if failures and planted != "single_failure":
            if roll < FAIL_RATE:
                status = Status.FAILED
            elif roll < FAIL_RATE + PARTIAL_RATE:
                status = Status.PARTIAL
        parent = last_ok.id if kind is not Kind.FULL and last_ok is not None else None
        if planted == "failed_full" and event.local_date == FAILED_FULL_DATE:
            status = Status.FAILED
        if planted == "single_failure" and event.local_date == SINGLE_FAILURE_DATE:
            status = Status.FAILED
        if planted == "orphan" and event.local_date == ORPHAN_DATE:
            parent, status = ORPHAN_PARENT, Status.OK
        if status is Status.FAILED:
            size = size * fail_share // 100
        elif status is Status.PARTIAL:
            size = size * partial_share // 100
        stamp = event.when.strftime("%Y%m%dT%H%M%SZ")
        backup = BackupSet(
            id=f"{client}-{stamp}-{kind.value[0]}",
            client=client,
            kind=kind,
            parent_id=parent,
            started_at=event.when,
            size_bytes=size,
            status=status,
            tags=event.tags,
        )
        sets.append(backup)
        if status is Status.OK:
            last_ok = backup
    if planted == "legal_hold":
        sets = _tag_last_in_month(sets, HOLD_MONTH, HOLD_TAG, tz)
    return sets


def _tag_last_in_month(
    sets: list[BackupSet], month: tuple[int, int], tag: str, tz: ZoneInfo
) -> list[BackupSet]:
    candidates = [
        s
        for s in sets
        if s.status is Status.OK
        and (s.started_at.astimezone(tz).year, s.started_at.astimezone(tz).month) == month
    ]
    if not candidates:
        return sets
    target = max(candidates, key=lambda s: (s.started_at, s.id))
    return [replace(s, tags=(*s.tags, tag)) if s.id == target.id else s for s in sets]


def generate_catalog(
    *,
    seed: int = SEED,
    clients: int = CLIENT_COUNT,
    days: int = DAYS,
    end: date = END_DATE,
    plant: bool = True,
    failures: bool = True,
) -> list[BackupSet]:
    """The full synthetic catalog for ``clients`` clinics and ``days`` days ending on ``end``."""
    start = end - timedelta(days=days - 1)
    by_client = {name: key for key, name in PLANTED.items()}
    sets: list[BackupSet] = []
    for index in range(1, clients + 1):
        name = client_name(index)
        rng = random.Random(seed * 1000 + index)
        planted = by_client.get(name) if plant else None
        sets.extend(
            generate_client(name, rng, start=start, end=end, planted=planted, failures=failures)
        )
    return sets
