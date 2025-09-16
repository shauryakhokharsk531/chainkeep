from __future__ import annotations

from zoneinfo import ZoneInfo

from chainkeep.catalog import Catalog, Status
from chainkeep.synth import (
    CLIENT_COUNT,
    DAYS,
    FAILED_FULL_DATE,
    HOLD_TAG,
    ORPHAN_DATE,
    ORPHAN_PARENT,
    PLANTED,
    SINGLE_FAILURE_DATE,
    generate_catalog,
)

DENVER = ZoneInfo("America/Denver")


def local_date(s):
    return s.started_at.astimezone(DENVER).date()


def test_planted_dates_fall_on_the_weekdays_the_scenarios_need():
    assert FAILED_FULL_DATE.weekday() == 6  # Sunday
    assert ORPHAN_DATE.weekday() == 5  # Saturday
    assert SINGLE_FAILURE_DATE.weekday() == 3  # Thursday


def test_generation_is_deterministic_and_seed_sensitive():
    first = generate_catalog(clients=4, days=60)
    assert first == generate_catalog(clients=4, days=60)
    assert first != generate_catalog(seed=14, clients=4, days=60)


def test_catalog_shape(synth_catalog: Catalog):
    assert len(synth_catalog.clients()) == CLIENT_COUNT
    first_client = synth_catalog.for_client("clinic-01")
    assert len({local_date(s) for s in first_client}) == DAYS
    assert first_client[-1].started_at.astimezone(DENVER).date().isoformat() == "2026-11-25"
    sundays = [s for s in first_client if local_date(s).weekday() == 6]
    assert {s.kind.value for s in sundays} == {"full"}


def test_failure_and_partial_rates_are_near_the_stated_rates(synth_catalog: Catalog):
    statuses = [s.status for s in synth_catalog]
    failed = statuses.count(Status.FAILED) / len(statuses)
    partial = statuses.count(Status.PARTIAL) / len(statuses)
    assert 0.025 < failed < 0.035
    assert 0.007 < partial < 0.013


def test_full_sizes_grow_about_a_fifth_of_a_percent_a_week():
    sets = generate_catalog(clients=30, days=400, plant=False, failures=False)
    ratios = []
    for index in range(1, 31):
        fulls = [
            s.size_bytes
            for s in sets
            if s.client == f"clinic-{index:02d}" and s.kind.value == "full"
        ]
        ratios.append((sum(fulls[-8:]) / 8) / (sum(fulls[:8]) / 8))
    mean_ratio = sum(ratios) / len(ratios)
    # The first and last eight fulls are centred about 48 weeks apart: 48 x 0.2% = +9.6%.
    assert 1.04 < mean_ratio < 1.16


def test_failed_sunday_full_chains_following_incrementals_to_the_previous_full(synth_catalog):
    client = PLANTED["failed_full"]
    sets = {s.id: s for s in synth_catalog.for_client(client)}
    failed = next(s for s in sets.values() if local_date(s) == FAILED_FULL_DATE)
    assert failed.kind.value == "full" and failed.status is Status.FAILED
    monday = next(
        s for s in sets.values() if local_date(s).toordinal() == FAILED_FULL_DATE.toordinal() + 1
    )
    chain = [s for s in synth_catalog.chain(monday.id)]
    assert failed.id not in {s.id for s in chain}
    assert chain[-1].kind.value == "full" and local_date(chain[-1]) < FAILED_FULL_DATE
    assert synth_catalog.is_restorable(monday.id)


def test_orphan_incremental_is_reported_and_unrestorable(synth_catalog):
    issues = {i.set_id: i for i in synth_catalog.issues}
    orphan = next(
        s for s in synth_catalog.for_client(PLANTED["orphan"]) if local_date(s) == ORPHAN_DATE
    )
    assert orphan.parent_id == ORPHAN_PARENT
    assert issues[orphan.id].reason == "unknown_parent"
    assert [i.reason for i in issues.values()] == ["unknown_parent"]
    assert not synth_catalog.is_restorable(orphan.id)


def test_legal_hold_tags_one_set_the_last_in_march(synth_catalog):
    tagged = [s for s in synth_catalog if HOLD_TAG in s.tags]
    assert len(tagged) == 1
    (held,) = tagged
    assert held.client == PLANTED["legal_hold"]
    assert (local_date(held).year, local_date(held).month) == (2026, 3)
    march = [
        s
        for s in synth_catalog.for_client(held.client)
        if (local_date(s).year, local_date(s).month) == (2026, 3) and s.status is Status.OK
    ]
    assert held.id == max(march, key=lambda s: s.started_at).id


def test_dst_clinic_has_both_01_30s_on_the_fall_back_day(synth_catalog):
    sets = synth_catalog.for_client(PLANTED["dst"])
    nov1 = [s for s in sets if local_date(s).isoformat() == "2026-11-01"]
    stamps = sorted(s.started_at.strftime("%H:%M") for s in nov1)
    assert stamps == ["07:00", "07:30", "08:30"]
    mar7 = [s for s in sets if s.started_at.strftime("%Y-%m-%dT%H:%M") == "2026-03-08T06:30"]
    assert len(mar7) == 1 and local_date(mar7[0]).isoformat() == "2026-03-07"


def test_offline_clinic_has_no_sets_in_the_two_weeks(synth_catalog):
    weeks = {
        tuple(local_date(s).isocalendar()[:2]) for s in synth_catalog.for_client(PLANTED["offline"])
    }
    assert (2026, 40) not in weeks and (2026, 44) not in weeks
    assert (2026, 39) in weeks and (2026, 41) in weeks


def test_single_failure_clinic_has_exactly_one_failed_run(synth_catalog):
    sets = synth_catalog.for_client(PLANTED["single_failure"])
    bad = [s for s in sets if s.status is not Status.OK]
    assert [local_date(s) for s in bad] == [SINGLE_FAILURE_DATE]
