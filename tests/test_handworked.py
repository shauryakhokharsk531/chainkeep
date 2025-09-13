"""A 60-day catalog worked out by hand.

One client, UTC, a backup at 01:00 every day from Monday 2026-01-05 (day 1) to Thursday 2026-03-05
(day 60). Day 1 and every Sunday are fulls (100 bytes), the rest incrementals (10 bytes) whose
parent is the most recent ``ok`` set. Day 40 (Fri Feb 13) failed and day 58 (Tue Mar 3) is partial.
Policy: keep_daily 7, keep_weekly 4, keep_monthly 2, reference time 2026-03-05 12:00Z.

Daily, newest first, with no restorable point on Mar 3: Mar 5 (d60), Mar 4 (d59), Mar 2 (d57),
Mar 1 (d56), Feb 28 (d55), Feb 27 (d54), Feb 26 (d53).
Weekly: W10 d60, W09 d56 (Sunday Mar 1), W08 d49 (Sunday Feb 22), W07 d42 (Sunday Feb 15).
Monthly: March d60, February d55 (Saturday Feb 28).
Dependencies: d60 -> d59 -> d57 -> d56; d55 -> d54 -> d53 -> d52 -> d51 -> d50 -> d49.
"""

from __future__ import annotations

from datetime import date, timedelta

from chainkeep.catalog import Catalog
from chainkeep.plan import build_plan
from chainkeep.policy import Policy
from chainkeep.select import select
from tests.helpers import at, make

NOW = at("2026-03-05T12:00:00+00:00")
POLICY = Policy(keep_daily=7, keep_weekly=4, keep_monthly=2)

KEPT = {
    "d42", "d49", "d50", "d51", "d52", "d53", "d54", "d55", "d56", "d57", "d59", "d60",
}  # fmt: skip
DEPENDENCY_ONLY = {"d50", "d51", "d52"}


def sixty_days() -> list:
    sets = []
    last_ok = None
    for k in range(1, 61):
        day = date(2026, 1, 5) + timedelta(days=k - 1)
        is_full = k == 1 or day.weekday() == 6
        status = "failed" if k == 40 else "partial" if k == 58 else "ok"
        sets.append(
            make(
                f"d{k:02d}",
                kind="full" if is_full else "incremental",
                parent=None if is_full else last_ok,
                when=f"{day.isoformat()}T01:00:00+00:00",
                size=100 if is_full else 10,
                status=status,
            )
        )
        if status == "ok":
            last_ok = f"d{k:02d}"
    return sets


def test_calendar_is_what_the_docstring_says():
    sets = {s.id: s for s in sixty_days()}
    assert sets["d60"].started_at.isoformat() == "2026-03-05T01:00:00+00:00"
    assert sets["d40"].started_at.weekday() == 4 and sets["d58"].started_at.weekday() == 1
    assert sets["d57"].parent_id == "d56" and sets["d59"].parent_id == "d57"
    assert sets["d41"].parent_id == "d39"


def test_rules_pick_exactly_the_hand_worked_sets():
    chosen = select(Catalog(sixty_days()), POLICY, NOW)
    assert chosen == {
        "d60": ("daily", "weekly", "monthly"),
        "d59": ("daily",),
        "d57": ("daily",),
        "d56": ("daily", "weekly"),
        "d55": ("daily", "monthly"),
        "d54": ("daily",),
        "d53": ("daily",),
        "d49": ("weekly",),
        "d42": ("weekly",),
    }


def test_plan_keeps_and_deletes_the_exact_id_sets():
    catalog = Catalog(sixty_days())
    plan = build_plan(catalog, POLICY, NOW)
    (client,) = plan.clients
    assert {k.id for k in client.kept} == KEPT
    assert {k.id for k in client.dependency_only} == DEPENDENCY_ONLY
    all_ids = {s.id for s in catalog}
    assert set(client.deleted) == all_ids - KEPT
    assert len(client.deleted) == 48
    assert "d40" in client.deleted and "d58" in client.deleted  # failed and partial are gone


def test_plan_bytes_before_and_after():
    plan = build_plan(Catalog(sixty_days()), POLICY, NOW)
    (client,) = plan.clients
    # 9 fulls and 51 incrementals before; 3 fulls (d42, d49, d56) and 9 incrementals after.
    assert client.bytes_before == 9 * 100 + 51 * 10 == 1410
    assert client.bytes_after == 3 * 100 + 9 * 10 == 390
    assert client.dependency_bytes == 30
    assert (plan.bytes_before, plan.bytes_after) == (1410, 390)
