"""SharePoint target through Microsoft Graph, app-only (client credentials) with the Sites.Selected permission.

Files over 4 MB go through an upload session in 10 MiB slices (a multiple of 320 KiB, as Graph requires).
Graph needs the total size up front, so streams of unknown length are spooled to a temp file first.
"""

from __future__ import annotations

import tempfile
import threading
import time
from typing import Iterable, Iterator
from urllib.parse import quote

from ..http import make_session
from .base import BackupTarget

GRAPH = "https://graph.microsoft.com/v1.0"
SIMPLE_UPLOAD_LIMIT = 4 * 1024 * 1024
SLICE = 32 * 320 * 1024  # 10 MiB


class SharePointTarget(BackupTarget):
    def __init__(self, tenant_id: str, client_id: str, client_secret: str, drive_id: str, root_folder: str):
        if not all([tenant_id, client_id, client_secret, drive_id]):
            raise ValueError("SharePoint target needs SP_TENANT_ID, SP_CLIENT_ID, SP_CLIENT_SECRET and SP_DRIVE_ID")
        self.tenant_id, self.client_id, self.client_secret = tenant_id, client_id, client_secret
        self.drive_id = drive_id
        self.root = root_folder.strip("/")
        self.session = make_session(retry_post=True)
        self._token: str | None = None
        self._expires = 0.0
        self._lock = threading.Lock()

    # ----------------------------------------------------------------- auth
    def _headers(self) -> dict:
        with self._lock:
            if not self._token or time.time() > self._expires - 120:
                resp = self.session.post(
                    f"https://login.microsoftonline.com/{self.tenant_id}/oauth2/v2.0/token",
                    data={"client_id": self.client_id, "client_secret": self.client_secret,
                          "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials"},
                    timeout=60)
                resp.raise_for_status()
                body = resp.json()
                self._token = body["access_token"]
                self._expires = time.time() + int(body.get("expires_in", 3600))
        return {"Authorization": f"Bearer {self._token}"}

    def _item(self, path: str) -> str:
        full = f"{self.root}/{path}".strip("/")
        return f"{GRAPH}/drives/{self.drive_id}/root:/{quote(full)}:"

    # ---------------------------------------------------------------- write
    def put_bytes(self, path, data, content_type="application/octet-stream"):
        if len(data) <= SIMPLE_UPLOAD_LIMIT:
            resp = self.session.put(self._item(path) + "/content", data=data,
                                    headers={**self._headers(), "Content-Type": content_type}, timeout=300)
            resp.raise_for_status()
        else:
            self._upload_session(path, iter([data]), len(data))

    def put_stream(self, path, chunks: Iterable[bytes], size=None, content_type="application/octet-stream"):
        if size is None:
            with tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024) as spool:
                for chunk in chunks:
                    spool.write(chunk)
                size = spool.tell()
                spool.seek(0)
                return self._put_known(path, iter(lambda: spool.read(SLICE), b""), size, content_type)
        return self._put_known(path, chunks, size, content_type)

    def _put_known(self, path, chunks, size, content_type):
        if size <= SIMPLE_UPLOAD_LIMIT:
            self.put_bytes(path, b"".join(chunks), content_type)
        else:
            self._upload_session(path, chunks, size)
        return size

    def _upload_session(self, path: str, chunks: Iterable[bytes], size: int) -> None:
        resp = self.session.post(self._item(path) + "/createUploadSession",
                                 json={"item": {"@microsoft.graph.conflictBehavior": "replace"}},
                                 headers=self._headers(), timeout=60)
        resp.raise_for_status()
        upload_url = resp.json()["uploadUrl"]
        offset = 0
        buffer = bytearray()

        def send(data: bytes) -> None:
            nonlocal offset
            end = offset + len(data) - 1
            r = self.session.put(upload_url, data=data, timeout=600,
                                 headers={"Content-Length": str(len(data)),
                                          "Content-Range": f"bytes {offset}-{end}/{size}"})
            r.raise_for_status()
            offset = end + 1

        for chunk in chunks:
            buffer.extend(chunk)
            while len(buffer) >= SLICE:
                send(bytes(buffer[:SLICE]))
                del buffer[:SLICE]
        if buffer:
            send(bytes(buffer))

    # ----------------------------------------------------------------- read
    def open_stream(self, path) -> Iterator[bytes]:
        resp = self.session.get(self._item(path) + "/content", headers=self._headers(), stream=True, timeout=900)
        if resp.status_code == 404:
            raise FileNotFoundError(path)
        resp.raise_for_status()
        yield from resp.iter_content(chunk_size=4 * 1024 * 1024)

    def exists(self, path):
        resp = self.session.get(self._item(path), headers=self._headers(), timeout=60)
        return resp.status_code == 200

    def list(self, prefix):
        prefix = prefix.lstrip("/")
        if prefix.endswith("/"):
            folder = prefix.rstrip("/")
        else:
            folder = prefix.rsplit("/", 1)[0] if "/" in prefix else ""
        for path in self._walk(folder):
            if path.startswith(prefix):
                yield path

    def _walk(self, folder: str) -> Iterator[str]:
        url = self._item(folder) + "/children"
        while url:
            resp = self.session.get(url, headers=self._headers(), timeout=120)
            if resp.status_code == 404:
                return
            resp.raise_for_status()
            body = resp.json()
            for item in body.get("value", []):
                child = f"{folder}/{item['name']}".strip("/")
                if "folder" in item:
                    yield from self._walk(child)
                else:
                    yield child
            url = body.get("@odata.nextLink")

    def delete(self, path):
        resp = self.session.delete(self._item(path), headers=self._headers(), timeout=60)
        if resp.status_code not in (204, 404):
            resp.raise_for_status()
