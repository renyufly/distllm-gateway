"""Generate bounded, reproducible synthetic text requests; sends no HTTP traffic."""

import argparse
from contextlib import nullcontext
import json
import math
from pathlib import Path
import platform
import random
import string
import sys


def generate_trace(*, count=20, seed=42, shared_ratio=0.5, interval_ms=100):
    """Return metadata followed by requests; ratios refer to requests, not tokens."""
    if type(count) is not int or not 1 <= count <= 10000:
        raise ValueError("count must be an integer in 1..10000")
    if type(seed) is not int or not 0 <= seed <= 2**32 - 1:
        raise ValueError("seed must be an integer in 0..4294967295")
    if (type(shared_ratio) not in (int, float) or not math.isfinite(shared_ratio)
            or not 0 <= shared_ratio <= 1):
        raise ValueError("shared_ratio must be finite and in 0..1")
    if (type(interval_ms) not in (int, float) or not math.isfinite(interval_ms)
            or not 0 <= interval_ms <= 3600000):
        raise ValueError("interval_ms must be finite and in 0..3600000")
    shared_ratio = float(shared_ratio)
    interval_ms = float(interval_ms)
    rng = random.Random(seed)
    shared_count = math.floor(count * shared_ratio)
    shared_indices = set(rng.sample(range(count), shared_count))
    common_prefix = "shared-prefix|" * 32

    def records():
        yield {
            "type": "metadata", "schema_version": 1,
            "generator": "distllm-synthetic-text-v1", "python_version": platform.python_version(),
            "seed": seed, "request_count": count, "interval_ms": interval_ms,
            "requested_shared_ratio": shared_ratio, "shared_requests": shared_count,
            "realized_shared_ratio": shared_count / count,
            "prefix_unit": "characters", "shared_prefix_chars": len(common_prefix),
            "tokenizer": None, "workload": "synthetic_text",
        }
        for index in range(count):
            shared = index in shared_indices
            prefix = common_prefix if shared else "".join(
                rng.choices(string.ascii_lowercase, k=len(common_prefix)))
            text = prefix + f"|request={index:06d}|value={rng.getrandbits(32):08x}"
            yield {
                "type": "request", "trace_request_id": f"trace-{index:06d}",
                "arrival_offset_ms": index * interval_ms,
                "shared_prefix_group": "shared" if shared else None,
                "input_chars": len(text),
                "payload": {"model": "mock-model", "messages": [{"role": "user", "content": text}],
                            "stream": True},
            }
    return records()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--shared-ratio", type=float, default=0.5)
    parser.add_argument("--interval-ms", type=float, default=100)
    parser.add_argument("--output", default="-", help="New JSONL path; '-' writes stdout. Existing files are refused.")
    args = parser.parse_args()
    try:
        records = generate_trace(count=args.count, seed=args.seed,
                                 shared_ratio=args.shared_ratio, interval_ms=args.interval_ms)
        target = (nullcontext(sys.stdout) if args.output == "-" else
                  Path(args.output).open("x", encoding="utf-8", newline="\n"))
        with target as output:
            for record in records:
                output.write(json.dumps(record, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n")
    except (ValueError, OSError) as error:
        parser.exit(2, f"trace generation failed: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
