"""Acceptance tests for deterministic pre-generation and mid-stream failures.

Tests cover configuration, real HTTP behavior and CLI-to-worker propagation.
The observer only signals that request cleanup has ended.
"""

from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import unittest

import server


@contextmanager
def failing_worker(config=None):
    if config is None:
        config = server.MockConfig(0, 0, 1, capacity=1, failure_mode="http_error")
    finished = queue.Queue()

    class ObservedHandler(server.MockHandler):
        def finish(self):
            try:
                super().finish()
            finally:
                finished.put(None)

    httpd = server.create_server(config)
    httpd.RequestHandlerClass = ObservedHandler
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    try:
        yield httpd, finished
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)
        if thread.is_alive():
            raise AssertionError("fault-test server did not stop")


def post(httpd, finished, stream=False, invalid=False):
    payload = {"model": "mock-model", "messages": [{"role": "user", "content": "test"}],
               "stream": stream}
    if invalid:
        payload["messages"] = []
    connection = http.client.HTTPConnection(*httpd.server_address, timeout=2)
    try:
        connection.request("POST", "/v1/chat/completions", json.dumps(payload),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        finished.get(timeout=2)  # No retry hides a leaked slot or release race.
        return result
    finally:
        connection.close()


class PreGenerationFailureTests(unittest.TestCase):
    def test_cli_http_error_mode_reaches_live_worker(self):
        worker = subprocess.Popen(
            [sys.executable, "-B", str(Path(server.__file__).resolve()),
             "--port", "0", "--ttft-ms", "0", "--token-interval-ms", "0",
             "--output-tokens", "1", "--capacity", "1", "--failure-mode", "http_error"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        # Bound startup wait, and stop the process before waiting for reader cleanup.
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                ready = pool.submit(worker.stdout.readline).result(timeout=3).strip()
                match = re.search(r"http://127\.0\.0\.1:(\d+)$", ready)
                self.assertIsNotNone(match, f"unexpected worker startup: {ready!r}")
                connection = http.client.HTTPConnection("127.0.0.1", int(match.group(1)), timeout=2)
                try:
                    connection.request("POST", "/v1/chat/completions", json.dumps({
                        "model": "mock-model", "messages": [{"role": "user", "content": "test"}],
                        "stream": True,
                    }), {"Content-Type": "application/json"})
                    response = connection.getresponse()
                    body = response.read()
                    self.assertEqual(response.status, 503)
                    self.assertEqual(json.loads(body)["error"]["code"], "injected_failure")
                finally:
                    connection.close()
            finally:
                if worker.poll() is None:
                    worker.terminate()
                worker.wait(timeout=3)
                worker.stdout.close()
                worker.stderr.close()

    def test_unknown_failure_mode_is_rejected(self):
        for mode in ["", "random", True, None, 1, []]:
            with self.subTest(mode=mode):
                with self.assertRaises(ValueError):
                    server.MockConfig(failure_mode=mode)

    def test_configured_503_is_json_and_releases_capacity_in_both_modes(self):
        with failing_worker() as (httpd, finished):
            # Capacity is one; repeated 503s prove the preceding failure released it.
            for stream in [False, True, False, True]:
                with self.subTest(stream=stream):
                    status, headers, body = post(httpd, finished, stream=stream)
                    self.assertEqual(status, 503)
                    self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
                    self.assertEqual(int(headers["Content-Length"]), len(body))
                    self.assertEqual(json.loads(body)["error"]["code"], "injected_failure")
                    self.assertNotIn(b"data:", body)
                    self.assertNotIn(b"[DONE]", body)

    def test_fault_mode_preserves_request_validation_before_generation(self):
        with failing_worker() as (httpd, finished):
            status, _, body = post(httpd, finished, invalid=True)
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(body)["error"]["code"], "invalid_request")
            status, _, body = post(httpd, finished)
            self.assertEqual(status, 503)
            self.assertEqual(json.loads(body)["error"]["code"], "injected_failure")

    def test_cli_rejects_an_unknown_failure_mode(self):
        result = subprocess.run(
            [sys.executable, "-B", str(Path(server.__file__).resolve()),
             "--port", "0", "--failure-mode", "random"],
            capture_output=True, text=True, timeout=3,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice", result.stderr)
        self.assertNotIn("unrecognized arguments", result.stderr)


class TruncatedStreamTests(unittest.TestCase):
    def test_truncation_count_must_be_valid_and_smaller_than_output(self):
        for count in [0, -1, True, 1.5, 129]:
            with self.subTest(count=count):
                with self.assertRaises(ValueError):
                    server.MockConfig(output_tokens=4, failure_mode="truncate_stream",
                                      fail_after_tokens=count)
        for count, output in [(1, 1), (4, 4), (5, 4)]:
            with self.subTest(count=count, output=output):
                with self.assertRaises(ValueError):
                    server.MockConfig(output_tokens=output, failure_mode="truncate_stream",
                                      fail_after_tokens=count)

    def test_truncation_emits_exact_prefix_without_success_and_releases_slot(self):
        for count in [1, 2, 3]:
            with self.subTest(count=count):
                config = server.MockConfig(0, 0, 4, capacity=1,
                                           failure_mode="truncate_stream", fail_after_tokens=count)
                with failing_worker(config) as (httpd, finished):
                    for _ in range(2):
                        status, headers, body = post(httpd, finished, stream=True)
                        self.assertEqual(status, 200)
                        self.assertEqual(headers["Content-Type"], "text/event-stream")
                        self.assertNotIn(b"[DONE]", body)
                        self.assertNotIn(b"HTTP/", body)
                        frames = body.split(b"\n\n")
                        self.assertEqual(frames.pop(), b"")
                        self.assertEqual(len(frames), count)
                        chunks = []
                        for frame in frames:
                            self.assertTrue(frame.startswith(b"data: "))
                            chunks.append(json.loads(frame[6:]))
                        self.assertEqual(len({chunk["id"] for chunk in chunks}), 1)
                        fragments = []
                        for chunk in chunks:
                            self.assertEqual(chunk["object"], "chat.completion.chunk")
                            self.assertEqual(chunk["model"], "mock-model")
                            choice = chunk["choices"][0]
                            self.assertIsNone(choice["finish_reason"])
                            fragments.append(choice["delta"]["content"])
                        self.assertEqual(fragments, ["mock_0", " mock_1", " mock_2"][:count])

    def test_stream_only_fault_rejects_non_stream_without_leaking_capacity(self):
        config = server.MockConfig(0, 0, 4, capacity=1,
                                   failure_mode="truncate_stream", fail_after_tokens=2)
        with failing_worker(config) as (httpd, finished):
            for _ in range(2):
                status, _, body = post(httpd, finished, stream=False)
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["error"]["code"], "stream_required")
            status, _, body = post(httpd, finished, stream=True)
            self.assertEqual(status, 200)
            self.assertEqual(body.count(b"data: "), 2)
            self.assertNotIn(b"[DONE]", body)

    def test_stream_requirement_is_checked_before_capacity_admission(self):
        config = server.MockConfig(0, 0, 4, capacity=1,
                                   failure_mode="truncate_stream", fail_after_tokens=2)
        with failing_worker(config) as (httpd, finished):
            # Hold the real public permit pool full; validation must still win.
            acquired = httpd.generation_slots.acquire(blocking=False)
            self.assertTrue(acquired)
            try:
                status, _, body = post(httpd, finished, stream=False)
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["error"]["code"], "stream_required")
            finally:
                if acquired:
                    httpd.generation_slots.release()

    def assert_cli_truncation(self, extra_args, expected_count):
        worker = subprocess.Popen(
            [sys.executable, "-B", str(Path(server.__file__).resolve()),
             "--port", "0", "--ttft-ms", "0", "--token-interval-ms", "0",
             "--output-tokens", "4", "--capacity", "1",
             "--failure-mode", "truncate_stream", *extra_args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                ready = pool.submit(worker.stdout.readline).result(timeout=3).strip()
                match = re.search(r"http://127\.0\.0\.1:(\d+)$", ready)
                self.assertIsNotNone(match, f"CLI did not start in truncation mode: {ready!r}")
                connection = http.client.HTTPConnection("127.0.0.1", int(match.group(1)), timeout=2)
                try:
                    connection.request("POST", "/v1/chat/completions", json.dumps({
                        "model": "mock-model", "messages": [{"role": "user", "content": "test"}],
                        "stream": True,
                    }), {"Content-Type": "application/json"})
                    response = connection.getresponse()
                    body = response.read()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.getheader("Content-Type"), "text/event-stream")
                    self.assertEqual(body.count(b"data: "), expected_count)
                    self.assertNotIn(b"[DONE]", body)
                    for frame in body.split(b"\n\n")[:-1]:
                        self.assertIsNone(json.loads(frame[6:])["choices"][0]["finish_reason"])
                finally:
                    connection.close()
            finally:
                if worker.poll() is None:
                    worker.terminate()
                worker.wait(timeout=3)
                worker.stdout.close()
                worker.stderr.close()

    def test_cli_truncation_options_reach_live_worker(self):
        self.assert_cli_truncation(["--fail-after-tokens", "2"], expected_count=2)

    def test_cli_truncation_default_matches_config_default(self):
        self.assert_cli_truncation([], expected_count=1)


if __name__ == "__main__":
    unittest.main()
