# gha-schedule-audit

Compare a GitHub Actions schedule with the runs GitHub actually recorded. See
late run creation, the time between creation and GitHub's reported start, and
expected slots with no scheduled run in the observation window.

[한국어 사용 안내](README.ko.md) · [Download the CLI](https://github.com/erossx/gha-schedule-audit/releases/latest)

```text
Expected (UTC)               Status            Creation delay  Start delay  Run ID
2026-12-04T00:00:00Z         on-time                      90s         150s  101
2026-12-04T01:00:00Z         no-run-in-window               —            —  —
2026-12-04T02:00:00Z         late                        720s          30s  103
```

## Try it

Download `gha-schedule-audit.pyz` from the release and run it with Python 3.10
or later. A source checkout can use `python3 -m gha_schedule_audit` in place of
`python3 gha-schedule-audit.pyz`.

For a live GitHub.com workflow, install and sign in to [GitHub CLI](https://cli.github.com/).
Supply the one UTC cron expression that was active for the full period, the
repository and workflow, and the expected slot range.

```sh
python3 gha-schedule-audit.pyz \
  --repo OWNER/REPO --workflow nightly.yml \
  --cron '17 * * * *' \
  --from 2026-12-04T00:00:00Z --to 2026-12-04T03:00:00Z \
  --grace-minutes 5 --match-minutes 60
```

The live path uses read-only authenticated API requests. It supports public
repositories and private repositories that your credentials can read. A workflow
ID can replace the file name.

Use `--runs FILE` or `--runs -` for stdin to examine previously exported JSON
offline. Pass an explicit `--as-of` cutoff and include all runs from the selected
workflow in the observation interval. The bundled example includes a succeeding
manual dispatch in the empty slot.

```sh
python3 gha-schedule-audit.pyz \
  --runs examples/runs.json --json \
  --cron '0 * * * *' \
  --from 2026-12-04T00:00:00Z --to 2026-12-04T03:00:00Z \
  --as-of 2026-12-04T04:00:00Z
```

Offline inputs accept a GitHub REST response with `workflow_runs` or a
`gh run list --json databaseId,event,createdAt,startedAt,attempt,status,url,workflowDatabaseId` array.
Check that the export covers the full observation interval, including its
trailing match window. A truncated or retention-limited export can produce
apparent gaps. Run [the demo](examples/runs.json) with a source checkout or
download the JSON file alongside the CLI.

## Read the report

The slot window is `[--from, --to)` and can cover up to 31 days. Use explicit
RFC 3339 offsets for boundaries. The observation cutoff `--as-of` is exclusive
and defaults to the current time in live mode. The tool looks forward from the
last expected slot for up to `--match-minutes`, bounded by that cutoff. The match
window must be longer than grace and is capped at 4,320 minutes (three days).

| Status | Meaning |
| --- | --- |
| `on-time` | One unambiguous run was created within the grace period, including its endpoint. |
| `late` | One unambiguous run was created after grace and before the end of the match window. |
| `ambiguous` | A slot has multiple candidate runs or a run can belong to multiple slots. |
| `pending` | No candidate is visible yet and the match window is still open. |
| `no-run-in-window` | No eligible scheduled run is visible and the full match window has elapsed. |

Each candidate run must have `event=schedule` and fall in
`[expected_at, expected_at + match window)`. The matching considers plausible
slots near the report boundaries. Set the match window to the amount of lateness
you want to investigate. A window longer than the cadence can make assignments
ambiguous. A run from a much older slot can appear eligible for a later slot if
the true delay exceeds the chosen window. GitHub's run records provide creation
and start timestamps and lack a definitive original slot identifier.

Creation delay is the time from the expected slot to run creation. Start delay is
the time from creation to GitHub's reported first-attempt start. It can be
unavailable, including when history exposes only a rerun's start. A run counts
once across reruns. Run IDs without any candidate slot in the observed span are
listed separately. Run conclusions have no bearing on schedule punctuality.

Use `--json` for a versioned report with UTC timestamps, candidate run IDs and
separate numeric delay fields. Exit status is **0** when every slot is on time
and there are no unmatched runs, **1** for findings (including pending slots),
and **2** for invalid input, an empty slot range, or a failed query.

This release supports one unchanged five-field UTC cron expression with a
minimum five-minute interval. A bare `*` leaves a day field unrestricted.
If both day-of-month and day-of-week are restricted, either can match. Use separate inputs for separate periods if the
cron changed. Workflows with multiple triggers under `on.schedule`, local-time
schedules, deleted or expired history, and the reason a run is missing are
outside this report's coverage. [GitHub's schedule documentation](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

## Develop

```sh
python3 -B -m unittest discover -s tests -v
python3 tools/package.py gha-schedule-audit.pyz
```

[MIT License](LICENSE)
