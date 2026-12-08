"""Sequential replay acceptance: bounded input, real client reuse, safe output."""

from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from workers.mock import server
from test_client import worker
import trace_generator
import replayer


class ReplayerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.trace = self.directory / "trace.jsonl"
        self.output = self.directory / "results.jsonl"

    def write_trace(self, count=3, interval_ms=100, records=None):
        if records is None:
            records = list(trace_generator.generate_trace(count=count, seed=7, interval_ms=interval_ms))
        self.trace.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
        return records

    def read_output(self):
        return [json.loads(line) for line in self.output.read_text(encoding="utf-8").splitlines()]

    def test_load_trace_validates_count_order_and_hashes_original_bytes(self):
        original = self.write_trace()
        meta, requests, digest = replayer.load_trace(self.trace)
        self.assertEqual(meta, original[0])
        self.assertEqual(requests, original[1:])
        self.assertEqual(digest, hashlib.sha256(self.trace.read_bytes()).hexdigest())
        self.assertEqual(len({row["trace_request_id"] for row in requests}), 3)

    def test_invalid_trace_is_rejected_before_output_creation(self):
        original = list(trace_generator.generate_trace(count=2))
        cases = []
        for field, value in [("schema_version", True), ("schema_version", 2),
                             ("request_count", 3)]:
            records = json.loads(json.dumps(original))
            records[0][field] = value
            cases.append(records)
        duplicate = json.loads(json.dumps(original))
        duplicate[2]["trace_request_id"] = duplicate[1]["trace_request_id"]
        cases.append(duplicate)
        unordered = json.loads(json.dumps(original))
        unordered[1]["arrival_offset_ms"] = 200
        cases.append(unordered)
        bad_payload = json.loads(json.dumps(original))
        bad_payload[1]["payload"]["stream"] = "true"
        cases.append(bad_payload)
        for records in cases:
            with self.subTest(records=records):
                self.write_trace(records=records)
                with self.assertRaises(ValueError):
                    replayer.replay_sequential(self.trace, "http://127.0.0.1:1/x", self.output)
                self.assertFalse(self.output.exists())

    def test_existing_output_is_never_overwritten(self):
        self.write_trace()
        self.output.write_bytes(b"keep-existing-result")
        with self.assertRaises(FileExistsError):
            replayer.replay_sequential(self.trace, "http://127.0.0.1:1/x", self.output)
        self.assertEqual(self.output.read_bytes(), b"keep-existing-result")

    def test_invalid_options_are_rejected_without_creating_output(self):
        self.write_trace()
        cases = [{"read_timeout_s": 0}, {"read_timeout_s": True},
                 {"cancel_after_tokens": 0}, {"cancel_after_tokens": True},
                 {"worker_config": {"api_key": "do-not-record"}}]
        for options in cases:
            with self.subTest(options=options):
                with self.assertRaises(ValueError):
                    replayer.replay_sequential(self.trace, "http://127.0.0.1:1/x", self.output, **options)
                self.assertFalse(self.output.exists())

    def test_success_is_in_trace_order_with_sequential_timestamps_and_safe_metadata(self):
        trace = self.write_trace()
        config = server.MockConfig(0, 0, 2)
        with worker(config) as endpoint:
            summary = replayer.replay_sequential(self.trace, endpoint, self.output,
                                                 worker_config=asdict(config))
        records = self.read_output()
        meta = records[0]
        self.assertEqual(meta["type"], "run_metadata")
        self.assertEqual(meta["mode"], "sequential_closed_loop")
        self.assertEqual(meta["concurrency"], 1)
        self.assertFalse(meta["planned_arrivals_used"])
        self.assertEqual(meta["worker_config"], asdict(config))
        self.assertEqual(meta["worker_config_source"], "caller_supplied_unverified")
        self.assertEqual(meta["trace_sha256"], hashlib.sha256(self.trace.read_bytes()).hexdigest())
        results = records[1:-1]
        self.assertEqual([row["type"] for row in results], ["result"] * 3)
        self.assertEqual([row["trace_request_id"] for row in results],
                         [row["trace_request_id"] for row in trace[1:]])
        self.assertEqual([row["planned_arrival_offset_ms"] for row in results], [0, 100, 200])
        previous_end = 0
        for row in results:
            self.assertGreaterEqual(row["actual_start_offset_ms"], previous_end)
            self.assertGreaterEqual(row["actual_end_offset_ms"], row["actual_start_offset_ms"])
            previous_end = row["actual_end_offset_ms"]
            self.assertEqual(row["measurement"]["status"], "success")
            self.assertTrue(row["measurement"]["done_received"])
        self.assertEqual(len({row["measurement"]["request_id"] for row in results}), 3)
        self.assertEqual(records[-1], summary)
        self.assertEqual(summary["type"], "run_summary")
        self.assertEqual(summary["completed_requests"], 3)
        self.assertEqual(summary["counts"]["success"], 3)
        self.assertEqual(sum(summary["counts"].values()), 3)
        self.assertNotIn(trace[1]["payload"]["messages"][0]["content"], self.output.read_text())

    def test_http_errors_and_truncation_are_saved_and_do_not_stop_the_batch(self):
        self.write_trace(count=2)
        cases = [(server.MockConfig(0, 0, 1, failure_mode="http_error"), "http_error"),
                 (server.MockConfig(0, 0, 4, failure_mode="truncate_stream", fail_after_tokens=2), "truncated")]
        for index, (config, expected) in enumerate(cases):
            with self.subTest(expected=expected):
                output = self.directory / f"failure-{index}.jsonl"
                with worker(config) as endpoint:
                    summary = replayer.replay_sequential(self.trace, endpoint, output)
                records = [json.loads(line) for line in output.read_text().splitlines()]
                self.assertEqual(summary["completed_requests"], 2)
                self.assertEqual(summary["counts"][expected], 2)
                self.assertEqual([r["measurement"]["status"] for r in records[1:-1]], [expected] * 2)

    def test_timeout_and_explicit_cancellation_are_preserved(self):
        self.write_trace(count=1)
        cases = [(server.MockConfig(300, 0, 1), {"read_timeout_s": 0.05}, "timeout"),
                 (server.MockConfig(0, 30, 4), {"cancel_after_tokens": 2}, "cancelled")]
        for index, (config, options, expected) in enumerate(cases):
            with self.subTest(expected=expected):
                output = self.directory / f"client-stop-{index}.jsonl"
                with worker(config) as endpoint:
                    summary = replayer.replay_sequential(self.trace, endpoint, output, **options)
                self.assertEqual(summary["counts"][expected], 1)
                self.assertEqual(summary["completed_requests"], 1)

    def test_cli_replays_without_sleeping_for_planned_offsets(self):
        self.write_trace(count=2, interval_ms=3600000)
        with worker() as endpoint:
            result = subprocess.run(
                [sys.executable, "-B", str(Path(replayer.__file__).resolve()),
                 "--trace", str(self.trace), "--endpoint", endpoint, "--output", str(self.output)],
                capture_output=True, text=True, timeout=3,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertEqual(summary["counts"]["success"], 2)
        self.assertEqual(len(self.read_output()), 4)


if __name__ == "__main__":
    unittest.main()
