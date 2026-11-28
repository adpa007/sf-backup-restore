from datetime import datetime, timedelta, timezone

import pytest

from sfbackup import backup, local, paths
from sfbackup.config import Settings
from sfbackup.services import Services
from sfbackup.state import MemoryStateStore
from sfbackup.storage import MemoryTarget

from .fakes import FakeBulk, FakeOrg, FakeSalesforce

T0 = datetime(2026, 11, 22, 20, 30, tzinfo=timezone.utc)  # a Sunday


@pytest.fixture
def env():
    org = FakeOrg(T0 - timedelta(days=1))
    sf = FakeSalesforce(org)
    settings = Settings(target="memory", retention_days=30, bulk_page_size=2, file_chunk_size=2,
                        restore_chunk_size=3)
    svc = Services(settings=settings, sf=sf, bulk=FakeBulk(sf), target=MemoryTarget(), store=MemoryStateStore())
    return org, svc


def seed(org):
    acme = org.add("Account", Name="Acme", Industry="Rail", AnnualRevenue="1000.5", OwnerId="005ACTIVE")
    globex = org.add("Account", Name="Globex", Industry="Energy", AnnualRevenue="", OwnerId="005INACTIVE")
    c1 = org.add("Contact", LastName="Rao", Email="rao@acme.test", AccountId=acme)
    c2 = org.add("Contact", LastName="Shah", Email="shah@acme.test", AccountId=acme)
    c3 = org.add("Contact", LastName="Ng", Email="ng@globex.test", AccountId=globex)
    doc = org.add_file(acme, "contract", b"signed contract")
    return acme, globex, c1, c2, c3, doc


def test_full_then_incremental_backup(env):
    org, svc = env
    acme, *_ = seed(org)

    first = local.run_backup(svc, now=T0)
    assert first["status"] == "Completed"
    runs = backup.list_runs(svc)
    assert runs[0]["type"] == "FULL"
    run1 = runs[0]["RowKey"]
    # bulk_page_size=2 forces paging: 2 accounts -> 1 page, 3 contacts -> 2 pages
    assert len(list(svc.target.list(paths.data_prefix(run1, "Contact")))) == 2
    assert svc.target.exists(paths.manifest(run1))
    files = list(svc.store.query("files"))
    assert len(files) == 1 and svc.target.get_bytes(files[0]["path"]) == b"signed contract"

    # next day: one change, one delete -> incremental captures exactly those
    org.now = T0 + timedelta(hours=12)
    org.touch("Account", acme, Industry="Transport")
    second = local.run_backup(svc, now=T0 + timedelta(days=1))
    assert second["status"] == "Completed"
    run2 = backup.list_runs(svc)[-1]
    assert run2["type"] == "INCREMENTAL"
    rows = svc.store.get("runobjects", run2["RowKey"], "Account")
    assert rows["records"] == 1 and rows["full"] is False
    # files are not copied twice
    assert len(list(svc.store.query("files"))) == 1


def test_restore_deleted_account_with_contacts_and_file(env):
    org, svc = env
    acme, globex, c1, c2, c3, doc = seed(org)
    local.run_backup(svc, now=T0)
    snapshot = backup.list_runs(svc)[-1]["RowKey"]

    # Disaster: Acme is deleted and purged with its contacts and its file
    org.delete("Account", acme, purge=True)
    org.delete("Contact", c1, purge=True)
    org.delete("Contact", c2, purge=True)
    for cv in org.files.values():
        cv["deleted"] = True
    org.files = {}
    org.links = []

    job_id, summary = local.run_preview(svc, {
        "snapshot": snapshot, "object": "Account", "mode": "restore_deleted", "include_files": True,
        "filter": {"conditions": [{"field": "Name", "op": "eq", "value": "Acme"}]},
        "children": [{"object": "Contact", "field": "AccountId", "parent": "Account"}],
    })
    assert summary["order"] == ["Account", "Contact"]
    acc = next(o for o in summary["objects"] if o["name"] == "Account")
    con = next(o for o in summary["objects"] if o["name"] == "Contact")
    assert (acc["total"], acc["missing"]) == (1, 1)
    assert (con["total"], con["missing"]) == (2, 2)
    assert summary["files"]["links"] == 1

    result = local.run_restore(svc, job_id, sf_job_id="a0XJOB")
    assert result["status"] == "Completed", result
    assert result["totals"]["inserted"] == 3
    assert result["totals"]["uploaded"] == 1

    new_acme = next(r for r in org.records["Account"].values() if r["Name"] == "Acme")
    assert new_acme["Id"] != acme
    assert new_acme["AnnualRevenue"] == 1000.5  # converted to a number for the API
    contacts = [r for r in org.records["Contact"].values() if r.get("AccountId") == new_acme["Id"]]
    assert sorted(c["LastName"] for c in contacts) == ["Rao", "Shah"]  # lookups re-pointed to the new Id
    restored_file = next(f for f in org.files.values() if f["Title"] == "contract")
    assert restored_file["data"] == b"signed contract"
    assert any(link["LinkedEntityId"] == new_acme["Id"] for link in org.links)

    assert org.bypass_calls == [True, False]  # automation bypass switched on, then off
    assert org.jobs["a0XJOB"]["Status__c"] == "Completed"


def test_recycle_bin_records_are_undeleted_not_recreated(env):
    org, svc = env
    acme, *_ = seed(org)
    local.run_backup(svc, now=T0)
    snapshot = backup.list_runs(svc)[-1]["RowKey"]
    org.delete("Account", acme)  # soft delete: still in the recycle bin

    job_id, summary = local.run_preview(svc, {"snapshot": snapshot, "object": "Account", "mode": "restore_deleted",
                                              "filter": {"ids": [acme]}})
    assert summary["objects"][0]["deleted"] == 1
    result = local.run_restore(svc, job_id)
    assert result["totals"]["undeleted"] == 1
    assert result["totals"]["inserted"] == 0
    assert org.records["Account"][acme]["IsDeleted"] is False  # same Id kept


def test_revert_changed_values(env):
    org, svc = env
    acme, *_ = seed(org)
    local.run_backup(svc, now=T0)
    snapshot = backup.list_runs(svc)[-1]["RowKey"]
    org.touch("Account", acme, Industry="Wrong", Name="Acme Ltd")

    job_id, summary = local.run_preview(svc, {"snapshot": snapshot, "object": "Account", "mode": "revert",
                                              "filter": {"ids": [acme]}})
    assert summary["objects"][0]["changed"] == 1
    page = local.restore.preview_page(svc, job_id)
    assert sorted(page["rows"][0]["changed"]) == ["Industry", "Name"]

    result = local.run_restore(svc, job_id)
    assert result["totals"]["updated"] == 1
    assert org.records["Account"][acme]["Industry"] == "Rail"
    assert org.records["Account"][acme]["Name"] == "Acme"


def test_inactive_owner_is_dropped_with_a_warning(env):
    org, svc = env
    acme, globex, *_ = seed(org)
    local.run_backup(svc, now=T0)
    snapshot = backup.list_runs(svc)[-1]["RowKey"]
    org.delete("Account", globex, purge=True)

    job_id, _ = local.run_preview(svc, {"snapshot": snapshot, "object": "Account", "mode": "restore_deleted",
                                        "filter": {"ids": [globex]}})
    result = local.run_restore(svc, job_id, sf_job_id="a0XJOB2")
    assert result["totals"]["inserted"] == 1
    assert result["status"] == "Completed"  # warnings don't count as failures
    assert "OwnerId" not in next(r for r in org.records["Account"].values() if r["Name"] == "Globex")


def test_point_in_time_uses_full_plus_incrementals(env):
    org, svc = env
    acme, *_ = seed(org)
    local.run_backup(svc, now=T0)
    org.now = T0 + timedelta(hours=6)
    org.touch("Account", acme, Industry="Transport")
    local.run_backup(svc, now=T0 + timedelta(days=1))
    org.now = T0 + timedelta(days=1, hours=6)
    org.touch("Account", acme, Industry="Aviation")
    local.run_backup(svc, now=T0 + timedelta(days=2))
    runs = [r["RowKey"] for r in backup.list_runs(svc)]

    from sfbackup.snapshot import build_predicate, object_chain, object_schema_at, scan_state
    chain = object_chain(svc, "Account", runs[1])
    assert chain == runs[:2]
    sch = object_schema_at(svc, "Account", chain)
    state = scan_state(svc, chain, "Account", build_predicate({"ids": [acme]}, sch))
    assert state[acme]["Industry"] == "Transport"


def test_retention_keeps_the_full_backup_that_kept_runs_depend_on(env):
    org, svc = env
    seed(org)
    svc.settings = Settings(target="memory", retention_days=3, bulk_page_size=50, full_backup_weekday=6)
    day = T0
    for _ in range(10):  # Sunday full, then incrementals; next Sunday full again
        org.now = day - timedelta(hours=1)
        local.run_backup(svc, now=day)
        day += timedelta(days=1)
    runs = backup.list_runs(svc)
    types = [r["type"] for r in runs]
    assert types[0] == "FULL"  # the oldest kept run is a full one
    assert len(runs) <= 5


def test_large_id_lists_stay_out_of_table_rows(env):
    org, svc = env
    acme, *_ = seed(org)
    local.run_backup(svc, now=T0)
    snapshot = backup.list_runs(svc)[-1]["RowKey"]
    ids = [acme] + [f"001ZZ{n:010d}AAA" for n in range(5000)]  # ~100 KB of Ids
    job_id, summary = local.run_preview(svc, {"snapshot": snapshot, "object": "Account", "mode": "revert",
                                              "filter": {"ids": ids}})
    assert summary["objects"][0]["total"] == 1
    assert svc.target.get_json(f"restore/{job_id}/request.json")["filter"]["ids"][0] == acme


def test_runs_are_reported_to_salesforce_and_policy_selects_objects(env):
    org, svc = env
    seed(org)
    org.policy = {"Id": "a0P1", "Object_Mode__c": "Selected", "Retention_Days__c": 10, "Backup_Files__c": False}
    org.policy_objects = [{"Object_Name__c": "Account", "Include__c": True}]
    result = local.run_backup(svc, now=T0)
    assert result["objects_ok"] == 1  # only Account, as the policy says
    run_id = backup.list_runs(svc)[-1]["RowKey"]
    reported = org.runs[run_id]
    assert reported["Status__c"] == "Completed" and reported["Objects_Total__c"] == 1
    assert reported["Records__c"] == 2 and reported["Files_Copied__c"] == 0  # files off in the policy
    live = backup.run_objects(svc, run_id)
    assert [o["object"] for o in live["objects"]] == ["Account"]
