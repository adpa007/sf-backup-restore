"""The backup policy lives in Salesforce (Backup_Policy__c + Backup_Object__c), edited in the Backup Console.

The engine reads it at the start of every run and on every scheduler tick. If the package objects aren't
in the org (an older install), or no policy exists yet, the Function App settings apply unchanged.
"""

from __future__ import annotations

import logging
from dataclasses import replace

from .config import Settings

log = logging.getLogger(__name__)

POLICY_FIELDS = [
    "Id", "Active__c", "Schedule_Type__c", "Schedule_Hour__c", "Schedule_Minute__c", "Schedule_Days__c",
    "Hourly_Interval__c", "Time_Zone__c", "Full_Backup_Day__c", "Retention_Days__c", "Backup_Files__c",
    "Backup_Attachments__c", "Object_Mode__c", "Parallelism__c",
]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def load_policy(sf) -> dict | None:
    try:
        rows = list(sf.query(f"SELECT {', '.join(POLICY_FIELDS)} FROM Backup_Policy__c "
                             "ORDER BY LastModifiedDate DESC LIMIT 1"))
    except Exception as exc:  # objects not deployed, or no access: fall back to app settings
        log.info("No backup policy in Salesforce (%s); using app settings", str(exc)[:200])
        return None
    if not rows:
        return None
    policy = rows[0]
    try:
        selected = list(sf.query("SELECT Object_Name__c, Include__c FROM Backup_Object__c"))
    except Exception:
        selected = []
    policy["objects_included"] = sorted(r["Object_Name__c"] for r in selected if r.get("Include__c"))
    policy["objects_excluded"] = sorted(r["Object_Name__c"] for r in selected if not r.get("Include__c"))
    return policy


def apply_policy(settings: Settings, policy: dict | None) -> Settings:
    """Overlay the Salesforce policy on the app settings."""
    if not policy:
        return settings
    changes: dict = {}
    if policy.get("Retention_Days__c"):
        changes["retention_days"] = int(policy["Retention_Days__c"])
    if policy.get("Full_Backup_Day__c") in WEEKDAYS:
        changes["full_backup_weekday"] = WEEKDAYS.index(policy["Full_Backup_Day__c"])
    if policy.get("Backup_Files__c") is not None:
        changes["backup_files"] = bool(policy["Backup_Files__c"])
    if policy.get("Backup_Attachments__c") is not None:
        changes["backup_attachments"] = bool(policy["Backup_Attachments__c"])
    if policy.get("Parallelism__c"):
        changes["parallel_objects"] = max(1, min(int(policy["Parallelism__c"]), 25))
    if policy.get("Object_Mode__c") == "Selected":
        changes["objects_include"] = policy.get("objects_included", [])
        changes["objects_exclude"] = []
    else:
        changes["objects_include"] = []
        changes["objects_exclude"] = policy.get("objects_excluded", [])
    return replace(settings, **changes)
