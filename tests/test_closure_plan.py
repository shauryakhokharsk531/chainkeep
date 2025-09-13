from __future__ import annotations

import pytest

from chainkeep.catalog import Catalog
from chainkeep.closure import close
from chainkeep.plan import apply_plan, build_plan
from chainkeep.policy import Policy
from chainkeep.select import select
from chainkeep.store import MemoryStore, OrphanError
from tests.helpers import at, make

NOW = at("2026-03-12T12:00:00+00:00")


def week() -> list:
    """Sunday full, then one incremental a day: Mon, Tue, Wed, Thu."""
    return [
        make("sun", kind="full", when="2026-03-08T01:00:00Z", size=100),
        make("mon", parent="sun", when="2026-03-09T01:00:00Z"),
        make("tue", parent="mon", when="2026-03-10T01:00:00Z"),
        make("wed", parent="tue", when="2026-03-11T01:00:00Z"),
        make("thu", parent="wed", when="2026-03-12T01:00:00Z"),
    ]


def test_keeping_a_wednesday_incremental_keeps_the_chain_as_dependency_only():
    catalog = Catalog(week()[:4])  # Sunday to Wednesday
    selection = select(catalog, Policy(keep_last=1), NOW)
    assert selection == {"wed": ("last",)}
    keeps = close(catalog, selection)
    assert set(keeps) == {"wed", "tue", "mon", "sun"}
    assert [keeps[i].dependency_only for i in ("wed", "tue", "mon", "sun")] == [
        False,
        True,
        True,
        True,
    ]
    assert keeps["tue"].needed_by == "wed" and keeps["sun"].needed_by == "wed"
    plan = build_plan(catalog, Policy(keep_last=1), NOW)
    (client,) = plan.clients
    assert client.deleted == ()
    assert client.dependency_bytes == 100 + 10 + 10


def test_differential_keeps_its_full_but_not_the_incrementals_between():
    sets = [
        make("full", kind="full", when="2026-03-08T01:00:00Z", size=100),
        make("inc", parent="full", when="2026-03-09T01:00:00Z"),
        make("diff", kind="differential", parent="full", when="2026-03-10T01:00:00Z", size=30),
    ]
    plan = build_plan(Catalog(sets), Policy(keep_last=1), NOW)
    (client,) = plan.clients
    assert {k.id for k in client.kept} == {"diff", "full"}
    assert client.deleted == ("inc",)
    assert client.bytes_after == 130


def test_delete_order_is_leaves_first_and_total():
    sets = week() + [
        make("old_full", kind="full", when="2026-03-01T01:00:00Z"),
        make("old_a", parent="old_full", when="2026-03-02T01:00:00Z"),
        make("old_b", parent="old_a", when="2026-03-03T01:00:00Z"),
    ]
    catalog = Catalog(sets)
    plan = build_plan(catalog, Policy(keep_last=1), NOW)
    assert plan.delete_order == ("old_b", "old_a", "old_full")
    position = {sid: n for n, sid in enumerate(plan.delete_order)}
    for sid in plan.delete_order:
        for child in catalog.children(sid):
            assert position[child] < position[sid]


def test_replaying_the_plan_on_the_fake_store_never_orphans_a_child():
    # Three clients, each with a six-set chain that the plan deletes as a whole.
    sets = []
    for c in range(3):
        client = f"c{c}"
        sets.append(make(f"{client}f", client=client, kind="full", when="2026-02-01T01:00:00Z"))
        parent = f"{client}f"
        for d in range(2, 7):
            sid = f"{client}i{d}"
            sets.append(make(sid, client=client, parent=parent, when=f"2026-02-0{d}T01:00:00Z"))
            parent = sid
        sets.append(
            make(f"{client}keeper", client=client, kind="full", when="2026-03-11T01:00:00Z")
        )
    plan = build_plan(Catalog(sets), Policy(keep_last=1), NOW)
    assert len(plan.delete_order) == 18
    # The fake raises OrphanError on any delete that leaves a child behind.
    store = MemoryStore(sets)
    outcome = apply_plan(plan, store)
    assert store.deletion_log == list(plan.delete_order)
    assert set(outcome.deleted) == set(plan.delete_order)
    remaining = {s.id for s in store.list_sets()}
    assert remaining == {"c0keeper", "c1keeper", "c2keeper"}


def test_fake_store_refuses_a_parent_first_order():
    store = MemoryStore(week())
    with pytest.raises(OrphanError, match="mon still depends on it"):
        store.delete("sun")
    assert store.deletion_log == []


def test_apply_refuses_to_orphan_a_set_the_catalog_did_not_know():
    old = make("a", kind="full", when="2026-03-01T01:00:00Z")
    new = make("b", kind="full", when="2026-03-02T01:00:00Z")
    plan = build_plan(Catalog([old, new]), Policy(keep_last=1), NOW)
    assert plan.delete_order == ("a",)
    store = MemoryStore([old, new, make("surprise", parent="a", when="2026-03-03T01:00:00Z")])
    with pytest.raises(OrphanError, match="refusing to delete a"):
        apply_plan(plan, store)
    assert store.deletion_log == []


def test_held_set_and_its_chain_are_never_deleted_and_are_reported_held():
    sets = week() + [make("later", kind="full", when="2026-03-12T05:00:00Z")]
    sets[2] = make("tue", parent="mon", when="2026-03-10T01:00:00Z", tags=("legal-hold",))
    policy = Policy(keep_last=1, hold_tags=("legal-hold",))
    plan = build_plan(Catalog(sets), policy, NOW)
    (client,) = plan.clients
    kept = {k.id: k for k in client.kept}
    assert set(kept) == {"later", "tue", "mon", "sun"}
    assert [k.id for k in client.held] == ["tue"]
    assert kept["mon"].dependency_only and kept["sun"].dependency_only
    assert set(client.deleted) == {"wed", "thu"}
    assert not {"tue", "mon", "sun"} & set(plan.delete_order)


def test_plan_json_shape_and_issues():
    sets = [make("f", kind="full"), make("lost", parent="gone", when="2026-01-06T01:00:00Z")]
    plan = build_plan(Catalog(sets), Policy(keep_last=1), NOW)
    data = plan.to_dict()
    assert data["delete_order"] == ["lost"]
    assert data["issues"][0]["reason"] == "unknown_parent"
    assert data["clients"][0]["kept"][0]["rules"] == ["last"]
    assert data["bytes_before"] == 20 and data["bytes_after"] == 10


def test_apply_refuses_a_parent_cycle_before_deleting_anything():
    catalog = Catalog(
        [
            make("f", kind="full", when="2026-01-09T01:00:00+00:00"),
            make("a", parent="b", when="2026-01-05T01:00:00+00:00"),
            make("b", parent="a", when="2026-01-06T01:00:00+00:00"),
            make("tail", parent="a", when="2026-01-07T01:00:00+00:00"),
        ]
    )
    plan = build_plan(catalog, Policy(keep_last=1), at("2026-01-10T00:00:00+00:00"))
    assert set(plan.delete_order) == {"a", "b", "tail"}
    store = MemoryStore(catalog)
    with pytest.raises(OrphanError):
        apply_plan(plan, store)
    assert store.deletion_log == []
    assert {s.id for s in store.list_sets()} == {"f", "a", "b", "tail"}
