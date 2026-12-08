"""Single-request mock measurement client with bounded HTTP/SSE observations."""

import argparse
import http.client
import json
import math
import time
from urllib.parse import urlsplit
import uuid


MAX_RESPONSE_BYTES = 1024 * 1024
MAX_EVENT_BYTES = 64 * 1024
SAFE_ERROR_CODES = {"injected_failure", "worker_overloaded", "invalid_request", "stream_required",
                    "body_too_large", "length_required", "unsupported_media_type", "not_found"}


class ProtocolError(Exception):
    """Malformed or oversized response; report a fixed, non-sensitive reason."""


def iter_sse_data(response):
    """Yield complete data events with bounded memory; discard unfinished EOF data."""
    data = []
    event_size = 0
    total_size = 0
    while True:
        line = response.readline(MAX_EVENT_BYTES + 1)
        if not line:
            return
        event_size += len(line)
        total_size += len(line)
        if event_size > MAX_EVENT_BYTES or total_size > MAX_RESPONSE_BYTES:
            raise ProtocolError("response_limit")
        # A non-terminated last line cannot complete an SSE event.
        if not line.endswith(b"\n"):
            return
        line = line[:-1]
        if line.endswith(b"\r"):
            line = line[:-1]
        if not line:
            if data:
                yield b"\n".join(data).decode("utf-8")
            data = []
            event_size = 0
        elif line.startswith(b"data:"):
            value = line[5:]
            data.append(value[1:] if value.startswith(b" ") else value)
        # SSE comments, id/event/retry and unknown fields do not contain content.


def consume_sse(response, result, started, cancel_after_tokens):
    """Classify events and update measurements in-place.

    Iterate iter_sse_data(response); count only nonempty delta.content strings.
    Measure on receipt with time.monotonic(), not worker-created timestamps.
    Require a valid finish event before DONE; EOF without DONE is truncated.
    Return immediately when requested cancellation threshold is reached.
    Update partial measurements as events arrive so timeout retains them.
    Do not close connections here: run_request owns their finally cleanup.
    """
    ''' 读取一条 SSE 响应流，统计收到的内容，并判断请求最终是成功、截断还是主动取消 '''
    finish_seen = False # 是否收到过生成结束事件

    for data in iter_sse_data(response):
        if data == "[DONE]":
            result["done_received"] = True
            if not finish_seen:
                # 没有生成结束事件就收到 [DONE]，视为协议错误
                raise ProtocolError("done_without_finish")
            result.update(status="success", error_code=None)
            return

        # 解析并校验内容事件。
        chunk = _decode_json(data.encode("utf-8"))
        if (
            not isinstance(chunk, dict)
            or chunk.get("object") != "chat.completion.chunk"
        ):
            raise ProtocolError("invalid_chunk")

        choices = chunk.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise ProtocolError("invalid_choices")

        choice = choices[0]
        if (
            not isinstance(choice, dict)
            or type(choice.get("index")) is not int
            or choice["index"] != 0
        ):
            raise ProtocolError("invalid_choice")

        delta = choice.get("delta")
        reason = choice.get("finish_reason")

        if (
            not isinstance(delta, dict)
            or reason not in (None, "stop", "length", "content_filter")
        ):
            raise ProtocolError("invalid_delta_or_finish")

        if finish_seen:
            raise ProtocolError("event_after_finish")
        if "role" in delta and delta["role"] != "assistant":
            raise ProtocolError("invalid_role")
        if "content" in delta and not isinstance(delta["content"], str):
            raise ProtocolError("invalid_content")

        # 只有非空内容才计为本 mock 的模拟 token。
        content = delta.get("content", "")
        if content:
            # 记录首内容时间和 TPOT
            now_ms = (time.monotonic() - started) * 1000
            result["output_tokens"] += 1

            if result["first_content_ms"] is None:
                result["first_content_ms"] = now_ms

            count = result["output_tokens"]
            if count >= 2:
                result["tpot_ms"] = (
                    (now_ms - result["first_content_ms"]) / (count - 1)
                )

        # 收到生成结束事件，但仍需继续等 [DONE]。
        if reason is not None:
            finish_seen = True

        # 客户端按设置主动停止。
        if (
            content
            and cancel_after_tokens is not None
            and result["output_tokens"] >= cancel_after_tokens
        ):
            result.update(
                status="cancelled",
                error_code="client_cancelled",
            )
            return

    # 连接结束了，但没有走到合法 [DONE] 的成功路径，所以判为截断
    result.update(status="truncated", error_code="missing_done")
    
    
    

def _reject_json_constant(value):
    raise ProtocolError("invalid_json")


def _decode_json(raw):
    return json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)


def _validate_completion(value):
    if not isinstance(value, dict) or value.get("object") != "chat.completion":
        raise ProtocolError("invalid_completion")
    choices = value.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ProtocolError("invalid_completion")
    choice = choices[0]
    message = choice.get("message")
    if (choice.get("index") != 0 or not isinstance(message, dict)
            or message.get("role") != "assistant" or not isinstance(message.get("content"), str)
            or choice.get("finish_reason") not in ("stop", "length", "content_filter")):
        raise ProtocolError("invalid_completion")


def run_request(endpoint, payload, *, read_timeout_s=5.0, cancel_after_tokens=None):
    """Return safe observations; socket timeout is not an end-to-end deadline.

    Ordinary responses expose total latency only. SSE measures first content
    and mock content-event intervals; these are not real tokenizer counts.
    """
    if (type(read_timeout_s) not in (int, float) or not math.isfinite(read_timeout_s)
            or read_timeout_s <= 0):
        raise ValueError("read_timeout_s must be positive and finite")
    if not isinstance(payload, dict) or type(payload.get("stream", False)) is not bool:
        raise ValueError("payload must be an object with a boolean stream flag")
    stream = payload.get("stream", False)
    if cancel_after_tokens is not None:
        if type(cancel_after_tokens) is not int or cancel_after_tokens < 1 or not stream:
            raise ValueError("cancellation needs a positive integer count and stream=true")
    url = urlsplit(endpoint)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.password is not None or url.fragment):
        raise ValueError("endpoint must be an HTTP(S) URL without credentials or fragment")
    port = url.port  # Invalid ports are input errors, not transport failures.
    try:
        body = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("payload must be JSON serializable") from error
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("request exceeds 1 MiB")
    connection_type = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    connection = connection_type(url.hostname, port=port, timeout=read_timeout_s)
    path = (url.path or "/") + ("?" + url.query if url.query else "")
    result = {
        "request_id": "client-" + uuid.uuid4().hex,
        "status": None, "http_status": None, "elapsed_ms": None,
        "first_content_ms": None, "output_tokens": 0 if stream else None,
        "tpot_ms": None, "done_received": False, "error_code": None,
        "token_count_kind": "mock_content_events", "timeout_kind": "socket_io",
    }
    response = None
    started = time.monotonic()
    try:
        connection.request("POST", path, body=body, headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        result["http_status"] = response.status
        if not 200 <= response.status < 300:
            result.update(status="http_error", error_code="http_status_error")
            # Optional error detail is bounded and limited to known mock codes.
            raw = response.read(MAX_EVENT_BYTES + 1)
            if len(raw) <= MAX_EVENT_BYTES:
                try:
                    value = _decode_json(raw)
                    error = value.get("error") if isinstance(value, dict) else None
                    code = error.get("code") if isinstance(error, dict) else None
                    if isinstance(code, str) and code in SAFE_ERROR_CODES:
                        result["error_code"] = code
                except (ValueError, UnicodeError, ProtocolError):
                    pass
        elif stream:
            media_type = response.getheader("Content-Type", "").split(";")[0].strip().lower()
            if media_type != "text/event-stream":
                raise ProtocolError("unexpected_content_type")
            consume_sse(response, result, started, cancel_after_tokens)
        else:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ProtocolError("response_limit")
            _validate_completion(_decode_json(raw))
            result["status"] = "success"
    except TimeoutError:
        result.update(status="timeout", error_code="socket_timeout")
    except (ProtocolError, ValueError, UnicodeError):
        result.update(status="protocol_error", error_code="invalid_response")
    except (OSError, http.client.HTTPException):
        result.update(status="transport_error", error_code="network_error")
    finally:
        try:
            if response is not None:
                response.close()
        finally:
            connection.close()
            result["elapsed_ms"] = (time.monotonic() - started) * 1000
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True, help="Full completion URL")
    parser.add_argument("--request", required=True, help="JSON request file")
    parser.add_argument("--read-timeout", type=float, default=5.0, help="Socket I/O timeout in seconds")
    parser.add_argument("--cancel-after-tokens", type=int)
    args = parser.parse_args()
    try:
        with open(args.request, "rb") as request_file:
            raw = request_file.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("request limit")
        payload = _decode_json(raw)
        result = run_request(args.endpoint, payload, read_timeout_s=args.read_timeout,
                             cancel_after_tokens=args.cancel_after_tokens)
    except (OSError, ValueError, UnicodeError, ProtocolError):
        parser.error("invalid endpoint, request file, or client options")
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return 0 if result["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
