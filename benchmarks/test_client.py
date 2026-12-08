"""Single-request client acceptance. Run from repository root with unittest."""

from contextlib import contextmanager
import http.client
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

from workers.mock import server
import client


def request_payload(stream=False):
    return {"model": "mock-model", "messages": [{"role": "user", "content": "private-test-input"}],
            "stream": stream}


@contextmanager
def worker(config=None, stream_body=None, ordinary_body=None, disconnect_before_headers=False):
    config = config or server.MockConfig(0, 0, 4)
    finished = threading.Event()

    class ObservedHandler(server.MockHandler):
        def handle_stream(self):
            if stream_body is None:
                return super().handle_stream()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(stream_body)

        def handle_non_stream(self):
            if disconnect_before_headers:
                return  # Actual HTTP connection closes without a response header.
            if ordinary_body is None:
                return super().handle_non_stream()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(ordinary_body)))
            self.end_headers()
            self.wfile.write(ordinary_body)

        def finish(self):
            try:
                super().finish()
            finally:
                finished.set()

    httpd = server.create_server(config)
    httpd.RequestHandlerClass = ObservedHandler
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}/v1/chat/completions"
    finally:
        # A timed-out/cancelled client need not have stopped server sleep yet.
        finished.wait(timeout=2)
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def event(delta, finish_reason=None):
    return ("data: " + json.dumps({
        "id": "fixture", "object": "chat.completion.chunk", "created": 1,
        "model": "mock-model", "choices": [
            {"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }) + "\n\n").encode()


class ClientScaffoldTests(unittest.TestCase):
    def test_ordinary_response_measures_total_only_and_omits_sensitive_content(self):
        with worker() as endpoint:
            result = client.run_request(endpoint, request_payload())
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["http_status"], 200)
        self.assertGreaterEqual(result["elapsed_ms"], 0)
        self.assertIsNone(result["first_content_ms"])
        self.assertIsNone(result["tpot_ms"])
        self.assertIsNone(result["output_tokens"])
        self.assertFalse(result["done_received"])
        self.assertIsNone(result["error_code"])
        self.assertEqual(result["timeout_kind"], "socket_io")
        self.assertNotIn("private-test-input", json.dumps(result))
        self.assertNotIn("mock_0", json.dumps(result))

    def test_http_error_is_classified_before_sse_parsing(self):
        with worker(server.MockConfig(0, 0, 1, failure_mode="http_error")) as endpoint:
            result = client.run_request(endpoint, request_payload(stream=True))
        self.assertEqual(result["status"], "http_error")
        self.assertEqual(result["http_status"], 503)
        self.assertEqual(result["error_code"], "injected_failure")
        self.assertIsNone(result["first_content_ms"])
        self.assertEqual(result["output_tokens"], 0)

    def test_ordinary_header_timeout_is_not_reported_as_success(self):
        with worker(server.MockConfig(300, 0, 1)) as endpoint:
            result = client.run_request(endpoint, request_payload(), read_timeout_s=0.05)
        self.assertEqual(result["status"], "timeout")
        self.assertIsNone(result["http_status"])
        self.assertIsNone(result["first_content_ms"])

    def test_peer_close_before_headers_is_transport_error(self):
        # A local refused connect may instead time out on some Windows setups.
        # Use a real peer EOF to exercise a deterministic transport failure.
        with worker(disconnect_before_headers=True) as endpoint:
            result = client.run_request(endpoint, request_payload())
        self.assertEqual(result["status"], "transport_error")
        self.assertIsNone(result["http_status"])

    def test_bad_ordinary_json_is_protocol_error(self):
        for body in [b"{broken", b"{}", b"[]"]:
            with self.subTest(body=body):
                with worker(ordinary_body=body) as endpoint:
                    result = client.run_request(endpoint, request_payload())
                self.assertEqual(result["status"], "protocol_error")

    def test_invalid_options_are_rejected_before_network(self):
        for value in [0, -1, True, float("nan"), float("inf")]:
            with self.subTest(timeout=value):
                with self.assertRaises(ValueError):
                    client.run_request("http://127.0.0.1:1/x", request_payload(), read_timeout_s=value)
        for value in [0, -1, True, 1.5]:
            with self.subTest(cancel=value):
                with self.assertRaises(ValueError):
                    client.run_request("http://127.0.0.1:1/x", request_payload(stream=True),
                                       cancel_after_tokens=value)

    def test_cli_prints_one_safe_json_result(self):
        with worker() as endpoint, tempfile.TemporaryDirectory() as directory:
            request_file = Path(directory) / "request.json"
            request_file.write_text(json.dumps(request_payload()), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-B", str(Path(client.__file__).resolve()),
                 "--endpoint", endpoint, "--request", str(request_file)],
                capture_output=True, text=True, timeout=3,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertEqual(json.loads(result.stdout)["status"], "success")


class SSEFramingTests(unittest.TestCase):
    def test_parser_handles_comments_crlf_and_multiple_data_lines(self):
        body = io.BytesIO(b": keepalive\r\n\r\nid: 7\r\ndata: hello\r\ndata: world\r\n\r\n")
        self.assertEqual(list(client.iter_sse_data(body)), ["hello\nworld"])

    def test_parser_does_not_dispatch_incomplete_event_at_eof(self):
        self.assertEqual(list(client.iter_sse_data(io.BytesIO(b"data: incomplete\n"))), [])

    def test_parser_limits_event_memory(self):
        body = io.BytesIO(b"data: " + b"x" * (64 * 1024) + b"\n\n")
        with self.assertRaises(client.ProtocolError):
            list(client.iter_sse_data(body))


class SSEClassificationTests(unittest.TestCase):
    def test_success_counts_content_and_measures_ttft_and_tpot(self):
        with worker(server.MockConfig(80, 30, 4)) as endpoint:
            result = client.run_request(endpoint, request_payload(stream=True))
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["output_tokens"], 4)
        self.assertTrue(result["done_received"])
        self.assertGreaterEqual(result["first_content_ms"], 60)
        self.assertGreaterEqual(result["tpot_ms"], 20)
        self.assertEqual(result["token_count_kind"], "mock_content_events")

    def test_http_200_without_done_is_truncated(self):
        config = server.MockConfig(0, 0, 4, failure_mode="truncate_stream", fail_after_tokens=2)
        with worker(config) as endpoint:
            result = client.run_request(endpoint, request_payload(stream=True))
        self.assertEqual(result["status"], "truncated")
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["output_tokens"], 2)
        self.assertFalse(result["done_received"])

    def test_empty_role_and_finish_events_do_not_count_as_tokens(self):
        body = (event({"role": "assistant"}) + event({"content": ""})
                + event({"content": "x"}) + event({}, "stop") + b"data: [DONE]\n\n")
        with worker(stream_body=body) as endpoint:
            result = client.run_request(endpoint, request_payload(stream=True))
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["output_tokens"], 1)
        self.assertIsNone(result["tpot_ms"])

    def test_first_content_read_timeout_preserves_zero_tokens_and_http_status(self):
        with worker(server.MockConfig(300, 0, 1)) as endpoint:
            result = client.run_request(endpoint, request_payload(stream=True), read_timeout_s=0.05)
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["output_tokens"], 0)
        self.assertIsNone(result["first_content_ms"])

    def test_explicit_cancellation_retains_partial_observations(self):
        with worker(server.MockConfig(0, 50, 4)) as endpoint:
            result = client.run_request(endpoint, request_payload(stream=True), cancel_after_tokens=2)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["output_tokens"], 2)
        self.assertFalse(result["done_received"])
        self.assertIsNotNone(result["first_content_ms"])
        self.assertIsNotNone(result["tpot_ms"])

    def test_done_without_finish_and_malformed_events_are_protocol_errors(self):
        bodies = [b"data: [DONE]\n\n", b"data: {broken\n\n", b"data: {}\n\n",
                  event({"content": 123}) + event({}, "stop") + b"data: [DONE]\n\n"]
        for body in bodies:
            with self.subTest(body=body):
                with worker(stream_body=body) as endpoint:
                    result = client.run_request(endpoint, request_payload(stream=True))
                self.assertEqual(result["status"], "protocol_error")


if __name__ == "__main__":
    unittest.main()
