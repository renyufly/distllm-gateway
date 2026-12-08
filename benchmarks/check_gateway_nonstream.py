"""Functional checks: real Go gateway -> Python mock; no performance claims.

Run explicitly: python -B benchmarks/check_gateway_nonstream.py -v
Uses temporary binaries and local ports; stops only its own processes.
"""

from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workers.mock.server import MockConfig, create_server
from benchmarks.client import run_request

PATH = "/v1/chat/completions"
HIDDEN = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def request(port, stream=False, path=PATH):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        body = json.dumps({"model": "mock-model", "messages": [
            {"role": "user", "content": "integration check"}], "stream": stream})
        connection.request("POST", path, body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


@contextmanager
def running_gateway(binary, config, timeout="2s"):
    worker = create_server(config, port=0)
    thread = threading.Thread(target=worker.serve_forever, daemon=True)
    thread.start()
    process = None
    try:
        # Reserve then release an ephemeral port. A competing bind is reported
        # as a startup failure; no existing listener is terminated.
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        upstream = f"http://127.0.0.1:{worker.server_port}{PATH}"
        with tempfile.TemporaryFile() as logs:
            process = subprocess.Popen([
                str(binary), "--listen", f"127.0.0.1:{port}",
                "--upstream", upstream, "--upstream-timeout", timeout,
            ], cwd=ROOT, stdout=logs, stderr=logs, creationflags=HIDDEN)
            try:
                deadline = time.monotonic() + 5
                while True:
                    if process.poll() is not None:
                        raise RuntimeError("gateway exited during startup")
                    try:
                        status, payload = request(port, path="/readiness-probe")
                        if status != 404 or payload.get("error", {}).get("code") != "not_found":
                            raise RuntimeError("unexpected readiness response")
                        break
                    except (OSError, http.client.HTTPException):
                        if time.monotonic() >= deadline:
                            raise TimeoutError("gateway did not become ready")
                        time.sleep(0.02)
                yield port
            finally:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
    finally:
        worker.shutdown()
        worker.server_close()
        thread.join(timeout=3)


class GatewayNonstreamIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="distllm-check-")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.binary = Path(cls.temporary.name) / (
            "gateway.exe" if sys.platform == "win32" else "gateway")
        subprocess.run([
            "go", "build", "-o", str(cls.binary), "./cmd/gateway",
        ], cwd=ROOT, env=dict(os.environ, GOTOOLCHAIN="local", GOPROXY="off"),
            check=True, timeout=60, creationflags=HIDDEN)

    def test_normal_completion(self):
        config = MockConfig(ttft_ms=10, token_interval_ms=5, output_tokens=4)
        with running_gateway(self.binary, config) as port:
            status, payload = request(port)
            self.assertEqual(status, 200)
            self.assertEqual(payload["model"], "mock-model")
            self.assertEqual(payload["choices"][0]["message"]["content"],
                             "".join(config.tokens()))
            self.assertEqual(payload["choices"][0]["finish_reason"], "stop")

    def test_worker_503_is_preserved(self):
        with running_gateway(self.binary, MockConfig(failure_mode="http_error")) as port:
            status, payload = request(port)
            self.assertEqual(status, 503)
            self.assertEqual(payload["error"]["code"], "injected_failure")

    def test_worker_timeout_becomes_504(self):
        config = MockConfig(ttft_ms=300, token_interval_ms=0)
        with running_gateway(self.binary, config, timeout="50ms") as port:
            status, payload = request(port)
            self.assertEqual(status, 504)
            self.assertEqual(payload["error"]["code"], "upstream_timeout")

    def test_stream_success_and_truncation(self):
        for mode, expected in (("none", "success"), ("truncate_stream", "truncated")):
            with self.subTest(mode=mode):
                config = MockConfig(ttft_ms=10, token_interval_ms=5,
                                    failure_mode=mode, fail_after_tokens=1)
                with running_gateway(self.binary, config) as port:
                    result = run_request(
                        f"http://127.0.0.1:{port}{PATH}",
                        {"model": "mock-model", "messages": [
                            {"role": "user", "content": "integration check"}], "stream": True},
                    )
                    self.assertEqual(result["http_status"], 200)
                    self.assertEqual(result["status"], expected)

    def test_stream_worker_503_is_preserved(self):
        with running_gateway(self.binary, MockConfig(failure_mode="http_error")) as port:
            status, payload = request(port, stream=True)
            self.assertEqual(status, 503)
            self.assertEqual(payload["error"]["code"], "injected_failure")


if __name__ == "__main__":
    unittest.main()
