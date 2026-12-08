"""Local-only mock completion worker. No model or real tokenizer is loaded."""

import argparse
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import time
import uuid
import threading


MAX_BODY_BYTES = 16 * 1024
MODEL = "mock-model"


@dataclass(frozen=True)
class MockConfig:
    ttft_ms: int = 200
    token_interval_ms: int = 50
    output_tokens: int = 4
    capacity: int = 2  # 
    failure_mode: str = "none"
    fail_after_tokens: int = 1

    def __post_init__(self):
        for name, upper in [("ttft_ms", 5000), ("token_interval_ms", 5000),
                            ("output_tokens", 128),
                            ("capacity", 1024), ("fail_after_tokens", 128)]:
            value = getattr(self, name)
            lower = 1 if name in ("output_tokens", "capacity", "fail_after_tokens")  else 0
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError(f"{name} must be an integer in {lower}..{upper}")     
        if self.completion_delay_ms > 30000:
            raise ValueError("total simulated completion delay must be <= 30000 ms")
        if self.failure_mode not in ("none","http_error", "truncate_stream"):
            raise ValueError("failure_mode must be 'none' or 'http_error' or 'truncate_stream'.")
        if self.failure_mode == "truncate_stream":
            if self.fail_after_tokens >= self.output_tokens:
               raise ValueError("fail_after_tokens must be less than output_tokens") 


    @property
    def completion_delay_ms(self):
        return self.ttft_ms + (self.output_tokens - 1) * self.token_interval_ms

    def tokens(self):
        """One fixed text fragment per simulated token; not tokenizer output."""
        return tuple(f"mock_{index}" if index == 0 else f" mock_{index}"
                     for index in range(self.output_tokens))


def reject_non_json_constant(value):
    raise ValueError("non-JSON number")


def validate_request(value):
    """Validate the supported subset and return its stream flag."""
    if not isinstance(value, dict) or set(value) - {"model", "messages", "stream"}:
        raise ValueError("expected an object containing only model, messages, stream")
    if value.get("model") != MODEL:
        raise ValueError("model must be mock-model")
    messages = value.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages must be a non-empty list")
    for message in messages:
        if (not isinstance(message, dict) or set(message) != {"role", "content"}
                or message["role"] not in ("system", "user", "assistant")
                or not isinstance(message["content"], str)):
            raise ValueError("messages must contain only role and plain text content")
    stream = value.get("stream", False)
    if type(stream) is not bool:
        raise ValueError("stream must be a boolean")
    return stream


class MockHandler(BaseHTTPRequestHandler):
    # HTTP/1.0 + explicit close avoids ambiguous framing in this teaching worker.
    protocol_version = "HTTP/1.0"

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, format, *args):
        # Default access logging can contain untrusted URLs. No prompt/body logs.
        pass

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode("utf-8")
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def send_problem(self, status, code, message):
        self.send_json(status, {"error": {"type": "mock_worker_error",
                                         "code": code, "message": message}})

    def do_POST(self):
        try:
            self.handle_completion()
        except OSError:
            # A disconnected client must not trigger a second HTTP response.
            self.close_connection = True

    def handle_completion(self):
        if self.path != "/v1/chat/completions":
            self.send_problem(404, "not_found", "unknown endpoint")
            return
        
        if self.headers.get_all("Transfer-Encoding"):
            self.send_problem(400, "unsupported_transfer_encoding", "Transfer-Encoding is unsupported")
            return
        
        lengths = self.headers.get_all("Content-Length", [])
        if not lengths:
            self.send_problem(411, "length_required", "Content-Length is required")
            return
        if (len(lengths) != 1 or not lengths[0].isascii()
                or not lengths[0].isdigit() or len(lengths[0]) > 20):
            self.send_problem(400, "invalid_length", "invalid Content-Length")
            return
        size = int(lengths[0])
        if size > MAX_BODY_BYTES:
            self.send_problem(413, "body_too_large", "request body exceeds 16 KiB")
            return
        if self.headers.get_content_type() != "application/json":
            self.send_problem(415, "unsupported_media_type", "Content-Type must be application/json")
            return
        try:
            raw = self.rfile.read(size)
        except TimeoutError:
            self.send_problem(408, "body_timeout", "request body read timed out")
            return
        if len(raw) != size:
            self.send_problem(400, "incomplete_body", "incomplete request body")
            return
        try:
            payload = json.loads(raw.decode("utf-8"), parse_constant=reject_non_json_constant)
            stream = validate_request(payload)
        except (ValueError, RecursionError):
            self.send_problem(400, "invalid_request", "invalid JSON or unsupported request fields")
            return
        ''' 完成全部 JSON/字段校验 '''
        if not stream and self.server.config.failure_mode == "truncate_stream":
            self.send_problem(400, "stream_required", "stream mode is required")
            return

        if not self.server.generation_slots.acquire(blocking=False):
            self.send_problem(429, "worker_overloaded", "worker_overloaded")
            return
        try:
            config = self.server.config
            ''' 判断 failure_mode '''
            if config.failure_mode == "http_error":
                self.send_problem(503, "injected_failure", "configured mock worker failure")
                return
            else: 
                if stream:
                    '''逐段发送 SSE 响应 '''
                    self.handle_stream()
                    return
                else:
                    ''' 普通响应 '''
                    self.handle_non_stream()
                
        finally:
            self.server.generation_slots.release()

    def handle_non_stream(self):
        config = self.server.config
        time.sleep(config.completion_delay_ms / 1000)
        self.send_json(200, {
            "id": "chatcmpl-mock-" + uuid.uuid4().hex,
            "object": "chat.completion",
            "created": int(time.time()),
            "model": MODEL,
            "choices": [{"index": 0,
                            "message": {"role": "assistant", "content": "".join(config.tokens())},
                            "finish_reason": "stop"}],
        })

    def handle_stream(self):
        """Send validated completion as timed SSE events, then one DONE marker."""
        # 请求已经校验完成，现在开始逐段发送 SSE 响应
        config = self.server.config
        # 同一条流中的所有 JSON 事件共用这个 request_id 和 created
        request_id = "chatcmpl-mock-" + uuid.uuid4().hex
        created = int(time.time())
        # 发送一次响应头 (不代表已经输出内容)
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.flush()

        def send_event(payload):
            # 发送 SSE JSON 事件
            data = json.dumps(payload, ensure_ascii=True, allow_nan=False)
            self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
            self.wfile.flush() # 排出本地写缓冲

        for index, fragment in enumerate(config.tokens()):
            # config.tokens() 只返回 ("mock_0", " mock_1", " mock_2", " mock_3")
            # enumerate() 会为每个元素附加从 0 开始的序号
            # index 区分首段与后续片段
            if index == 0:
                ''' 模拟等待 TTFT 时间然后返回结果'''
                time.sleep( config.ttft_ms / 1000)
            else:
                time.sleep(config.token_interval_ms / 1000)

            send_event({
                "id": request_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": MODEL,
                "choices": [{
                    "index": 0,
                    "delta": {"content": fragment},
                    "finish_reason": None,
                }],
            })

            ''' '''
            if config.failure_mode == "truncate_stream" and (index+1) >= config.fail_after_tokens:
                return


        # 发送结束事件
        send_event({
            "id": request_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": MODEL,
            "choices": [{
                "index": 0,
                "delta": {},
                "finish_reason": "stop",
            }],
        }) 

        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()   
        



class MockHTTPServer(ThreadingHTTPServer):
    def __init__(self, config, port):
        self.config = config
        super().__init__(("127.0.0.1", port), MockHandler)
        
        self.generation_slots = threading.BoundedSemaphore(config.capacity)


def create_server(config, port=0):
    """Bind a local server; caller owns serve_forever/shutdown/server_close."""
    return MockHTTPServer(config, port)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--ttft-ms", type=int, default=200)
    parser.add_argument("--token-interval-ms", type=int, default=50)
    parser.add_argument("--output-tokens", type=int, default=4)

    parser.add_argument("--capacity", type=int, default=2)
    parser.add_argument("--failure-mode", type=str, choices=("none", "http_error", "truncate_stream"), default="none")
    parser.add_argument("--fail-after-tokens", type=int, default=1)
    args = parser.parse_args()

    try:
        config = MockConfig(
            args.ttft_ms,
            args.token_interval_ms,
            args.output_tokens,
            args.capacity,
            failure_mode=args.failure_mode,
            fail_after_tokens=args.fail_after_tokens,
        )
        
        if not 0 <= args.port <= 65535:
            raise ValueError("port must be in 0..65535 (0 selects a free port)")
    
    except ValueError as error:
        parser.error(str(error))
    
    with create_server(config, args.port) as httpd:
        print(f"Mock worker (no model): http://127.0.0.1:{httpd.server_port}", flush=True)
        try:
            httpd.serve_forever()  
        except KeyboardInterrupt:
            pass

if __name__ == "__main__":
    main()
