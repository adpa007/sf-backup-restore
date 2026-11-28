"""Application settings, read from environment variables (Function App settings)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

# Objects that are never worth backing up, or cannot be queried through the Bulk API.
DEFAULT_EXCLUDED_OBJECTS = {
    "ApexLog",
    "AsyncApexJob",
    "AuthSession",
    "BackgroundOperation",
    "ContentDocumentLink",  # needs an Id filter; backed up by the file step instead
    "EventLogFile",
    "LoginHistory",
    "LoginGeo",
    "SetupAuditTrail",
    "FieldPermissions",
    "ObjectPermissions",
    "PermissionSetTabSetting",
    "SetupEntityAccess",
    "UserLogin",
}

# Name suffixes skipped unless an object is listed explicitly in SFB_OBJECTS_INCLUDE.
DEFAULT_EXCLUDED_SUFFIXES = ("Share", "History", "Feed", "ChangeEvent", "__mdt", "__e", "__b", "__x")


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _csv(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def _secret(value: str | None) -> str:
    """An unresolved Key Vault reference (secret not set) counts as empty."""
    return "" if not value or value.startswith("@Microsoft.KeyVault(") else value


def _int(name: str, default: int) -> int:
    return int(_env(name, str(default)))


@dataclass(frozen=True)
class Settings:
    # Salesforce (JWT bearer flow)
    sf_login_url: str = "https://login.salesforce.com"
    sf_client_id: str = ""
    sf_username: str = ""
    sf_private_key: str = ""
    sf_client_secret: str = ""  # set for the client credentials flow instead of a private key
    sf_api_version: str = "64.0"

    # Storage target: "blob" or "sharepoint"
    target: str = "blob"
    blob_account_url: str | None = None
    blob_connection_string: str | None = None
    blob_container: str = "backups"

    # State (Azure Table Storage); defaults to the same account as the blobs
    table_account_url: str | None = None
    table_connection_string: str | None = None
    table_prefix: str = "sfb"

    # SharePoint (Microsoft Graph, app-only with Sites.Selected)
    sp_tenant_id: str | None = None
    sp_client_id: str | None = None
    sp_client_secret: str | None = None
    sp_drive_id: str | None = None
    sp_root_folder: str = "SalesforceBackup"

    # Backup behaviour
    objects_include: list[str] = field(default_factory=list)
    objects_exclude: list[str] = field(default_factory=list)
    full_backup_weekday: int = 6  # 0 = Monday ... 6 = Sunday
    retention_days: int = 30
    backup_files: bool = True
    backup_attachments: bool = True
    parallel_objects: int = 4
    parallel_file_chunks: int = 4
    file_chunk_size: int = 50
    bulk_page_size: int = 50000
    restore_chunk_size: int = 2000

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            sf_login_url=_env("SF_LOGIN_URL", "https://login.salesforce.com").rstrip("/"),
            sf_client_id=_env("SF_CLIENT_ID", ""),
            sf_username=_env("SF_USERNAME", ""),
            sf_private_key=_secret(_env("SF_PRIVATE_KEY", "")).replace("\\n", "\n"),
            sf_client_secret=_secret(_env("SF_CLIENT_SECRET", "")),
            sf_api_version=_env("SF_API_VERSION", "64.0"),
            target=_env("SFB_TARGET", "blob").lower(),
            blob_account_url=_env("SFB_BLOB_ACCOUNT_URL"),
            blob_connection_string=_env("SFB_BLOB_CONNECTION_STRING"),
            blob_container=_env("SFB_BLOB_CONTAINER", "backups"),
            table_account_url=_env("SFB_TABLE_ACCOUNT_URL"),
            table_connection_string=_env("SFB_TABLE_CONNECTION_STRING", _env("SFB_BLOB_CONNECTION_STRING")),
            table_prefix=_env("SFB_TABLE_PREFIX", "sfb"),
            sp_tenant_id=_env("SP_TENANT_ID"),
            sp_client_id=_env("SP_CLIENT_ID"),
            sp_client_secret=_env("SP_CLIENT_SECRET"),
            sp_drive_id=_env("SP_DRIVE_ID"),
            sp_root_folder=_env("SP_ROOT_FOLDER", "SalesforceBackup"),
            objects_include=_csv(_env("SFB_OBJECTS_INCLUDE")),
            objects_exclude=_csv(_env("SFB_OBJECTS_EXCLUDE")),
            full_backup_weekday=_int("SFB_FULL_BACKUP_WEEKDAY", 6),
            retention_days=_int("SFB_RETENTION_DAYS", 30),
            backup_files=_env("SFB_BACKUP_FILES", "true").lower() == "true",
            backup_attachments=_env("SFB_BACKUP_ATTACHMENTS", "true").lower() == "true",
            parallel_objects=_int("SFB_PARALLEL_OBJECTS", 4),
            parallel_file_chunks=_int("SFB_PARALLEL_FILE_CHUNKS", 4),
            file_chunk_size=_int("SFB_FILE_CHUNK_SIZE", 50),
            bulk_page_size=_int("SFB_BULK_PAGE_SIZE", 50000),
            restore_chunk_size=_int("SFB_RESTORE_CHUNK_SIZE", 2000),
        )

    def is_object_selected(self, name: str) -> bool:
        if self.objects_include:
            return name in self.objects_include
        if name in DEFAULT_EXCLUDED_OBJECTS or name in self.objects_exclude:
            return False
        return not name.endswith(DEFAULT_EXCLUDED_SUFFIXES)
