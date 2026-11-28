from datetime import datetime, timezone

import function_app as fa
from sfbackup.config import Settings
from sfbackup.policy import apply_policy
from sfbackup.schedule import current_slot, is_due, next_slot

UTC = timezone.utc


# ------------------------------------------------------------------ schedule
def daily(hour=2, days=None, tz="Asia/Kolkata"):
    return {"Schedule_Type__c": "Daily", "Schedule_Hour__c": hour, "Schedule_Minute__c": 0,
            "Schedule_Days__c": days, "Time_Zone__c": tz}


def test_daily_slot_in_local_time():
    # 02:00 IST is 20:30 UTC the previous day
    now = datetime(2026, 11, 28, 21, 0, tzinfo=UTC)
    assert current_slot(daily(), now) == datetime(2026, 11, 28, 20, 30, tzinfo=UTC)
    assert is_due(daily(), now, last_started=None)
    assert not is_due(daily(), now, last_started=datetime(2026, 11, 28, 20, 31, tzinfo=UTC))
    assert next_slot(daily(), now) == datetime(2026, 11, 29, 20, 30, tzinfo=UTC)


def test_missed_slot_older_than_six_hours_is_skipped():
    now = datetime(2026, 11, 29, 6, 0, tzinfo=UTC)  # 11:30 IST, 9.5 hours after the slot
    assert not is_due(daily(), now, last_started=None)


def test_weekly_days_and_hourly_and_manual():
    sunday_only = daily(days="Sunday")
    monday = datetime(2026, 11, 30, 21, 0, tzinfo=UTC)  # Tuesday 02:30 IST
    assert current_slot(sunday_only, monday).astimezone(UTC).date().isoformat() == "2026-11-28"  # Sun 02:00 IST
    hourly = {"Schedule_Type__c": "Hourly", "Hourly_Interval__c": 4, "Time_Zone__c": "UTC"}
    assert current_slot(hourly, datetime(2026, 11, 28, 10, 15, tzinfo=UTC)) == datetime(2026, 11, 28, 8, 0, tzinfo=UTC)
    assert current_slot({"Schedule_Type__c": "Manual"}, monday) is None
    assert not is_due({**daily(), "Active__c": False}, datetime(2026, 11, 28, 21, 0, tzinfo=UTC), None)


# -------------------------------------------------------------------- policy
def test_policy_overrides_settings():
    s = apply_policy(Settings(), {"Retention_Days__c": 90, "Full_Backup_Day__c": "Saturday", "Backup_Files__c": False,
                                  "Object_Mode__c": "Selected", "objects_included": ["Account", "Contact"],
                                  "Parallelism__c": 50})
    assert (s.retention_days, s.full_backup_weekday, s.backup_files, s.parallel_objects) == (90, 5, False, 25)
    assert s.is_object_selected("Account") and not s.is_object_selected("Lead")
    s2 = apply_policy(Settings(), {"Object_Mode__c": "All", "objects_excluded": ["Lead"]})
    assert s2.is_object_selected("Account") and not s2.is_object_selected("Lead")
    assert apply_policy(Settings(), None) == Settings()


# ------------------------------------------------- sliding-window orchestrator
class Task:
    def __init__(self, name, payload):
        self.name, self.payload = name, payload
        self.is_completed = False
        self.result = None


class Ctx:
    def __init__(self, inp, objects, cancel_after=None):
        self._input = inp
        self.objects = objects
        self.instance_id = "inst"
        self.current_utc_datetime = datetime(2026, 11, 28, tzinfo=UTC)
        self.calls = []
        self.started = []
        self.max_parallel = 0
        self.cancel = Task("cancel", None)
        self.cancel_after = cancel_after

    def get_input(self):
        return self._input

    def set_custom_status(self, status):
        self.status = status

    def wait_for_external_event(self, name):
        return self.cancel

    def call_activity_with_retry(self, name, retry, payload):
        return ("activity", name, payload)

    def call_activity(self, name, payload):
        return ("activity", name, payload)

    def call_sub_orchestrator(self, name, payload, instance_id=None):
        t = Task(name, payload)
        self.started.append(t)
        return t

    def task_any(self, tasks):
        return ("any", tasks, None)

    def task_all(self, tasks):
        return AllTask(tasks)


class AllTask:
    def __init__(self, tasks):
        self.tasks = tasks
        self.is_completed = all(t.is_completed for t in tasks)


def drive(gen, ctx, plan):
    value = None
    finished = 0
    while True:
        try:
            step = gen.send(value)
        except StopIteration as stop:
            return stop.value
        if isinstance(step, AllTask):  # waiting for a wave after a cancel
            step = ("any", [step], None)
        kind, a, b = step
        if kind == "any":
            wave = next(t for t in a if isinstance(t, AllTask))
            running = [t for t in wave.tasks if not t.is_completed]
            ctx.max_parallel = max(ctx.max_parallel, len(running))
            for t in running:
                t.is_completed = True
                t.result = {"object": t.payload["object"], "status": "ok", "records": 1}
                finished += 1
            wave.is_completed = True
            if ctx.cancel_after and finished >= ctx.cancel_after:
                ctx.cancel.is_completed = True
            value = wave
        else:
            ctx.calls.append((a, b))
            if a == "a_plan_backup":
                value = plan
            elif a == "a_finalize_backup":
                value = {"status": "Cancelled" if b["plan"].get("cancelled") else "Completed",
                         "objects": len(b["results"])}
            else:
                value = {"ok": True}


def make_plan(n, par):
    return {"run_id": "R", "type": "FULL", "until": "U", "files": False, "files_since": None, "parallel": par,
            "objects": [{"name": f"O{i}", "since": None} for i in range(n)]}


def test_runner_runs_waves_of_parallel_and_reports_progress():
    ctx = Ctx({"type": "FULL"}, None)
    summary = drive(fa.backup_flow(ctx), ctx, make_plan(60, 5))
    assert summary == {"status": "Completed", "objects": 60}
    assert ctx.max_parallel == 5 and len(ctx.started) == 60
    plan_call = next(b for a, b in ctx.calls if a == "a_plan_backup")
    assert plan_call["request"]["instance_id"] == "inst"
    progress = [b["done"] for a, b in ctx.calls if a == "a_run_progress"]
    assert progress[-1] == 60 and len(progress) >= 2


def test_cancel_stops_starting_new_objects():
    ctx = Ctx({"type": "FULL"}, None, cancel_after=3)
    summary = drive(fa.backup_flow(ctx), ctx, make_plan(40, 2))
    assert summary["status"] == "Cancelled"
    assert len(ctx.started) < 10
