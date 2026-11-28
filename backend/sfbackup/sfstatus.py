"""Report backup runs to Salesforce (Backup_Run__c, upserted by Run_Id__c), so the console shows them natively
and Salesforce sends the notifications. Reporting never breaks a backup: errors are logged and ignored.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

RUN_OBJECT = "Backup_Run__c"
FAILURE_OBJECT = "Backup_Run_Object__c"


def upsert_run(sf, run_id: str, fields: dict) -> None:
    try:
        sf.request("PATCH", f"sobjects/{RUN_OBJECT}/Run_Id__c/{run_id}", json=fields)
    except Exception:
        log.warning("Could not report run %s to Salesforce", run_id, exc_info=True)


def record_failures(sf, run_id: str, failures: list[dict]) -> None:
    """One Backup_Run_Object__c row per failed object (successful objects are only counted, to save storage)."""
    if not failures:
        return
    try:
        rows = [{"Backup_Run__r": {"Run_Id__c": run_id}, "Object_Name__c": f["object"][:80],
                 "Status__c": "Failed", "Error__c": (f.get("error") or "")[:32000]} for f in failures]
        for i in range(0, len(rows), 200):
            sf.insert_collection(FAILURE_OBJECT, rows[i:i + 200])
    except Exception:
        log.warning("Could not record failed objects for run %s", run_id, exc_info=True)
