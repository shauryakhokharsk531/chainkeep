from __future__ import annotations

import pytest

from chainkeep.policy import Policy, contract_policy
from chainkeep.simulate import SimulationError, compare_policies

SMALL = {"clients": 2, "days": 365}


def test_longer_daily_retention_costs_more_steady_state_storage():
    base = contract_policy()
    result = compare_policies(base.with_(keep_daily=14), base.with_(keep_daily=30), **SMALL)
    assert result.second.steady_bytes > result.first.steady_bytes
    assert result.second.final_sets > result.first.final_sets
    assert result.change_permille > 0


def test_same_seed_gives_identical_results_and_other_seeds_differ():
    base = contract_policy()
    args = (base.with_(keep_daily=14), base.with_(keep_daily=30))
    first = compare_policies(*args, seed=13, **SMALL)
    again = compare_policies(*args, seed=13, **SMALL)
    other = compare_policies(*args, seed=14, **SMALL)
    assert first == again
    assert first.first.daily_bytes != other.first.daily_bytes


def test_series_covers_every_day_and_storage_is_bounded_by_the_policy():
    result = compare_policies(Policy(keep_daily=3), Policy(keep_daily=5), clients=1, days=120)
    series = result.first.daily_bytes
    assert len(series) == 120
    assert result.first.peak_bytes >= result.first.steady_bytes > 0
    # Three dailies need at most their chains (a full and six incrementals each, one client),
    # so the retained set count stays far below the number of backups taken.
    assert result.first.final_sets <= 3 * 7


def test_policy_that_drops_the_newest_backup_is_rejected():
    with pytest.raises(SimulationError, match="keep the newest backup"):
        compare_policies(Policy(keep_weekly=4), Policy(keep_daily=3), clients=1, days=30)


def test_rejects_empty_simulation():
    with pytest.raises(SimulationError):
        compare_policies(Policy(keep_daily=1), Policy(keep_daily=2), clients=0)
