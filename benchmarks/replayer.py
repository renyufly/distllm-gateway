"""Sequential mock trace replayer; complete replay_requests as the learning task."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

if __package__:
    from .client import run_request
else:
    from client import run_request


STATUSES = ("success", "http_error", "truncated", "timeout", "cancelled",
            "transport_error", "protocol_error")
MAX_TRACE_BYTES = 16 * 1024 * 1024
MAX_LINE_BYTES = 64 * 1024
WORKER_NUMERIC_LIMITS = {"ttft_ms": (0, 5000), "token_interval_ms": (0, 5000),
                         "output_tokens": (1, 128), "capacity": (1, 1024),
                         "fail_after_tokens": (1, 128)}


def _reject_constant(value):
    raise ValueError("non-finite JSON numbers are unsupported")


def _json(raw):
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise ValueError("invalid JSON record") from error


def load_trace(trace_path):
    """Validate the entire bounded trace before output creation or HTTP traffic."""
    with Path(trace_path).open("rb") as source:
        raw = source.read(MAX_TRACE_BYTES + 1)
    if not raw or len(raw) > MAX_TRACE_BYTES:
        raise ValueError("trace must contain 1..16 MiB of data")
    lines = raw.splitlines()
    if len(lines) > 10001 or any(len(line) > MAX_LINE_BYTES for line in lines):
        raise ValueError("trace record count or line size exceeds limit")
    records = [_json(line) for line in lines]
    meta = records[0]
    if (not isinstance(meta, dict) or meta.get("type") != "metadata"
            or type(meta.get("schema_version")) is not int or meta["schema_version"] != 1
            or type(meta.get("request_count")) is not int
            or not 1 <= meta["request_count"] <= 10000):
        raise ValueError("unsupported trace metadata")
    requests = records[1:]
    if len(requests) != meta["request_count"]:
        raise ValueError("trace count does not match metadata")
    identifiers = set()
    previous_offset = 0
    for row in requests:
        if not isinstance(row, dict) or row.get("type") != "request":
            raise ValueError("expected a request record")
        identifier = row.get("trace_request_id")
        if (not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", identifier)
                or identifier in identifiers):
            raise ValueError("trace request IDs must be bounded and unique")
        identifiers.add(identifier)
        offset = row.get("arrival_offset_ms")
        if (type(offset) not in (int, float) or not math.isfinite(offset)
                or offset < previous_offset):
            raise ValueError("planned offsets must be finite, nonnegative and ordered")
        previous_offset = offset
        payload = row.get("payload")
        if (not isinstance(payload, dict) or set(payload) - {"model", "messages", "stream"}
                or not isinstance(payload.get("model"), str) or not payload["model"]
                or type(payload.get("stream", False)) is not bool):
            raise ValueError("unsupported request payload")
        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ValueError("messages must be a nonempty list")
        for message in messages:
            if (not isinstance(message, dict) or set(message) != {"role", "content"}
                    or message["role"] not in ("system", "user", "assistant")
                    or not isinstance(message["content"], str)):
                raise ValueError("unsupported text message")
        if len(json.dumps(payload, ensure_ascii=True).encode("utf-8")) > 16 * 1024:
            raise ValueError("payload exceeds mock worker body limit")
    return meta, requests, hashlib.sha256(raw).hexdigest()


def write_record(output, record):
    """Flush one bounded result; a crashed run must not pretend to be complete."""
    output.write(json.dumps(record, ensure_ascii=True, allow_nan=False) + "\n")
    output.flush()


def replay_requests(requests, endpoint, output, started, *, read_timeout_s, cancel_after_tokens):
    """User task: run_request once per row, write results, return status counts.

    Counts must include every STATUSES key. Each result record contains type,
    trace_request_id, planned_arrival_offset_ms, actual_start_offset_ms,
    actual_end_offset_ms and measurement (the unchanged run_request result).
    Offsets use time.monotonic() relative to started, multiplied by 1000.
    Never sleep for arrival_offset_ms, retry failures, or write raw payloads.
    """
    # 所有终态都从 0 开始计数。
    counts = {status: 0 for status in STATUSES}
    for row in requests:
        # 相对于本次重放起点的实际开始时间。
        actual_start_offset_ms = (time.monotonic() - started) * 1000

        # 复用 单请求客户端，保留其完整测量结果。
        measurement = run_request(
            endpoint,
            row["payload"],
            read_timeout_s=read_timeout_s,
            cancel_after_tokens=cancel_after_tokens,
        )

        actual_end_offset_ms = (time.monotonic() - started) * 1000

        # 每个请求都写一条记录，成功或失败均保留。
        write_record(output, {
            "type": "result",
            "trace_request_id": row["trace_request_id"],
            "planned_arrival_offset_ms": row["arrival_offset_ms"],
            "actual_start_offset_ms": actual_start_offset_ms,
            "actual_end_offset_ms": actual_end_offset_ms,
            "measurement": measurement,
        })

        counts[measurement["status"]] += 1

    # 等全部请求执行完再返回。
    return counts

def _validate_options(endpoint, read_timeout_s, cancel_after_tokens, worker_config):
    url = urlsplit(endpoint)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.password is not None or url.fragment):
        raise ValueError("invalid completion endpoint")
    _ = url.port
    if (type(read_timeout_s) not in (int, float) or not math.isfinite(read_timeout_s)
            or read_timeout_s <= 0):
        raise ValueError("read timeout must be positive and finite")
    if cancel_after_tokens is not None and (type(cancel_after_tokens) is not int or cancel_after_tokens < 1):
        raise ValueError("cancel count must be a positive integer")
    if worker_config is not None:
        if (not isinstance(worker_config, dict)
                or set(worker_config) != set(WORKER_NUMERIC_LIMITS) | {"failure_mode"}):
            raise ValueError("supply exactly the six public mock configuration fields")
        for key, (lower, upper) in WORKER_NUMERIC_LIMITS.items():
            value = worker_config[key]
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError("invalid declared mock configuration")
        if worker_config["failure_mode"] not in ("none", "http_error", "truncate_stream"):
            raise ValueError("invalid declared mock fault mode")


def replay_sequential(trace_path, endpoint, output_path, *, read_timeout_s=5.0,
                      cancel_after_tokens=None, worker_config=None):
    _validate_options(endpoint, read_timeout_s, cancel_after_tokens, worker_config)
    metadata, requests, trace_hash = load_trace(trace_path)
    if cancel_after_tokens is not None and any(not row["payload"].get("stream", False) for row in requests):
        raise ValueError("explicit token cancellation needs streaming requests")
    with Path(output_path).open("x", encoding="utf-8", newline="\n") as output:
        write_record(output, {
            "type": "run_metadata", "schema_version": 1,
            "mode": "sequential_closed_loop", "concurrency": 1,
            "planned_arrivals_used": False, "warmup_requests": 0,
            "trace_sha256": trace_hash,
            "endpoint_id": hashlib.sha256(endpoint.encode("utf-8")).hexdigest(),
            "read_timeout_s": read_timeout_s, "timeout_kind": "socket_io",
            "cancel_after_tokens": cancel_after_tokens,
            "worker_config": worker_config,
            "worker_config_source": "caller_supplied_unverified" if worker_config is not None else "not_recorded",
            "trace_metadata": {key: metadata[key] for key in (
                "schema_version", "generator", "python_version", "seed", "request_count", "interval_ms",
                "requested_shared_ratio", "realized_shared_ratio", "prefix_unit", "tokenizer") if key in metadata},
        })
        started = time.monotonic()
        counts = replay_requests(requests, endpoint, output, started,
                                 read_timeout_s=read_timeout_s, cancel_after_tokens=cancel_after_tokens)
        if (not isinstance(counts, dict) or set(counts) != set(STATUSES)
                or any(type(value) is not int or value < 0 for value in counts.values())
                or sum(counts.values()) != len(requests)):
            raise ValueError("replay loop did not account for every request")
        summary = {"type": "run_summary", "requested_requests": len(requests),
                   "completed_requests": sum(counts.values()), "counts": counts,
                   "elapsed_ms": (time.monotonic() - started) * 1000}
        write_record(output, summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--output", required=True, help="New results JSONL; existing files are refused")
    parser.add_argument("--read-timeout", type=float, default=5.0)
    parser.add_argument("--cancel-after-tokens", type=int)
    parser.add_argument("--worker-config", help="JSON file with six public mock configuration fields")
    args = parser.parse_args()
    try:
        worker_config = None
        if args.worker_config:
            with Path(args.worker_config).open("rb") as source:
                raw = source.read(MAX_LINE_BYTES + 1)
            if len(raw) > MAX_LINE_BYTES:
                raise ValueError("configuration file too large")
            worker_config = _json(raw)
        summary = replay_sequential(args.trace, args.endpoint, args.output,
                                    read_timeout_s=args.read_timeout,
                                    cancel_after_tokens=args.cancel_after_tokens,
                                    worker_config=worker_config)
    except NotImplementedError:
        parser.exit(2, "Replay loop is not implemented; results may contain metadata only.\n")
    except (OSError, ValueError):
        parser.error("invalid trace/options, unavailable output, or incomplete replay")
    print(json.dumps(summary, ensure_ascii=True, allow_nan=False))
    return 0 if summary["counts"]["success"] == summary["completed_requests"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
