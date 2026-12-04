"""Read scheduled GitHub Actions runs from JSON or authenticated ``gh api``."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any


class SourceError(ValueError):
    """The requested run history could not be read without ambiguity."""


_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})"
)
_UTC = timezone.utc


def parse_timestamp(value: str) -> datetime:
    """Parse an RFC 3339 timestamp with an explicit zone, returning UTC."""
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise SourceError("Expected an RFC 3339 timestamp with an explicit UTC offset.")
    # datetime accepts offsets such as +01:60 by normalizing them; RFC 3339 does not.
    if value[-1:] not in ("Z", "z"):
        if int(value[-5:-3]) > 23 or int(value[-2:]) > 59:
            raise SourceError("Invalid RFC 3339 UTC offset.")
    normalized = value[:-1] + "+00:00" if value[-1:] in ("Z", "z") else value
    try:
        return datetime.fromisoformat(normalized).astimezone(_UTC)
    except (ValueError, OverflowError) as exc:
        raise SourceError("Invalid RFC 3339 timestamp.") from exc


@dataclass(frozen=True)
class Run:
    id: int
    created_at: datetime
    started_at: datetime | None
    attempts: int
    url: str | None


def _field(record: dict[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in record:
            return record[name]
    return default


def _positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SourceError(f"Run history contains an invalid {label}.")
    return value


def _decode(text: str) -> Any:
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise SourceError("Run history is not valid JSON.") from exc


def _merge(runs: list[Run]) -> list[Run]:
    by_id: dict[int, Run] = {}
    for run in runs:
        previous = by_id.get(run.id)
        if previous is None:
            by_id[run.id] = run
            continue
        if previous.created_at != run.created_at:
            raise SourceError("Duplicate run IDs have conflicting creation timestamps.")
        if (previous.started_at is not None and run.started_at is not None
                and previous.started_at != run.started_at):
            raise SourceError("Duplicate run IDs have conflicting first-attempt start timestamps.")
        by_id[run.id] = Run(
            run.id, run.created_at, previous.started_at or run.started_at,
            max(previous.attempts, run.attempts), previous.url or run.url,
        )
    return sorted(by_id.values(), key=lambda run: (run.created_at, run.id))


def _parse_records(records: Any) -> list[Run]:
    if not isinstance(records, list):
        raise SourceError("Run history must contain a JSON array of runs.")
    runs: list[Run] = []
    workflow_ids: set[int] = set()
    for record in records:
        if not isinstance(record, dict):
            raise SourceError("Run history contains a non-object run.")
        event = record.get("event")
        if not isinstance(event, str):
            raise SourceError("Every run must include its event type.")
        if event != "schedule":
            continue
        workflow_id = _field(record, "workflow_id", "workflowDatabaseId", "workflowId")
        if workflow_id is not None:
            workflow_ids.add(_positive_int(workflow_id, "workflow ID"))
            if len(workflow_ids) > 1:
                raise SourceError("Run history contains multiple workflows; select one workflow.")
        run_id = _positive_int(_field(record, "id", "databaseId", "database_id"), "run ID")
        created_at = parse_timestamp(_field(record, "created_at", "createdAt"))
        attempts = _positive_int(
            _field(record, "run_attempt", "runAttempt", "attempt", "attempts", default=1),
            "attempt count",
        )
        start = _field(record, "run_started_at", "runStartedAt", "started_at", "startedAt")
        started_at = parse_timestamp(start) if start not in (None, "") else None
        # Latest reruns and pre-run placeholder timestamps cannot establish the
        # original dispatch delay. Equal timestamps remain valid for completed runs.
        status = record.get("status")
        if attempts > 1 or status in ("queued", "pending", "waiting", "requested"):
            started_at = None
        url = _field(record, "html_url", "htmlUrl", "url")
        if url is not None and not isinstance(url, str):
            raise SourceError("Run history contains an invalid run URL.")
        runs.append(Run(run_id, created_at, started_at, attempts, url))
    return _merge(runs)


def read_history(path: str) -> list[Run]:
    """Read ``gh run list --json`` or a REST ``workflow_runs`` JSON document."""
    try:
        contents = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError, ValueError) as exc:
        raise SourceError("Could not read the UTF-8 run history file.") from exc
    data = _decode(contents)
    if isinstance(data, dict):
        if "workflow_runs" not in data:
            raise SourceError("REST run history must contain workflow_runs.")
        data = data["workflow_runs"]
    return _parse_records(data)


def _endpoint(repo: str, workflow: str) -> str:
    if not isinstance(repo, str) or not re.fullmatch(
        r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?/[A-Za-z0-9_.-]+", repo
    ) or repo.split("/")[-1] in (".", ".."):
        raise SourceError("Repository must be a github.com OWNER/REPO name.")
    if not isinstance(workflow, str):
        raise SourceError("Workflow must be a YAML basename or a positive numeric ID.")
    if re.fullmatch(r"[0-9]+", workflow):
        try:
            workflow = str(int(workflow))
        except ValueError as exc:
            raise SourceError("Invalid numeric workflow ID.") from exc
        if workflow == "0":
            raise SourceError("Workflow ID must be positive.")
    elif not re.fullmatch(r"[A-Za-z0-9_.-]+\.ya?ml", workflow):
        raise SourceError("Workflow must be a .yml/.yaml basename or a positive numeric ID.")
    return f"repos/{repo}/actions/workflows/{workflow}/runs"


def _utc_bound(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise SourceError("History bounds must be timezone-aware datetimes.")
    try:
        return value.astimezone(_UTC)
    except (ValueError, OverflowError) as exc:
        raise SourceError("Invalid history time bound.") from exc


def _pages(endpoint: str, lower: datetime, upper: datetime) -> tuple[list[Any], int]:
    # GitHub search timestamps have second precision and inclusive endpoints.
    # Query the containing seconds, then enforce the exact half-open bounds locally.
    start = lower.replace(microsecond=0)
    end = upper.replace(microsecond=0)
    if not upper.microsecond:
        end -= timedelta(seconds=1)
    interval = f"{start.isoformat(timespec='seconds').replace('+00:00', 'Z')}..{end.isoformat(timespec='seconds').replace('+00:00', 'Z')}"
    command = [
        "gh", "api", "--hostname", "github.com", "--method", "GET", endpoint,
        "--paginate", "--slurp", "-f", "per_page=100", "-f", "event=schedule",
        "-f", f"created={interval}",
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=120)
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise SourceError("Could not run gh api; check gh installation and authentication.") from exc
    if result.returncode:
        # Never echo stdout/stderr: authentication helpers may expose sensitive text.
        raise SourceError("GitHub history request failed; check gh authentication, repository and workflow access.")
    pages = _decode(result.stdout)
    if not isinstance(pages, list) or not pages:
        raise SourceError("gh api returned an invalid paginated response.")
    records: list[Any] = []
    total = 0
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("workflow_runs"), list):
            raise SourceError("GitHub response is missing workflow_runs.")
        count = page.get("total_count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise SourceError("GitHub response is missing a valid total_count.")
        total = max(total, count)
        records.extend(page["workflow_runs"])
    if total < 1000 and len(records) < total:
        raise SourceError("GitHub returned incomplete run history; retry the request.")
    return records, total


def fetch_history(repo: str, workflow: str, lower: datetime, upper: datetime) -> list[Run]:
    """Read authenticated public/private GitHub history in ``[lower, upper)``.

    Three-day chunks bound requests. Dense chunks are bisected because GitHub's
    filtered workflow-runs API exposes at most 1,000 runs, even with pagination.
    """
    endpoint = _endpoint(repo, workflow)
    lower, upper = _utc_bound(lower), _utc_bound(upper)
    if upper <= lower:
        raise SourceError("History upper bound must be later than its lower bound.")
    records: list[Any] = []

    def collect(start: datetime, end: datetime) -> None:
        chunk, total = _pages(endpoint, start, end)
        if total >= 1000:
            middle = (start + (end - start) / 2).replace(microsecond=0)
            if not start < middle < end:
                raise SourceError(
                    "GitHub's 1,000-run filtered-result cap was reached within one second; "
                    "complete history cannot be retrieved for this window."
                )
            collect(start, middle)
            collect(middle, end)
        else:
            records.extend(chunk)

    cursor = lower
    while cursor < upper:
        end = cursor + min(timedelta(days=3), upper - cursor)
        collect(cursor, end)
        cursor = end
    return [run for run in _parse_records(records) if lower <= run.created_at < upper]
