"""HTTP contract tests. Run from repo root with unittest discover."""

import http.client
import json
import threading
import time
import unittest

import server


def read_sse_events(response):
    """Parse this mock's data-only SSE events, recording complete-event arrival."""
    events = []
    data = []
    while line := response.readline():
        if line == b"\n":
            if not data:
                raise AssertionError("unexpected empty event")
            events.append((b"\n".join(data).decode("utf-8"), time.monotonic()))
            data = []
        elif line.startswith(b"data: ") and line.endswith(b"\n"):
            data.append(line[6:-1])
        else:
            raise AssertionError(f"unexpected SSE line: {line!r}")
    if data:
        raise AssertionError("stream ended without an event boundary")
    return events


class WorkerHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.create_server(server.MockConfig(0, 0, 3))
        cls.thread = threading.Thread(
            target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.02}
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=2)

    def request(self, body, headers=None, path="/v1/chat/completions"):
        connection = http.client.HTTPConnection(*self.httpd.server_address, timeout=2)
        self.addCleanup(connection.close)
        connection.request(
            "POST", path, body,
            headers=headers if headers is not None else {"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()

    def valid_request(self, **overrides):
        return json.dumps({
            "model": "mock-model",
            "messages": [{"role": "user", "content": "sensitive-example"}],
            **overrides,
        }).encode()

    def test_completion_has_fixed_content_and_distinct_ids(self):
        ids = set()
        for _ in range(2):
            status, headers, body = self.request(self.valid_request())
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
            self.assertEqual(int(headers["Content-Length"]), len(body))
            result = json.loads(body)
            self.assertEqual(result["object"], "chat.completion")
            self.assertEqual(result["model"], "mock-model")
            self.assertEqual(result["choices"], [{
                "index": 0,
                "message": {"role": "assistant", "content": "mock_0 mock_1 mock_2"},
                "finish_reason": "stop",
            }])
            self.assertNotIn("sensitive-example", body.decode())
            self.assertNotIn("usage", result)
            ids.add(result["id"])
        self.assertEqual(len(ids), 2)

    def test_stream_matches_completion_and_has_one_terminal_marker(self):
        status, headers, body = self.request(self.valid_request(stream=True))
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "text/event-stream")
        self.assertNotIn("Content-Length", headers)
        self.assertEqual(headers["Cache-Control"], "no-cache")
        # Inspect actual framing, not just HTTP status or JSON substring matches.
        self.assertTrue(body.endswith(b"data: [DONE]\n\n"))
        frames = body.split(b"\n\n")
        self.assertEqual(frames.pop(), b"")
        self.assertEqual(frames[-1], b"data: [DONE]")
        self.assertEqual(frames.count(b"data: [DONE]"), 1)
        self.assertEqual(len(frames), 5)  # 3 content, 1 finish, 1 DONE.
        events = []
        for frame in frames[:-1]:
            self.assertTrue(frame.startswith(b"data: "))
            events.append(json.loads(frame[6:]))
        self.assertEqual(len({event["id"] for event in events}), 1)
        self.assertEqual(len({event["created"] for event in events}), 1)
        for event in events:
            self.assertTrue(event["id"].startswith("chatcmpl-mock-"))
            self.assertIsInstance(event["created"], int)
            self.assertEqual(event["model"], "mock-model")
            self.assertEqual(event["object"], "chat.completion.chunk")
        self.assertEqual([event["choices"] for event in events], [
            [{"index": 0, "delta": {"content": "mock_0"}, "finish_reason": None}],
            [{"index": 0, "delta": {"content": " mock_1"}, "finish_reason": None}],
            [{"index": 0, "delta": {"content": " mock_2"}, "finish_reason": None}],
            [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        ])
        status, _, normal_body = self.request(self.valid_request(stream=False))
        self.assertEqual(status, 200)
        content = "".join(event["choices"][0]["delta"]["content"] for event in events[:-1])
        self.assertEqual(content, json.loads(normal_body)["choices"][0]["message"]["content"])

    def test_rejects_invalid_json_and_request_shapes(self):
        invalid = [b'{', b'[]', b'null', b'\xff', b'{"model": NaN}',
                   self.valid_request(model="other"),
                   self.valid_request(messages=[]),
                   self.valid_request(messages=[{"role": "user", "content": []}]),
                   self.valid_request(messages=[{"role": "tool", "content": "x"}]),
                   self.valid_request(messages=[{"role": "user", "content": "x", "name": "x"}]),
                   self.valid_request(stream="false"),
                   self.valid_request(temperature=0.5)]
        for body in invalid:
            with self.subTest(body=body):
                status, _, response = self.request(body)
                self.assertEqual(status, 400)
                self.assertIn("error", json.loads(response))
                self.assertNotIn(b'sensitive-example', response)

    def test_rejects_wrong_content_type_and_oversized_body(self):
        status, _, _ = self.request(self.valid_request(), {"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        status, _, _ = self.request(b' ' * (16 * 1024 + 1))
        self.assertEqual(status, 413)

    def test_unknown_path(self):
        status, _, _ = self.request(self.valid_request(), path="/missing")
        self.assertEqual(status, 404)

    def test_rejects_ambiguous_or_missing_framing(self):
        cases = [([], 411),
                 ([("Content-Length", "-1")], 400),
                 ([("Content-Length", "wat")], 400),
                 ([("Content-Length", "0"), ("Content-Length", "0")], 400),
                 ([("Transfer-Encoding", "chunked")], 400)]
        for framing, expected in cases:
            with self.subTest(framing=framing):
                connection = http.client.HTTPConnection(*self.httpd.server_address, timeout=2)
                try:
                    connection.putrequest("POST", "/v1/chat/completions")
                    connection.putheader("Content-Type", "application/json")
                    for key, value in framing:
                        connection.putheader(key, value)
                    connection.endheaders()
                    response = connection.getresponse()
                    self.assertEqual(response.status, expected)
                    response.read()
                finally:
                    connection.close()


class ConfigAndDelayTests(unittest.TestCase):
    def test_invalid_config_is_rejected(self):
        for values in [(-1, 0, 1), (5001, 0, 1), (0, -1, 1), (0, 5001, 1),
                       (0, 0, 0), (0, 0, 129), (True, 0, 1), (0, 0, 1.5),
                       (5000, 5000, 8)]:
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    server.MockConfig(*values)

    def test_non_stream_waits_for_simulated_completion(self):
        httpd = server.create_server(server.MockConfig(60, 30, 3))
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        connection = http.client.HTTPConnection(*httpd.server_address, timeout=2)
        try:
            started = time.monotonic()
            connection.request("POST", "/v1/chat/completions", json.dumps({
                "model": "mock-model", "messages": [{"role": "user", "content": "hi"}],
            }), {"Content-Type": "application/json"})
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 200)
            self.assertGreaterEqual(time.monotonic() - started, 0.11)
        finally:
            connection.close()
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)

    def test_stream_delivers_content_incrementally_after_configured_waits(self):
        httpd = server.create_server(server.MockConfig(200, 200, 3))
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        connection = http.client.HTTPConnection(*httpd.server_address, timeout=3)
        try:
            started = time.monotonic()
            connection.request("POST", "/v1/chat/completions", json.dumps({
                "model": "mock-model", "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
            }), {"Content-Type": "application/json"})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            events = read_sse_events(response)
            self.assertEqual(events[-1][0], "[DONE]")
            chunks = [(json.loads(data), at) for data, at in events[:-1]]
            contents = [(chunk["choices"][0]["delta"]["content"], at)
                        for chunk, at in chunks if chunk["choices"][0]["delta"].get("content")]
            self.assertEqual([content for content, _ in contents], ["mock_0", " mock_1", " mock_2"])
            self.assertGreaterEqual(contents[0][1] - started, 0.18)
            gaps = [contents[i][1] - contents[i - 1][1] for i in range(1, len(contents))]
            # Buffered whole-response delivery would collapse these gaps to ~0.
            for gap in gaps:
                self.assertGreaterEqual(gap, 0.18)
            print("\nSSE timing probe (ms): " + json.dumps({
                "first_content": round((contents[0][1] - started) * 1000, 1),
                "content_intervals": [round(gap * 1000, 1) for gap in gaps],
            }))
        finally:
            connection.close()
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)

    def test_single_token_stream_still_has_finish_and_done(self):
        httpd = server.create_server(server.MockConfig(0, 0, 1))
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        connection = http.client.HTTPConnection(*httpd.server_address, timeout=2)
        try:
            connection.request("POST", "/v1/chat/completions", json.dumps({
                "model": "mock-model", "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
            }), {"Content-Type": "application/json"})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            events = read_sse_events(response)
            self.assertEqual(len(events), 3)
            self.assertEqual(json.loads(events[0][0])["choices"][0]["delta"], {"content": "mock_0"})
            self.assertEqual(json.loads(events[1][0])["choices"], [
                {"index": 0, "delta": {}, "finish_reason": "stop"}])
            self.assertEqual(events[2][0], "[DONE]")
        finally:
            connection.close()
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
