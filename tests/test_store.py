from __future__ import annotations

import pytest

from chainkeep.catalog import Catalog
from chainkeep.plan import apply_plan, build_plan
from chainkeep.policy import Policy
from chainkeep.store import LocalDirStore, MemoryStore, StoreError
from tests.helpers import at, make

NOW = at("2026-03-12T12:00:00+00:00")


def populated(tmp_path):
    sets = [
        make("f1", kind="full", when="2026-03-01T01:00:00Z", size=100),
        make("a1", parent="f1", when="2026-03-02T01:00:00Z"),
        make("a2", parent="a1", when="2026-03-03T01:00:00Z"),
        make("f2", kind="full", when="2026-03-08T01:00:00Z", size=100),
        make("b1", parent="f2", when="2026-03-09T01:00:00Z"),
    ]
    store = LocalDirStore(tmp_path / "nas")
    for s in sets:
        store.put(s, payload=b"x" * s.size_bytes)
    return store, sets


def files(store: LocalDirStore) -> set[str]:
    return {p.name for p in store.root.iterdir()}


def test_local_store_writes_a_payload_and_a_sidecar_per_set(tmp_path):
    store, sets = populated(tmp_path)
    assert files(store) == {f"{s.id}.{ext}" for s in sets for ext in ("bak", "json")}
    assert store.list_sets() == sorted(sets, key=lambda s: (s.started_at, s.id))


def test_deleted_files_match_the_plan_and_a_rerun_deletes_nothing(tmp_path):
    store, sets = populated(tmp_path)
    plan = build_plan(Catalog(sets), Policy(keep_last=1), NOW)
    assert plan.delete_order == ("a2", "a1", "f1")
    first = apply_plan(plan, store)
    assert first.deleted == ("a2", "a1", "f1")
    assert first.bytes_freed == 120
    assert files(store) == {"f2.bak", "f2.json", "b1.bak", "b1.json"}
    again = apply_plan(plan, store)
    assert again.deleted == () and again.already_gone == ("a2", "a1", "f1")
    # Re-planning from what the store now holds finds nothing left to delete.
    replanned = build_plan(Catalog(store.list_sets()), Policy(keep_last=1), NOW)
    assert replanned.delete_order == ()


def test_interrupted_delete_is_finished_by_the_next_run(tmp_path):
    store, sets = populated(tmp_path)
    (store.root / "a2.bak").unlink()  # payload gone, sidecar still lists the set
    plan = build_plan(Catalog(sets), Policy(keep_last=1), NOW)
    apply_plan(plan, store)
    assert "a2.json" not in files(store)


def test_unsafe_ids_and_unknown_sets_are_rejected(tmp_path):
    store, _ = populated(tmp_path)
    with pytest.raises(StoreError, match="unsafe"):
        store.delete("../outside")
    with pytest.raises(StoreError, match="no such set"):
        store.delete("ghost")


def test_corrupt_sidecar_is_reported(tmp_path):
    store, _ = populated(tmp_path)
    (store.root / "f1.json").write_text("{broken")
    with pytest.raises(StoreError, match="unreadable sidecar f1.json"):
        store.list_sets()


def test_missing_directory_is_an_empty_store(tmp_path):
    assert LocalDirStore(tmp_path / "none").list_sets() == []


def test_memory_store_rejects_unknown_delete():
    with pytest.raises(StoreError, match="no such set"):
        MemoryStore().delete("x")
