"""Storage target abstraction. The engine only talks to this interface, so Blob and SharePoint are swappable."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any, Iterable, Iterator


class BackupTarget(ABC):
    @abstractmethod
    def put_bytes(self, path: str, data: bytes, content_type: str = "application/octet-stream") -> None: ...

    @abstractmethod
    def put_stream(self, path: str, chunks: Iterable[bytes], size: int | None = None,
                   content_type: str = "application/octet-stream") -> int:
        """Write a stream without holding it in memory. Returns bytes written."""

    @abstractmethod
    def open_stream(self, path: str) -> Iterator[bytes]: ...

    @abstractmethod
    def exists(self, path: str) -> bool: ...

    @abstractmethod
    def list(self, prefix: str) -> Iterator[str]:
        """Yield file paths (not folders) under a prefix, recursively."""

    @abstractmethod
    def delete(self, path: str) -> None: ...

    # ------------------------------------------------------------- helpers
    def get_bytes(self, path: str) -> bytes:
        return b"".join(self.open_stream(path))

    def put_json(self, path: str, value: Any) -> None:
        self.put_bytes(path, json.dumps(value, indent=1, default=str).encode(), "application/json")

    def get_json(self, path: str) -> Any:
        return json.loads(self.get_bytes(path))

    def delete_prefix(self, prefix: str) -> int:
        paths = list(self.list(prefix))
        for p in paths:
            self.delete(p)
        return len(paths)

    def iter_lines(self, path: str) -> Iterator[str]:
        """Yield text lines from a stored file (UTF-8), streaming."""
        buffer = b""
        for chunk in self.open_stream(path):
            buffer += chunk
            *lines, buffer = buffer.split(b"\n")
            for line in lines:
                yield line.decode("utf-8")
        if buffer:
            yield buffer.decode("utf-8")
