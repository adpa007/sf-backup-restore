"""Shared HTTP session with retries for throttling and transient errors."""

from __future__ import annotations

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

RETRY_STATUSES = (429, 500, 502, 503, 504)


def make_session(total_retries: int = 5, retry_post: bool = False) -> requests.Session:
    """POST is only retried when asked: retrying a record insert could create duplicates."""
    methods = {"GET", "PUT", "PATCH", "DELETE", "HEAD"}
    if retry_post:
        methods.add("POST")
    retry = Retry(
        total=total_retries,
        backoff_factor=2,
        status_forcelist=RETRY_STATUSES,
        allowed_methods=frozenset(methods),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    session = requests.Session()
    adapter = HTTPAdapter(max_retries=retry, pool_connections=16, pool_maxsize=32)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session
