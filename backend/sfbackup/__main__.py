"""Command line for running the engine from your machine, without Azure Functions.

    python -m sfbackup backup [--full]          run a backup now
    python -m sfbackup snapshots                list backups
    python -m sfbackup preview request.json     build a restore preview; prints its id and summary
    python -m sfbackup restore <preview-id>     run the restore for a preview

Settings come from environment variables (see local.settings.sample.json).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from . import backup, local
from .services import get_services


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sfbackup", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup", help="run a backup now")
    b.add_argument("--full", action="store_true", help="force a full backup")
    b.add_argument("--objects", help="comma-separated objects to back up (default: all)")
    sub.add_parser("snapshots", help="list backups")
    p = sub.add_parser("preview", help="build a restore preview from a JSON request file")
    p.add_argument("request_file")
    r = sub.add_parser("restore", help="run the restore for a preview")
    r.add_argument("preview_id")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    svc = get_services()

    if args.command == "backup":
        request = {"type": "FULL" if args.full else "AUTO"}
        if args.objects:
            request["objects"] = [o.strip() for o in args.objects.split(",") if o.strip()]
        result = local.run_backup(svc, request)
    elif args.command == "snapshots":
        result = [{"id": r["RowKey"], "type": r.get("type"), "status": r.get("status"), "records": r.get("records")}
                  for r in backup.list_runs(svc, statuses=None)]
    elif args.command == "preview":
        with open(args.request_file, encoding="utf-8") as fh:
            job_id, summary = local.run_preview(svc, json.load(fh))
        result = {"previewId": job_id, "summary": summary}
    else:
        result = local.run_restore(svc, args.preview_id)

    json.dump(result, sys.stdout, indent=2, default=str)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
