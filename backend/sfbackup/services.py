"""Builds the shared clients once per worker process."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from .config import Settings
from .salesforce import BulkClient, SalesforceClient
from .state import StateStore, make_store
from .storage import BackupTarget, make_target


@dataclass
class Services:
    settings: Settings
    sf: SalesforceClient
    bulk: BulkClient
    target: BackupTarget
    store: StateStore


def build_services(settings: Settings, target: BackupTarget | None = None, store: StateStore | None = None,
                   sf: SalesforceClient | None = None) -> Services:
    sf = sf or SalesforceClient(settings)
    return Services(settings=settings, sf=sf, bulk=BulkClient(sf),
                    target=target or make_target(settings), store=store or make_store(settings))


@lru_cache(maxsize=1)
def get_services() -> Services:
    return build_services(Settings.from_env())
