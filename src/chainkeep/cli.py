"""Command line: plan, apply, coverage, simulate, synth and demo."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from rich.console import Console

from chainkeep.catalog import Catalog, CatalogError, dump_csv, dump_json, load_catalog
from chainkeep.coverage import coverage
from chainkeep.plan import apply_plan, build_plan
from chainkeep.policy import Policy, PolicyError, contract_policy, load_policy
from chainkeep.report import (
    human_bytes,
    render_comparison,
    render_coverage,
    render_held,
    render_issues,
    render_plan,
)
from chainkeep.simulate import SimulationError, compare_policies
from chainkeep.store import LocalDirStore, StoreError
from chainkeep.synth import CLIENT_COUNT, DAYS, DEMO_NOW, END_DATE, SEED, generate_catalog

app = typer.Typer(
    help="Plan backup retention for full and incremental chains without orphaning a restore point.",
    no_args_is_help=True,
    add_completion=False,
)

CatalogArg = Annotated[Path, typer.Argument(help="Catalog file (.json or .csv).")]
PolicyOpt = Annotated[Path, typer.Option("--policy", "-p", help="Policy YAML file.")]
NowOpt = Annotated[
    str | None, typer.Option(help="Reference time, ISO 8601 with offset. Default: current time.")
]


def _fail(message: str) -> NoReturn:
    Console(stderr=True).print(f"error: {message}", markup=False, soft_wrap=True)
    raise typer.Exit(2)


def _parse_now(text: str | None) -> datetime:
    if text is None:
        return datetime.now(UTC)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        _fail(f"--now is not an ISO 8601 time: {text!r}")
    if parsed.tzinfo is None:
        _fail("--now needs a UTC offset, for example 2026-11-26T12:00:00Z")
    return parsed.astimezone(UTC)


def _load(catalog_path: Path, policy_path: Path) -> tuple[Catalog, Policy]:
    try:
        return load_catalog(catalog_path), load_policy(policy_path)
    except (CatalogError, PolicyError) as exc:
        _fail(str(exc))


@app.command()
def plan(
    catalog: CatalogArg,
    policy: PolicyOpt,
    now: NowOpt = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print the plan as JSON.")] = False,
) -> None:
    """Show what a policy keeps and deletes, and the storage before and after. Changes nothing."""
    loaded, rules = _load(catalog, policy)
    result = build_plan(loaded, rules, _parse_now(now))
    if as_json:
        typer.echo(json.dumps(result.to_dict(), indent=1))
        return
    console = Console()
    render_plan(console, result)
    render_held(console, result)
    render_issues(console, result.issues)


@app.command()
def apply(
    catalog: CatalogArg,
    policy: PolicyOpt,
    store: Annotated[Path, typer.Option("--store", help="Local backup directory to prune.")],
    now: NowOpt = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")] = False,
) -> None:
    """Delete the planned sets from a local store, leaves first."""
    loaded, rules = _load(catalog, policy)
    result = build_plan(loaded, rules, _parse_now(now))
    console = Console()
    console.print(
        f"{len(result.delete_order)} set(s) planned for deletion, "
        f"{human_bytes(result.bytes_before - result.bytes_after)} to free.",
        markup=False,
    )
    if not yes and not typer.confirm(f"Delete them from {store}?"):
        console.print("Nothing deleted.", markup=False)
        raise typer.Exit(1)
    try:
        outcome = apply_plan(result, LocalDirStore(store))
    except StoreError as exc:
        _fail(str(exc))
    console.print(
        f"Deleted {len(outcome.deleted)} set(s), {human_bytes(outcome.bytes_freed)} freed; "
        f"{len(outcome.already_gone)} already absent.",
        markup=False,
    )


@app.command("coverage")
def coverage_command(
    catalog: CatalogArg,
    policy: PolicyOpt,
    now: NowOpt = None,
    unmet_only: Annotated[
        bool, typer.Option("--unmet-only", help="List only clients with an unmet rule.")
    ] = False,
) -> None:
    """Report the worst restore-point gap and which calendar buckets have no restorable backup."""
    loaded, rules = _load(catalog, policy)
    render_coverage(Console(), coverage(loaded, rules, _parse_now(now)), unmet_only=unmet_only)


@app.command()
def simulate(
    policy: Annotated[list[Path], typer.Option("--policy", "-p", help="Give exactly two.")],
    seed: Annotated[int, typer.Option(help="Seed for the synthetic schedule.")] = SEED,
    clients: Annotated[int, typer.Option(help="Number of simulated clients.")] = 3,
    days: Annotated[int, typer.Option(help="Days to replay.")] = 365,
) -> None:
    """Replay a year of backups under two policies and compare steady-state storage."""
    if len(policy) != 2:
        _fail("simulate needs exactly two --policy files")
    try:
        first, second = (load_policy(p) for p in policy)
        result = compare_policies(first, second, seed=seed, clients=clients, days=days)
    except (PolicyError, SimulationError) as exc:
        _fail(str(exc))
    render_comparison(Console(), result)


@app.command()
def synth(
    out: Annotated[Path, typer.Argument(help="Output file, .json or .csv.")],
    seed: Annotated[int, typer.Option(help="Generator seed.")] = SEED,
    clients: Annotated[int, typer.Option(help="Number of clinics.")] = CLIENT_COUNT,
    days: Annotated[int, typer.Option(help="Days of history ending 2026-11-25.")] = DAYS,
) -> None:
    """Write the synthetic MSP catalog (30 clinics by default) for trying the other commands."""
    sets = generate_catalog(seed=seed, clients=clients, days=days)
    if out.suffix.lower() == ".json":
        dump_json(sets, out)
    elif out.suffix.lower() == ".csv":
        dump_csv(sets, out)
    else:
        _fail("output must end in .json or .csv")
    typer.echo(f"Wrote {len(sets)} sets for {clients} clients to {out}")


@app.command()
def demo(
    sim_clients: Annotated[int, typer.Option(help="Clients in the simulation.")] = 3,
) -> None:
    """Plan, cover and simulate the built-in synthetic catalog under the 14/8/12/7 contract."""
    console = Console()
    sets = generate_catalog()
    catalog = Catalog(sets)
    rules = contract_policy()
    clients = catalog.clients()
    console.print(
        f"Synthetic catalog: {len(clients)} clinics, {len(catalog)} sets, "
        f"{human_bytes(catalog.total_bytes())}, seed {SEED}, ending {END_DATE}.",
        markup=False,
    )
    console.print(f"Reference time {DEMO_NOW.isoformat().replace('+00:00', 'Z')}\n", markup=False)
    result = build_plan(catalog, rules, DEMO_NOW)
    render_plan(console, result)
    render_held(console, result)
    render_issues(console, result.issues)
    console.print()
    render_coverage(console, coverage(catalog, rules, DEMO_NOW), unmet_only=True)
    console.print()
    contender = rules.with_(keep_daily=30)
    render_comparison(
        console,
        compare_policies(rules, contender, clients=sim_clients),
    )


def main() -> None:
    app()


if __name__ == "__main__":
    main()
