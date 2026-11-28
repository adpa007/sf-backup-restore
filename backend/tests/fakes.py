"""A small in-memory Salesforce org, enough to run backup -> preview -> restore end to end in tests."""

from __future__ import annotations

import csv
import io
import itertools
import re
from datetime import datetime, timezone

from sfbackup.salesforce.bulk import ResultPage

_counter = itertools.count(1)


def new_id(prefix: str) -> str:
    return f"{prefix}{next(_counter):012d}AAA"  # like real Ids: unique in the first 15, then a 3-char suffix


def ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


FIELD = lambda name, ftype="string", **kw: {  # noqa: E731
    "name": name, "type": ftype, "createable": kw.get("createable", True), "updateable": kw.get("updateable", True),
    "calculated": False, "nillable": True, "referenceTo": kw.get("ref", []), "relationshipName": None,
    "nameField": kw.get("nameField", False)}

SYS = [FIELD("Id", "id", createable=False, updateable=False),
       FIELD("IsDeleted", "boolean", createable=False, updateable=False),
       FIELD("SystemModstamp", "datetime", createable=False, updateable=False)]

DESCRIBES = {
    "Account": {"name": "Account", "label": "Account", "createable": True, "updateable": True, "undeletable": True,
                "fields": SYS + [FIELD("Name", nameField=True), FIELD("Industry", "picklist"),
                                 FIELD("AnnualRevenue", "currency"), FIELD("OwnerId", "reference", ref=["User"]),
                                 FIELD("BillingAddress", "address", createable=False, updateable=False)]},
    "Contact": {"name": "Contact", "label": "Contact", "createable": True, "updateable": True, "undeletable": True,
                "fields": SYS + [FIELD("LastName", nameField=True), FIELD("Email", "email"),
                                 FIELD("AccountId", "reference", ref=["Account"])]},
}


class FakeOrg:
    def __init__(self, now: datetime):
        self.now = now
        self.records: dict[str, dict[str, dict]] = {"Account": {}, "Contact": {}}
        self.files: dict[str, dict] = {}       # ContentVersion Id -> {doc, data, ...}
        self.links: list[dict] = []
        self.bypass_calls: list[bool] = []
        self.jobs: dict[str, dict] = {}
        self.runs: dict[str, dict] = {}       # Backup_Run__c by Run_Id__c
        self.run_failures: list[dict] = []    # Backup_Run_Object__c rows
        self.policy: dict | None = None       # Backup_Policy__c (None = not configured)
        self.policy_objects: list[dict] = []  # Backup_Object__c

    # ------------------------------------------------------------- data
    def add(self, obj: str, **fields) -> str:
        prefix = {"Account": "001", "Contact": "003"}[obj]
        rid = fields.pop("Id", None) or new_id(prefix)
        rec = {"Id": rid, "IsDeleted": False, "SystemModstamp": ts(self.now), **fields}
        self.records[obj][rid] = rec
        return rid

    def touch(self, obj: str, rid: str, **fields) -> None:
        self.records[obj][rid].update(fields, SystemModstamp=ts(self.now))

    def delete(self, obj: str, rid: str, purge: bool = False) -> None:
        if purge:
            del self.records[obj][rid]
        else:
            self.touch(obj, rid, IsDeleted=True)

    def add_file(self, entity: str, title: str, data: bytes) -> str:
        doc = new_id("069")
        cv = new_id("068")
        self.files[cv] = {"Id": cv, "ContentDocumentId": doc, "VersionNumber": "1", "Title": title,
                          "PathOnClient": f"{title}.txt", "FileExtension": "txt", "ContentSize": len(data),
                          "Checksum": "x", "CreatedDate": ts(self.now), "data": data, "deleted": False}
        self.links.append({"Id": new_id("06A"), "ContentDocumentId": doc, "LinkedEntityId": entity,
                           "ShareType": "V", "Visibility": "AllUsers"})
        return doc


class FakeResponse:
    def __init__(self, data: bytes):
        self.data = data

    def iter_content(self, chunk_size=1024):
        for i in range(0, len(self.data), chunk_size):
            yield self.data[i:i + chunk_size]


class FakeSalesforce:
    def __init__(self, org: FakeOrg):
        self.org = org

    # metadata
    def describe_global(self):
        return [{"name": n, "queryable": True, "replicateable": True, "retrieveable": True} for n in DESCRIBES]

    def describe(self, name):
        return DESCRIBES[name]

    # query
    def query(self, soql, include_deleted=False):
        soql = re.sub(r" ORDER BY .*$", "", soql)
        m = re.match(r"SELECT (.+?) FROM (\w+)(?: WHERE (.+))?$", soql)
        fields = [f.strip() for f in m.group(1).split(",")]
        obj, where = m.group(2), m.group(3) or ""
        if obj == "Backup_Policy__c":
            if self.org.policy is None:
                raise RuntimeError("sObject type 'Backup_Policy__c' is not supported")
            yield dict(self.org.policy)
            return
        if obj == "Backup_Object__c":
            yield from (dict(r) for r in self.org.policy_objects)
            return
        if obj == "ContentVersion":
            for cv in self.org.files.values():
                yield {f: cv.get(f) for f in fields}
            return
        if obj == "Attachment":
            return
        if obj == "ContentDocument":
            ids = re.findall(r"'(\w+)'", where)
            docs = {cv["ContentDocumentId"]: cv for cv in self.org.files.values()}
            for d in ids:
                if d in docs:
                    yield {"Id": d, "IsDeleted": docs[d]["deleted"]}
            return
        if obj == "ContentDocumentLink":
            ids = re.findall(r"'(\w+)'", where)
            for link in self.org.links:
                if link["ContentDocumentId"] in ids:
                    yield {f: link.get(f) for f in fields}
            return
        ids = re.findall(r"'(\w+)'", where)
        for rec in self.org.records[obj].values():
            if ids and rec["Id"] not in ids:
                continue
            if rec["IsDeleted"] and not include_deleted:
                continue
            yield {f: rec.get(f) for f in fields}

    def query_by_ids(self, sobject, fields, ids, include_deleted=False, batch=200, id_field="Id"):
        for i in range(0, len(ids), batch):
            in_list = ",".join(f"'{x}'" for x in ids[i:i + batch])
            yield from self.query(f"SELECT {', '.join(fields)} FROM {sobject} WHERE {id_field} IN ({in_list})",
                                  include_deleted)

    def request(self, method, path, json=None, **kwargs):
        if path.startswith("sobjects/Backup_Run__c/Run_Id__c/"):
            run_id = path.rsplit("/", 1)[1]
            self.org.runs.setdefault(run_id, {}).update(json or {})
            return None
        raise AssertionError(f"unexpected request {method} {path}")

    # writes
    def insert_collection(self, sobject, records):
        if sobject == "Backup_Run_Object__c":
            self.org.run_failures.extend(records)
            return [{"success": True, "id": new_id("a0R")} for _ in records]
        results = []
        for r in records:
            if sobject == "ContentDocumentLink":
                dup = any(link["ContentDocumentId"] == r["ContentDocumentId"]
                          and link["LinkedEntityId"] == r["LinkedEntityId"] for link in self.org.links)
                if dup:
                    results.append({"success": False, "errors": [{"statusCode": "DUPLICATE_VALUE", "message": "dup"}]})
                    continue
                self.org.links.append({"Id": new_id("06A"), **r})
                results.append({"success": True, "id": self.org.links[-1]["Id"]})
                continue
            if r.get("OwnerId") == "005INACTIVE":
                results.append({"success": False, "errors": [{"statusCode": "INACTIVE_OWNER_OR_USER",
                                                              "message": "inactive", "fields": ["OwnerId"]}]})
                continue
            if sobject == "Contact" and r.get("AccountId") and r["AccountId"] not in self.org.records["Account"]:
                results.append({"success": False, "errors": [{"statusCode": "INVALID_CROSS_REFERENCE_KEY",
                                                              "message": "bad", "fields": ["AccountId"]}]})
                continue
            rid = self.org.add(sobject, **r)
            results.append({"success": True, "id": rid})
        return results

    def update_collection(self, sobject, records):
        out = []
        for r in records:
            fields = {k: v for k, v in r.items() if k != "Id"}
            self.org.touch(sobject, r["Id"], **fields)
            out.append({"success": True, "id": r["Id"]})
        return out

    def update(self, sobject, record_id, fields):
        self.org.jobs.setdefault(record_id, {}).update(fields)

    def apex_rest(self, method, path, payload=None):
        if path.endswith("bypass"):
            self.org.bypass_calls.append(payload["enabled"])
            return {"enabled": payload["enabled"]}
        if path.endswith("undelete"):
            out = []
            for rid in payload["ids"]:
                for obj in self.org.records.values():
                    if rid in obj and obj[rid]["IsDeleted"]:
                        obj[rid]["IsDeleted"] = False
                        out.append({"id": rid, "success": True})
                        break
                else:
                    out.append({"id": rid, "success": False, "error": "not in recycle bin"})
            return out
        raise AssertionError(path)

    def stream_blob(self, sobject, record_id, field):
        return FakeResponse(self.org.files[record_id]["data"])

    def insert_with_blob(self, sobject, fields, blob_field, filename, content, content_type="application/octet-stream"):
        data = content.read()
        if sobject == "ContentVersion" and fields.get("FirstPublishLocationId", "").startswith("068"):
            raise AssertionError("bad parent")
        cv = new_id("068")
        doc = new_id("069")
        self.org.files[cv] = {"Id": cv, "ContentDocumentId": doc, "VersionNumber": "1", "Title": fields.get("Title"),
                              "PathOnClient": filename, "FileExtension": "txt", "ContentSize": len(data),
                              "Checksum": "x", "CreatedDate": ts(self.org.now), "data": data, "deleted": False}
        if fields.get("FirstPublishLocationId"):
            self.org.links.append({"Id": new_id("06A"), "ContentDocumentId": doc,
                                   "LinkedEntityId": fields["FirstPublishLocationId"],
                                   "ShareType": "V", "Visibility": "AllUsers"})
        return {"id": cv, "success": True}


class FakeBulk:
    """Runs the generated SOQL against the fake org and pages the CSV result."""

    def __init__(self, sf: FakeSalesforce):
        self.sf = sf
        self.jobs: dict[str, dict] = {}

    def create_query_job(self, soql, include_deleted=False):
        job_id = new_id("750")
        self.jobs[job_id] = {"soql": soql, "all": include_deleted}
        return job_id

    def get_query_job(self, job_id):
        return {"state": "JobComplete"}

    def query_results_page(self, job_id, locator, max_records):
        job = self.jobs[job_id]
        m = re.match(r"SELECT (.+?) FROM (\w+)(?: WHERE (.+))?$", job["soql"])
        fields = [f.strip() for f in m.group(1).split(",")]
        obj, where = m.group(2), m.group(3) or ""
        lower = re.search(r"> (\S+)", where)
        upper = re.search(r"<= (\S+)", where)
        rows = []
        for rec in self.sf.org.records[obj].values():
            if rec["IsDeleted"] and not job["all"]:
                continue
            stamp = rec["SystemModstamp"].replace(".000Z", "Z")
            if lower and not stamp > lower.group(1):
                continue
            if upper and not stamp <= upper.group(1):
                continue
            rows.append(rec)
        start = int(locator or 0)
        page = rows[start:start + max_records]
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(fields)
        for rec in page:
            writer.writerow(["true" if rec.get(f) is True else "false" if rec.get(f) is False else
                             ("" if rec.get(f) is None else rec.get(f)) for f in fields])
        nxt = str(start + max_records) if start + max_records < len(rows) else None
        return ResultPage(iter([out.getvalue().encode()]), nxt, len(page))
