import argparse
import json
import sys
from bisect import bisect_right
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from . import __version__
from .cron import CronSchedule
from .sources import Run, fetch_history, parse_timestamp, read_history


def timestamp(value: datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value is not None else None


def audit_slots(
    expected: list[datetime],
    nearby: list[datetime],
    runs: list[Run],
    observed_until: datetime,
    grace: timedelta,
    match: timedelta,
) -> tuple[list[dict], list[int]]:
    candidates: dict[datetime, list[tuple[Run, int]]] = {slot: [] for slot in expected}
    unmatched = []

    for run in sorted(runs, key=lambda item: (item.created_at, item.id)):
        first = bisect_right(nearby, run.created_at - match)
        last = bisect_right(nearby, run.created_at)
        if first == last:
            unmatched.append(run.id)
        for slot in nearby[first:last]:
            if slot in candidates:
                candidates[slot].append((run, last - first))

    results = []
    for slot, options in candidates.items():
        run = None
        creation_delay = None
        start_delay = None
        if not options:
            status = "pending" if observed_until < slot + match else "no-run-in-window"
        elif len(options) != 1 or options[0][1] != 1:
            status = "ambiguous"
        else:
            run = options[0][0]
            delay = run.created_at - slot
            creation_delay = delay.total_seconds()
            if run.started_at is not None:
                start_delay = (run.started_at - run.created_at).total_seconds()
            status = "on-time" if delay <= grace else "late"

        results.append({
            "expected_at": timestamp(slot),
            "status": status,
            "run_id": run.id if run else None,
            "created_at": timestamp(run.created_at) if run else None,
            "started_at": timestamp(run.started_at) if run else None,
            "creation_delay_seconds": creation_delay,
            "start_delay_seconds": start_delay,
            "attempts": run.attempts if run else None,
            "run_url": run.url if run else None,
            "candidate_run_ids": [candidate.id for candidate, _ in options],
        })
    return results, unmatched


def format_seconds(value: float | None) -> str:
    return "—" if value is None else f"{value:.15g}s"


def print_report(report: dict) -> None:
    source = report["source"]
    origin = f'{source["repo"]} / {source["workflow"]}' if source["kind"] == "github" else "JSON history"
    print(f'{origin} | cron: {report["cron"]} (UTC)')
    print(f'Window: [{report["from"]}, {report["to"]}) | as of: {report["as_of"]}')
    print(f'Grace: {report["grace_minutes"]}m | match: {report["match_minutes"]}m')
    print()
    print(f'{"Expected (UTC)":28} {"Status":17} {"Creation delay":>14} {"Start delay":>12}  Run ID')
    for slot in report["slots"]:
        run_ids = ", ".join(str(run_id) for run_id in slot["candidate_run_ids"]) or "—"
        print(
            f'{slot["expected_at"]:28} {slot["status"]:17} '
            f'{format_seconds(slot["creation_delay_seconds"]):>14} '
            f'{format_seconds(slot["start_delay_seconds"]):>12}  {run_ids}'
        )
    if report["unmatched_run_ids"]:
        print()
        print("Unmatched run IDs:", ", ".join(map(str, report["unmatched_run_ids"])))


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gha-schedule-audit",
        description="Compare expected UTC schedule slots with GitHub Actions run history.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--cron", required=True, help="one unchanged UTC cron expression")
    parser.add_argument("--from", dest="start", required=True, help="inclusive RFC 3339 slot boundary")
    parser.add_argument("--to", dest="end", required=True, help="exclusive RFC 3339 slot boundary")
    parser.add_argument("--as-of", help="exclusive observation cutoff (required with --runs)")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--repo", metavar="OWNER/REPO", help="fetch from GitHub with authenticated gh")
    source.add_argument("--runs", metavar="FILE", help="read history JSON or use - for stdin")
    parser.add_argument("--workflow", help="workflow file name or numeric ID for --repo")
    parser.add_argument("--grace-minutes", type=int, default=5, help="on-time creation tolerance (default: 5)")
    parser.add_argument("--match-minutes", type=int, default=60, help="match window length (default: 60)")
    parser.add_argument("--json", action="store_true", help="write the versioned JSON report")
    return parser


def build_report(args: argparse.Namespace) -> dict:
    if args.repo is not None and not args.workflow:
        raise ValueError("--workflow is required with --repo")
    if args.runs is not None and args.workflow is not None:
        raise ValueError("--workflow applies only to --repo")
    if args.runs is not None and args.as_of is None:
        raise ValueError("--as-of is required with --runs")
    if not 0 <= args.grace_minutes < args.match_minutes <= 4320:
        raise ValueError("require 0 <= --grace-minutes < --match-minutes <= 4320")

    schedule = CronSchedule.parse(args.cron)
    start, end = parse_timestamp(args.start), parse_timestamp(args.end)
    now = datetime.now(timezone.utc)
    as_of = parse_timestamp(args.as_of) if args.as_of is not None else now
    if not start < end <= as_of:
        raise ValueError("require --from < --to <= --as-of")
    if args.repo is not None and as_of > now:
        raise ValueError("--as-of cannot be in the future when fetching live history")
    if end - start > timedelta(days=31):
        raise ValueError("the slot window must be at most 31 days")

    grace = timedelta(minutes=args.grace_minutes)
    match = timedelta(minutes=args.match_minutes)
    expected = schedule.slots(start, end)
    if not expected:
        raise ValueError("the cron has no expected slots in the requested window")

    observed_until = min(as_of, expected[-1] + match)
    nearby = schedule.slots(start - match, observed_until)
    if args.repo is not None:
        history = fetch_history(args.repo, args.workflow, start, observed_until)
        source = {"kind": "github", "repo": args.repo, "workflow": args.workflow}
    else:
        history = read_history(args.runs)
        source = {"kind": "json"}

    runs = [run for run in history if start <= run.created_at < observed_until]
    # A run can exist by the cutoff even if its reported start has not occurred yet.
    runs = [
        replace(run, started_at=None)
        if run.started_at is not None and run.started_at >= as_of else run
        for run in runs
    ]
    slots, unmatched = audit_slots(expected, nearby, runs, observed_until, grace, match)
    return {
        "schema_version": 1,
        "cron": schedule.expression,
        "from": timestamp(start),
        "to": timestamp(end),
        "as_of": timestamp(as_of),
        "observed_until": timestamp(observed_until),
        "source": source,
        "grace_minutes": args.grace_minutes,
        "match_minutes": args.match_minutes,
        "slots": slots,
        "unmatched_run_ids": unmatched,
    }


def main(argv: list[str] | None = None) -> int:
    parser = make_parser()
    args = parser.parse_args(argv)
    try:
        report = build_report(args)
    except ValueError as error:
        parser.error(str(error))
    except OverflowError:
        parser.error("the timestamp range is too close to Python's calendar limits")

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print_report(report)
    has_findings = report["unmatched_run_ids"] or any(
        slot["status"] != "on-time" for slot in report["slots"]
    )
    return 1 if has_findings else 0


if __name__ == "__main__":
    sys.exit(main())
