from __future__ import annotations

from datetime import timedelta

import pytest

from chainkeep.policy import Policy, PolicyError, contract_policy, parse_duration, parse_policy

FULL_YAML = """
keep_last: 2
keep_daily: 14
keep_weekly: 8
keep_monthly: 12
keep_yearly: 7
keep_within: 36h
hold_tags: [legal-hold, audit]
timezone: America/Denver
"""


def test_full_policy_parses():
    policy = parse_policy(FULL_YAML)
    assert (policy.keep_last, policy.keep_daily, policy.keep_weekly) == (2, 14, 8)
    assert (policy.keep_monthly, policy.keep_yearly) == (12, 7)
    assert policy.keep_within == timedelta(hours=36)
    assert policy.hold_tags == ("audit", "legal-hold")
    assert policy.timezone == "America/Denver"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("30d", timedelta(days=30)),
        ("2w", timedelta(weeks=2)),
        ("1w2d", timedelta(days=9)),
        ("90m", timedelta(minutes=90)),
        ("1d 12h", timedelta(hours=36)),
    ],
)
def test_durations(text, expected):
    assert parse_duration(text) == expected


@pytest.mark.parametrize("text", ["", "abc", "10", "0d", "5x", "3d junk"])
def test_bad_durations(text):
    with pytest.raises(PolicyError):
        parse_duration(text)


def test_unknown_key_is_rejected():
    with pytest.raises(PolicyError, match="unknown key"):
        parse_policy("keep_daily: 3\nkeep_hourly: 4")


def test_policy_without_any_keep_rule_is_rejected():
    with pytest.raises(PolicyError, match="at least one keep rule"):
        parse_policy("hold_tags: [legal-hold]")


@pytest.mark.parametrize("text", ["keep_daily: -1", "keep_daily: 2.5", "keep_daily: true"])
def test_counts_must_be_non_negative_integers(text):
    with pytest.raises(PolicyError, match="keep_daily"):
        parse_policy(text)


def test_unknown_timezone_is_rejected():
    with pytest.raises(PolicyError, match="unknown time zone"):
        parse_policy("keep_daily: 1\ntimezone: Mars/Olympus")


def test_non_mapping_yaml_is_rejected():
    with pytest.raises(PolicyError, match="mapping"):
        parse_policy("- keep_daily")


def test_contract_policy_and_description():
    policy = contract_policy()
    assert policy.describe() == "daily 14, weekly 8, monthly 12, yearly 7, hold legal-hold"
    assert policy.with_(keep_daily=30).keep_daily == 30
    assert Policy(keep_within=timedelta(days=2)).describe() == "within 2d"
