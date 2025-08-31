"""Retention policy: counts per rule, a duration, legal-hold tags and the bucket time zone."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

COUNT_FIELDS = ("keep_last", "keep_daily", "keep_weekly", "keep_monthly", "keep_yearly")
_KNOWN_KEYS = frozenset({*COUNT_FIELDS, "keep_within", "hold_tags", "timezone"})
_DURATION_PART = re.compile(r"(\d+)\s*([wdhm])")
_UNITS = {
    "w": timedelta(weeks=1),
    "d": timedelta(days=1),
    "h": timedelta(hours=1),
    "m": timedelta(minutes=1),
}


class PolicyError(ValueError):
    """The policy file or its values are not usable."""


def parse_duration(text: str) -> timedelta:
    """Parse ``30d``, ``36h``, ``2w`` or a combination such as ``1w2d`` (units: w d h m)."""
    cleaned = text.strip().lower()
    parts = _DURATION_PART.findall(cleaned)
    if not cleaned or "".join(f"{n}{u}" for n, u in parts) != re.sub(r"\s+", "", cleaned):
        raise PolicyError(f"invalid duration {text!r} (examples: 36h, 30d, 2w, 1w2d)")
    total = sum((int(n) * _UNITS[u] for n, u in parts), timedelta())
    if total <= timedelta(0):
        raise PolicyError(f"duration {text!r} must be positive")
    return total


@dataclass(frozen=True, slots=True)
class Policy:
    keep_last: int = 0
    keep_daily: int = 0
    keep_weekly: int = 0
    keep_monthly: int = 0
    keep_yearly: int = 0
    keep_within: timedelta | None = None
    hold_tags: tuple[str, ...] = ()
    timezone: str = "UTC"

    def __post_init__(self) -> None:
        for name in COUNT_FIELDS:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise PolicyError(f"{name} must be a non-negative integer, got {value!r}")
        if self.keep_within is not None and self.keep_within <= timedelta(0):
            raise PolicyError("keep_within must be positive")
        object.__setattr__(self, "hold_tags", tuple(sorted(set(self.hold_tags))))
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise PolicyError(f"unknown time zone {self.timezone!r}") from exc
        if not any(getattr(self, n) for n in COUNT_FIELDS) and self.keep_within is None:
            raise PolicyError(
                "a policy needs at least one keep rule, or it would delete everything"
            )

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def with_(self, **changes: Any) -> Policy:
        return replace(self, **changes)

    def describe(self) -> str:
        parts = [
            f"{n.removeprefix('keep_')} {getattr(self, n)}"
            for n in COUNT_FIELDS
            if getattr(self, n)
        ]
        if self.keep_within is not None:
            parts.append(f"within {_format_duration(self.keep_within)}")
        if self.hold_tags:
            parts.append("hold " + "/".join(self.hold_tags))
        return ", ".join(parts)


def _format_duration(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes % (60 * 24) == 0:
        return f"{minutes // (60 * 24)}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def contract_policy() -> Policy:
    """The contract in the problem statement: 14 dailies, 8 weeklies, 12 monthlies, 7 yearlies."""
    return Policy(
        keep_daily=14,
        keep_weekly=8,
        keep_monthly=12,
        keep_yearly=7,
        hold_tags=("legal-hold",),
        timezone="America/Denver",
    )


def parse_policy(text: str, *, source: str = "policy") -> Policy:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise PolicyError(f"{source}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise PolicyError(f"{source}: expected a mapping of rule names to values")
    unknown = sorted(set(data) - _KNOWN_KEYS)
    if unknown:
        raise PolicyError(f"{source}: unknown key(s) {', '.join(map(str, unknown))}")
    kwargs: dict[str, Any] = {n: data[n] for n in COUNT_FIELDS if n in data}
    if "keep_within" in data:
        raw = data["keep_within"]
        if not isinstance(raw, str):
            raise PolicyError(f"{source}: keep_within must be a string such as '30d'")
        kwargs["keep_within"] = parse_duration(raw)
    if "hold_tags" in data:
        tags = data["hold_tags"]
        if isinstance(tags, str):
            tags = [tags]
        if not isinstance(tags, list) or not all(isinstance(t, str) and t for t in tags):
            raise PolicyError(f"{source}: hold_tags must be a list of non-empty strings")
        kwargs["hold_tags"] = tuple(tags)
    if "timezone" in data:
        if not isinstance(data["timezone"], str):
            raise PolicyError(f"{source}: timezone must be a string")
        kwargs["timezone"] = data["timezone"]
    try:
        return Policy(**kwargs)
    except PolicyError as exc:
        raise PolicyError(f"{source}: {exc}") from exc


def load_policy(path: str | Path) -> Policy:
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise PolicyError(f"cannot read {target}: {exc.strerror or exc}") from exc
    return parse_policy(text, source=target.name)
