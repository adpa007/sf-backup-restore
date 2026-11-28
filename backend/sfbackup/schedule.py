"""Decide whether a scheduled backup is due. The scheduler ticks every 15 minutes; the policy says when to run.

Schedule types:
  Daily   at Schedule_Hour__c:Schedule_Minute__c in Time_Zone__c, on Schedule_Days__c (all days if empty)
  Hourly  every Hourly_Interval__c hours, aligned to midnight in Time_Zone__c
  Manual  never runs on its own
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .policy import WEEKDAYS

DEFAULT_TZ = "Asia/Kolkata"


def _tz(policy: dict) -> ZoneInfo:
    try:
        return ZoneInfo(policy.get("Time_Zone__c") or DEFAULT_TZ)
    except Exception:
        return ZoneInfo(DEFAULT_TZ)


def _days(policy: dict) -> set[int]:
    raw = policy.get("Schedule_Days__c") or ""
    days = {WEEKDAYS.index(d.strip()) for d in raw.split(";") if d.strip() in WEEKDAYS}
    return days or set(range(7))


def current_slot(policy: dict, now: datetime) -> datetime | None:
    """Start of the most recent scheduled slot at or before `now` (UTC), or None when nothing is scheduled."""
    kind = policy.get("Schedule_Type__c") or "Daily"
    if kind == "Manual" or policy.get("Active__c") is False:
        return None
    tz = _tz(policy)
    local = now.astimezone(tz)
    if kind == "Hourly":
        every = max(1, int(policy.get("Hourly_Interval__c") or 1))
        slot = local.replace(minute=0, second=0, microsecond=0, hour=(local.hour // every) * every)
        return slot.astimezone(timezone.utc)
    hour = int(policy.get("Schedule_Hour__c") or 2)
    minute = int(policy.get("Schedule_Minute__c") or 0)
    days = _days(policy)
    for back in range(8):
        day = local - timedelta(days=back)
        slot = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if slot <= local and slot.weekday() in days:
            return slot.astimezone(timezone.utc)
    return None


def next_slot(policy: dict, now: datetime) -> datetime | None:
    kind = policy.get("Schedule_Type__c") or "Daily"
    if kind == "Manual" or policy.get("Active__c") is False:
        return None
    probe = now
    step = timedelta(minutes=15)
    current = current_slot(policy, now)
    for _ in range(4 * 24 * 8):  # look ahead up to 8 days
        probe += step
        slot = current_slot(policy, probe)
        if slot and slot != current:
            return slot
    return None


def is_due(policy: dict, now: datetime, last_started: datetime | None) -> bool:
    """Due when a slot has begun (within the last 6 hours) and no run has started since it began."""
    slot = current_slot(policy, now)
    if slot is None or now - slot > timedelta(hours=6):
        return False
    return last_started is None or last_started < slot
