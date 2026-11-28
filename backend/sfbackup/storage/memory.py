"""In-memory target, used by tests and local dry runs."""

from __future__ import annotations

from typing import Iterable, Iterator

from .base import BackupTarget


class MemoryTarget(BackupTarget):
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def put_bytes(self, path, data, content_type="application/octet-stream"):
        self.files[path] = bytes(data)

    def put_stream(self, path, chunks: Iterable[bytes], size=None, content_type="application/octet-stream"):
        data = b"".join(chunks)
        self.files[path] = data
        return len(data)

    def open_stream(self, path) -> Iterator[bytes]:
        if path not in self.files:
            raise FileNotFoundError(path)
        data = self.files[path]
        for i in range(0, len(data), 1024):
            yield data[i:i + 1024]
        if not data:
            yield b""

    def exists(self, path):
        return path in self.files

    def list(self, prefix):
        for p in sorted(self.files):
            if p.startswith(prefix):
                yield p

    def delete(self, path):
        self.files.pop(path, None)
