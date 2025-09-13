from __future__ import annotations

from datetime import timedelta

from chainkeep.catalog import Catalog
from chainkeep.coverage import coverage, worst_gap
from chainkeep.policy import Policy, contract_policy
from chainkeep.synth import DEMO_NOW, PLANTED
from tests.helpers import at, make


def by_client(report):
    return {c.client: c for c in report}


def test_offline_clinic_shows_weekly_coverage_six_of_eight(synth_catalog):
    report = by_client(coverage(synth_catalog, contract_policy(), DEMO_NOW))
    weekly = next(r for r in report[PLANTED["offline"]].rules if r.rule == "weekly")
    assert (weekly.covered, weekly.expected) == (6, 8)
    assert weekly.empty == ("2026-W40", "2026-W44")
    assert weekly.message() == ("weekly 6 of 8: 2026-W40 and 2026-W44 have no restorable backup")


def test_clinic_with_one_failed_nightly_has_a_48_hour_worst_gap(synth_catalog):
    report = by_client(coverage(synth_catalog, contract_policy(), DEMO_NOW))
    assert report[PLANTED["single_failure"]].worst_gap == timedelta(hours=48)
    daily = next(r for r in report[PLANTED["single_failure"]].rules if r.rule == "daily")
    assert daily.empty == ("2026-11-12",)
    assert (daily.covered, daily.expected) == (13, 14)


def test_history_shorter_than_the_rule_is_not_counted_as_missing(synth_catalog):
    report = by_client(coverage(synth_catalog, contract_policy(), DEMO_NOW))
    yearly = next(r for r in report["clinic-02"].rules if r.rule == "yearly")
    # 400 days of history reach back into 2025 only; 2026 is still filling.
    assert (yearly.requested, yearly.expected, yearly.covered) == (7, 1, 1)
    assert yearly.met and "history covers 1 of 7 requested" in yearly.message()


def test_current_bucket_is_not_counted():
    sets = [
        make("f", kind="full", when="2026-03-04T01:00:00Z"),
        make("g", kind="full", when="2026-03-10T01:00:00Z"),
    ]
    report = coverage(Catalog(sets), Policy(keep_daily=3), at("2026-03-10T12:00:00Z"))
    (daily,) = report[0].rules
    # Complete days before Mar 10 are Mar 9, 8 and 7, and the history starts on Mar 4.
    assert daily.empty == ("2026-03-07", "2026-03-08", "2026-03-09")


def test_worst_gap_rules():
    now = at("2026-03-31T00:00:00Z")
    pts = [at("2026-03-01T00:00:00Z"), at("2026-03-10T00:00:00Z"), at("2026-03-29T00:00:00Z")]
    # Between Mar 10 and Mar 29 is 19 days; the 30 day window starts Mar 1 so nothing is clipped.
    assert worst_gap(pts, now) == timedelta(days=19)
    # A 5 day window starts Mar 26, so the Mar 10 to Mar 29 stretch is clipped to Mar 26 to 29.
    assert worst_gap(pts, now, timedelta(days=5)) == timedelta(days=3)
    # The stretch after the last point runs to now.
    assert worst_gap([at("2026-03-01T00:00:00Z")], now) == timedelta(days=30)
    assert worst_gap([], now) is None


def test_client_with_no_restorable_point_has_no_gap_and_all_buckets_empty():
    catalog = Catalog([make("f", kind="full", status="failed", when="2026-03-01T01:00:00Z")])
    (item,) = coverage(catalog, Policy(keep_daily=2), at("2026-03-10T12:00:00Z"))
    assert item.worst_gap is None
    assert item.unmet[0].covered == 0
