"""Azure Functions entry point: HTTP API, schedule, durable orchestrations and activities.

Orchestrators only decide what happens next (they must stay deterministic); all I/O runs in activities,
which are short and retried on failure.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

import azure.durable_functions as df
import azure.functions as func

from sfbackup import backup, restore, schedule
from sfbackup.policy import load_policy
from sfbackup.schema import is_backup_candidate
from sfbackup.services import get_services

app = df.DFApp(http_auth_level=func.AuthLevel.FUNCTION)
log = logging.getLogger("sfbackup")

RETRY = df.RetryOptions(first_retry_interval_in_milliseconds=10_000, max_number_of_attempts=4)


def _in(payload):
    """Activity inputs normally arrive already decoded; tolerate JSON text and plain strings too."""
    if isinstance(payload, str):
        try:
            return json.loads(payload)
        except ValueError:
            return payload
    return payload


def _json(body, status: int = 200) -> func.HttpResponse:
    return func.HttpResponse(json.dumps(body, default=str), status_code=status, mimetype="application/json")


def _now() -> datetime:
    return datetime.now(timezone.utc)


# =============================================================== schedule
DEFAULT_POLICY = {"Schedule_Type__c": "Daily", "Schedule_Hour__c": 2, "Schedule_Minute__c": 0,
                  "Time_Zone__c": "Asia/Kolkata"}


ENDED = {"Completed", "Failed", "Terminated", "Canceled"}
PROGRESS_SECONDS = 60


async def _reconcile_runs(svc, client, runs: list[dict]) -> list[dict]:
    """Close runs still marked Running whose orchestration has ended or that a newer run has overtaken."""
    latest = runs[-1]["RowKey"] if runs else None
    for r in runs:
        if r.get("status") != "Running":
            continue
        iid = r.get("instance_id")
        if iid:
            st = await client.get_status(iid)
            rs = getattr(getattr(st, "runtime_status", None), "name", None) if st else None
            gone = rs is None or rs in ENDED
        else:
            gone = r["RowKey"] != latest
        if gone:
            backup.mark_abandoned(svc, r["RowKey"], _now(), "The backup stopped before finishing (the Azure job ended).")
            r["status"] = "Failed"
    return runs


def _last_started(svc) -> datetime | None:
    runs = backup.list_runs(svc, statuses=None)
    if not runs:
        return None
    return backup.parse_run_id(runs[-1]["RowKey"])


@app.timer_trigger(schedule="%BACKUP_SCHEDULE%", arg_name="timer", run_on_startup=False, use_monitor=True)
@app.durable_client_input(client_name="client")
async def scheduled_backup(timer: func.TimerRequest, client: df.DurableOrchestrationClient) -> None:
    """Ticks every 15 minutes; the Backup Policy in Salesforce decides whether a backup is due."""
    svc = get_services()
    policy = load_policy(svc.sf) or DEFAULT_POLICY
    now = _now()
    await _reconcile_runs(svc, client, backup.list_runs(svc, statuses=None))
    if not schedule.is_due(policy, now, _last_started(svc)):
        return
    slot = schedule.current_slot(policy, now)
    instance_id = f"backup-{slot:%Y%m%dT%H%M}"
    existing = await client.get_status(instance_id)
    if existing and existing.runtime_status:
        return  # this slot already has a run
    await client.start_new("backup_orchestrator", instance_id, {"type": "AUTO", "trigger": "Schedule"})


# ===================================================================== API
@app.route(route="keycheck", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def keycheck(req: func.HttpRequest) -> func.HttpResponse:
    """Diagnostics for 'Azure rejected the key': length and an 8-character fingerprint of the key that arrived,
    never the key itself. Compare with the fingerprint of the Function App's default key."""
    import hashlib
    key = req.headers.get("x-functions-key") or req.params.get("code") or ""
    return _json({"present": bool(key), "length": len(key), "sha256_8": hashlib.sha256(key.encode()).hexdigest()[:8],
                  "edges_trimmed": key != key.strip()})


@app.route(route="health", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def health(req: func.HttpRequest) -> func.HttpResponse:
    return _json({"status": "ok"})


@app.route(route="backups", methods=["POST"])
@app.durable_client_input(client_name="client")
async def start_backup(req: func.HttpRequest, client: df.DurableOrchestrationClient) -> func.HttpResponse:
    body = req.get_json() if req.get_body() else {}
    instance_id = await client.start_new("backup_orchestrator", None, {
        "type": (body.get("type") or "AUTO").upper(), "objects": body.get("objects"),
        "trigger": "Manual"})
    return _json({"instanceId": instance_id}, 202)


@app.route(route="snapshots", methods=["GET"])
def list_snapshots(req: func.HttpRequest) -> func.HttpResponse:
    svc = get_services()
    limit = int(req.params.get("limit", "60"))
    runs = backup.list_runs(svc, statuses=None)[-limit:]
    return _json([{
        "id": r["RowKey"], "type": r.get("type"), "status": r.get("status"), "until": r.get("until"),
        "started": r.get("started"), "finished": r.get("finished"), "records": r.get("records", 0),
        "objectsOk": r.get("objects_ok", 0), "objectsFailed": r.get("objects_failed", 0),
        "filesCopied": r.get("files_copied", 0), "filesFailed": r.get("files_failed", 0),
    } for r in reversed(runs)])


@app.route(route="snapshots/{run_id}", methods=["GET"])
def get_snapshot(req: func.HttpRequest) -> func.HttpResponse:
    svc = get_services()
    run_id = req.route_params["run_id"]
    from sfbackup import paths
    if not svc.target.exists(paths.manifest(run_id)):
        return _json({"error": "Snapshot not found or still running"}, 404)
    return _json(svc.target.get_json(paths.manifest(run_id)))


@app.route(route="status", methods=["GET"])
@app.durable_client_input(client_name="client")
async def status(req: func.HttpRequest, client: df.DurableOrchestrationClient) -> func.HttpResponse:
    """Home dashboard: schedule, next run, the run in progress (if any) and the last finished run."""
    svc = get_services()
    policy = load_policy(svc.sf)
    effective = policy or DEFAULT_POLICY
    nxt = schedule.next_slot(effective, _now())
    runs = await _reconcile_runs(svc, client, backup.list_runs(svc, statuses=None))
    running = next((r for r in reversed(runs) if r.get("status") == "Running"), None)
    finished = next((r for r in reversed(runs) if r.get("status") != "Running"), None)
    return _json({
        "policyFound": policy is not None,
        "schedule": {k: effective.get(k) for k in ("Schedule_Type__c", "Schedule_Hour__c", "Schedule_Minute__c",
                                                   "Schedule_Days__c", "Hourly_Interval__c", "Time_Zone__c")},
        "nextRun": nxt.isoformat() if nxt else None,
        "running": {"runId": running["RowKey"], "started": running.get("started"),
                    "objects": running.get("object_count")} if running else None,
        "lastRun": {"runId": finished["RowKey"], "status": finished.get("status"), "type": finished.get("type"),
                    "records": finished.get("records", 0), "finished": finished.get("finished")} if finished else None,
        "totalRuns": len(runs),
    })


@app.route(route="objects", methods=["GET"])
def objects(req: func.HttpRequest) -> func.HttpResponse:
    """Objects that can be backed up, with the record count from the last run, for the object picker."""
    svc = get_services()
    last = {}
    runs = backup.list_runs(svc)
    if runs:
        last = {r["RowKey"]: r for r in svc.store.query("runobjects", runs[-1]["RowKey"])}
    rows = []
    for o in svc.sf.describe_global():
        if not is_backup_candidate(o):
            continue
        name = o["name"]
        info = last.get(name, {})
        rows.append({"name": name, "label": o.get("label"), "custom": o.get("custom", False),
                     "namespace": name.split("__")[0] if name.count("__") > 1 else None,
                     "defaultIncluded": svc.settings.__class__().is_object_selected(name),
                     "lastRecords": info.get("records"), "lastStatus": info.get("status")})
    return _json(rows)


@app.route(route="runs/sync", methods=["POST"])
def sync_runs(req: func.HttpRequest) -> func.HttpResponse:
    """Copy run history from Azure into Salesforce (after upgrading from a version without run tracking)."""
    return _json({"synced": backup.sync_runs_to_salesforce(get_services())})


@app.route(route="runs/{run_id}/objects", methods=["GET"])
def run_object_status(req: func.HttpRequest) -> func.HttpResponse:
    return _json(backup.run_objects(get_services(), req.route_params["run_id"]))


@app.route(route="runs/{run_id}/cancel", methods=["POST"])
@app.durable_client_input(client_name="client")
async def cancel_run(req: func.HttpRequest, client: df.DurableOrchestrationClient) -> func.HttpResponse:
    run = get_services().store.get("runs", "run", req.route_params["run_id"])
    if not run or run.get("status") != "Running" or not run.get("instance_id"):
        return _json({"error": "That backup isn't running"}, 409)
    await client.raise_event(run["instance_id"], "cancel", {"by": "user"})
    return _json({"cancelRequested": True}, 202)


@app.route(route="previews", methods=["POST"])
@app.durable_client_input(client_name="client")
async def start_preview(req: func.HttpRequest, client: df.DurableOrchestrationClient) -> func.HttpResponse:
    body = req.get_json()
    try:
        restore.validate_request(body)
    except ValueError as exc:
        return _json({"error": str(exc)}, 400)
    instance_id = f"preview-{uuid.uuid4().hex[:20]}"
    get_services().store.upsert("jobs", "job", instance_id, {"status": "Previewing", "object": body["object"],
                                                             "mode": body["mode"]})
    await client.start_new("preview_orchestrator", instance_id, body)
    return _json({"previewId": instance_id}, 202)


@app.route(route="previews/{job_id}", methods=["GET"])
def get_preview(req: func.HttpRequest) -> func.HttpResponse:
    svc = get_services()
    job_id = req.route_params["job_id"]
    job = svc.store.get("jobs", "job", job_id)
    if not job:
        return _json({"error": "Preview not found"}, 404)
    result = {"previewId": job_id, "status": job.get("status"), "summary": job.get("summary"),
              "error": job.get("error"), "message": job.get("message")}
    if job.get("status") in ("Ready", "Running", "Completed", "Completed_With_Errors", "Failed") and job.get("summary"):
        result["page"] = restore.preview_page(
            svc, job_id, int(req.params.get("page", "1")), min(int(req.params.get("size", "50")), 500),
            req.params.get("status"), req.params.get("object"))
    return _json(result)


@app.route(route="restores", methods=["POST"])
@app.durable_client_input(client_name="client")
async def start_restore(req: func.HttpRequest, client: df.DurableOrchestrationClient) -> func.HttpResponse:
    body = req.get_json()
    preview_id = body.get("previewId")
    job = get_services().store.get("jobs", "job", preview_id or "")
    if not job or job.get("status") != "Ready":
        return _json({"error": "Run a preview first; the restore uses the preview's record set"}, 409)
    instance_id = await client.start_new("restore_orchestrator", f"restore-{preview_id}",
                                         {"job_id": preview_id, "sf_job_id": body.get("sfJobId")})
    return _json({"restoreId": instance_id}, 202)


@app.route(route="instances/{instance_id}", methods=["GET"])
@app.durable_client_input(client_name="client")
async def get_instance(req: func.HttpRequest, client: df.DurableOrchestrationClient) -> func.HttpResponse:
    status = await client.get_status(req.route_params["instance_id"])
    if not status or not status.runtime_status:
        return _json({"error": "Not found"}, 404)
    return _json({"status": status.runtime_status.name, "customStatus": status.custom_status,
                  "output": status.output, "created": status.created_time, "updated": status.last_updated_time})


@app.route(route="instances/{instance_id}/cancel", methods=["POST"])
@app.durable_client_input(client_name="client")
async def cancel_instance(req: func.HttpRequest, client: df.DurableOrchestrationClient) -> func.HttpResponse:
    instance_id = req.route_params["instance_id"]
    await client.raise_event(instance_id, "cancel", {"by": "user"})
    return _json({"cancelRequested": instance_id}, 202)


# =========================================================== orchestrators
@app.orchestration_trigger(context_name="context")
def backup_orchestrator(context: df.DurableOrchestrationContext):
    result = yield from backup_flow(context)
    return result


def backup_flow(context: df.DurableOrchestrationContext):
    """Plain generator behind backup_orchestrator. Runs objects in `parallel` lanes, reports progress to
    Salesforce every minute, and stops starting new objects when a cancel event arrives."""
    request = dict(context.get_input() or {})
    request["instance_id"] = context.instance_id
    plan = yield context.call_activity_with_retry("a_plan_backup", RETRY,
                                                   {"request": request, "now": context.current_utc_datetime.isoformat()})
    run_id = plan["run_id"]
    total = len(plan["objects"])
    context.set_custom_status({"phase": "data", "run_id": run_id, "type": plan["type"], "objects": total, "done": 0})
    cancel = context.wait_for_external_event("cancel")
    par = max(1, int(plan.get("parallel", 4)))
    objects = list(plan["objects"])

    # `par` independent lanes, each working through its share of objects back to back, so a slow object only
    # holds up its own lane. The run orchestrator wakes only for a lane finishing, a cancel or the progress tick:
    # waking per object (every wake-up replays the history) made a 1,208-object run several times slower.
    lanes = [context.call_sub_orchestrator(
        "backup_lane_orchestrator",
        {"run_id": run_id, "until": plan["until"], "objects": objects[i::par]},
        f"{context.instance_id}:lane{i}") for i in range(min(par, len(objects)))]
    whole = context.task_all(lanes)
    cancelled_flag = False
    while not whole.is_completed:
        tick = context.create_timer(context.current_utc_datetime + timedelta(seconds=PROGRESS_SECONDS))
        waits = [whole, tick] if (cancel.is_completed or cancelled_flag) else [whole, cancel, tick]
        yield context.task_any(waits)
        if cancel.is_completed and not cancelled_flag:
            cancelled_flag = True  # lanes check this flag before starting each object
            yield context.call_activity("a_flag_cancel", {"run_id": run_id})
        if not tick.is_completed:
            tick.cancel()
        if not whole.is_completed:
            progress = yield context.call_activity("a_run_progress", {"run_id": run_id, "count": True,
                                                                       "total": total})
            context.set_custom_status({"phase": "data", "run_id": run_id, "type": plan["type"],
                                       "objects": total, "done": progress.get("done", 0)})
    results = [r for lane in whole.result for r in lane]
    failed = sum(1 for r in results if r.get("status") != "ok")
    yield context.call_activity("a_run_progress", {"run_id": run_id, "done": len(results), "failed": failed,
                                                   "phase": f"Backed up {len(results)} of {total} objects"})

    file_result = None
    if cancel.is_completed or cancelled_flag:
        plan["cancelled"] = True
    elif plan["files"]:
        context.set_custom_status({"phase": "files", "run_id": run_id})
        yield context.call_activity("a_run_progress", {"run_id": run_id, "done": len(results),
                                                       "failed": sum(1 for r in results if r.get("status") != "ok"),
                                                       "phase": "Copying files and attachments"})
        file_result = yield context.call_sub_orchestrator(
            "backup_files_orchestrator",
            {"run_id": run_id, "since": plan["files_since"], "until": plan["until"],
             "parallel": plan.get("parallel_files", 4)}, f"{context.instance_id}:files")

    summary = yield context.call_activity_with_retry("a_finalize_backup", RETRY, {
        "plan": plan, "results": results, "files": file_result, "now": context.current_utc_datetime.isoformat()})
    context.set_custom_status({"phase": "done", **summary})
    return summary


@app.orchestration_trigger(context_name="context")
def backup_lane_orchestrator(context: df.DurableOrchestrationContext):
    result = yield from backup_lane_flow(context)
    return result


def backup_lane_flow(context: df.DurableOrchestrationContext):
    """One lane: back up its objects one after another; stop early if the run was cancelled."""
    inp = context.get_input()
    results = []
    for o in inp["objects"]:
        flag = yield context.call_activity("a_is_cancelled", {"run_id": inp["run_id"]})
        if flag.get("cancelled"):
            break
        r = yield context.call_sub_orchestrator(
            "backup_object_orchestrator",
            {"run_id": inp["run_id"], "object": o["name"], "since": o["since"], "until": inp["until"]},
            f"{context.instance_id}:{o['name']}")
        results.append(r)
    return results


@app.orchestration_trigger(context_name="context")
def backup_object_orchestrator(context: df.DurableOrchestrationContext):
    result = yield from backup_object_flow(context)
    return result


def backup_object_flow(context: df.DurableOrchestrationContext):
    """Plain generator behind backup_object_orchestrator (kept separate so tests can drive it)."""
    inp = context.get_input()
    try:
        result = yield from _backup_object_steps(context, inp)
    except Exception as exc:  # one object failing must never stop the whole backup
        result = {"object": inp["object"], "status": "failed", "error": str(exc)[:1000]}
    try:
        yield context.call_activity("a_object_result", {"run_id": inp["run_id"], "result": result})
    except Exception:
        pass  # live status only; the final summary still records the result
    return result


def _backup_object_steps(context: df.DurableOrchestrationContext, inp: dict):
    started = yield context.call_activity_with_retry("a_start_query", RETRY, inp)
    if started.get("error"):
        return {"object": inp["object"], "status": "failed", "error": started["error"]}
    job_id = started["job_id"]

    delay = 5
    while True:
        state = yield context.call_activity_with_retry("a_check_query", RETRY, {"job_id": job_id})
        if state["state"] == "JobComplete":
            break
        if state["state"] in ("Failed", "Aborted"):
            return {"object": inp["object"], "status": "failed", "error": state.get("error") or state["state"]}
        yield context.create_timer(context.current_utc_datetime + timedelta(seconds=delay))
        delay = min(delay * 2, 60)

    locator, part, records = None, 1, 0
    while True:
        page = yield context.call_activity_with_retry("a_copy_page", RETRY, {
            "run_id": inp["run_id"], "object": inp["object"], "job_id": job_id, "locator": locator, "part": part})
        records += page["records"]
        locator = page["next"]
        if not locator:
            break
        part += 1
    return {"object": inp["object"], "status": "ok", "records": records, "parts": part}


@app.orchestration_trigger(context_name="context")
def backup_files_orchestrator(context: df.DurableOrchestrationContext):
    inp = context.get_input()
    listing = yield context.call_activity_with_retry("a_list_files", RETRY, inp)
    totals = {"items": listing["items"], "copied": 0, "skipped": 0, "failed": 0, "bytes": 0, "errors": []}
    chunks = listing["chunks"]
    par = max(1, int(inp.get("parallel", 4)))
    for start in range(1, chunks + 1, par):
        tasks = [context.call_activity_with_retry("a_copy_files_chunk", RETRY, {"run_id": inp["run_id"], "n": n})
                 for n in range(start, min(start + par, chunks + 1))]
        for r in (yield context.task_all(tasks)):
            for k in ("copied", "skipped", "failed", "bytes"):
                totals[k] += r[k]
            totals["errors"].extend(r["errors"][: max(0, 50 - len(totals["errors"]))])
    links = yield context.call_activity_with_retry("a_backup_links", RETRY, {"run_id": inp["run_id"], "chunks": chunks})
    totals["links"] = links["links"]
    return totals


@app.orchestration_trigger(context_name="context")
def preview_orchestrator(context: df.DurableOrchestrationContext):
    req = context.get_input()
    try:
        summary = yield context.call_activity("a_preview", {"job_id": context.instance_id, "request": req})
    except Exception as exc:
        yield context.call_activity("a_job_failed", {"job_id": context.instance_id, "sf_job_id": req.get("sfJobId"),
                                                    "error": str(exc)})
        return {"status": "Failed", "error": str(exc)}
    yield context.call_activity("a_preview_ready", {"job_id": context.instance_id, "sf_job_id": req.get("sfJobId"),
                                                   "summary": summary})
    return {"status": "Ready", "summary": summary}


@app.orchestration_trigger(context_name="context")
def restore_orchestrator(context: df.DurableOrchestrationContext):
    inp = context.get_input()
    job_id, sf_job_id = inp["job_id"], inp.get("sf_job_id")
    try:
        plan = yield context.call_activity("a_restore_begin", {"job_id": job_id, "sf_job_id": sf_job_id})
    except Exception as exc:
        yield context.call_activity("a_job_failed", {"job_id": job_id, "sf_job_id": sf_job_id,
                                                    "error": f"Restore could not start: {exc}"})
        return {"status": "Failed", "error": str(exc)}
    chunk = int(plan.get("chunk", 2000))
    total = sum(plan["counts"].values()) + plan["files"]
    totals = {k: 0 for k in ("processed", "inserted", "undeleted", "updated", "skipped", "failed",
                             "linked", "uploaded")}
    done = 0
    failed_reason = None
    cancel = context.wait_for_external_event("cancel")

    def add(stats):
        for k, v in stats.items():
            if k in totals and isinstance(v, int):
                totals[k] += v

    try:
        steps = [("object", obj, off) for obj in plan["order"] for off in range(0, plan["counts"][obj], chunk)]
        steps += [("files", None, off) for off in range(0, plan["files"], 200)]
        for kind, obj, off in steps:
            if cancel.is_completed:
                failed_reason = "cancelled by user"
                break
            if kind == "object":
                stats = yield context.call_activity_with_retry("a_restore_chunk", RETRY, {
                    "job_id": job_id, "object": obj, "offset": off, "limit": chunk})
            else:
                stats = yield context.call_activity_with_retry("a_restore_files", RETRY, {
                    "job_id": job_id, "offset": off, "limit": 200})
            add(stats)
            done += stats.get("processed", 0)
            context.set_custom_status({"phase": kind, "object": obj, "done": done, "total": total, **totals})
            yield context.call_activity("a_restore_progress", {"sf_job_id": sf_job_id, "done": done,
                                                               "total": total, "totals": totals})
    except Exception as exc:
        failed_reason = str(exc)[:2000]

    result = yield context.call_activity_with_retry("a_restore_end", RETRY, {
        "job_id": job_id, "sf_job_id": sf_job_id, "totals": totals, "failed_reason": failed_reason})
    return {**result, "totals": totals}


# ============================================================== activities
@app.activity_trigger(input_name="payload")
def a_plan_backup(payload) -> dict:
    p = _in(payload)
    return backup.plan_backup(get_services(), datetime.fromisoformat(p["now"]), p.get("request"))


@app.activity_trigger(input_name="payload")
def a_object_result(payload) -> dict:
    p = _in(payload)
    backup.record_object_result(get_services(), p["run_id"], p["result"])
    return {"ok": True}


@app.activity_trigger(input_name="payload")
def a_run_progress(payload) -> dict:
    p = _in(payload)
    svc = get_services()
    if p.get("count"):  # periodic tick: count finished objects from the live table
        done, failed = backup.count_finished(svc, p["run_id"])
        backup.report_progress(svc, p["run_id"], done, failed, f"Backed up {done} of {p['total']} objects")
        return {"done": done, "failed": failed}
    backup.report_progress(svc, p["run_id"], p["done"], p["failed"], p["phase"])
    return {"ok": True}


@app.activity_trigger(input_name="payload")
def a_flag_cancel(payload) -> dict:
    get_services().store.upsert("runs", "run", _in(payload)["run_id"], {"cancel_requested": True})
    return {"ok": True}


@app.activity_trigger(input_name="payload")
def a_is_cancelled(payload) -> dict:
    run = get_services().store.get("runs", "run", _in(payload)["run_id"]) or {}
    return {"cancelled": bool(run.get("cancel_requested"))}


@app.activity_trigger(input_name="payload")
def a_start_query(payload) -> dict:
    p = _in(payload)
    return backup.start_object_query(get_services(), p["run_id"], p["object"], p.get("since"), p["until"])


@app.activity_trigger(input_name="payload")
def a_check_query(payload) -> dict:
    p = _in(payload)
    return backup.check_query(get_services(), p["job_id"] if isinstance(p, dict) else p)


@app.activity_trigger(input_name="payload")
def a_copy_page(payload) -> dict:
    p = _in(payload)
    return backup.copy_query_page(get_services(), p["run_id"], p["object"], p["job_id"], p.get("locator"), p["part"])


@app.activity_trigger(input_name="payload")
def a_list_files(payload) -> dict:
    p = _in(payload)
    return backup.list_files(get_services(), p["run_id"], p.get("since"), p["until"])


@app.activity_trigger(input_name="payload")
def a_copy_files_chunk(payload) -> dict:
    p = _in(payload)
    return backup.copy_files_chunk(get_services(), p["run_id"], p["n"])


@app.activity_trigger(input_name="payload")
def a_backup_links(payload) -> dict:
    p = _in(payload)
    return backup.backup_links(get_services(), p["run_id"], p["chunks"])


@app.activity_trigger(input_name="payload")
def a_finalize_backup(payload) -> dict:
    p = _in(payload)
    return backup.finalize_backup(get_services(), p["plan"], p["results"], p.get("files"),
                                  datetime.fromisoformat(p["now"]))


@app.activity_trigger(input_name="payload")
def a_preview(payload) -> dict:
    p = _in(payload)
    svc = get_services()
    restore.update_sf_job(svc, p["request"].get("sfJobId"), {"Status__c": "Previewing"})
    return restore.preview(svc, p["job_id"], p["request"])


@app.activity_trigger(input_name="payload")
def a_preview_ready(payload) -> dict:
    p = _in(payload)
    summary = p["summary"]
    restore.update_sf_job(get_services(), p.get("sf_job_id"), {
        "Status__c": "Ready", "Records_Total__c": summary.get("records", 0),
        "Summary_JSON__c": json.dumps(summary)[:131000], "Preview_Instance_Id__c": p["job_id"]})
    return {"ok": True}


@app.activity_trigger(input_name="payload")
def a_job_failed(payload) -> dict:
    p = _in(payload)
    svc = get_services()
    svc.store.upsert("jobs", "job", p["job_id"], {"status": "Failed", "error": p["error"][:8000]})
    restore.update_sf_job(svc, p.get("sf_job_id"), {"Status__c": "Failed", "Message__c": p["error"][:32000]})
    return {"ok": True}


@app.activity_trigger(input_name="payload")
def a_restore_begin(payload) -> dict:
    p = _in(payload)
    svc = get_services()
    plan = restore.restore_begin(svc, p["job_id"], p.get("sf_job_id"))
    plan["chunk"] = svc.settings.restore_chunk_size
    return plan


@app.activity_trigger(input_name="payload")
def a_restore_chunk(payload) -> dict:
    p = _in(payload)
    return restore.restore_object_chunk(get_services(), p["job_id"], p["object"], p["offset"], p["limit"])


@app.activity_trigger(input_name="payload")
def a_restore_files(payload) -> dict:
    p = _in(payload)
    return restore.restore_files_chunk(get_services(), p["job_id"], p["offset"], p["limit"])


@app.activity_trigger(input_name="payload")
def a_restore_progress(payload) -> dict:
    p = _in(payload)
    restore.restore_progress(get_services(), p.get("sf_job_id"), p["done"], p["total"], p["totals"])
    return {"ok": True}


@app.activity_trigger(input_name="payload")
def a_restore_end(payload) -> dict:
    p = _in(payload)
    return restore.restore_end(get_services(), p["job_id"], p.get("sf_job_id"), p["totals"], p.get("failed_reason"))
