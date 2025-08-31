"""Terminal rendering for plans, coverage and simulations."""

from __future__ import annotations

from datetime import timedelta

from rich.console import Console
from rich.table import Table

from chainkeep.catalog import Issue
from chainkeep.coverage import ClientCoverage
from chainkeep.plan import Plan
from chainkeep.simulate import Comparison


def human_bytes(value: int) -> str:
    for unit, size in (("TB", 10**12), ("GB", 10**9), ("MB", 10**6), ("KB", 10**3)):
        if value >= size:
            return f"{value / size:.1f} {unit}"
    return f"{value} B"


def human_hours(gap: timedelta | None) -> str:
    if gap is None:
        return "none"
    return f"{gap.total_seconds() / 3600:g} h"


def render_plan(console: Console, plan: Plan) -> None:
    table = Table(title=f"Retention plan: {plan.policy.describe()}", title_justify="left")
    table.add_column("Client")
    for name in ("Kept", "Deps", "Deleted", "Held", "Before", "After"):
        table.add_column(name, justify="right")
    for c in plan.clients:
        table.add_row(
            c.client,
            str(len(c.rule_kept)),
            str(len(c.dependency_only)),
            str(len(c.deleted)),
            str(len(c.held)),
            human_bytes(c.bytes_before),
            human_bytes(c.bytes_after),
        )
    table.add_section()
    table.add_row(
        f"{len(plan.clients)} clients",
        str(sum(len(c.rule_kept) for c in plan.clients)),
        str(sum(len(c.dependency_only) for c in plan.clients)),
        str(len(plan.delete_order)),
        str(sum(len(c.held) for c in plan.clients)),
        human_bytes(plan.bytes_before),
        human_bytes(plan.bytes_after),
    )
    console.print(table)
    console.print(
        "Kept = chosen by a rule. Deps = kept only because a kept set depends on it "
        f"({human_bytes(sum(c.dependency_bytes for c in plan.clients))})."
    )


def render_issues(console: Console, issues: tuple[Issue, ...]) -> None:
    if not issues:
        return
    console.print(f"\n{len(issues)} catalog issue(s), those sets are not restorable:")
    for issue in issues:
        console.print(f"  {issue.set_id}: {issue.reason} ({issue.detail})", soft_wrap=True)


def render_held(console: Console, plan: Plan) -> None:
    held = [(c.client, k) for c in plan.clients for k in c.held]
    if not held:
        return
    console.print(f"\n{len(held)} set(s) held by legal-hold tags, kept with their chains:")
    for client, keep in held:
        console.print(f"  {client}: {keep.id}", soft_wrap=True)


def render_coverage(console: Console, report: list[ClientCoverage], *, unmet_only: bool) -> None:
    rows = [c for c in report if c.unmet] if unmet_only else report
    table = Table(title="Coverage (last 30 days, complete calendar buckets)", title_justify="left")
    table.add_column("Client")
    table.add_column("Worst gap", justify="right")
    table.add_column("Rules not met")
    for c in rows:
        table.add_row(
            c.client,
            human_hours(c.worst_gap),
            "\n".join(r.message() for r in c.unmet) or "all met",
        )
    console.print(table)
    unmet = sum(1 for c in report if c.unmet)
    console.print(f"{unmet} of {len(report)} clients have at least one unmet rule.")


def render_comparison(console: Console, result: Comparison) -> None:
    table = Table(
        title=(f"Simulation: seed {result.seed}, {result.clients} clients, {result.days} days"),
        title_justify="left",
    )
    table.add_column("Policy")
    for name in ("Steady state", "Peak", "Final", "Sets kept"):
        table.add_column(name, justify="right")
    for r in (result.first, result.second):
        table.add_row(
            r.policy.describe(),
            human_bytes(r.steady_bytes),
            human_bytes(r.peak_bytes),
            human_bytes(r.final_bytes),
            str(r.final_sets),
        )
    console.print(table)
    change = result.change_permille / 10
    console.print(
        f"Second policy steady-state storage vs first: {change:+.1f}% (mean of the last 90 days)."
    )
