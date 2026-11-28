"""Turn Salesforce describe results into what the backup and restore engines need."""

from __future__ import annotations

from typing import Any

# Bulk API 2.0 can't return binary fields, and compound fields come back through their components.
UNSUPPORTED_BULK_TYPES = {"base64", "address", "location"}

# Set by the platform; never written back on restore.
SYSTEM_FIELDS = {
    "Id", "IsDeleted", "CreatedById", "CreatedDate", "LastModifiedById", "LastModifiedDate",
    "SystemModstamp", "LastActivityDate", "LastViewedDate", "LastReferencedDate", "MasterRecordId",
}


def object_schema(describe: dict) -> dict[str, Any]:
    """Reduce a describe result to the fields we back up and the facts restore needs about each."""
    fields = []
    for f in describe["fields"]:
        if f["type"] in UNSUPPORTED_BULK_TYPES:
            continue
        fields.append({
            "name": f["name"],
            "type": f["type"],
            "createable": f.get("createable", False),
            "updateable": f.get("updateable", False),
            "calculated": f.get("calculated", False),
            "nillable": f.get("nillable", True),
            "referenceTo": f.get("referenceTo") or [],
            "relationshipName": f.get("relationshipName"),
        })
    names = {f["name"] for f in fields}
    watermark = "SystemModstamp" if "SystemModstamp" in names else (
        "LastModifiedDate" if "LastModifiedDate" in names else None)
    name_field = next((f["name"] for f in describe["fields"] if f.get("nameField")), "Id")
    return {
        "name": describe["name"],
        "label": describe.get("label", describe["name"]),
        "fields": fields,
        "watermark": watermark,
        "has_is_deleted": "IsDeleted" in names,
        "name_field": name_field,
        "createable": describe.get("createable", False),
        "updateable": describe.get("updateable", False),
        "undeletable": describe.get("undeletable", False),
    }


# Objects Salesforce won't run an unfiltered Bulk query on ("Implementation restriction"): they always fail.
BULK_RESTRICTED = {"ActionableListMember", "IdeaComment", "Vote"}


def is_backup_candidate(global_entry: dict) -> bool:
    return bool(global_entry.get("queryable") and global_entry.get("retrieveable", True)
                and global_entry.get("replicateable") and not global_entry.get("deprecatedAndHidden")
                and global_entry.get("name") not in BULK_RESTRICTED)


def build_soql(schema: dict, since: str | None, until: str) -> str:
    fields = ", ".join(f["name"] for f in schema["fields"])
    wm = schema["watermark"]
    soql = f"SELECT {fields} FROM {schema['name']}"
    if wm:
        if since:
            soql += f" WHERE {wm} > {since} AND {wm} <= {until}"
        else:
            soql += f" WHERE {wm} <= {until}"
    return soql


# ------------------------------------------------------- value conversion
def to_api_value(value: str, ftype: str) -> Any:
    """Convert a CSV string from a backup into a JSON value for the REST API. Empty string means null."""
    if value is None or value == "":
        return None
    if ftype == "boolean":
        return value.lower() == "true"
    if ftype == "int":
        return int(float(value))
    if ftype in ("double", "currency", "percent"):
        return float(value)
    return value


def writable_fields(schema: dict, mode: str) -> list[dict]:
    """Fields we may send on insert ("create") or update ("update")."""
    key = "createable" if mode == "create" else "updateable"
    return [f for f in schema["fields"]
            if f.get(key) and not f.get("calculated") and f["name"] not in SYSTEM_FIELDS]
