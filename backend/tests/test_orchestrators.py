"""Drive the orchestrator generators by hand, the way the Durable runtime does, to test their wiring."""

from datetime import datetime, timezone

import function_app as fa


class FakeContext:
    def __init__(self, inp, responses):
        self._input = inp
        self.responses = responses  # activity name -> callable(payload) -> result (or raises)
        self.calls = []
        self.current_utc_datetime = datetime(2026, 11, 28, tzinfo=timezone.utc)
        self.instance_id = "test"

    def get_input(self):
        return self._input

    def call_activity_with_retry(self, name, retry, payload):
        return ("activity", name, payload)

    def call_activity(self, name, payload):
        return ("activity", name, payload)

    def create_timer(self, fire_at):
        return ("timer", None, None)


def run(orchestrator, ctx):
    """Send each yielded activity's result back in; exceptions from a fake activity are thrown in."""
    gen = orchestrator(ctx)
    value = None
    error = None
    while True:
        try:
            step = gen.throw(error) if error else gen.send(value)
        except StopIteration as stop:
            return stop.value
        error = None
        kind, name, payload = step
        if kind == "timer":
            value = None
            continue
        ctx.calls.append((name, payload))
        try:
            value = ctx.responses[name](payload)
        except Exception as exc:  # noqa: BLE001
            error = exc


def obj_input():
    return {"run_id": "R1", "object": "Account", "since": None, "until": "2026-11-28T00:00:00Z"}


def test_object_backup_pages_until_done_and_passes_dicts_to_activities():
    pages = iter([{"next": "L2", "records": 2}, {"next": None, "records": 1}])
    states = iter([{"state": "InProgress"}, {"state": "JobComplete"}])
    ctx = FakeContext(obj_input(), {
        "a_start_query": lambda p: {"job_id": "750X"},
        "a_check_query": lambda p: next(states),
        "a_copy_page": lambda p: next(pages),
    })
    result = run(fa.backup_object_orchestrator, ctx)
    assert result == {"object": "Account", "status": "ok", "records": 3, "parts": 2}
    check_payloads = [p for n, p in ctx.calls if n == "a_check_query"]
    assert all(p == {"job_id": "750X"} for p in check_payloads)
    copy_payloads = [p for n, p in ctx.calls if n == "a_copy_page"]
    assert [p["locator"] for p in copy_payloads] == [None, "L2"]


def test_object_failure_is_reported_not_raised():
    def boom(_):
        raise RuntimeError("Bulk API unavailable")

    ctx = FakeContext(obj_input(), {"a_start_query": lambda p: {"job_id": "750X"}, "a_check_query": boom})
    result = run(fa.backup_object_orchestrator, ctx)
    assert result["status"] == "failed" and "Bulk API unavailable" in result["error"]


def test_activity_input_helper_accepts_plain_strings():
    assert fa._in("750X") == "750X"
    assert fa._in('{"a": 1}') == {"a": 1}
    assert fa._in({"a": 1}) == {"a": 1}
