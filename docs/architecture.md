# Architecture

## Components

| Component | Runs on | Role |
|---|---|---|
| Backup orchestrator | Azure Durable Functions | Nightly timer (02:00 IST by default) → plan → one sub-orchestration per object (4 in parallel) → files → finalize |
| Restore orchestrator | Azure Durable Functions | Runs a prepared preview object by object, in chunks, then files; reports progress to Salesforce |
| HTTP API | Azure Functions (function key) | Used by the Salesforce console through a named credential |
| Backup storage | Blob Storage (or SharePoint) | CSV pages, file versions, manifests |
| Job state | Table Storage | Runs, per-object results, watermarks, file index, Id maps, jobs |
| Backup Console | Salesforce LWC + Apex | Browse backups, preview, restore, history |
| Apex REST | Salesforce | `undelete` (recycle bin) and `bypass` (automation off for the integration user) |
| Metadata backup | GitHub Actions | `sf project retrieve` nightly, committed to the `metadata-backup` branch |

Every step that does I/O is a short activity function that's retried automatically. A long backup is a chain of small steps, so no single function call runs near the timeout. A restart resumes where it stopped.

## Backup

1. **Plan.** Discover the objects (queryable, replicateable, minus `Share`, `History`, `Feed` and logs; configurable). Describe each one and store its schema with the run. A run is FULL when there's no full backup yet, when one is requested, or on the weekly full-backup day. Otherwise it's INCREMENTAL.
2. **Data, per object.** A Bulk API 2.0 query job selects all fields except binary and compound ones. Incrementals use `queryAll` with `SystemModstamp > last run AND <= this run`, so deleted records come through with `IsDeleted = true`. Result pages (50,000 rows) are streamed into `data/<run>/<Object>/part-NNNNN.csv`.
3. **Files.** List the new `ContentVersion` rows (created since the last run) and changed `Attachment` rows. Copy them in chunks of 50, streaming from the REST API into block blobs. A version is skipped if the file index already has it. Then the `ContentDocumentLink` rows for those documents are stored, so restores know which records each file belongs to.
4. **Finalize.** Write `manifest.json`, store per-object results, move each successful object's watermark forward, and apply retention.

An object that fails doesn't stop the run. The run is marked *Partial*, and that object's watermark stays where it was, so the next run picks up its changes. If an object fails in a full run, it gets a fresh full copy in the next run, so its restore chain never depends on a run that retention has removed.

### Storage layout

```
data/<run_id>/manifest.json
data/<run_id>/schema/<Object>.json
data/<run_id>/<Object>/part-00001.csv
data/<run_id>/ContentDocumentLink/part-00001.csv
files/<ContentDocumentId>/<ContentVersionId>
attachments/<ParentId>/<AttachmentId>
restore/<preview_id>/...                 preview set, rows, errors
```

Run ids are the backup's point in time in UTC, for example `20261128T202800Z`.

## Point-in-time reconstruction

To see an object as it was at backup *S*, the engine takes the most recent run at or before *S* where that object had a full copy, then replays every successful incremental after it up to *S*. For each record the latest version wins, and records flagged `IsDeleted` drop out. Filters are applied during the replay, so only matching records are held in memory.

## Restore

**Preview** (asynchronous):
1. Rebuild the root object at the snapshot and apply the filter (Ids and/or field conditions).
2. For each related object chosen, rebuild it and keep the rows whose lookup points at a selected parent. Chains work too: Account → Contact → Case.
3. Compare each record with the org: *gone*, *in recycle bin*, *changed* (with the changed fields) or *unchanged*.
4. Collect the file links and attachments of the selected records.

**Restore** (parents first, in chunks of 2,000):
- *In recycle bin*: undeleted through Apex REST. The original Id is kept, so nothing needs re-linking.
- *Gone*: re-created with the sObject Collections API, which keeps the order, so each new Id maps back to its old Id. Lookups in later records are re-pointed through that map. If an insert fails because a lookup or owner is no longer valid (an inactive user, a deleted parent outside the selection), the record is inserted again without that field and a warning is recorded.
- *Changed* (revert mode): only the fields that differ are written back.
- **Files:** if the document still exists, the link is recreated. If it's in the recycle bin, it's undeleted. If it's gone, the latest backed-up version is uploaded again with `FirstPublishLocationId` set to the restored record. Attachments are re-inserted against the new parent Id.
- Automation bypass is on while the restore runs and is switched off at the end, even after a failure.
- At the end, a results CSV listing every error and warning is attached to the `Restore_Job__c` record.

## Security

- No passwords or keys in code or settings. The Salesforce private key and the SharePoint secret live in Key Vault. The Function App reads them, and everything in Storage, through its managed identity. Shared-key access to the storage account is off.
- The HTTP API needs a function key. In Salesforce it sits in an external credential that only the SF Backup Admin permission set can use.
- The undelete and bypass endpoints are open only to the integration user (SF Backup Integration permission set). The bypass is per user, so other users' automation keeps running during a restore.
