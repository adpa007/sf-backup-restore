"""Preview and restore engine.

Flow: preview() builds the restore set from the backups and compares it with the org. The restore then
runs object by object (parents first) in chunks: undelete what is still in the recycle bin, re-create what
is gone (re-pointing lookups to the new Ids), and, in revert mode, write back changed field values.
Files and attachments are re-linked or re-uploaded at the end.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import tempfile
from datetime import datetime, timezone
from itertools import islice
from typing import Any, Iterator

from . import paths
from .backup import fmt_soql_dt, list_runs
from .schema import to_api_value, writable_fields
from .services import Services
from .snapshot import build_predicate, object_chain, object_schema_at, read_csv, scan_state

log = logging.getLogger(__name__)

MODES = ("restore_deleted", "revert", "insert_new")
JOB_OBJECT = "Restore_Job__c"
# Insert errors we can recover from by dropping the offending lookup/owner fields and retrying once.
RECOVERABLE = {"INVALID_CROSS_REFERENCE_KEY", "ENTITY_IS_DELETED", "INACTIVE_OWNER_OR_USER",
               "FIELD_INTEGRITY_EXCEPTION", "INVALID_FIELD_FOR_INSERT_UPDATE"}


# ----------------------------------------------------------- helpers
def _now() -> str:
    return fmt_soql_dt(datetime.now(timezone.utc))


def _write_jsonl(svc: Services, path: str, items: Iterator[dict] | list[dict]) -> int:
    buf = io.StringIO()
    n = 0
    for item in items:
        buf.write(json.dumps(item, default=str))
        buf.write("\n")
        n += 1
    svc.target.put_bytes(path, buf.getvalue().encode(), "application/x-ndjson")
    return n


def _read_jsonl(svc: Services, path: str) -> Iterator[dict]:
    if not svc.target.exists(path):
        return
    for line in svc.target.iter_lines(path):
        if line.strip():
            yield json.loads(line)


def normalize(value: Any, ftype: str) -> str:
    """Make a backup CSV value and a live REST value comparable."""
    if value is None or value == "":
        return ""
    if ftype == "boolean":
        return str(value).lower()
    if ftype in ("int", "double", "currency", "percent"):
        try:
            return repr(round(float(value), 8))
        except ValueError:
            return str(value)
    if ftype == "datetime":
        text = str(value).replace("Z", "+0000")
        for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
            try:
                return datetime.strptime(text, fmt).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
            except ValueError:
                continue
    return str(value)


def update_sf_job(svc: Services, sf_job_id: str | None, fields: dict) -> None:
    if not sf_job_id:
        return
    try:
        svc.sf.update(JOB_OBJECT, sf_job_id, fields)
    except Exception:  # status updates must never break the restore itself
        log.exception("Could not update %s %s", JOB_OBJECT, sf_job_id)


_describe_cache: dict[str, dict] = {}


def current_fields(svc: Services, obj: str) -> dict[str, dict]:
    if obj not in _describe_cache:
        _describe_cache[obj] = {f["name"]: f for f in svc.sf.describe(obj)["fields"]}
    return _describe_cache[obj]


# ------------------------------------------------------------ preview
def validate_request(req: dict) -> None:
    for key in ("snapshot", "object", "mode"):
        if not req.get(key):
            raise ValueError(f"'{key}' is required")
    if req["mode"] not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    seen = {req["object"]}
    for child in req.get("children") or []:
        if not child.get("object") or not child.get("field"):
            raise ValueError("Each child needs 'object' and 'field'")
        child.setdefault("parent", req["object"])
        if child["parent"] not in seen:
            raise ValueError(f"Child {child['object']} refers to parent {child['parent']}, which isn't selected before it")
        seen.add(child["object"])


def preview(svc: Services, job_id: str, req: dict) -> dict:
    validate_request(req)
    snapshot = req["snapshot"]
    specs = [{"object": req["object"], "filter": req.get("filter")}] + list(req.get("children") or [])
    selected: dict[str, dict[str, dict]] = {}
    schemas: dict[str, dict] = {}
    order: list[str] = []

    for spec in specs:
        obj = spec["object"]
        chain = object_chain(svc, obj, snapshot)
        sch = object_schema_at(svc, obj, chain)
        if "filter" in spec and obj == req["object"] and not order:
            predicate = build_predicate(spec.get("filter"), sch)
        else:
            field = spec["field"]
            if field not in {f["name"] for f in sch["fields"]}:
                raise ValueError(f"{obj} has no field {field} in the backup")
            parent_ids = set(selected[spec["parent"]])
            predicate = (lambda f, ids: (lambda row: row.get(f) in ids))(field, parent_ids)  # noqa: B023
        rows = scan_state(svc, chain, obj, predicate)
        if obj in selected:
            selected[obj].update(rows)
        else:
            selected[obj] = rows
            order.append(obj)
        schemas[obj] = sch

    for obj in order:
        _write_jsonl(svc, paths.restore_set(job_id, obj), list(selected[obj].values()))
    svc.target.put_json(f"restore/{job_id}/schemas.json", schemas)

    # Compare with the org
    preview_rows: list[dict] = []
    object_summaries = []
    for obj in order:
        sch = schemas[obj]
        counts = {"name": obj, "total": len(selected[obj]), "unchanged": 0, "changed": 0, "deleted": 0, "missing": 0}
        live = current_fields(svc, obj)
        compare = [f for f in writable_fields(sch, "update") if f["name"] in live and live[f["name"]].get("updateable")]
        has_deleted = "IsDeleted" in live
        query_fields = ["Id"] + (["IsDeleted"] if has_deleted else []) + [f["name"] for f in compare]
        ids = list(selected[obj])
        org = {r["Id"]: r for r in svc.sf.query_by_ids(obj, query_fields, ids, include_deleted=has_deleted, batch=100)}
        for rid, row in selected[obj].items():
            o = org.get(rid)
            changed: list[str] = []
            if o is None:
                status = "missing"
            elif o.get("IsDeleted"):
                status = "deleted"
            else:
                changed = [f["name"] for f in compare
                           if normalize(row.get(f["name"]), f["type"]) != normalize(o.get(f["name"]), f["type"])]
                status = "changed" if changed else "unchanged"
            counts[status] += 1
            preview_rows.append({"object": obj, "id": rid, "name": row.get(sch.get("name_field") or "Id") or rid,
                                 "status": status, "changed": changed[:25]})
        object_summaries.append(counts)
    _write_jsonl(svc, paths.restore_rows(job_id), preview_rows)

    file_items = _collect_file_items(svc, snapshot, {rid for rows in selected.values() for rid in rows}) \
        if req.get("include_files") else []
    _write_jsonl(svc, f"restore/{job_id}/files.jsonl", file_items)

    summary = {
        "objects": object_summaries,
        "order": order,
        "records": sum(o["total"] for o in object_summaries),
        "to_restore": sum(o["total"] - o["unchanged"] for o in object_summaries)
        if req["mode"] != "insert_new" else sum(o["total"] for o in object_summaries),
        "files": {"links": sum(1 for f in file_items if f["kind"] == "link"),
                  "attachments": sum(1 for f in file_items if f["kind"] == "att")},
    }
    svc.target.put_json(f"restore/{job_id}/request.json", req)  # can hold thousands of Ids: too big for a table row
    svc.store.upsert("jobs", "job", job_id, {"status": "Ready", "mode": req["mode"], "object": req["object"],
                                             "summary": summary, "previewed": _now()})
    return summary


def _collect_file_items(svc: Services, snapshot: str, record_ids: set[str]) -> list[dict]:
    items: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for run in list_runs(svc):
        run_id = run["RowKey"]
        if run_id > snapshot:
            continue
        path = paths.data_part(run_id, "ContentDocumentLink", 1)
        if not svc.target.exists(path):
            continue
        for link in read_csv(svc, path):
            key = (link["ContentDocumentId"], link["LinkedEntityId"])
            if link["LinkedEntityId"] in record_ids and key not in seen:
                seen.add(key)
                items.append({"kind": "link", "doc": link["ContentDocumentId"], "entity": link["LinkedEntityId"],
                              "share_type": link.get("ShareType") or "V", "visibility": link.get("Visibility") or "AllUsers"})
    for rid in sorted(record_ids):
        for att in svc.store.query("attachments", rid):
            items.append({"kind": "att", "id": att["RowKey"], "parent": rid, "name": att.get("name"),
                          "content_type": att.get("content_type"), "path": att.get("path")})
    return items


def preview_page(svc: Services, job_id: str, page: int = 1, size: int = 50, status: str | None = None,
                 obj: str | None = None) -> dict:
    rows = [r for r in _read_jsonl(svc, paths.restore_rows(job_id))
            if (not status or r["status"] == status) and (not obj or r["object"] == obj)]
    start = max(page - 1, 0) * size
    return {"total": len(rows), "page": page, "size": size, "rows": rows[start:start + size]}


# ------------------------------------------------------------ restore
def restore_begin(svc: Services, job_id: str, sf_job_id: str | None) -> dict:
    job = svc.store.get("jobs", "job", job_id)
    if not job or job.get("status") != "Ready":
        raise ValueError(f"Preview {job_id} isn't ready to restore (status: {job and job.get('status')})")
    svc.store.upsert("jobs", "job", job_id, {"status": "Running", "started": _now(), "sf_job_id": sf_job_id})
    svc.sf.apex_rest("POST", "sfbackup/v1/bypass", {"enabled": True})
    update_sf_job(svc, sf_job_id, {"Status__c": "Running", "Started__c": _now(), "Progress__c": 0})
    return {"order": job["summary"]["order"], "counts": {o["name"]: o["total"] for o in job["summary"]["objects"]},
            "files": job["summary"]["files"]["links"] + job["summary"]["files"]["attachments"]}


def _remap(value: str, idmap: dict[str, str]) -> str:
    return idmap.get(value, value)


def _record_payload(row: dict, fields: list[dict], idmap: dict[str, str], for_update: bool) -> dict:
    out: dict[str, Any] = {}
    for f in fields:
        raw = row.get(f["name"], "")
        if f["type"] == "reference" and raw:
            raw = _remap(raw, idmap)
        value = to_api_value(raw, f["type"])
        if value is None and not for_update:
            continue
        out[f["name"]] = value
    return out


def restore_object_chunk(svc: Services, job_id: str, obj: str, offset: int, limit: int) -> dict:
    job = svc.store.get("jobs", "job", job_id)
    mode = job["mode"]
    schemas = svc.target.get_json(f"restore/{job_id}/schemas.json")
    sch = schemas[obj]
    rows = list(islice(_read_jsonl(svc, paths.restore_set(job_id, obj)), offset, offset + limit))
    stats = {"processed": len(rows), "inserted": 0, "undeleted": 0, "updated": 0, "skipped": 0, "failed": 0}
    if not rows:
        return stats
    errors: list[dict] = []
    idmap = {r["RowKey"]: r["new_id"] for r in svc.store.query("idmap", job_id)}

    live = current_fields(svc, obj)
    create_fields = [f for f in writable_fields(sch, "create") if f["name"] in live and live[f["name"]].get("createable")]
    update_fields = [f for f in writable_fields(sch, "update") if f["name"] in live and live[f["name"]].get("updateable")]
    has_deleted = "IsDeleted" in live

    query_fields = ["Id"] + (["IsDeleted"] if has_deleted else [])
    if mode == "revert":
        query_fields += [f["name"] for f in update_fields]
    org = {r["Id"]: r for r in svc.sf.query_by_ids(obj, query_fields, [r["Id"] for r in rows],
                                                  include_deleted=has_deleted, batch=100)}

    to_undelete, to_insert, to_update = [], [], []
    for row in rows:
        live_rec = org.get(row["Id"])
        if mode == "insert_new" or live_rec is None:
            to_insert.append(row)
        elif live_rec.get("IsDeleted"):
            to_undelete.append(row)
        elif mode == "revert":
            to_update.append((row, live_rec))
        else:
            stats["skipped"] += 1

    # 1. Undelete from the recycle bin (keeps the original Id, so nothing needs re-linking)
    for i in range(0, len(to_undelete), 200):
        batch = to_undelete[i:i + 200]
        results = svc.sf.apex_rest("POST", "sfbackup/v1/undelete", {"ids": [r["Id"] for r in batch]}) or []
        by_id = {r["id"]: r for r in results}
        for row in batch:
            res = by_id.get(row["Id"], {})
            if res.get("success"):
                stats["undeleted"] += 1
                if mode == "revert":
                    to_update.append((row, None))
            else:
                to_insert.append(row)  # purged meanwhile, or not undeletable: re-create instead

    # 2. Re-create records that are gone
    new_ids: dict[str, dict] = {}
    for i in range(0, len(to_insert), 200):
        batch = to_insert[i:i + 200]
        payloads = [_record_payload(r, create_fields, idmap, for_update=False) for r in batch]
        results = svc.sf.insert_collection(obj, payloads)
        retry_rows, retry_payloads = [], []
        for row, payload, res in zip(batch, payloads, results):
            if res.get("success"):
                new_ids[row["Id"]] = {"new_id": res["id"], "object": obj}
                idmap[row["Id"]] = res["id"]
                stats["inserted"] += 1
                continue
            errs = res.get("errors") or []
            bad = {fld for e in errs if e.get("statusCode") in RECOVERABLE for fld in (e.get("fields") or [])}
            if bad and all(e.get("statusCode") in RECOVERABLE for e in errs):
                retry_rows.append((row, sorted(bad)))
                retry_payloads.append({k: v for k, v in payload.items() if k not in bad})
            else:
                stats["failed"] += 1
                errors.append({"object": obj, "old_id": row["Id"], "action": "insert", "error": _err(errs)})
        if retry_payloads:
            for (row, dropped), res in zip(retry_rows, svc.sf.insert_collection(obj, retry_payloads)):
                if res.get("success"):
                    new_ids[row["Id"]] = {"new_id": res["id"], "object": obj}
                    idmap[row["Id"]] = res["id"]
                    stats["inserted"] += 1
                    errors.append({"object": obj, "old_id": row["Id"], "new_id": res["id"], "action": "insert",
                                   "error": f"Warning: restored without {', '.join(dropped)} (value no longer valid)"})
                else:
                    stats["failed"] += 1
                    errors.append({"object": obj, "old_id": row["Id"], "action": "insert",
                                   "error": _err(res.get("errors"))})
    if new_ids:
        svc.store.upsert_many("idmap", job_id, new_ids)

    # 3. Write back changed values (revert mode)
    updates = []
    for row, live_rec in to_update:
        payload = _record_payload(row, update_fields, idmap, for_update=True)
        if live_rec is not None:
            payload = {k: v for k, v in payload.items()
                       if normalize(v, _ftype(update_fields, k)) != normalize(live_rec.get(k), _ftype(update_fields, k))}
        if payload:
            updates.append((row, {"Id": row["Id"], **payload}))
        else:
            stats["skipped"] += 1
    for i in range(0, len(updates), 200):
        batch = updates[i:i + 200]
        for (row, _), res in zip(batch, svc.sf.update_collection(obj, [p for _, p in batch])):
            if res.get("success"):
                stats["updated"] += 1
            else:
                stats["failed"] += 1
                errors.append({"object": obj, "old_id": row["Id"], "action": "update", "error": _err(res.get("errors"))})

    if errors:
        _write_jsonl(svc, paths.restore_errors(job_id, obj, offset), errors)
    return stats


def _ftype(fields: list[dict], name: str) -> str:
    return next((f["type"] for f in fields if f["name"] == name), "string")


def _err(errors: list[dict] | None) -> str:
    return "; ".join(f"{e.get('statusCode')}: {e.get('message')}" for e in (errors or []))[:1000] or "Unknown error"


# -------------------------------------------------------------- files
def restore_files_chunk(svc: Services, job_id: str, offset: int, limit: int) -> dict:
    items = list(islice(_read_jsonl(svc, f"restore/{job_id}/files.jsonl"), offset, offset + limit))
    stats = {"processed": len(items), "linked": 0, "uploaded": 0, "skipped": 0, "failed": 0}
    if not items:
        return stats
    errors: list[dict] = []
    idmap = {r["RowKey"]: r["new_id"] for r in svc.store.query("idmap", job_id)}

    docs = sorted({i["doc"] for i in items if i["kind"] == "link"})
    live_docs = {d["Id"]: d for d in svc.sf.query_by_ids("ContentDocument", ["Id", "IsDeleted"], docs,
                                                         include_deleted=True)} if docs else {}
    in_bin = [d for d, rec in live_docs.items() if rec.get("IsDeleted")]
    if in_bin:
        for res in svc.sf.apex_rest("POST", "sfbackup/v1/undelete", {"ids": in_bin}) or []:
            if res.get("success"):
                live_docs[res["id"]]["IsDeleted"] = False

    atts = [i["id"] for i in items if i["kind"] == "att"]
    live_atts = {a["Id"] for a in svc.sf.query_by_ids("Attachment", ["Id"], atts)} if atts else set()

    new_docs: dict[str, dict] = {}
    for item in items:
        try:
            if item["kind"] == "link":
                entity = idmap.get(item["entity"], item["entity"])
                doc = item["doc"]
                live_doc = live_docs.get(doc)
                if live_doc and not live_doc.get("IsDeleted"):
                    res = svc.sf.insert_collection("ContentDocumentLink", [{
                        "ContentDocumentId": doc, "LinkedEntityId": entity,
                        "ShareType": item["share_type"], "Visibility": item["visibility"]}])[0]
                    if res.get("success"):
                        stats["linked"] += 1
                    elif any(e.get("statusCode") == "DUPLICATE_VALUE" for e in res.get("errors") or []):
                        stats["skipped"] += 1
                    else:
                        raise RuntimeError(_err(res.get("errors")))
                elif ("doc:" + doc) in idmap or doc in new_docs:
                    new_doc = idmap.get("doc:" + doc) or new_docs[doc]["new_id"]
                    res = svc.sf.insert_collection("ContentDocumentLink", [{
                        "ContentDocumentId": new_doc, "LinkedEntityId": entity,
                        "ShareType": item["share_type"], "Visibility": item["visibility"]}])[0]
                    if not res.get("success") and not any(
                            e.get("statusCode") == "DUPLICATE_VALUE" for e in res.get("errors") or []):
                        raise RuntimeError(_err(res.get("errors")))
                    stats["linked"] += 1
                else:
                    new_doc = _reupload_document(svc, doc, entity)
                    new_docs[doc] = {"new_id": new_doc, "object": "ContentDocument"}
                    stats["uploaded"] += 1
            else:
                if item["id"] in live_atts:
                    stats["skipped"] += 1
                    continue
                parent = idmap.get(item["parent"], item["parent"])
                with _spooled(svc, item["path"]) as fh:
                    svc.sf.insert_with_blob("Attachment", {"ParentId": parent, "Name": item["name"],
                                                           "ContentType": item.get("content_type")},
                                            "Body", item["name"], fh, item.get("content_type") or "application/octet-stream")
                stats["uploaded"] += 1
        except Exception as exc:
            stats["failed"] += 1
            errors.append({"object": "File" if item["kind"] == "link" else "Attachment",
                           "old_id": item.get("doc") or item.get("id"), "action": "file", "error": str(exc)[:1000]})
    if new_docs:
        svc.store.upsert_many("idmap", job_id, {"doc:" + k: v for k, v in new_docs.items()})
    if errors:
        _write_jsonl(svc, paths.restore_errors(job_id, "files", offset), errors)
    return stats


class _spooled:
    """Copy a stored file to a temp file so the multipart upload knows its length."""

    def __init__(self, svc: Services, path: str):
        self.svc, self.path = svc, path

    def __enter__(self):
        self.fh = tempfile.TemporaryFile()
        for chunk in self.svc.target.open_stream(self.path):
            self.fh.write(chunk)
        self.fh.seek(0)
        return self.fh

    def __exit__(self, *exc):
        self.fh.close()


def _reupload_document(svc: Services, doc_id: str, entity: str) -> str:
    versions = sorted(svc.store.query("files", doc_id), key=lambda v: int(v.get("version_number") or 0))
    if not versions:
        raise RuntimeError(f"File {doc_id} isn't in the backup")
    latest = versions[-1]
    title = latest.get("title") or "file"
    filename = latest.get("path_on_client") or (f"{title}.{latest['extension']}" if latest.get("extension") else title)
    with _spooled(svc, latest["path"]) as fh:
        res = svc.sf.insert_with_blob("ContentVersion", {"Title": title, "PathOnClient": filename,
                                                         "FirstPublishLocationId": entity},
                                      "VersionData", filename, fh)
    cv = next(svc.sf.query(f"SELECT ContentDocumentId FROM ContentVersion WHERE Id = '{res['id']}'"))
    return cv["ContentDocumentId"]


# ----------------------------------------------------------------- end
def restore_progress(svc: Services, sf_job_id: str | None, done: int, total: int, totals: dict) -> None:
    pct = round(100 * done / total, 1) if total else 100
    update_sf_job(svc, sf_job_id, {"Progress__c": min(pct, 99), "Records_Processed__c": totals.get("processed", 0),
                                   "Records_Failed__c": totals.get("failed", 0)})


def restore_end(svc: Services, job_id: str, sf_job_id: str | None, totals: dict, failed_reason: str | None) -> dict:
    try:
        svc.sf.apex_rest("POST", "sfbackup/v1/bypass", {"enabled": False})
    except Exception:
        log.exception("Could not switch the automation bypass off; switch it off in Setup > Custom Settings")

    errors = [e for p in sorted(svc.target.list(paths.restore_errors_prefix(job_id))) for e in _read_jsonl(svc, p)]
    real_failures = [e for e in errors if not str(e.get("error", "")).startswith("Warning:")]
    if failed_reason:
        status = "Failed"
    elif real_failures:
        status = "Completed_With_Errors"
    else:
        status = "Completed"

    if errors and sf_job_id:
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=["object", "old_id", "new_id", "action", "error"],
                                lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(errors)
        try:
            svc.sf.insert_with_blob("ContentVersion", {"Title": f"Restore results {job_id}",
                                                       "PathOnClient": f"restore-results-{job_id}.csv",
                                                       "FirstPublishLocationId": sf_job_id},
                                    "VersionData", f"restore-results-{job_id}.csv",
                                    io.BytesIO(out.getvalue().encode()), "text/csv")
        except Exception:
            log.exception("Could not attach the results file to %s", sf_job_id)

    message = (f"Restored: {totals.get('inserted', 0)} re-created, {totals.get('undeleted', 0)} undeleted, "
               f"{totals.get('updated', 0)} updated, {totals.get('skipped', 0)} skipped, "
               f"{totals.get('failed', 0)} failed. Files: {totals.get('linked', 0)} linked, "
               f"{totals.get('uploaded', 0)} uploaded.")
    if failed_reason:
        message = f"Restore stopped: {failed_reason}\n{message}"
    update_sf_job(svc, sf_job_id, {"Status__c": status, "Completed__c": _now(), "Progress__c": 100,
                                   "Records_Processed__c": totals.get("processed", 0),
                                   "Records_Failed__c": totals.get("failed", 0), "Message__c": message[:32000]})
    svc.store.upsert("jobs", "job", job_id, {"status": status, "finished": _now(), "totals": totals,
                                             "message": message[:8000]})
    return {"status": status, "message": message, "errors": len(errors)}
