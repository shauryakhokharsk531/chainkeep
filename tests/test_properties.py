"""Properties checked with hypothesis on random catalogs (150 examples each)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from chainkeep.catalog import BackupSet, Catalog, Kind, Status
from chainkeep.plan import apply_plan, build_plan
from chainkeep.policy import COUNT_FIELDS, Policy
from chainkeep.select import select
from chainkeep.store import MemoryStore

PROPERTY = settings(
    max_examples=150,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

# Starting points that put clock changes inside the generated range.
BASES = [
    datetime(2026, 1, 1, tzinfo=UTC),
    datetime(2026, 3, 6, 12, tzinfo=UTC),
    datetime(2026, 10, 30, 18, tzinfo=UTC),
    datetime(2025, 12, 20, tzinfo=UTC),
]
ZONES = ["UTC", "America/Denver", "Pacific/Auckland", "Asia/Kolkata"]


@st.composite
def catalogs(draw) -> Catalog:
    """Random chains for one or two clients: mixed kinds and statuses, ties, defects, holds."""
    sets: list[BackupSet] = []
    for client in ("c1", "c2")[: draw(st.integers(1, 2))]:
        now = draw(st.sampled_from(BASES))
        ids: list[str] = []
        last_full: str | None = None
        for n in range(draw(st.integers(1, 28))):
            now += timedelta(minutes=draw(st.one_of(st.integers(0, 90), st.integers(0, 60 * 40))))
            set_id = f"{client}-{n:02d}"
            kind = Kind.FULL if n == 0 else draw(st.sampled_from(list(Kind)))
            if kind is Kind.DIFFERENTIAL and last_full is None:
                kind = Kind.INCREMENTAL
            pick = draw(st.integers(0, 9))
            if kind is Kind.FULL:
                parent = None
            elif kind is Kind.DIFFERENTIAL:
                parent = last_full
            elif pick == 9:
                parent = f"{client}-missing"
            elif pick >= 7 and ids:
                parent = ids[draw(st.integers(0, len(ids) - 1))]
            else:
                parent = ids[-1] if ids else f"{client}-missing"
            status = draw(st.sampled_from([Status.OK] * 7 + [Status.FAILED, Status.PARTIAL]))
            tags = ("legal-hold",) if draw(st.integers(0, 19)) == 0 else ()
            sets.append(
                BackupSet(
                    id=set_id,
                    client=client,
                    kind=kind,
                    parent_id=parent,
                    started_at=now,
                    size_bytes=draw(st.integers(1, 1000)),
                    status=status,
                    tags=tags,
                )
            )
            ids.append(set_id)
            if kind is Kind.FULL:
                last_full = set_id
    return Catalog(sets)


@st.composite
def policies(draw) -> Policy:
    counts = {name: draw(st.integers(0, 6)) for name in COUNT_FIELDS}
    within = draw(st.one_of(st.none(), st.integers(1, 24 * 40).map(lambda h: timedelta(hours=h))))
    if not any(counts.values()) and within is None:
        counts["keep_last"] = 1
    return Policy(
        **counts,
        keep_within=within,
        hold_tags=draw(st.sampled_from([(), ("legal-hold",)])),
        timezone=draw(st.sampled_from(ZONES)),
    )


@st.composite
def reference_times(draw, catalog: Catalog) -> datetime:
    return max(s.started_at for s in catalog) + timedelta(hours=draw(st.integers(0, 24 * 60)))


@st.composite
def scenario(draw):
    catalog = draw(catalogs())
    return catalog, draw(policies()), draw(reference_times(catalog))


@PROPERTY
@given(scenario())
def test_every_kept_restore_point_is_restorable_after_the_plan(case):
    catalog, policy, now = case
    plan = build_plan(catalog, policy, now)
    selection = select(catalog, policy, now)
    after = Catalog(s for s in catalog if s.id in plan.kept_ids)
    for set_id, rules in selection.items():
        if rules != ("hold",):
            assert catalog.is_restorable(set_id) and catalog.get(set_id).status is Status.OK
    for client_plan in plan.clients:
        for keep in client_plan.rule_kept:
            if keep.rules != ("hold",):
                assert catalog.is_restorable(keep.id)
    for kept in plan.kept_ids:
        # Nothing a kept set depends on was deleted, and restorability is unchanged.
        assert after.is_restorable(kept) == catalog.is_restorable(kept)
        for ancestor in catalog.chain(kept):
            assert ancestor.id in plan.kept_ids


@PROPERTY
@given(scenario())
def test_applying_the_plan_and_replanning_deletes_nothing(case):
    catalog, policy, now = case
    plan = build_plan(catalog, policy, now)
    survivors = Catalog(s for s in catalog if s.id in plan.kept_ids)
    again = build_plan(survivors, policy, now)
    assert again.delete_order == ()
    assert again.kept_ids == plan.kept_ids


@PROPERTY
@given(scenario(), st.sampled_from(list(COUNT_FIELDS) + ["keep_within"]), st.integers(1, 5))
def test_raising_a_keep_count_never_deletes_what_the_smaller_policy_kept(case, field, extra):
    catalog, policy, now = case
    if field == "keep_within":
        current = policy.keep_within or timedelta(0)
        bigger = policy.with_(keep_within=current + timedelta(days=extra))
    else:
        bigger = policy.with_(**{field: getattr(policy, field) + extra})
    small_kept = build_plan(catalog, policy, now).kept_ids
    big_kept = build_plan(catalog, bigger, now).kept_ids
    assert small_kept <= big_kept


def oracle(catalog: Catalog, policy: Policy, now: datetime) -> set[str]:
    """Brute force: enumerate every bucket explicitly, then take the newest N non-empty ones."""
    tz = policy.tz
    chosen: set[str] = set()
    calendars = {
        "daily": lambda t: (t.year, t.month, t.day),
        "weekly": lambda t: tuple(t.isocalendar())[:2],
        "monthly": lambda t: (t.year, t.month),
        "yearly": lambda t: (t.year,),
    }
    for client in catalog.clients():
        points = [s for s in catalog.for_client(client) if catalog.is_restorable(s.id)]
        newest_first = sorted(points, key=lambda s: (s.started_at, s.id), reverse=True)
        chosen |= {s.id for s in newest_first[: policy.keep_last]}
        for rule, key_of in calendars.items():
            buckets: dict[tuple, list[BackupSet]] = {}
            for s in points:
                buckets.setdefault(key_of(s.started_at.astimezone(tz)), []).append(s)
            for key in sorted(buckets, reverse=True)[: getattr(policy, f"keep_{rule}")]:
                chosen.add(max(buckets[key], key=lambda s: (s.started_at, s.id)).id)
        if policy.keep_within is not None:
            cutoff = now - policy.keep_within
            chosen |= {s.id for s in points if s.started_at >= cutoff}
    chosen |= {s.id for s in catalog if set(policy.hold_tags) & set(s.tags)}
    return chosen


@PROPERTY
@given(scenario())
def test_bucket_selection_equals_the_brute_force_oracle(case):
    catalog, policy, now = case
    assert set(select(catalog, policy, now)) == oracle(catalog, policy, now)


@PROPERTY
@given(scenario())
def test_replaying_a_plan_never_deletes_a_set_with_a_surviving_child(case):
    catalog, policy, now = case
    plan = build_plan(catalog, policy, now)
    store = MemoryStore(catalog)  # raises OrphanError if any delete leaves a child behind
    apply_plan(plan, store)
    assert {s.id for s in store.list_sets()} == plan.kept_ids
