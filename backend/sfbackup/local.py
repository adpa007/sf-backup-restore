"""Run a backup, preview or restore in-process, without Durable Functions.

Mirrors the orchestrators step for step. Used by the tests and by the command line (`python -m sfbackup`),
which is handy for a first run against a Developer Edition org from your laptop.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone

from . import backup, restore
from .services import Services


def run_backup(svc: Services, request: dict | None = None, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    plan = backup.plan_backup(svc, now, request)
    results = []
    for o in plan["objects"]:
        started = backup.start_object_query(svc, plan["run_id"], o["name"], o["since"], plan["until"])
        if started.get("error"):
            results.append({"object": o["name"], "status": "failed", "error": started["error"]})
            continue
        while True:
            state = backup.check_query(svc, started["job_id"])
            if state["state"] == "JobComplete":
                break
            if state["state"] in ("Failed", "Aborted"):
                break
            time.sleep(3)
        if state["state"] != "JobComplete":
            results.append({"object": o["name"], "status": "failed", "error": state.get("error") or state["state"]})
            continue
        locator, part, records = None, 1, 0
        while True:
            page = backup.copy_query_page(svc, plan["run_id"], o["name"], started["job_id"], locator, part)
            records += page["records"]
            locator = page["next"]
            if not locator:
                break
            part += 1
        results.append({"object": o["name"], "status": "ok", "records": records, "parts": part})

    file_result = None
    if plan["files"]:
        listing = backup.list_files(svc, plan["run_id"], plan["files_since"], plan["until"])
        file_result = {"items": listing["items"], "copied": 0, "skipped": 0, "failed": 0, "bytes": 0, "errors": []}
        for n in range(1, listing["chunks"] + 1):
            r = backup.copy_files_chunk(svc, plan["run_id"], n)
            for k in ("copied", "skipped", "failed", "bytes"):
                file_result[k] += r[k]
            file_result["errors"].extend(r["errors"])
        file_result["links"] = backup.backup_links(svc, plan["run_id"], listing["chunks"])["links"]
    return backup.finalize_backup(svc, plan, results, file_result, now)


def run_preview(svc: Services, request: dict, job_id: str | None = None) -> tuple[str, dict]:
    job_id = job_id or f"preview-{uuid.uuid4().hex[:20]}"
    svc.store.upsert("jobs", "job", job_id, {"status": "Previewing", "object": request.get("object"),
                                             "mode": request.get("mode")})
    return job_id, restore.preview(svc, job_id, request)


def run_restore(svc: Services, job_id: str, sf_job_id: str | None = None) -> dict:
    plan = restore.restore_begin(svc, job_id, sf_job_id)
    chunk = svc.settings.restore_chunk_size
    totals = {k: 0 for k in ("processed", "inserted", "undeleted", "updated", "skipped", "failed",
                             "linked", "uploaded")}
    failed_reason = None
    try:
        for obj in plan["order"]:
            for off in range(0, plan["counts"][obj], chunk):
                for k, v in restore.restore_object_chunk(svc, job_id, obj, off, chunk).items():
                    totals[k] = totals.get(k, 0) + v
        for off in range(0, plan["files"], 200):
            for k, v in restore.restore_files_chunk(svc, job_id, off, 200).items():
                totals[k] = totals.get(k, 0) + v
    except Exception as exc:
        failed_reason = str(exc)
    result = restore.restore_end(svc, job_id, sf_job_id, totals, failed_reason)
    return {**result, "totals": totals}
