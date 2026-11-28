"""Where things live in the backup target. One place, so the layout is easy to read and change.

data/<run_id>/manifest.json                     run summary
data/<run_id>/schema/<Object>.json              fields backed up for the object in this run
data/<run_id>/<Object>/part-00001.csv           Bulk API result pages
data/<run_id>/ContentDocumentLink/part-*.csv    file-to-record links captured in this run
files/<ContentDocumentId>/<ContentVersionId>    file versions (immutable; stored once)
attachments/<ParentId>/<AttachmentId>           legacy attachments
work/<run_id>/files-<n>.json                    file work lists for a run (deleted when the run ends)
restore/<job_id>/...                            preview sets, rows and errors of a restore job
"""


def run_prefix(run_id: str) -> str:
    return f"data/{run_id}/"


def manifest(run_id: str) -> str:
    return f"data/{run_id}/manifest.json"


def plan(run_id: str) -> str:
    return f"data/{run_id}/plan.json"


def schema(run_id: str, obj: str) -> str:
    return f"data/{run_id}/schema/{obj}.json"


def data_part(run_id: str, obj: str, part: int) -> str:
    return f"data/{run_id}/{obj}/part-{part:05d}.csv"


def data_prefix(run_id: str, obj: str) -> str:
    return f"data/{run_id}/{obj}/"


def file_version(doc_id: str, version_id: str) -> str:
    return f"files/{doc_id}/{version_id}"


def attachment(parent_id: str, attachment_id: str) -> str:
    return f"attachments/{parent_id}/{attachment_id}"


def file_worklist(run_id: str, n: int) -> str:
    return f"work/{run_id}/files-{n:05d}.json"


def work_prefix(run_id: str) -> str:
    return f"work/{run_id}/"


def restore_set(job_id: str, obj: str) -> str:
    return f"restore/{job_id}/set/{obj}.jsonl"


def restore_links(job_id: str) -> str:
    return f"restore/{job_id}/links.jsonl"


def restore_rows(job_id: str) -> str:
    return f"restore/{job_id}/preview-rows.jsonl"


def restore_errors(job_id: str, obj: str, offset: int) -> str:
    return f"restore/{job_id}/errors/{obj}-{offset:08d}.jsonl"


def restore_errors_prefix(job_id: str) -> str:
    return f"restore/{job_id}/errors/"
