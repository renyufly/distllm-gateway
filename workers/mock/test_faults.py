"""M0.2b1 acceptance: deterministic HTTP failure before generation.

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
def failing_worker():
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


if __name__ == "__main__":
    unittest.main()
