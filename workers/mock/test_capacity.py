"""Capacity acceptance tests: real HTTP and semaphore, controlled generation.

Run all mock tests from the repository root:
    python -B -m unittest discover -s workers/mock -p 'test_*.py' -v
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import subprocess
import sys
import threading
import unittest

import server


class GenerationGate:
    """Test-only coordination after production code has acquired a slot."""

    def __init__(self, count=1, failure=None):
        self.count = count
        self.failure = failure
        self.entered = threading.Event()
        self.proceed = threading.Event()
        self.finished = threading.Event()
        self.lock = threading.Lock()
        self.claimed = 0
        self.completed = 0

    def before_generation(self, handler, stream):
        with self.lock:
            if self.claimed >= self.count:
                return
            self.claimed += 1
            handler.held_by_test_gate = True
            if self.claimed == self.count:
                self.entered.set()
        if not self.proceed.wait(timeout=5):
            raise RuntimeError("test did not release its generation gate")
        if self.failure == "before_headers":
            raise ConnectionResetError("test injection before response headers")
        if self.failure == "after_headers":
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream" if stream else "application/json")
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.flush()
            raise ConnectionResetError("test injection after response headers")

    def after_request(self):
        # Called from Handler.finish, after the production finally has run.
        with self.lock:
            self.completed += 1
            if self.completed == self.count:
                self.finished.set()


@contextmanager
def running_worker(config, gate=None):
    """Own the real server and make all test-owned lifecycle cleanup explicit."""
    httpd = server.create_server(config)
    if gate is not None:
        class ControlledHandler(server.MockHandler):
            def handle_stream(self):
                gate.before_generation(self, stream=True)
                super().handle_stream()

            def handle_non_stream(self):
                gate.before_generation(self, stream=False)
                super().handle_non_stream()

            def finish(self):
                try:
                    super().finish()
                finally:
                    if getattr(self, "held_by_test_gate", False):
                        gate.after_request()

        httpd.RequestHandlerClass = ControlledHandler
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    try:
        yield httpd
    finally:
        if gate is not None:
            gate.proceed.set()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)
        if thread.is_alive():
            raise AssertionError("test server thread did not stop")


def post_completion(httpd, stream=False, invalid=False):
    payload = {"model": "mock-model", "messages": [{"role": "user", "content": "test"}],
               "stream": stream}
    if invalid:
        payload["messages"] = []
    # A blocking acquire would time out here while the first request is held.
    connection = http.client.HTTPConnection(*httpd.server_address, timeout=2)
    try:
        connection.request("POST", "/v1/chat/completions", json.dumps(payload),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


class CapacityTests(unittest.TestCase):
    @contextmanager
    def held_requests(self, modes, capacity=1, failure=None):
        gate = GenerationGate(count=len(modes), failure=failure)
        config = server.MockConfig(0, 0, 1, capacity=capacity)
        with running_worker(config, gate) as httpd:
            with ThreadPoolExecutor(max_workers=len(modes)) as pool:
                futures = [pool.submit(post_completion, httpd, mode) for mode in modes]
                try:
                    self.assertTrue(gate.entered.wait(timeout=2), "request did not enter generation")
                    yield httpd, gate, futures
                finally:
                    # Release before executor shutdown even when an assertion fails.
                    gate.proceed.set()

    def assert_overloaded(self, result):
        status, body = result
        self.assertEqual(status, 429)
        self.assertEqual(json.loads(body)["error"]["code"], "worker_overloaded")

    def assert_success(self, result, stream):
        status, body = result
        self.assertEqual(status, 200)
        if stream:
            self.assertTrue(body.endswith(b"data: [DONE]\n\n"))
            self.assertEqual(body.count(b"data: [DONE]"), 1)
        else:
            self.assertEqual(json.loads(body)["choices"][0]["message"]["content"], "mock_0")

    def test_capacity_rejects_zero_negative_bool_and_out_of_range(self):
        for value in [0, -1, True, 1.5, 1025]:
            with self.subTest(capacity=value):
                with self.assertRaises(ValueError):
                    server.MockConfig(capacity=value)

    def test_capacity_accepts_lower_and_upper_boundary(self):
        for value in [1, 1024]:
            with self.subTest(capacity=value):
                with running_worker(server.MockConfig(0, 0, 1, capacity=value)) as httpd:
                    self.assert_success(post_completion(httpd), stream=False)

    def test_full_capacity_rejects_both_response_modes_without_waiting(self):
        for active_stream in [False, True]:
            with self.subTest(active_stream=active_stream):
                with self.held_requests([active_stream]) as (httpd, gate, futures):
                    for rejected_stream in [False, True]:
                        self.assert_overloaded(post_completion(httpd, stream=rejected_stream))
                    self.assertFalse(gate.proceed.is_set())
                    self.assertFalse(futures[0].done(), "overload handling released the active request")

    def test_success_releases_slot_for_next_request_in_both_modes(self):
        for stream in [False, True]:
            with self.subTest(stream=stream):
                with self.held_requests([stream]) as (httpd, gate, futures):
                    gate.proceed.set()
                    self.assert_success(futures[0].result(timeout=2), stream)
                    self.assertTrue(gate.finished.wait(timeout=2))
                    self.assert_success(post_completion(httpd, stream=not stream), not stream)

    def test_two_slots_accept_two_requests_and_reject_a_third(self):
        with self.held_requests([False, True], capacity=2) as (httpd, gate, futures):
            # Both real requests reached generation before this assertion.
            self.assert_overloaded(post_completion(httpd))
            gate.proceed.set()
            for mode, future in zip([False, True], futures):
                self.assert_success(future.result(timeout=2), mode)
            self.assertTrue(gate.finished.wait(timeout=2))
            self.assert_success(post_completion(httpd), stream=False)

    def test_invalid_request_neither_consumes_nor_releases_generation_slot(self):
        with self.held_requests([True]) as (httpd, gate, futures):
            status, body = post_completion(httpd, invalid=True)
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(body)["error"]["code"], "invalid_request")
            self.assert_overloaded(post_completion(httpd))
            gate.proceed.set()
            self.assert_success(futures[0].result(timeout=2), stream=True)
            self.assertTrue(gate.finished.wait(timeout=2))
            self.assert_success(post_completion(httpd), stream=False)

    def test_oserror_releases_slot_before_and_after_response_commit(self):
        for stream in [False, True]:
            for failure in ["before_headers", "after_headers"]:
                with self.subTest(stream=stream, failure=failure):
                    with self.held_requests([stream], failure=failure) as (httpd, gate, futures):
                        gate.proceed.set()
                        if failure == "before_headers":
                            with self.assertRaises(http.client.RemoteDisconnected):
                                futures[0].result(timeout=2)
                        else:
                            status, body = futures[0].result(timeout=2)
                            self.assertEqual(status, 200)
                            self.assertEqual(body, b"")  # Truncated; no fabricated DONE/JSON error.
                        self.assertTrue(gate.finished.wait(timeout=2))
                        self.assert_success(post_completion(httpd, stream=stream), stream)

    def test_worker_instances_have_independent_capacity(self):
        with self.held_requests([True]) as (busy_worker, _, _):
            with running_worker(server.MockConfig(0, 0, 1, capacity=1)) as idle_worker:
                self.assert_overloaded(post_completion(busy_worker))
                self.assert_success(post_completion(idle_worker), stream=False)

    def test_cli_passes_capacity_to_config_validation(self):
        result = subprocess.run(
            [sys.executable, "-B", str(Path(server.__file__).resolve()),
             "--port", "0", "--capacity", "-1"],
            capture_output=True, text=True, timeout=3,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("capacity must be an integer", result.stderr)
        self.assertNotIn("unrecognized arguments", result.stderr)


if __name__ == "__main__":
    unittest.main()
