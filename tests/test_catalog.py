from __future__ import annotations

import json

import pytest

from chainkeep.catalog import (
    BackupSet,
    Catalog,
    CatalogError,
    Kind,
    dump_csv,
    dump_json,
    load_catalog,
)
from tests.helpers import at, make


def chain_catalog() -> Catalog:
    return Catalog(
        [
            make("f", kind="full", when="2026-01-04T01:00:00Z"),
            make("i1", parent="f", when="2026-01-05T01:00:00Z"),
            make("i2", parent="i1", when="2026-01-06T01:00:00Z"),
        ]
    )


def test_chain_runs_from_set_to_root_and_depth_counts_it():
    catalog = chain_catalog()
    assert [s.id for s in catalog.chain("i2")] == ["i2", "i1", "f"]
    assert catalog.depth("i2") == 3
    assert catalog.depth("f") == 1
    assert catalog.issues == ()


def test_unknown_parent_makes_set_and_descendants_unrestorable():
    catalog = Catalog(
        [
            make("f", kind="full", when="2026-01-04T01:00:00Z"),
            make("lost", parent="nowhere", when="2026-01-05T01:00:00Z"),
            make("child", parent="lost", when="2026-01-06T01:00:00Z"),
        ]
    )
    assert catalog.is_restorable("f")
    assert catalog.reason("lost") == "unknown_parent"
    assert catalog.reason("child") == "broken_chain"
    issues = {i.set_id: i for i in catalog.issues}
    assert issues["lost"].detail == "parent nowhere is not in the catalog"
    assert "depends on lost" in issues["child"].detail


def test_child_of_failed_set_marks_rest_of_chain_unrestorable():
    catalog = Catalog(
        [
            make("f", kind="full", when="2026-01-04T01:00:00Z"),
            make("i1", parent="f", status="failed", when="2026-01-05T01:00:00Z"),
            make("i2", parent="i1", when="2026-01-06T01:00:00Z"),
            make("i3", parent="i2", when="2026-01-07T01:00:00Z"),
        ]
    )
    assert [catalog.reason(i) for i in ("f", "i1", "i2", "i3")] == [
        None,
        "failed",
        "broken_chain",
        "broken_chain",
    ]
    # A failed run is a status, not a catalog defect, so only its dependents are issues.
    assert [i.set_id for i in catalog.issues] == ["i2", "i3"]


def test_partial_set_is_not_restorable():
    catalog = Catalog([make("f", kind="full", status="partial")])
    assert catalog.reason("f") == "partial"
    assert catalog.restorable_for("c1") == []


def test_cycles_and_self_parent_are_detected():
    catalog = Catalog(
        [
            make("a", parent="b", when="2026-01-05T01:00:00Z"),
            make("b", parent="a", when="2026-01-06T01:00:00Z"),
            make("c", parent="c", when="2026-01-07T01:00:00Z"),
            make("tail", parent="a", when="2026-01-08T01:00:00Z"),
        ]
    )
    assert catalog.reason("a") == "cycle"
    assert catalog.reason("b") == "cycle"
    assert catalog.reason("c") == "cycle"
    assert catalog.reason("tail") == "broken_chain"
    assert len(catalog.chain("a")) == 2  # the walk stops instead of looping


def test_differential_needs_a_full_parent():
    catalog = Catalog(
        [
            make("f", kind="full", when="2026-01-04T01:00:00Z"),
            make("i", parent="f", when="2026-01-05T01:00:00Z"),
            make("d_ok", kind="differential", parent="f", when="2026-01-06T01:00:00Z"),
            make("d_bad", kind="differential", parent="i", when="2026-01-07T01:00:00Z"),
        ]
    )
    assert catalog.is_restorable("d_ok")
    assert catalog.reason("d_bad") == "differential_parent_not_full"


def test_parent_in_another_client_is_rejected():
    catalog = Catalog(
        [
            make("f", kind="full", client="a"),
            make("i", parent="f", client="b", when="2026-01-06T01:00:00Z"),
        ]
    )
    assert catalog.reason("i") == "cross_client_parent"


def test_incremental_without_parent_is_a_defect():
    catalog = Catalog([make("i")])
    assert catalog.reason("i") == "no_parent"


def test_duplicate_ids_are_rejected():
    with pytest.raises(CatalogError, match="duplicate set id 'a'"):
        Catalog([make("a", kind="full"), make("a", kind="full")])


def test_set_validation():
    with pytest.raises(ValueError, match="UTC offset"):
        BackupSet(
            id="a", client="c", kind=Kind.FULL, started_at=at("2026-01-05T01:00:00"), size_bytes=1
        )
    with pytest.raises(ValueError, match="a full has no parent"):
        make("a", kind="full", parent="b")
    with pytest.raises(ValueError, match="invalid set id"):
        make("../escape", kind="full")
    with pytest.raises(ValueError, match="negative"):
        make("a", kind="full", size=-1)


def test_started_at_is_normalised_to_utc():
    s = make("a", kind="full", when="2026-01-05T01:00:00-07:00")
    assert s.started_at.isoformat() == "2026-01-05T08:00:00+00:00"


def sample_sets() -> list[BackupSet]:
    return [
        make("f", kind="full", when="2026-01-04T01:00:00Z", size=100, tags=("legal-hold", "a")),
        make("i1", parent="f", when="2026-01-05T01:00:00Z", status="partial"),
    ]


def test_json_and_csv_round_trip(tmp_path):
    sets = sample_sets()
    dump_json(sets, tmp_path / "c.json")
    dump_csv(sets, tmp_path / "c.csv")
    from_json = list(load_catalog(tmp_path / "c.json"))
    from_csv = list(load_catalog(tmp_path / "c.csv"))
    assert from_json == from_csv == sorted(sets, key=lambda s: (s.started_at, s.id))
    assert from_json[0].tags == ("a", "legal-hold")
    assert "legal-hold;a" not in (tmp_path / "c.csv").read_text()
    assert "a;legal-hold" in (tmp_path / "c.csv").read_text()


def test_json_accepts_wrapped_object(tmp_path):
    rows = [s.to_dict() for s in sample_sets()]
    (tmp_path / "c.json").write_text(json.dumps({"sets": rows}))
    assert len(load_catalog(tmp_path / "c.json")) == 2


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (
            '[{"id": "a", "client": "c", "kind": "weekly", "started_at": "2026-01-01T00:00:00Z", '
            '"size_bytes": 1}]',
            "entry 1",
        ),
        (
            '[{"id": "a", "client": "c", "kind": "full", "started_at": "yesterday", '
            '"size_bytes": 1}]',
            "not ISO 8601",
        ),
        (
            '[{"id": "a", "client": "c", "kind": "full", "started_at": "2026-01-01T00:00:00Z"}]',
            "missing size_bytes",
        ),
        ("{not json", "invalid JSON"),
        ('"text"', "expected a list"),
    ],
)
def test_bad_json_names_the_problem(tmp_path, content, message):
    (tmp_path / "c.json").write_text(content)
    with pytest.raises(CatalogError, match=message):
        load_catalog(tmp_path / "c.json")


def test_loader_rejects_unknown_format_and_missing_file(tmp_path):
    (tmp_path / "c.txt").write_text("x")
    with pytest.raises(CatalogError, match="unsupported catalog format"):
        load_catalog(tmp_path / "c.txt")
    with pytest.raises(CatalogError, match="cannot read"):
        load_catalog(tmp_path / "absent.json")


def test_csv_requires_columns(tmp_path):
    (tmp_path / "c.csv").write_text("id,client\na,b\n")
    with pytest.raises(CatalogError, match="missing column"):
        load_catalog(tmp_path / "c.csv")
