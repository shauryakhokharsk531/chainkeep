from __future__ import annotations

import json
import re

import pytest
from typer.testing import CliRunner

from chainkeep.catalog import dump_csv, dump_json
from chainkeep.cli import app
from chainkeep.store import LocalDirStore
from tests.test_handworked import NOW, sixty_days

runner = CliRunner()
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
POLICY_TEXT = "keep_daily: 7\nkeep_weekly: 4\nkeep_monthly: 2\ntimezone: UTC\n"
NOW_TEXT = NOW.isoformat().replace("+00:00", "Z")


def run(*args: str):
    result = runner.invoke(app, list(args), env={"COLUMNS": "100", "NO_COLOR": "1"})
    text = " ".join(ANSI.sub("", result.output).split())
    return result, text


@pytest.fixture
def files(tmp_path):
    dump_json(sixty_days(), tmp_path / "catalog.json")
    dump_csv(sixty_days(), tmp_path / "catalog.csv")
    (tmp_path / "policy.yaml").write_text(POLICY_TEXT)
    return tmp_path


def test_plan_prints_the_summary_row(files):
    result, text = run(
        "plan", str(files / "catalog.json"), "-p", str(files / "policy.yaml"), "--now", NOW_TEXT
    )
    assert result.exit_code == 0
    assert "Retention plan: daily 7, weekly 4, monthly 2" in text
    # client, kept (rule), deps, deleted, held, before, after
    assert "c1 │ 9 │ 3 │ 48 │ 0 │ 1.4 KB │ 390 B" in text


def test_plan_json_matches_csv_input(files):
    args = ("-p", str(files / "policy.yaml"), "--now", NOW_TEXT, "--json")
    from_json, _ = run("plan", str(files / "catalog.json"), *args)
    from_csv, _ = run("plan", str(files / "catalog.csv"), *args)
    assert from_json.exit_code == 0
    data = json.loads(from_json.output)
    assert data == json.loads(from_csv.output)
    assert data["bytes_before"] == 1410 and data["bytes_after"] == 390
    assert len(data["delete_order"]) == 48
    # d13 (Saturday Jan 17, six incrementals deep) is the earliest of the deepest deleted sets.
    assert data["delete_order"][0] == "d13"
    # Roots go last: d35 (Sunday Feb 8) is the newest deleted full, and every set before it is a
    # descendant or an older root.
    assert data["delete_order"][-1] == "d35"


def test_apply_deletes_only_the_planned_files_and_a_rerun_is_a_no_op(files):
    store = LocalDirStore(files / "nas")
    for s in sixty_days():
        store.put(s)
    args = (
        "apply",
        str(files / "catalog.json"),
        "-p",
        str(files / "policy.yaml"),
        "--store",
        str(files / "nas"),
        "--now",
        NOW_TEXT,
        "--yes",
    )
    # With d57 kept, d58 (partial) is deleted along with everything the plan lists.
    first, text = run(*args)
    assert first.exit_code == 0, first.output
    assert "Deleted 48 set(s)" in text
    assert len(store.list_sets()) == 12
    second, text = run(*args)
    assert second.exit_code == 0
    assert "Deleted 0 set(s)" in text and "48 already absent" in text


def test_apply_without_yes_asks_and_declines(files):
    store = LocalDirStore(files / "nas")
    for s in sixty_days():
        store.put(s)
    result = runner.invoke(
        app,
        [
            "apply",
            str(files / "catalog.json"),
            "-p",
            str(files / "policy.yaml"),
            "--store",
            str(files / "nas"),
            "--now",
            NOW_TEXT,
        ],
        input="n\n",
    )
    assert result.exit_code == 1
    assert len(store.list_sets()) == 60


def test_coverage_lists_unmet_buckets(files):
    result, text = run(
        "coverage",
        str(files / "catalog.json"),
        "-p",
        str(files / "policy.yaml"),
        "--now",
        "2026-03-06T12:00:00Z",
    )
    assert result.exit_code == 0
    # d58 (Mar 3) is partial, so that day has no restorable backup.
    assert "daily 6 of 7: 2026-03-03 has no restorable backup" in text
    assert "1 of 1 clients have at least one unmet rule." in text


def test_simulate_compares_two_policies(files):
    (files / "a.yaml").write_text("keep_daily: 14\nkeep_weekly: 8\n")
    (files / "b.yaml").write_text("keep_daily: 30\nkeep_weekly: 8\n")
    result, text = run(
        "simulate",
        "--policy",
        str(files / "a.yaml"),
        "--policy",
        str(files / "b.yaml"),
        "--clients",
        "1",
        "--days",
        "200",
    )
    assert result.exit_code == 0, result.output
    assert "Simulation: seed 13, 1 clients, 200 days" in text
    assert re.search(r"Second policy steady-state storage vs first: \+\d+\.\d%", text)


def test_simulate_needs_exactly_two_policies(files):
    result, text = run("simulate", "--policy", str(files / "policy.yaml"))
    assert result.exit_code == 2
    assert "exactly two --policy files" in text


def test_synth_writes_a_catalog_that_plan_reads(tmp_path):
    out = tmp_path / "small.csv"
    result, text = run("synth", str(out), "--clients", "2", "--days", "30")
    assert result.exit_code == 0 and "for 2 clients" in text
    (tmp_path / "p.yaml").write_text("keep_daily: 3\ntimezone: America/Denver\n")
    plan, _ = run(
        "plan", str(out), "-p", str(tmp_path / "p.yaml"), "--now", "2026-11-26T12:00:00Z", "--json"
    )
    assert plan.exit_code == 0
    assert [c["client"] for c in json.loads(plan.output)["clients"]] == ["clinic-01", "clinic-02"]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["plan", "nope.json", "-p", "policy.yaml"], "cannot read nope.json"),
        (["plan", "catalog.json", "-p", "nope.yaml"], "cannot read nope.yaml"),
        (
            ["plan", "catalog.json", "-p", "policy.yaml", "--now", "tomorrow"],
            "--now is not an ISO 8601 time",
        ),
        (
            ["plan", "catalog.json", "-p", "policy.yaml", "--now", "2026-03-05T12:00:00"],
            "--now needs a UTC offset",
        ),
    ],
)
def test_errors_exit_2_with_a_message(files, monkeypatch, args, message):
    monkeypatch.chdir(files)
    result, text = run(*args)
    assert result.exit_code == 2
    assert message in text


def test_bad_policy_is_reported_not_raised(files):
    (files / "bad.yaml").write_text("keep_hourly: 3\n")
    result, text = run("plan", str(files / "catalog.json"), "-p", str(files / "bad.yaml"))
    assert result.exit_code == 2 and "unknown key(s) keep_hourly" in text


def test_demo_runs_end_to_end():
    result, text = run("demo")
    assert result.exit_code == 0, result.output
    assert "30 clinics" in text
    assert "weekly 6 of 8: 2026-W40 and 2026-W44 have no restorable backup" in text
    assert "clinic-09: clinic-09-20260331T070000Z-i" in text
    assert "unknown_parent" in text
    match = re.search(r"Second policy steady-state storage vs first: \+(\d+\.\d)%", text)
    assert match and float(match.group(1)) > 0
