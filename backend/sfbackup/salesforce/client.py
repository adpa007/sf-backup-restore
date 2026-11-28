"""Salesforce REST client using the OAuth 2.0 JWT bearer flow."""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Iterable, Iterator
from urllib.parse import quote

import jwt
import requests
from requests_toolbelt.multipart.encoder import MultipartEncoder

from ..config import Settings
from ..http import make_session


class SalesforceError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, body: Any = None):
        super().__init__(message)
        self.status = status
        self.body = body


class SalesforceClient:
    """Thin REST wrapper. Authenticates lazily and re-authenticates once on 401."""

    def __init__(self, settings: Settings, session: requests.Session | None = None):
        self.settings = settings
        self.session = session or make_session()
        self._token: str | None = None
        self._instance_url: str | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ auth
    def _authenticate(self) -> None:
        s = self.settings
        if s.sf_client_secret:
            # Client credentials flow: the External Client App runs as its configured integration user.
            # Salesforce requires the org's My Domain URL here, not login/test.salesforce.com.
            if not s.sf_client_id:
                raise SalesforceError("SF_CLIENT_ID is required with SF_CLIENT_SECRET")
            data = {"grant_type": "client_credentials", "client_id": s.sf_client_id,
                    "client_secret": s.sf_client_secret}
        else:
            if not (s.sf_client_id and s.sf_username and s.sf_private_key):
                raise SalesforceError("Set SF_CLIENT_ID with SF_CLIENT_SECRET (client credentials), "
                                      "or SF_CLIENT_ID, SF_USERNAME and SF_PRIVATE_KEY (JWT bearer)")
            claims = {"iss": s.sf_client_id, "sub": s.sf_username, "aud": s.sf_login_url,
                      "exp": int(time.time()) + 180}
            data = {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": jwt.encode(claims, s.sf_private_key, algorithm="RS256")}
        resp = self.session.post(f"{s.sf_login_url}/services/oauth2/token", data=data, timeout=60)
        if resp.status_code != 200:
            raise SalesforceError(f"Salesforce authentication failed: {resp.text}", resp.status_code, resp.text)
        body = resp.json()
        self._token = body["access_token"]
        self._instance_url = body["instance_url"].rstrip("/")

    def _ensure_auth(self) -> None:
        with self._lock:
            if not self._token:
                self._authenticate()

    @property
    def instance_url(self) -> str:
        self._ensure_auth()
        return self._instance_url  # type: ignore[return-value]

    @property
    def base(self) -> str:
        return f"/services/data/v{self.settings.sf_api_version}"

    # --------------------------------------------------------------- request
    def request(self, method: str, path: str, *, stream: bool = False, raw: bool = False,
                expected: Iterable[int] = (200, 201, 204), **kwargs: Any) -> Any:
        """Call Salesforce. `path` may be absolute (starting with /services) or relative to the API base."""
        self._ensure_auth()
        url_path = path if path.startswith("/services") else f"{self.base}/{path.lstrip('/')}"
        headers = kwargs.pop("headers", {})
        timeout = kwargs.pop("timeout", 300)
        for attempt in (1, 2):
            headers["Authorization"] = f"Bearer {self._token}"
            resp = self.session.request(method, self._instance_url + url_path, headers=headers,
                                        stream=stream, timeout=timeout, **kwargs)
            if resp.status_code == 401 and attempt == 1:
                with self._lock:
                    self._authenticate()
                continue
            break
        if resp.status_code not in expected:
            try:
                body = resp.json()
            except ValueError:
                body = resp.text
            raise SalesforceError(f"{method} {url_path} failed ({resp.status_code}): {body}", resp.status_code, body)
        if raw or stream:
            return resp
        if resp.status_code == 204 or not resp.content:
            return None
        return resp.json()

    # ------------------------------------------------------------- metadata
    def describe_global(self) -> list[dict]:
        return self.request("GET", "sobjects")["sobjects"]

    def describe(self, sobject: str) -> dict:
        return self.request("GET", f"sobjects/{sobject}/describe")

    # ---------------------------------------------------------------- query
    def query(self, soql: str, include_deleted: bool = False) -> Iterator[dict]:
        endpoint = "queryAll" if include_deleted else "query"
        result = self.request("GET", f"{endpoint}?q={quote(soql)}")
        while True:
            for rec in result.get("records", []):
                rec.pop("attributes", None)
                yield rec
            next_url = result.get("nextRecordsUrl")
            if not next_url:
                return
            result = self.request("GET", next_url)

    def query_by_ids(self, sobject: str, fields: list[str], ids: list[str], include_deleted: bool = False,
                     batch: int = 200, id_field: str = "Id") -> Iterator[dict]:
        """Query records in batches of Ids (keeps the SOQL URL well below its length limit)."""
        field_list = ", ".join(dict.fromkeys(fields))
        for i in range(0, len(ids), batch):
            chunk = ids[i:i + batch]
            in_list = ",".join(f"'{x}'" for x in chunk)
            yield from self.query(f"SELECT {field_list} FROM {sobject} WHERE {id_field} IN ({in_list})",
                                  include_deleted=include_deleted)

    # ---------------------------------------------------------------- write
    def insert_collection(self, sobject: str, records: list[dict]) -> list[dict]:
        """Insert up to 200 records; results come back in the same order as the input."""
        payload = {"allOrNone": False,
                   "records": [{"attributes": {"type": sobject}, **r} for r in records]}
        return self.request("POST", "composite/sobjects", json=payload)

    def update_collection(self, sobject: str, records: list[dict]) -> list[dict]:
        payload = {"allOrNone": False,
                   "records": [{"attributes": {"type": sobject}, **r} for r in records]}
        return self.request("PATCH", "composite/sobjects", json=payload)

    def update(self, sobject: str, record_id: str, fields: dict) -> None:
        self.request("PATCH", f"sobjects/{sobject}/{record_id}", json=fields)

    def apex_rest(self, method: str, path: str, payload: Any = None) -> Any:
        return self.request(method, f"/services/apexrest/{path.lstrip('/')}", json=payload)

    # ---------------------------------------------------------------- blobs
    def stream_blob(self, sobject: str, record_id: str, field: str) -> requests.Response:
        """Stream a binary field such as ContentVersion.VersionData or Attachment.Body."""
        return self.request("GET", f"sobjects/{sobject}/{record_id}/{field}", stream=True, timeout=900)

    def insert_with_blob(self, sobject: str, fields: dict, blob_field: str, filename: str,
                         content: Any, content_type: str = "application/octet-stream") -> dict:
        """Insert ContentVersion / Attachment with a binary body using a streamed multipart request."""
        part_name = "entity_content" if sobject == "ContentVersion" else "entity_" + sobject.lower()
        encoder = MultipartEncoder(fields={
            part_name: (None, json.dumps(fields), "application/json"),
            blob_field: (filename, content, content_type),
        })
        return self.request("POST", f"sobjects/{sobject}", data=encoder,
                            headers={"Content-Type": encoder.content_type}, timeout=1800)
