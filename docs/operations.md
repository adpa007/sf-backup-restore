# Operations

## Settings (Function App configuration)

| Setting | Default | Meaning |
|---|---|---|
| `BACKUP_SCHEDULE` | `0 30 20 * * *` | NCRONTAB in UTC (20:30 UTC = 02:00 IST) |
| `SFB_FULL_BACKUP_WEEKDAY` | `6` | Weekly full backup day, 0 = Monday … 6 = Sunday |
| `SFB_RETENTION_DAYS` | `30` | Runs older than this are deleted, except the full backup the oldest kept run builds on |
| `SFB_OBJECTS_INCLUDE` | empty | Comma-separated: back up only these objects |
| `SFB_OBJECTS_EXCLUDE` | empty | Comma-separated: skip these objects as well as the defaults |
| `SFB_BACKUP_FILES` / `SFB_BACKUP_ATTACHMENTS` | `true` | Turn file copying off, for example on a first trial |
| `SFB_PARALLEL_OBJECTS` | `4` | Objects backed up at once (each uses a Bulk API query job) |
| `SFB_RESTORE_CHUNK_SIZE` | `2000` | Records per restore step |
| `SF_API_VERSION` | `64.0` | Salesforce API version |

## Monitoring

- **Backup Console → Backups** shows each run with its status (*Completed*, *Partial*, *Failed*), records and file counts.
- **`GET /api/snapshots/<run_id>`** returns the manifest, including each failed object and its error.
- **Application Insights → Failures** shows exceptions from any activity, with the stack trace.
- **Alerts:** a simple start is an Application Insights alert on `exceptions | where cloud_RoleName == "<functionAppName>"`, or on the `backup_orchestrator` failing.

## Cost

The main costs are storage and API calls. Compute is a few minutes a day.

| Item | Typical small org |
|---|---|
| Functions (Flex Consumption) | Within the monthly free grant |
| Blob Storage | About $0.02 per GB-month Hot. Runs older than 30 days move to Cool automatically. |
| Table Storage, Key Vault, App Insights | Cents |
| Salesforce API | Bulk queries use very few API calls. Each file copied uses one REST call. |

The Bicep template creates a monthly budget with email alerts at 80% (actual) and 100% (forecast).

## Limitations

| Area | Limitation | What to do |
|---|---|---|
| Objects | Objects the Bulk API can't query (some system and setup objects), big objects and external objects are skipped. | Listed under `skipped_objects` in the manifest. |
| Fields | Compound fields (address, geolocation) are captured through their component fields. Binary fields are captured only for files and attachments. | — |
| Purged records | If a record is created and purged between two runs, it was never backed up. | Shorten the schedule if that matters. |
| Re-created records | They get new Ids. Links from outside Salesforce (emails, other systems) still point at the old Id. CreatedDate and CreatedBy show the restore, not the original. | Prefer the recycle bin while it lasts (15 days). The old Id → new Id map is in the results file. |
| Not writable | Formula, roll-up, auto-number and system fields can't be restored. Auto-numbers are reissued. | — |
| File links | Links between existing files and records are captured with each new file version and on every full backup. A link added later to an old file is captured at the next full backup. | The weekly full backup covers this. |
| Ownership and sharing | Owner is restored if the user is still active; otherwise the record goes to the integration user, with a warning. Manual shares (`Share` objects) aren't backed up. | — |
| Managed packages | Package objects are backed up. Restoring them can hit the package's own validation. | Test in a sandbox first. |
| Metadata | Backed up to Git, not restored by the console. | Redeploy from the `metadata-backup` branch with `sf project deploy start`. |
| Retention | Backed-up files are never removed by run retention, because many runs share them. | Delete old `files/` blobs by hand if you need to. |
| Compliance | Deleting a person's data in Salesforce doesn't delete it from older backups. | Old runs age out with retention. For GDPR erasure requests, delete their rows from the backups too. |

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `Salesforce authentication failed: user hasn't approved this consumer` | The connected app policy isn't *Admin approved users are pre-authorized*, or the user's profile or permission set isn't added to the app. |
| `invalid_grant: audience is invalid` | `SF_LOGIN_URL` doesn't match the org: production uses `login`, sandboxes use `test`, or use your My Domain URL. |
| Fewer files backed up than expected | The integration user lacks **Query All Files**. |
| Console: `Backup service returned 401` | The function key in the external credential is wrong, or the named credential URL is wrong. |
| Restore stuck in *Queued* | Check Application Insights for `restore_orchestrator`. The integration user may lack access to `SFBackupRestResource`. |
| Bypass still on after a failed restore | Setup → Custom Settings → SF Backup Settings → Manage → clear it for the integration user. |
