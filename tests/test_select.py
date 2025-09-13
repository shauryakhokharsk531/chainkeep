from __future__ import annotations

from datetime import timedelta

from chainkeep.catalog import Catalog
from chainkeep.policy import Policy
from chainkeep.select import select
from tests.helpers import at, make

NOW = at("2026-03-10T12:00:00+00:00")


def nightly(prefix: str, first: str, count: int, **kw):
    """Fulls only, one per day at 01:00 UTC starting on ``first``."""
    start = at(first)
    return [
        make(f"{prefix}{n:02d}", kind="full", when=(start + timedelta(days=n)).isoformat(), **kw)
        for n in range(count)
    ]


def test_failed_set_is_never_selected_and_partial_never_fills_a_bucket():
    sets = [
        make("d1", kind="full", when="2026-03-07T01:00:00Z"),
        make("d2", kind="full", when="2026-03-08T01:00:00Z", status="partial"),
        make("d3", kind="full", when="2026-03-09T01:00:00Z", status="failed"),
        make("d4", kind="full", when="2026-03-10T01:00:00Z"),
    ]
    chosen = select(Catalog(sets), Policy(keep_daily=3), NOW)
    # d2 and d3 are skipped, so the three buckets are Mar 10, Mar 7 and nothing older: two kept.
    assert set(chosen) == {"d4", "d1"}
    chosen_last = select(Catalog(sets), Policy(keep_last=2), NOW)
    assert set(chosen_last) == {"d4", "d1"}


def test_empty_buckets_do_not_count_towards_the_limit():
    sets = [
        make("a", kind="full", when="2026-03-01T01:00:00Z"),
        make("b", kind="full", when="2026-03-05T01:00:00Z"),
        make("c", kind="full", when="2026-03-09T01:00:00Z"),
    ]
    assert set(select(Catalog(sets), Policy(keep_daily=2), NOW)) == {"c", "b"}


def test_newest_point_in_each_bucket_wins():
    sets = [
        make("early", kind="full", when="2026-03-09T01:00:00Z"),
        make("late", kind="full", when="2026-03-09T20:00:00Z"),
    ]
    assert select(Catalog(sets), Policy(keep_daily=1), NOW) == {"late": ("daily",)}


def test_ties_break_by_id_whatever_the_input_order():
    one = make("a", kind="full", when="2026-03-09T01:00:00Z")
    two = make("b", kind="full", when="2026-03-09T01:00:00Z")
    for order in ([one, two], [two, one]):
        assert select(Catalog(order), Policy(keep_last=1), NOW) == {"b": ("last",)}


def test_buckets_use_local_dates_not_utc_dates():
    # Denver is on MDT (UTC-6) after 2026-03-08: 22:30 local on Mar 8 is 04:30 UTC on Mar 9.
    sets = [
        make("evening", kind="full", when="2026-03-09T04:30:00+00:00"),
        make("night", kind="full", when="2026-03-09T09:00:00+00:00"),  # 03:00 local, Mar 9
    ]
    local = select(Catalog(sets), Policy(keep_daily=2, timezone="America/Denver"), NOW)
    utc = select(Catalog(sets), Policy(keep_daily=2), NOW)
    assert set(local) == {"evening", "night"}  # two local days
    assert set(utc) == {"night"}  # both in one UTC day


def test_fall_back_day_counts_each_hour_once_in_its_bucket():
    # 2026-11-01 01:30 happens twice in Denver: 07:30Z (MDT) and 08:30Z (MST).
    sets = [
        make("oct31", kind="full", when="2026-10-31T07:00:00Z"),
        make("first", kind="full", when="2026-11-01T07:30:00Z"),
        make("second", kind="full", when="2026-11-01T08:30:00Z"),
        make("nov2", kind="full", when="2026-11-02T08:00:00Z"),
    ]
    chosen = select(
        Catalog(sets), Policy(keep_daily=3, timezone="America/Denver"), at("2026-11-03T12:00:00Z")
    )
    assert set(chosen) == {"nov2", "second", "oct31"}


def test_weekly_buckets_follow_iso_weeks_across_the_new_year():
    # 2025-12-29 (Monday) is in ISO week 2026-W01, 2025-12-28 (Sunday) is in 2025-W52.
    sets = [
        make("sun", kind="full", when="2025-12-28T12:00:00Z"),
        make("mon", kind="full", when="2025-12-29T12:00:00Z"),
        make("jan2", kind="full", when="2026-01-02T12:00:00Z"),
    ]
    chosen = select(Catalog(sets), Policy(keep_weekly=2), at("2026-01-05T00:00:00Z"))
    assert chosen == {"jan2": ("weekly",), "sun": ("weekly",)}


def test_monthly_and_yearly_buckets():
    sets = [
        make("y24", kind="full", when="2024-12-31T12:00:00Z"),
        make("y25a", kind="full", when="2025-06-01T12:00:00Z"),
        make("y25b", kind="full", when="2025-06-20T12:00:00Z"),
        make("y25c", kind="full", when="2025-12-01T12:00:00Z"),
    ]
    now = at("2026-01-10T00:00:00Z")
    assert select(Catalog(sets), Policy(keep_yearly=2), now) == {
        "y25c": ("yearly",),
        "y24": ("yearly",),
    }
    assert set(select(Catalog(sets), Policy(keep_monthly=3), now)) == {"y25c", "y25b", "y24"}


def test_keep_within_and_keep_last_report_their_own_rules():
    sets = nightly("n", "2026-03-01T01:00:00Z", 10)
    chosen = select(Catalog(sets), Policy(keep_last=1, keep_within=timedelta(days=2)), NOW)
    assert chosen == {"n09": ("last", "within"), "n08": ("within",)}


def test_hold_tag_keeps_a_set_whatever_its_status():
    sets = [
        make("held_failed", kind="full", status="failed", tags=("legal-hold",)),
        make("plain", kind="full", when="2026-03-09T01:00:00Z"),
    ]
    chosen = select(Catalog(sets), Policy(keep_last=1, hold_tags=("legal-hold",)), NOW)
    assert chosen == {"plain": ("last",), "held_failed": ("hold",)}


def test_unrestorable_chain_never_supplies_a_restore_point():
    sets = [
        make("f", kind="full", when="2026-03-01T01:00:00Z", status="failed"),
        make("i", parent="f", when="2026-03-02T01:00:00Z"),
    ]
    assert select(Catalog(sets), Policy(keep_last=5), NOW) == {}
