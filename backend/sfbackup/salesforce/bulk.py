"""Bulk API 2.0: query jobs (for backup) and ingest jobs (for large restores)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator

from .client import SalesforceClient

TERMINAL_STATES = {"JobComplete", "Failed", "Aborted"}


@dataclass
class ResultPage:
    chunks: Iterator[bytes]
    next_locator: str | None
    records: int


class BulkClient:
    def __init__(self, sf: SalesforceClient):
        self.sf = sf

    # ---------------------------------------------------------------- query
    def create_query_job(self, soql: str, include_deleted: bool = False) -> str:
        body = {
            "operation": "queryAll" if include_deleted else "query",
            "query": soql,
            "contentType": "CSV",
            "columnDelimiter": "COMMA",
            "lineEnding": "LF",
        }
        return self.sf.request("POST", "jobs/query", json=body)["id"]

    def get_query_job(self, job_id: str) -> dict:
        return self.sf.request("GET", f"jobs/query/{job_id}")

    def abort_query_job(self, job_id: str) -> None:
        self.sf.request("PATCH", f"jobs/query/{job_id}", json={"state": "Aborted"})

    def query_results_page(self, job_id: str, locator: str | None, max_records: int) -> ResultPage:
        params = {"maxRecords": max_records}
        if locator:
            params["locator"] = locator
        resp = self.sf.request("GET", f"jobs/query/{job_id}/results", params=params, stream=True,
                               headers={"Accept": "text/csv"}, timeout=900)
        next_locator = resp.headers.get("Sforce-Locator")
        if next_locator in (None, "", "null"):
            next_locator = None
        records = int(resp.headers.get("Sforce-NumberOfRecords", "0"))
        return ResultPage(resp.iter_content(chunk_size=4 * 1024 * 1024), next_locator, records)

    # --------------------------------------------------------------- ingest
    def create_ingest_job(self, sobject: str, operation: str, external_id_field: str | None = None) -> str:
        body = {"object": sobject, "operation": operation, "contentType": "CSV", "lineEnding": "LF"}
        if external_id_field:
            body["externalIdFieldName"] = external_id_field
        return self.sf.request("POST", "jobs/ingest", json=body)["id"]

    def upload_ingest_data(self, job_id: str, csv_bytes: bytes) -> None:
        self.sf.request("PUT", f"jobs/ingest/{job_id}/batches", data=csv_bytes,
                        headers={"Content-Type": "text/csv"}, expected=(201,))

    def close_ingest_job(self, job_id: str) -> None:
        self.sf.request("PATCH", f"jobs/ingest/{job_id}", json={"state": "UploadComplete"})

    def get_ingest_job(self, job_id: str) -> dict:
        return self.sf.request("GET", f"jobs/ingest/{job_id}")

    def ingest_results(self, job_id: str, kind: str) -> str:
        """kind: successfulResults | failedResults | unprocessedrecords"""
        resp = self.sf.request("GET", f"jobs/ingest/{job_id}/{kind}", raw=True, headers={"Accept": "text/csv"})
        return resp.text
