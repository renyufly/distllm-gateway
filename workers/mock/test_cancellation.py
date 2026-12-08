"""Observe real client timeout/close and eventual mock capacity recovery.

No socket or production sleep is mocked. These tests do not promise immediate
cancellation: the synchronous worker may notice closure only on a later write.
"""

from contextlib import contextmanager
import http.client
import json
import socket
import threading
import time
import unittest

import server


class RequestObservation:
    def __init__(self):
        self.lock = threading.Lock()
        self.assigned = False
        self.entered = threading.Event()
        self.finished = threading.Event()
        self.finished_at = None
        self.write_error_at = None


@contextmanager
def observed_worker(config):
    observation = RequestObservation()

    class ObservedHandler(server.MockHandler):
        watch_first_request = False

        def do_POST(self):
            with observation.lock:
                if not observation.assigned:
                    observation.assigned = True
                    self.watch_first_request = True
            super().do_POST()

        def observe_generation(self, generate):
            if self.watch_first_request:
                observation.entered.set()
            try:
                generate()
            except OSError:
                if self.watch_first_request:
                    observation.write_error_at = time.monotonic()
                raise  # Keep the real do_POST error handling and finally path.

        def handle_stream(self):
            self.observe_generation(super().handle_stream)

        def handle_non_stream(self):
            self.observe_generation(super().handle_non_stream)

        def finish(self):
            try:
                super().finish()
            finally:
                if self.watch_first_request:
                    # The production handle_completion finally has already run.
                    observation.finished_at = time.monotonic()
                    observation.finished.set()

    httpd = server.create_server(config)
    httpd.RequestHandlerClass = ObservedHandler
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    try:
        yield httpd, observation
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)
        if thread.is_alive():
            raise AssertionError("cancellation-test server did not stop")


def open_raw_request(httpd, stream):
    """Keep socket ownership so the test can set a read timeout and close it."""
    body = json.dumps({"model": "mock-model", "messages": [{"role": "user", "content": "test"}],
                       "stream": stream}).encode()
    sock = socket.create_connection(httpd.server_address, timeout=2)
    try:
        header = ("POST /v1/chat/completions HTTP/1.0\r\n"
                  "Host: 127.0.0.1\r\nContent-Type: application/json\r\n"
                  f"Content-Length: {len(body)}\r\n\r\n").encode("ascii")
        sock.sendall(header + body)
        return sock, http.client.HTTPResponse(sock)
    except BaseException:
        sock.close()
        raise


class ClientCancellationTests(unittest.TestCase):
    def assert_recovery(self, httpd, observation, closed_at, scenario):
        self.assertTrue(observation.finished.wait(timeout=2), "cancelled request did not finish")
        connection = http.client.HTTPConnection(*httpd.server_address, timeout=2)
        try:
            connection.request("POST", "/v1/chat/completions", json.dumps({
                "model": "mock-model", "messages": [{"role": "user", "content": "next"}],
                "stream": False,
            }), {"Content-Type": "application/json"})
            response = connection.getresponse()
            body = response.read()
            self.assertEqual(response.status, 200, "next request could not acquire capacity")
            self.assertEqual(json.loads(body)["object"], "chat.completion")
        finally:
            connection.close()
        print("\nClient cancellation probe: " + json.dumps({
            "scenario": scenario,
            "handler_finish_after_close_ms": round((observation.finished_at - closed_at) * 1000, 1),
            "write_error_observed": observation.write_error_at is not None,
        }))

    def test_sse_read_timeout_before_first_content_eventually_releases_slot(self):
        with observed_worker(server.MockConfig(300, 50, 2, capacity=1)) as (httpd, observation):
            sock, response = open_raw_request(httpd, stream=True)
            try:
                response.begin()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Content-Type"), "text/event-stream")
                self.assertTrue(observation.entered.wait(timeout=2))
                sock.settimeout(0.05)
                with self.assertRaises(TimeoutError):
                    response.readline()
            finally:
                closed_at = time.monotonic()
                response.close()
                sock.close()
            self.assert_recovery(httpd, observation, closed_at, "sse_first_content_timeout")

    def test_client_close_after_first_content_eventually_releases_slot(self):
        with observed_worker(server.MockConfig(0, 100, 4, capacity=1)) as (httpd, observation):
            sock, response = open_raw_request(httpd, stream=True)
            try:
                response.begin()
                self.assertEqual(response.status, 200)
                line = response.readline()
                self.assertTrue(line.startswith(b"data: "))
                self.assertEqual(json.loads(line[6:])["choices"][0]["delta"], {"content": "mock_0"})
                self.assertEqual(response.readline(), b"\n")
                # This is an explicit client close, not server-injected truncation.
            finally:
                closed_at = time.monotonic()
                response.close()
                sock.close()
            self.assert_recovery(httpd, observation, closed_at, "explicit_close_after_first_content")

    def test_non_stream_header_timeout_eventually_releases_slot(self):
        with observed_worker(server.MockConfig(300, 0, 1, capacity=1)) as (httpd, observation):
            sock, response = open_raw_request(httpd, stream=False)
            try:
                self.assertTrue(observation.entered.wait(timeout=2))
                sock.settimeout(0.05)
                with self.assertRaises(TimeoutError):
                    response.begin()
            finally:
                closed_at = time.monotonic()
                response.close()
                sock.close()
            self.assert_recovery(httpd, observation, closed_at, "non_stream_response_timeout")


if __name__ == "__main__":
    unittest.main()
