from .base import BackupTarget
from .memory import MemoryTarget

__all__ = ["BackupTarget", "MemoryTarget", "make_target"]


def make_target(settings) -> BackupTarget:
    if settings.target == "sharepoint":
        from .sharepoint import SharePointTarget
        return SharePointTarget(settings.sp_tenant_id, settings.sp_client_id, settings.sp_client_secret,
                                settings.sp_drive_id, settings.sp_root_folder)
    if settings.target == "memory":
        return MemoryTarget()
    from .blob import BlobTarget
    return BlobTarget(settings.blob_container, settings.blob_account_url, settings.blob_connection_string)
