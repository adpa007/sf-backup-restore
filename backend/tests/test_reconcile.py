import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import function_app as fa
from sfbackup import backup
from sfbackup.config import Settings
from sfbackup.services import Services
from sfbackup.state import MemoryStateStore
from sfbackup.storage import MemoryTarget

from .fakes import FakeBulk, FakeOrg, FakeSalesforce

NOW = datetime(2026, 11, 28, 15, 0, tzinfo=timezone.utc)


def make_svc():
    org = FakeOrg(NOW)
    sf = FakeSalesforce(org)
    svc = Services(settings=Settings(target="memory"), sf=sf, bulk=FakeBulk(sf), target=MemoryTarget(),
                   store=MemoryStateStore())
    return org, svc


class FakeClient:
    def __init__(self, statuses):
        self.statuses = statuses

    async def get_status(self, iid):
        name = self.statuses.get(iid)
        return SimpleNamespace(runtime_status=SimpleNamespace(name=name) if name else None)


def test_reconcile_closes_dead_and_superseded_runs():
    org, svc = make_svc()
    svc.store.upsert("runs", "run", "20261128T100000Z", {"status": "Running"})                       # no instance, superseded
    svc.store.upsert("runs", "run", "20261128T110000Z", {"status": "Running", "instance_id": "dead"})  # job failed
    svc.store.upsert("runs", "run", "20261128T120000Z", {"status": "Running", "instance_id": "live"})  # still going
    runs = backup.list_runs(svc, statuses=None)
    asyncio.run(fa._reconcile_runs(svc, FakeClient({"dead": "Failed", "live": "Running"}), runs))
    status = {r["RowKey"]: r["status"] for r in backup.list_runs(svc, statuses=None)}
    assert status == {"20261128T100000Z": "Failed", "20261128T110000Z": "Failed", "20261128T120000Z": "Running"}
    assert org.runs["20261128T110000Z"]["Status__c"] == "Failed"


def test_sync_copies_history_to_salesforce():
    org, svc = make_svc()
    svc.store.upsert("runs", "run", "20261128T114724Z", {
        "status": "Partial", "type": "FULL", "records": 328546, "objects_ok": 1201, "objects_failed": 3,
        "object_count": 1204, "started": "2026-11-28T11:47:24Z", "finished": "2026-11-28T12:23:57Z"})
    assert backup.sync_runs_to_salesforce(svc) == 1
    row = org.runs["20261128T114724Z"]
    assert row["Type__c"] == "Full" and row["Records__c"] == 328546 and row["Objects_Done__c"] == 1204
