# Salesforce Backup and Restore on Azure

Automatic daily backups of a Salesforce org (records, files, attachments and metadata) to your own Azure storage, with a restore console inside Salesforce.

- **Backups run off-platform** on Azure Functions, so Apex limits don't apply. Data comes out through the Bulk API 2.0, and files are streamed straight to storage at any size.
- **There's a full backup weekly and incrementals daily.** Each version of a file is stored once and never copied again.
- **Restore from inside Salesforce.** Pick a backup and the records, preview what will change, then restore. Records in the recycle bin are undeleted with their original Id. Purged records are re-created, and their related records and files are re-linked to the new Ids. Revert mode writes old field values back.
- **Metadata goes to Git every night**, through a GitHub Action, so every configuration change is in the commit history.
- **It's cheap.** For a small org it costs a few dollars a month on Azure: pay-per-use Functions, Blob Storage and Table Storage.

```
 Salesforce org                                   Your Azure subscription
┌───────────────────────────┐   API call       ┌──────────────────────────────────────┐
│ Backup Console (LWC)      │ ───────────────▶ │ Function App (Python, Durable)       │
│ Restore_Job__c status     │ ◀─────────────── │  • nightly backup orchestration       │
│ Apex REST: undelete,      │   REST/Bulk API  │  • preview + restore orchestration    │
│ automation bypass         │ ◀──────────────▶ │  • HTTP API for the console           │
└───────────────────────────┘                  │ Blob: backups   Table: job state      │
                                               │ Key Vault, App Insights, budget       │
 GitHub: nightly metadata → metadata-backup    └──────────────────────────────────────┘
```

## Repository layout

| Path | What it is |
|---|---|
| `backend/` | Azure Functions app (Python 3.11): backup engine, restore engine, HTTP API, tests |
| `infra/` | Bicep template for every Azure resource |
| `salesforce/` | SFDX project: Backup Console LWC, Apex, `Restore_Job__c`, permission sets, named credential |
| `.github/workflows/` | CI, Azure deploy, Salesforce deploy, nightly metadata backup |
| `docs/` | [Setup](docs/setup.md), [architecture](docs/architecture.md), [operations and limits](docs/operations.md) |

## Getting started

Follow **[docs/setup.md](docs/setup.md)**. It takes about an hour the first time, end to end. In short:

1. Create a certificate and a connected app (JWT bearer flow) for an integration user.
2. `az deployment group create -g rg-sfbackup -f infra/main.bicep -p infra/main.bicepparam`
3. Put the private key in Key Vault, then publish `backend/` to the Function App.
4. `sf project deploy start -d force-app` in `salesforce/`. Set the named credential URL and function key.
5. Open **Backup Console** and run the first full backup.

## Running the tests

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
```

The end-to-end tests run backup → preview → restore against an in-memory fake org. They cover the paging, incrementals, recycle-bin undelete, re-creating purged parents and children, re-linking files, reverting changed values, inactive owners, point-in-time chains and retention.
