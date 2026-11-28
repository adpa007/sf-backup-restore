"""Backup engine. Each function here is one short, retryable step; the orchestrator chains them."""

from __future__ import annotations

import csv
import io
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import paths, sfstatus
from .policy import apply_policy, load_policy
from .schema import build_soql, is_backup_candidate, object_schema
from .services import Services

log = logging.getLogger(__name__)

FILES_WATERMARK = "__files__"
OK_STATUSES = ("Completed", "Partial")


def fmt_soql_dt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_run_id(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def parse_run_id(run_id: str) -> datetime:
    return datetime.strptime(run_id, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


# ----------------------------------------------------------------- runs
def list_runs(svc: Services, statuses: tuple[str, ...] | None = OK_STATUSES) -> list[dict]:
    runs = [r for r in svc.store.query("runs", "run") if statuses is None or r.get("status") in statuses]
    return sorted(runs, key=lambda r: r["RowKey"])


def last_full_run(svc: Services) -> dict | None:
    fulls = [r for r in list_runs(svc) if r.get("type") == "FULL"]
    return fulls[-1] if fulls else None


# ------------------------------------------------------------------ plan
def effective_settings(svc: Services):
    """App settings with the Salesforce backup policy laid over them."""
    return apply_policy(svc.settings, load_policy(svc.sf))


def plan_backup(svc: Services, now: datetime, request: dict | None = None) -> dict:
    request = request or {}
    s = effective_settings(svc)
    until_dt = (now - timedelta(minutes=2)).replace(microsecond=0)
    run_id = make_run_id(until_dt)
    until = fmt_soql_dt(until_dt)

    requested_type = (request.get("type") or "AUTO").upper()
    last_full = last_full_run(svc)
    if requested_type == "FULL" or last_full is None:
        run_type = "FULL"
    elif requested_type == "INCREMENTAL":
        run_type = "INCREMENTAL"
    else:
        due = now.weekday() == s.full_backup_weekday and \
            (now - parse_run_id(last_full["RowKey"])) > timedelta(days=6)
        run_type = "FULL" if due else "INCREMENTAL"

    if request.get("objects"):
        names = list(request["objects"])
    else:
        names = sorted(o["name"] for o in svc.sf.describe_global()
                       if is_backup_candidate(o) and s.is_object_selected(o["name"]))

    def describe_one(name: str):
        try:
            sch = object_schema(svc.sf.describe(name))
        except Exception as exc:  # object removed or not accessible to the integration user
            return name, None, str(exc)[:500]
        svc.target.put_json(paths.schema(run_id, name), sch)
        return name, sch, None

    # Describing hundreds of objects one by one is slow; do it with a small thread pool.
    with ThreadPoolExecutor(max_workers=8) as pool:
        described = list(pool.map(describe_one, names))

    objects, skipped = [], []
    for name, sch, error in described:
        if sch is None:
            skipped.append({"name": name, "error": error})
            continue
        since = None
        if run_type == "INCREMENTAL" and sch["watermark"]:
            wm = svc.store.get("watermarks", "obj", name)
            # If the object failed in the last full run, take a fresh full copy of it now, so its
            # restore chain never depends on a run that retention may already have removed.
            if wm and last_full and wm.get("run_id", "") >= last_full["RowKey"]:
                since = wm.get("until")
        objects.append({"name": name, "since": since})

    files_since = None
    if run_type == "INCREMENTAL":
        wm = svc.store.get("watermarks", "obj", FILES_WATERMARK)
        files_since = wm.get("until") if wm else None

    svc.store.upsert("runs", "run", run_id, {
        "type": run_type, "status": "Running", "until": until, "started": fmt_soql_dt(now),
        "object_count": len(objects), "skipped_objects": skipped[:50],
        "instance_id": request.get("instance_id"), "trigger": request.get("trigger", "Manual"),
    })
    svc.target.put_json(paths.plan(run_id), {"objects": [o["name"] for o in objects], "skipped": skipped})
    sfstatus.upsert_run(svc.sf, run_id, {
        "Type__c": run_type.title(), "Status__c": "Running", "Started__c": fmt_soql_dt(now),
        "Objects_Total__c": len(objects), "Objects_Done__c": 0, "Objects_Failed__c": 0,
        "Instance_Id__c": request.get("instance_id"), "Triggered_By__c": request.get("trigger", "Manual"),
        "Message__c": f"Backing up {len(objects)} objects" + (f"; {len(skipped)} skipped" if skipped else ""),
    })
    return {"run_id": run_id, "type": run_type, "until": until, "objects": objects,
            "files": s.backup_files or s.backup_attachments, "files_since": files_since, "skipped": skipped,
            "parallel": s.parallel_objects, "parallel_files": s.parallel_file_chunks,
            "retention_days": s.retention_days}


# --------------------------------------------------------- object data
def start_object_query(svc: Services, run_id: str, obj: str, since: str | None, until: str) -> dict:
    sch = svc.target.get_json(paths.schema(run_id, obj))
    soql = build_soql(sch, since, until)
    include_deleted = bool(since and sch["has_is_deleted"])
    try:
        job_id = svc.bulk.create_query_job(soql, include_deleted=include_deleted)
    except Exception as exc:
        return {"error": str(exc)[:1000]}
    return {"job_id": job_id}


def check_query(svc: Services, job_id: str) -> dict:
    job = svc.bulk.get_query_job(job_id)
    return {"state": job["state"], "error": job.get("errorMessage")}


def copy_query_page(svc: Services, run_id: str, obj: str, job_id: str, locator: str | None, part: int) -> dict:
    page = svc.bulk.query_results_page(job_id, locator, svc.settings.bulk_page_size)
    written = 0
    if page.records > 0 or part == 1:
        written = svc.target.put_stream(paths.data_part(run_id, obj, part), page.chunks, content_type="text/csv")
    else:
        for _ in page.chunks:  # drain the response
            pass
    return {"next": page.next_locator, "records": page.records, "bytes": written}


def record_object_result(svc: Services, run_id: str, result: dict) -> None:
    """Store one object's outcome as soon as it finishes, for the live progress screen."""
    svc.store.upsert("runobjects", run_id, result["object"], {
        "status": result.get("status"), "records": result.get("records", 0), "parts": result.get("parts", 0),
        "error": (result.get("error") or "")[:1000] or None, "finished": fmt_soql_dt(datetime.now(timezone.utc)),
    })


def count_finished(svc: Services, run_id: str) -> tuple[int, int]:
    rows = list(svc.store.query("runobjects", run_id))
    return len(rows), sum(1 for r in rows if r.get("status") != "ok")


def report_progress(svc: Services, run_id: str, done: int, failed: int, phase: str) -> None:
    sfstatus.upsert_run(svc.sf, run_id, {"Objects_Done__c": done, "Objects_Failed__c": failed,
                                         "Message__c": phase})


def run_objects(svc: Services, run_id: str) -> dict:
    """Every object in a run with its state: queued, ok or failed (for the progress screen)."""
    plan = svc.target.get_json(paths.plan(run_id)) if svc.target.exists(paths.plan(run_id)) else {"objects": []}
    done = {r["RowKey"]: r for r in svc.store.query("runobjects", run_id)}
    rows = []
    for name in plan["objects"]:
        r = done.get(name)
        rows.append({"object": name, "status": r.get("status") if r else "queued",
                     "records": (r or {}).get("records", 0), "error": (r or {}).get("error"),
                     "finished": (r or {}).get("finished")})
    run = svc.store.get("runs", "run", run_id) or {}
    return {"run_id": run_id, "status": run.get("status"), "type": run.get("type"), "started": run.get("started"),
            "finished": run.get("finished"), "objects": rows, "skipped": plan.get("skipped", [])}


# ---------------------------------------------------------------- files
CV_FIELDS = ["Id", "ContentDocumentId", "VersionNumber", "Title", "PathOnClient", "FileExtension",
             "ContentSize", "Checksum", "CreatedDate"]
ATT_FIELDS = ["Id", "ParentId", "Name", "ContentType", "BodyLength", "SystemModstamp"]


def list_files(svc: Services, run_id: str, since: str | None, until: str) -> dict:
    s = effective_settings(svc)
    items: list[dict] = []
    if s.backup_files:
        where = f"CreatedDate <= {until}" + (f" AND CreatedDate > {since}" if since else "")
        for r in svc.sf.query(f"SELECT {', '.join(CV_FIELDS)} FROM ContentVersion WHERE {where}"):
            items.append({"kind": "cv", **r})
    if s.backup_attachments:
        where = f"SystemModstamp <= {until}" + (f" AND SystemModstamp > {since}" if since else "")
        for r in svc.sf.query(f"SELECT {', '.join(ATT_FIELDS)} FROM Attachment WHERE {where}"):
            items.append({"kind": "att", **r})

    size = s.file_chunk_size
    chunks = 0
    for i in range(0, len(items), size):
        chunks += 1
        svc.target.put_json(paths.file_worklist(run_id, chunks), items[i:i + size])
    return {"chunks": chunks, "items": len(items)}


def copy_files_chunk(svc: Services, run_id: str, n: int) -> dict:
    items = svc.target.get_json(paths.file_worklist(run_id, n))
    stats = {"copied": 0, "skipped": 0, "bytes": 0, "failed": 0, "errors": []}
    for item in items:
        try:
            if item["kind"] == "cv":
                if svc.store.get("files", item["ContentDocumentId"], item["Id"]):
                    stats["skipped"] += 1
                    continue
                path = paths.file_version(item["ContentDocumentId"], item["Id"])
                resp = svc.sf.stream_blob("ContentVersion", item["Id"], "VersionData")
                written = svc.target.put_stream(path, resp.iter_content(4 * 1024 * 1024), size=item.get("ContentSize"))
                svc.store.upsert("files", item["ContentDocumentId"], item["Id"], {
                    "path": path, "title": item.get("Title"), "path_on_client": item.get("PathOnClient"),
                    "extension": item.get("FileExtension"), "size": written, "checksum": item.get("Checksum"),
                    "version_number": int(item.get("VersionNumber") or 1), "created": item.get("CreatedDate"),
                    "run_id": run_id,
                })
            else:
                existing = svc.store.get("attachments", item["ParentId"], item["Id"])
                if existing and existing.get("modstamp") == item.get("SystemModstamp"):
                    stats["skipped"] += 1
                    continue
                path = paths.attachment(item["ParentId"], item["Id"])
                resp = svc.sf.stream_blob("Attachment", item["Id"], "Body")
                written = svc.target.put_stream(path, resp.iter_content(4 * 1024 * 1024), size=item.get("BodyLength"))
                svc.store.upsert("attachments", item["ParentId"], item["Id"], {
                    "path": path, "name": item.get("Name"), "content_type": item.get("ContentType"),
                    "size": written, "modstamp": item.get("SystemModstamp"), "run_id": run_id,
                })
            stats["copied"] += 1
            stats["bytes"] += written
        except Exception as exc:
            stats["failed"] += 1
            if len(stats["errors"]) < 20:
                stats["errors"].append({"id": item.get("Id"), "error": str(exc)[:300]})
    return stats


LINK_FIELDS = ["Id", "ContentDocumentId", "LinkedEntityId", "ShareType", "Visibility"]


def backup_links(svc: Services, run_id: str, chunks: int) -> dict:
    """Capture which records each newly backed-up document is attached to."""
    doc_ids: list[str] = []
    for n in range(1, chunks + 1):
        for item in svc.target.get_json(paths.file_worklist(run_id, n)):
            if item["kind"] == "cv":
                doc_ids.append(item["ContentDocumentId"])
    doc_ids = list(dict.fromkeys(doc_ids))
    if not doc_ids:
        return {"links": 0}
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(LINK_FIELDS)
    count = 0
    for rec in svc.sf.query_by_ids("ContentDocumentLink", LINK_FIELDS, doc_ids, id_field="ContentDocumentId"):
        writer.writerow([rec.get(f) or "" for f in LINK_FIELDS])
        count += 1
    svc.target.put_bytes(paths.data_part(run_id, "ContentDocumentLink", 1), out.getvalue().encode(), "text/csv")
    return {"links": count}


# ------------------------------------------------------------- finalize
def finalize_backup(svc: Services, plan: dict, object_results: list[dict], file_result: dict | None,
                    now: datetime) -> dict:
    run_id = plan["run_id"]
    since_by_obj = {o["name"]: o["since"] for o in plan["objects"]}
    ok = [r for r in object_results if r.get("status") == "ok"]
    failed = [r for r in object_results if r.get("status") != "ok"]

    rows = {}
    for r in object_results:
        name = r["object"]
        rows[name] = {"status": r.get("status"), "records": r.get("records", 0), "parts": r.get("parts", 0),
                      "since": since_by_obj.get(name), "full": since_by_obj.get(name) is None,
                      "error": (r.get("error") or "")[:1000] or None}
        if r.get("status") == "ok":
            svc.store.upsert("watermarks", "obj", name, {"until": plan["until"], "run_id": run_id})
    svc.store.upsert_many("runobjects", run_id, rows)

    files_ok = file_result is not None and not file_result.get("error")
    if files_ok:
        svc.store.upsert("watermarks", "obj", FILES_WATERMARK, {"until": plan["until"], "run_id": run_id})

    if not object_results:
        status = "Failed"
    elif failed or (file_result and (file_result.get("error") or file_result.get("failed"))):
        status = "Partial" if ok else "Failed"
    else:
        status = "Completed"

    manifest = {
        "run_id": run_id, "type": plan["type"], "until": plan["until"], "status": status,
        "finished": fmt_soql_dt(now),
        "objects": rows, "skipped_objects": plan.get("skipped", []), "files": file_result,
    }
    svc.target.put_json(paths.manifest(run_id), manifest)
    svc.store.upsert("runs", "run", run_id, {
        "status": status, "finished": fmt_soql_dt(now),
        "records": sum(r.get("records", 0) for r in ok),
        "objects_ok": len(ok), "objects_failed": len(failed),
        "files_copied": (file_result or {}).get("copied", 0),
        "files_failed": (file_result or {}).get("failed", 0),
        "failed_objects": [r["object"] for r in failed][:50],
    })
    svc.target.delete_prefix(paths.work_prefix(run_id))
    removed = apply_retention(svc, now, plan.get("retention_days"))
    files = file_result or {}
    message = (f"{len(ok)} objects backed up, {len(failed)} failed, "
               f"{sum(r.get('records', 0) for r in ok):,} records; files: {files.get('copied', 0)} copied, "
               f"{files.get('failed', 0)} failed.")
    if plan.get("cancelled"):
        status = "Cancelled"
        message = "Cancelled by a user. " + message
        svc.store.upsert("runs", "run", run_id, {"status": status})
    sfstatus.upsert_run(svc.sf, run_id, {
        "Status__c": status, "Finished__c": fmt_soql_dt(now), "Objects_Done__c": len(object_results),
        "Objects_Failed__c": len(failed), "Records__c": sum(r.get("records", 0) for r in ok),
        "Files_Copied__c": files.get("copied", 0), "Files_Failed__c": files.get("failed", 0),
        "Bytes_Written__c": files.get("bytes", 0), "Message__c": message[:32000],
    })
    sfstatus.record_failures(svc.sf, run_id, failed)
    return {"run_id": run_id, "status": status, "objects_ok": len(ok), "objects_failed": len(failed),
            "records": sum(r.get("records", 0) for r in ok), "retention_removed": removed}


def mark_abandoned(svc: Services, run_id: str, now: datetime, reason: str) -> None:
    """A run left as Running whose orchestration is gone (crash, redeploy, superseded) is closed as Failed."""
    svc.store.upsert("runs", "run", run_id, {"status": "Failed", "finished": fmt_soql_dt(now), "message": reason})
    sfstatus.upsert_run(svc.sf, run_id, {"Status__c": "Failed", "Finished__c": fmt_soql_dt(now), "Message__c": reason})


def sync_runs_to_salesforce(svc: Services) -> int:
    """Copy every run in Azure to Backup_Run__c (used once after upgrading, and safe to repeat)."""
    n = 0
    for r in list_runs(svc, statuses=None):
        fields = {
            "Type__c": (r.get("type") or "").title() or None, "Status__c": r.get("status"),
            "Started__c": r.get("started") or fmt_soql_dt(parse_run_id(r["RowKey"])), "Finished__c": r.get("finished"),
            "Objects_Total__c": r.get("object_count"), "Records__c": r.get("records", 0),
            "Objects_Done__c": (r.get("objects_ok") or 0) + (r.get("objects_failed") or 0) or None,
            "Objects_Failed__c": r.get("objects_failed"), "Files_Copied__c": r.get("files_copied"),
            "Files_Failed__c": r.get("files_failed"), "Instance_Id__c": r.get("instance_id"),
            "Triggered_By__c": r.get("trigger"), "Message__c": r.get("message"),
        }
        sfstatus.upsert_run(svc.sf, r["RowKey"], {k: v for k, v in fields.items() if v is not None})
        n += 1
    return n


def apply_retention(svc: Services, now: datetime, retention_days: int | None = None) -> list[str]:
    """Delete runs older than the retention window, keeping the full backup the oldest kept run builds on."""
    retention_days = retention_days or svc.settings.retention_days
    runs = list_runs(svc, statuses=None)
    finished = [r for r in runs if r.get("status") in OK_STATUSES]
    if not finished:
        return []
    cutoff = make_run_id(now - timedelta(days=retention_days))
    kept = [r for r in finished if r["RowKey"] >= cutoff] or [finished[-1]]
    oldest_kept = kept[0]["RowKey"]
    base_fulls = [r for r in finished if r.get("type") == "FULL" and r["RowKey"] <= oldest_kept]
    if not base_fulls:
        return []
    keep_from = base_fulls[-1]["RowKey"]
    removed = []
    for r in runs:
        if r["RowKey"] < keep_from and r.get("status") != "Running":
            run_id = r["RowKey"]
            svc.target.delete_prefix(paths.run_prefix(run_id))
            for row in list(svc.store.query("runobjects", run_id)):
                svc.store.delete("runobjects", run_id, row["RowKey"])
            svc.store.delete("runs", "run", run_id)
            removed.append(run_id)
    return removed
