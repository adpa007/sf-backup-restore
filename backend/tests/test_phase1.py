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
    """Minimal stand-in for DurableOrchestrationContext: sub-orchestrations finish when awaited."""

    def __init__(self, inp, cancel_at_tick=None):
        self._input = inp
        self.instance_id = "inst"
        self.current_utc_datetime = datetime(2026, 11, 28, tzinfo=UTC)
        self.calls = []
        self.lanes = []
        self.cancel = Task("cancel", None)
        self.cancel_at_tick = cancel_at_tick
        self.ticks = 0
        self.cancelled_flag = False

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
        if name == "backup_lane_orchestrator":
            self.lanes.append(t)
        return t

    def create_timer(self, when):
        return Timer()

    def task_any(self, tasks):
        return ("any", tasks, None)

    def task_all(self, tasks):
        return AllTask(tasks)


class Timer:
    def __init__(self):
        self.is_completed = False
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class AllTask:
    def __init__(self, tasks):
        self.tasks = tasks
        self.is_completed = False
        self.result = None


def drive(gen, ctx, plan, ticks_before_done=2):
    """Lanes finish after `ticks_before_done` progress ticks; a lane run after a cancel backs up nothing."""
    value = None
    while True:
        try:
            step = gen.send(value)
        except StopIteration as stop:
            return stop.value
        kind, a, b = step
        if kind == "any":
            whole = next(t for t in a if isinstance(t, AllTask))
            timer = next(t for t in a if isinstance(t, Timer))
            ctx.ticks += 1
            if ctx.cancel_at_tick and ctx.ticks >= ctx.cancel_at_tick and not ctx.cancel.is_completed:
                ctx.cancel.is_completed = True
            elif ctx.ticks > ticks_before_done or ctx.cancelled_flag:
                whole.is_completed = True
                whole.result = [[{"object": o["name"], "status": "ok", "records": 1}
                                 for o in lane.payload["objects"][: 1 if ctx.cancelled_flag else None]]
                                for lane in whole.tasks]
            else:
                timer.is_completed = True
            value = None
        else:
            ctx.calls.append((a, b))
            if a == "a_plan_backup":
                value = plan
            elif a == "a_flag_cancel":
                ctx.cancelled_flag = True
                value = {"ok": True}
            elif a == "a_run_progress" and b.get("count"):
                value = {"done": 3, "failed": 0}
            elif a == "a_finalize_backup":
                value = {"status": "Cancelled" if b["plan"].get("cancelled") else "Completed",
                         "objects": len(b["results"])}
            else:
                value = {"ok": True}


def make_plan(n, par):
    return {"run_id": "R", "type": "FULL", "until": "U", "files": False, "files_since": None, "parallel": par,
            "objects": [{"name": f"O{i}", "since": None} for i in range(n)]}


def test_runner_splits_objects_into_lanes_and_reports_progress():
    ctx = Ctx({"type": "FULL"})
    summary = drive(fa.backup_flow(ctx), ctx, make_plan(60, 5))
    assert summary == {"status": "Completed", "objects": 60}
    assert len(ctx.lanes) == 5 and sorted(len(t.payload["objects"]) for t in ctx.lanes) == [12] * 5
    plan_call = next(b for a, b in ctx.calls if a == "a_plan_backup")
    assert plan_call["request"]["instance_id"] == "inst"
    ticks = [b for a, b in ctx.calls if a == "a_run_progress" and b.get("count")]
    final = [b for a, b in ctx.calls if a == "a_run_progress" and not b.get("count")]
    assert len(ticks) == 2 and final[-1]["done"] == 60


def test_cancel_sets_flag_and_marks_run_cancelled():
    ctx = Ctx({"type": "FULL"}, cancel_at_tick=1)
    summary = drive(fa.backup_flow(ctx), ctx, make_plan(40, 4))
    assert summary["status"] == "Cancelled"
    assert any(a == "a_flag_cancel" for a, _ in ctx.calls)


def test_lane_stops_when_cancel_flag_is_set():
    class LaneCtx:
        instance_id = "lane"
        def __init__(self):
            self.started = []
        def get_input(self):
            return {"run_id": "R", "until": "U", "objects": [{"name": f"O{i}", "since": None} for i in range(5)]}
        def call_activity(self, name, payload):
            return ("flag",)
        def call_sub_orchestrator(self, name, payload, instance_id=None):
            self.started.append(payload["object"])
            return ("sub", payload)
    ctx = LaneCtx()
    gen = fa.backup_lane_flow(ctx)
    step, value, checks = gen.send(None), None, 0
    try:
        while True:
            if step[0] == "flag":
                checks += 1
                value = {"cancelled": checks > 2}
            else:
                value = {"object": step[1]["object"], "status": "ok"}
            step = gen.send(value)
    except StopIteration as stop:
        assert [r["object"] for r in stop.value] == ["O0", "O1"]
    assert ctx.started == ["O0", "O1"]
