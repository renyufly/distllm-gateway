"""Deterministic synthetic trace acceptance; no network or model required."""

import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

import trace_generator


class TraceTests(unittest.TestCase):
    def test_same_seed_reproduces_payloads_and_planned_arrivals(self):
        first = list(trace_generator.generate_trace(count=8, seed=42, shared_ratio=0.5, interval_ms=25))
        second = list(trace_generator.generate_trace(count=8, seed=42, shared_ratio=0.5, interval_ms=25))
        self.assertEqual(first, second)
        self.assertEqual(first[0]["type"], "metadata")
        requests = first[1:]
        self.assertEqual(len(requests), 8)
        self.assertEqual([row["arrival_offset_ms"] for row in requests], [0, 25, 50, 75, 100, 125, 150, 175])
        self.assertEqual(len({row["trace_request_id"] for row in requests}), 8)
        for row in requests:
            self.assertEqual(row["payload"]["model"], "mock-model")
            self.assertTrue(row["payload"]["stream"])
            self.assertEqual(set(row["payload"]), {"model", "messages", "stream"})

    def test_other_seed_changes_actual_requests_not_just_metadata(self):
        first = list(trace_generator.generate_trace(count=8, seed=1))
        second = list(trace_generator.generate_trace(count=8, seed=2))
        self.assertNotEqual([r["payload"] for r in first[1:]], [r["payload"] for r in second[1:]])

    def test_shared_ratio_is_request_level_and_realized_count_is_reported(self):
        records = list(trace_generator.generate_trace(count=10, seed=7, shared_ratio=0.25))
        meta = records[0]
        self.assertEqual(meta["shared_requests"], 2)
        self.assertEqual(meta["requested_shared_ratio"], 0.25)
        self.assertEqual(meta["realized_shared_ratio"], 0.2)
        self.assertEqual(meta["prefix_unit"], "characters")
        self.assertIsNone(meta["tokenizer"])
        shared = [row for row in records[1:] if row["shared_prefix_group"] == "shared"]
        self.assertEqual(len(shared), 2)
        texts = [row["payload"]["messages"][0]["content"] for row in shared]
        prefix_chars = meta["shared_prefix_chars"]
        self.assertGreater(prefix_chars, 0)
        self.assertEqual(texts[0][:prefix_chars], texts[1][:prefix_chars])
        self.assertNotEqual(texts[0], texts[1])
        lengths = [len(row["payload"]["messages"][0]["content"]) for row in records[1:]]
        self.assertEqual(len(set(lengths)), 1, "shared grouping should not change input character lengths")

    def test_zero_and_full_shared_ratio_and_zero_interval_are_supported(self):
        for ratio, expected in [(0.0, 0), (1.0, 4)]:
            with self.subTest(ratio=ratio):
                records = list(trace_generator.generate_trace(count=4, shared_ratio=ratio, interval_ms=0))
                self.assertEqual(records[0]["shared_requests"], expected)
                self.assertEqual(sum(r["shared_prefix_group"] == "shared" for r in records[1:]), expected)
                self.assertEqual([r["arrival_offset_ms"] for r in records[1:]], [0, 0, 0, 0])

    def test_generation_does_not_change_global_random_state(self):
        before = random.getstate()
        list(trace_generator.generate_trace(count=4, seed=19))
        self.assertEqual(random.getstate(), before)

    def test_invalid_inputs_are_rejected(self):
        cases = [{"count": 0}, {"count": True}, {"count": 10001}, {"seed": True},
                 {"seed": -1}, {"shared_ratio": True}, {"shared_ratio": -0.1},
                 {"shared_ratio": 1.1}, {"shared_ratio": float("nan")},
                 {"interval_ms": -1}, {"interval_ms": float("inf")}, {"interval_ms": True}]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    list(trace_generator.generate_trace(**kwargs))

    def test_cli_writes_jsonl_and_never_overwrites_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "trace.jsonl"
            command = [sys.executable, "-B", str(Path(trace_generator.__file__).resolve()),
                       "--count", "4", "--seed", "42", "--shared-ratio", "0.5",
                       "--interval-ms", "10", "--output", str(output)]
            result = subprocess.run(command, capture_output=True, text=True, timeout=3)
            self.assertEqual(result.returncode, 0, result.stderr)
            raw = output.read_bytes()
            records = [json.loads(line) for line in raw.splitlines()]
            self.assertEqual(len(records), 5)
            self.assertEqual(records[0]["schema_version"], 1)
            self.assertEqual([row["arrival_offset_ms"] for row in records[1:]], [0, 10, 20, 30])
            again = subprocess.run(command, capture_output=True, text=True, timeout=3)
            self.assertEqual(again.returncode, 2)
            self.assertEqual(output.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
