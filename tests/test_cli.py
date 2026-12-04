"""Offline, subprocess-level regression tests; no network or third-party modules."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def run(identifier, created, started=None, event="schedule", attempt=1):
    return {"id": identifier, "event": event, "created_at": created,
            "run_started_at": started or created, "run_attempt": attempt}


def stamp(hour, minute=0, second=0):
    return f"2026-12-04T{hour:02d}:{minute:02d}:{second:02d}Z"


class CliTests(unittest.TestCase):
    def invoke(self, records=None, extra=(), raw=None):
        with tempfile.TemporaryDirectory(prefix="gha-audit-test-") as directory:
            fixture = Path(directory) / "runs.json"
            fixture.write_text(raw if raw is not None else json.dumps(records), encoding="utf-8")
            command = [sys.executable, "-B", "-m", "gha_schedule_audit",
                       "--cron", "0 * * * *", "--from", stamp(0),
                       "--to", stamp(3), "--as-of", stamp(4),
                       "--runs", str(fixture), "--json", *extra]
            return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=15)

    def report(self, records, code=1, extra=()):
        result = self.invoke(records, extra)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        try:
            return json.loads(result.stdout)
        except ValueError:
            self.fail("Expected JSON report: " + result.stdout + result.stderr)

    def statuses(self, report):
        return [slot["status"] for slot in report["slots"]]

    def test_on_time_and_report_contract(self):
        report = self.report([run(i + 1, stamp(i, 5)) for i in range(3)], 0)
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["cron"], "0 * * * *")
        self.assertEqual(report["source"]["kind"], "json")
        self.assertEqual(report["grace_minutes"], 5)
        self.assertEqual(report["match_minutes"], 60)
        self.assertEqual(self.statuses(report), ["on-time"] * 3)
        self.assertEqual(report["unmatched_run_ids"], [])
        required = {"expected_at", "status", "run_id", "created_at", "started_at",
                    "creation_delay_seconds", "start_delay_seconds", "candidate_run_ids"}
        for slot in report["slots"]:
            self.assertTrue(required <= slot.keys())

    def test_manual_run_never_hides_missing_scheduled_run(self):
        report = self.report([run(1, stamp(0), event="workflow_dispatch")])
        self.assertEqual(self.statuses(report), ["no-run-in-window"] * 3)
        self.assertEqual(report["unmatched_run_ids"], [])

    def test_creation_and_start_delay_are_separate(self):
        report = self.report([run(1, stamp(0, 2), stamp(0, 25))])
        slot = report["slots"][0]
        self.assertEqual(slot["status"], "on-time")
        self.assertEqual(slot["creation_delay_seconds"], 120)
        self.assertEqual(slot["start_delay_seconds"], 1380)

    def test_late_creation_even_when_start_is_immediate(self):
        report = self.report([run(1, stamp(0, 5, 1))])
        self.assertEqual(report["slots"][0]["status"], "late")
        self.assertEqual(report["slots"][0]["creation_delay_seconds"], 301)

    def test_multiple_runs_are_ambiguous_and_candidates_chronological(self):
        report = self.report([run(20, stamp(0, 30)), run(10, stamp(0, 2))])
        slot = report["slots"][0]
        self.assertEqual(slot["status"], "ambiguous")
        self.assertEqual(slot["candidate_run_ids"], [10, 20])

    def test_overlapping_windows_are_ambiguous_including_prior_slot(self):
        report = self.report([run(1, stamp(0, 2))], extra=("--match-minutes", "90"))
        self.assertEqual(report["slots"][0]["status"], "ambiguous")

    def test_outside_report_future_slot_can_make_last_slot_ambiguous(self):
        report = self.report([run(1, stamp(3, 10))], extra=("--match-minutes", "90"))
        self.assertEqual(report["slots"][-1]["status"], "ambiguous")

    def test_matching_window_end_is_exclusive(self):
        report = self.report([run(1, stamp(1))])
        self.assertEqual(self.statuses(report), ["no-run-in-window", "on-time", "no-run-in-window"])

    def test_report_end_is_exclusive_and_ordinary_later_slots_ignored(self):
        records = [run(i + 1, stamp(i)) for i in range(4)]
        report = self.report(records, 0)
        self.assertEqual(len(report["slots"]), 3)
        self.assertEqual(report["unmatched_run_ids"], [])

    def test_pending_before_complete_window_and_missing_at_exact_end(self):
        report = self.report([], extra=("--to", stamp(0, 30), "--as-of", stamp(0, 59, 59)))
        self.assertEqual(self.statuses(report), ["pending"])
        report = self.report([], extra=("--to", stamp(0, 30), "--as-of", stamp(1)))
        self.assertEqual(self.statuses(report), ["no-run-in-window"])

    def test_as_of_is_exclusive_and_future_records_do_not_change_history(self):
        report = self.report([run(1, stamp(0, 30)), run(2, stamp(0, 31))],
                             extra=("--to", stamp(0, 30), "--as-of", stamp(0, 30)))
        self.assertEqual(self.statuses(report), ["pending"])
        self.assertEqual(report["unmatched_run_ids"], [])

    def test_runs_outside_short_matching_window_are_unmatched(self):
        records = [run(i + 1, stamp(i)) for i in range(3)] + [run(4, stamp(0, 20))]
        report = self.report(records, extra=("--match-minutes", "10"))
        self.assertEqual(report["unmatched_run_ids"], [4])
        self.assertEqual(self.statuses(report), ["on-time"] * 3)

    def test_rest_envelope_and_gh_run_list_formats(self):
        records = [run(i + 1, stamp(i)) for i in range(3)]
        self.assertEqual(self.statuses(self.report({"total_count": 3, "workflow_runs": records}, 0)),
                         ["on-time"] * 3)
        gh_records = [{"databaseId": i + 1, "event": "schedule", "createdAt": stamp(i),
                       "startedAt": stamp(i, 1), "attempt": 1} for i in range(3)]
        self.assertEqual(self.statuses(self.report(gh_records, 0)), ["on-time"] * 3)

    def test_duplicate_run_id_and_rerun_preserve_first_attempt_start(self):
        records = [run(1, stamp(0, 1), stamp(0, 40), attempt=2),
                   run(1, stamp(0, 1), stamp(0, 2)), run(1, stamp(0, 1), stamp(0, 2))]
        slot = self.report(records)["slots"][0]
        self.assertEqual(slot["status"], "on-time")
        self.assertEqual(slot["candidate_run_ids"], [1])
        self.assertEqual(slot["start_delay_seconds"], 60)

    def test_latest_only_rerun_has_no_first_attempt_start_evidence(self):
        slot = self.report([run(1, stamp(0, 1), stamp(0, 40), attempt=2)])["slots"][0]
        self.assertEqual(slot["status"], "on-time")
        self.assertIsNone(slot["started_at"])
        self.assertIsNone(slot["start_delay_seconds"])

    def test_start_at_or_after_observation_cutoff_is_unknown(self):
        for started in (stamp(0, 30), stamp(0, 31)):
            with self.subTest(started=started):
                slot = self.report([run(1, stamp(0, 1), started)], 0,
                                   extra=("--to", stamp(0, 30), "--as-of", stamp(0, 30)))["slots"][0]
                self.assertIsNone(slot["started_at"])
                self.assertIsNone(slot["start_delay_seconds"])

    def test_mock_github_fetch_and_query_failure(self):
        with tempfile.TemporaryDirectory(prefix="gha-audit-mock-") as directory:
            executable = Path(directory) / "gh"
            capture = Path(directory) / "args.json"
            pages = [{"total_count": 3, "workflow_runs": [run(i + 1, stamp(i)) for i in range(3)]}]
            script = ("#!" + sys.executable + "\nimport json, sys\n"
                      + "from pathlib import Path\n"
                      + "Path(" + repr(str(capture)) + ").write_text(json.dumps(sys.argv[1:]))\n"
                      + "print(" + repr(json.dumps(pages)) + ")\n")
            executable.write_text(script, encoding="utf-8")
            executable.chmod(0o700)
            environment = dict(os.environ, PATH=directory + os.pathsep + os.environ.get("PATH", ""))
            command = [sys.executable, "-B", "-m", "gha_schedule_audit", "--cron", "0 * * * *",
                       "--from", stamp(0), "--to", stamp(3), "--as-of", stamp(4),
                       "--repo", "owner/project", "--workflow", "nightly.yml", "--json"]
            result = subprocess.run(command, cwd=ROOT, env=environment, text=True,
                                    capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout)["source"]["kind"], "github")
            args = json.loads(capture.read_text())
            self.assertEqual(args[0], "api")
            self.assertIn("GET", args)
            self.assertIn("repos/owner/project/actions/workflows/nightly.yml/runs", args)
            self.assertIn("--paginate", args)
            self.assertIn("--slurp", args)
            self.assertIn("event=schedule", args)
            self.assertTrue(any(value.startswith("created=") for value in args))
            executable.write_text("#!" + sys.executable + "\nimport sys\nsys.exit(1)\n", encoding="utf-8")
            result = subprocess.run(command, cwd=ROOT, env=environment, text=True,
                                    capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_invalid_json_and_shapes_are_errors(self):
        for raw in ("{", "null", '"text"', '{"workflow_runs": {}}', '[42]',
                    '[{"id": 1, "event": "schedule", "created_at": "garbage"}]'):
            with self.subTest(raw=raw):
                result = self.invoke(raw=raw)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_invalid_intervals_and_tolerances_are_errors(self):
        for extra in (("--from", stamp(3)), ("--as-of", stamp(2)),
                      ("--from", "2026-12-04T00:00:00"),
                      ("--grace-minutes", "-1"), ("--match-minutes", "0"),
                      ("--match-minutes", "5"), ("--grace-minutes", "nan"),
                      ("--match-minutes", "inf"), ("--cron", "not cron"),
                      ("--cron", "0 0 31 2 *")):
            with self.subTest(extra=extra):
                result = self.invoke([], extra=extra)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_valid_expression_with_no_slots_is_error(self):
        result = self.invoke([], extra=("--cron", "0 12 * * *"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
