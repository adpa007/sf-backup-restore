"""Azure Blob Storage target. Large files are uploaded as staged blocks, so memory stays bounded."""

from __future__ import annotations

import base64
import uuid
from typing import Iterable, Iterator

from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import BlobBlock, BlobServiceClient, ContentSettings

from .base import BackupTarget

BLOCK_SIZE = 8 * 1024 * 1024


class BlobTarget(BackupTarget):
    def __init__(self, container: str, account_url: str | None = None, connection_string: str | None = None,
                 credential=None):
        if connection_string:
            service = BlobServiceClient.from_connection_string(connection_string)
        elif account_url:
            if credential is None:
                from azure.identity import DefaultAzureCredential
                credential = DefaultAzureCredential()
            service = BlobServiceClient(account_url, credential=credential)
        else:
            raise ValueError("Set SFB_BLOB_ACCOUNT_URL or SFB_BLOB_CONNECTION_STRING")
        self.container = service.get_container_client(container)

    def put_bytes(self, path, data, content_type="application/octet-stream"):
        self.container.upload_blob(path, data, overwrite=True,
                                   content_settings=ContentSettings(content_type=content_type))

    def put_stream(self, path, chunks: Iterable[bytes], size=None, content_type="application/octet-stream"):
        blob = self.container.get_blob_client(path)
        block_ids: list[BlobBlock] = []
        buffer = bytearray()
        total = 0

        def flush(data: bytes) -> None:
            block_id = base64.b64encode(uuid.uuid4().hex.encode()).decode()
            blob.stage_block(block_id, data)
            block_ids.append(BlobBlock(block_id=block_id))

        for chunk in chunks:
            if not chunk:
                continue
            buffer.extend(chunk)
            total += len(chunk)
            while len(buffer) >= BLOCK_SIZE:
                flush(bytes(buffer[:BLOCK_SIZE]))
                del buffer[:BLOCK_SIZE]
        if buffer or not block_ids:
            flush(bytes(buffer))
        blob.commit_block_list(block_ids, content_settings=ContentSettings(content_type=content_type))
        return total

    def open_stream(self, path) -> Iterator[bytes]:
        try:
            downloader = self.container.download_blob(path)
        except ResourceNotFoundError as exc:
            raise FileNotFoundError(path) from exc
        yield from downloader.chunks()

    def exists(self, path):
        return self.container.get_blob_client(path).exists()

    def list(self, prefix):
        for item in self.container.list_blobs(name_starts_with=prefix):
            yield item.name

    def delete(self, path):
        try:
            self.container.delete_blob(path)
        except ResourceNotFoundError:
            pass
