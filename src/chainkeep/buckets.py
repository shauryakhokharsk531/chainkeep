"""Calendar buckets in the policy's time zone, shared by selection and coverage."""

from __future__ import annotations

from datetime import datetime, timedelta

BUCKET_RULES = ("daily", "weekly", "monthly", "yearly")

BucketKey = tuple[int, ...]


def bucket_key(rule: str, local: datetime) -> BucketKey:
    """The bucket a local wall-clock time falls in. Keys of one rule sort chronologically."""
    if rule == "daily":
        return (local.year, local.month, local.day)
    if rule == "weekly":
        iso = local.isocalendar()
        return (iso[0], iso[1])
    if rule == "monthly":
        return (local.year, local.month)
    if rule == "yearly":
        return (local.year,)
    raise ValueError(f"unknown bucket rule {rule!r}")


def bucket_label(rule: str, key: BucketKey) -> str:
    if rule == "daily":
        return f"{key[0]:04d}-{key[1]:02d}-{key[2]:02d}"
    if rule == "weekly":
        return f"{key[0]:04d}-W{key[1]:02d}"
    if rule == "monthly":
        return f"{key[0]:04d}-{key[1]:02d}"
    return f"{key[0]:04d}"


def previous_buckets(rule: str, now_local: datetime, count: int) -> list[BucketKey]:
    """The ``count`` complete buckets before the one containing ``now_local``, newest first."""
    today = now_local.date()
    keys: list[BucketKey] = []
    for step in range(1, count + 1):
        if rule == "daily":
            day = today - timedelta(days=step)
            keys.append((day.year, day.month, day.day))
        elif rule == "weekly":
            monday = today - timedelta(days=today.weekday()) - timedelta(weeks=step)
            iso = monday.isocalendar()
            keys.append((iso[0], iso[1]))
        elif rule == "monthly":
            index = today.year * 12 + (today.month - 1) - step
            keys.append((index // 12, index % 12 + 1))
        elif rule == "yearly":
            keys.append((today.year - step,))
        else:
            raise ValueError(f"unknown bucket rule {rule!r}")
    return keys
