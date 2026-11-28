"""Job state in Azure Table Storage (or memory for tests).

Tables:
  runs         PK "run"            RK run_id           one row per backup run
  runobjects   PK run_id           RK object           per-object result of a run
  watermarks   PK "obj"            RK object           last successful backup point per object
  files        PK ContentDocumentId RK ContentVersionId backed-up file versions
  attachments  PK ParentId         RK AttachmentId     backed-up attachments
  idmap        PK job_id           RK old record Id    old -> new Id for records re-created by a restore
  jobs         PK "job"            RK job_id           preview / restore jobs
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any, Iterator

TABLES = ("runs", "runobjects", "watermarks", "files", "attachments", "idmap", "jobs")
_JSON_PREFIX = "json:"


def _encode(data: dict) -> dict:
    out = {}
    for k, v in data.items():
        if isinstance(v, (dict, list)):
            out[k] = _JSON_PREFIX + json.dumps(v, default=str)
        elif v is None:
            continue
        else:
            out[k] = v
    return out


def _decode(entity: dict) -> dict:
    out = {}
    for k, v in entity.items():
        if isinstance(v, str) and v.startswith(_JSON_PREFIX):
            out[k] = json.loads(v[len(_JSON_PREFIX):])
        else:
            out[k] = v
    return out


class StateStore(ABC):
    @abstractmethod
    def upsert(self, table: str, pk: str, rk: str, data: dict) -> None: ...

    @abstractmethod
    def get(self, table: str, pk: str, rk: str) -> dict | None: ...

    @abstractmethod
    def query(self, table: str, pk: str | None = None) -> Iterator[dict]: ...

    @abstractmethod
    def delete(self, table: str, pk: str, rk: str) -> None: ...

    def upsert_many(self, table: str, pk: str, rows: dict[str, dict]) -> None:
        for rk, data in rows.items():
            self.upsert(table, pk, rk, data)


MAX_PROPERTY_CHARS = 32_000  # Azure Table string properties hold up to 64 KiB (32K UTF-16 characters)


class MemoryStateStore(StateStore):
    def __init__(self) -> None:
        self.data: dict[str, dict[tuple[str, str], dict]] = {t: {} for t in TABLES}

    def upsert(self, table, pk, rk, data):
        encoded = _encode(data)
        for k, v in encoded.items():  # fail like Azure would, so tests catch oversized rows
            if isinstance(v, str) and len(v) > MAX_PROPERTY_CHARS:
                raise ValueError(f"{table}.{k} is {len(v)} characters; Azure Tables allow {MAX_PROPERTY_CHARS}")
        current = self.data[table].get((pk, rk), {"PartitionKey": pk, "RowKey": rk})
        current.update(encoded)
        self.data[table][(pk, rk)] = current

    def get(self, table, pk, rk):
        row = self.data[table].get((pk, rk))
        return _decode(dict(row)) if row else None

    def query(self, table, pk=None):
        for (p, _r), row in sorted(self.data[table].items()):
            if pk is None or p == pk:
                yield _decode(dict(row))

    def delete(self, table, pk, rk):
        self.data[table].pop((pk, rk), None)


class TableStateStore(StateStore):
    def __init__(self, prefix: str, account_url: str | None = None, connection_string: str | None = None,
                 credential=None):
        from azure.data.tables import TableServiceClient

        if connection_string:
            self.service = TableServiceClient.from_connection_string(connection_string)
        else:
            if credential is None:
                from azure.identity import DefaultAzureCredential
                credential = DefaultAzureCredential()
            self.service = TableServiceClient(endpoint=account_url, credential=credential)
        self.prefix = prefix
        self._clients: dict[str, Any] = {}

    def _client(self, table: str):
        if table not in self._clients:
            name = f"{self.prefix}{table}"
            self._clients[table] = self.service.create_table_if_not_exists(name)
        return self._clients[table]

    def upsert(self, table, pk, rk, data):
        from azure.data.tables import UpdateMode
        entity = {"PartitionKey": pk, "RowKey": rk, **_encode(data)}
        self._client(table).upsert_entity(entity, mode=UpdateMode.MERGE)

    def get(self, table, pk, rk):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            return _decode(dict(self._client(table).get_entity(pk, rk)))
        except ResourceNotFoundError:
            return None

    def query(self, table, pk=None):
        client = self._client(table)
        if pk is None:
            rows = client.list_entities()
        else:
            rows = client.query_entities("PartitionKey eq @pk", parameters={"pk": pk})
        for row in rows:
            yield _decode(dict(row))

    def delete(self, table, pk, rk):
        self._client(table).delete_entity(pk, rk)

    def upsert_many(self, table, pk, rows):
        from azure.data.tables import UpdateMode
        client = self._client(table)
        items = [("upsert", {"PartitionKey": pk, "RowKey": rk, **_encode(d)}, {"mode": UpdateMode.MERGE})
                 for rk, d in rows.items()]
        for i in range(0, len(items), 100):  # table transactions hold up to 100 operations
            client.submit_transaction(items[i:i + 100])


def make_store(settings) -> StateStore:
    if settings.target == "memory":
        return MemoryStateStore()
    account_url = settings.table_account_url
    if not account_url and settings.blob_account_url:
        account_url = settings.blob_account_url.replace(".blob.", ".table.")
    return TableStateStore(settings.table_prefix, account_url, settings.table_connection_string)
