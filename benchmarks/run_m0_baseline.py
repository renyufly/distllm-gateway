"""Run small local-only mock scenarios and preserve raw sequential results.

This is a functional baseline: 8 requests per case, no GPU, no open-loop load.
The output directory must be new. Only processes started here are stopped.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import platform
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
HIDDEN = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n", encoding="utf-8")


def run_case(directory, trace, name, config, read_timeout=5.0, cancel_after=None):
    config_path = directory / f"{name}.worker-config.json"
    output_path = directory / f"{name}.jsonl"
    write_json(config_path, config)
    worker_command = [sys.executable, "-B", "workers/mock/server.py", "--port", "0"]
    for key, value in config.items():
        worker_command += ["--" + key.replace("_", "-"), str(value)]
    with (directory / f"{name}.worker-stderr.log").open("w", encoding="utf-8") as errors:
        worker = subprocess.Popen(worker_command, cwd=ROOT, stdout=subprocess.PIPE,
                                  stderr=errors, text=True, creationflags=HIDDEN)
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                ready = pool.submit(worker.stdout.readline).result(timeout=5).strip()
                match = re.search(r"http://127\.0\.0\.1:(\d+)$", ready)
                if match is None:
                    raise RuntimeError("mock worker did not report readiness")
                endpoint = f"http://127.0.0.1:{match.group(1)}/v1/chat/completions"
                replay_command = [sys.executable, "-B", "benchmarks/replayer.py",
                                  "--trace", str(trace), "--endpoint", endpoint,
                                  "--output", str(output_path), "--worker-config", str(config_path),
                                  "--read-timeout", str(read_timeout)]
                if cancel_after is not None:
                    replay_command += ["--cancel-after-tokens", str(cancel_after)]
                replay = subprocess.run(replay_command, cwd=ROOT, capture_output=True,
                                        text=True, timeout=30, creationflags=HIDDEN)
                (directory / f"{name}.replayer-stderr.log").write_text(replay.stderr, encoding="utf-8")
                if replay.returncode not in (0, 1):
                    raise RuntimeError("replayer did not complete; inspect preserved stderr")
                records = [json.loads(line) for line in output_path.read_text(encoding="utf-8").splitlines()]
                if (len(records) < 3 or records[0].get("type") != "run_metadata"
                        or records[-1].get("type") != "run_summary"):
                    raise RuntimeError("result file lacks a complete run")
                summary = records[-1]
                if (summary != json.loads(replay.stdout)
                        or len(records[1:-1]) != summary["requested_requests"]
                        or sum(summary["counts"].values()) != summary["requested_requests"]):
                    raise RuntimeError("result count/summary mismatch")
                return {"name": name, "worker_config": config, "read_timeout_s": read_timeout,
                        "cancel_after_tokens": cancel_after, "result_file": output_path.name,
                        "worker_command": worker_command, "replayer_command": replay_command,
                        "replayer_exit_code": replay.returncode, "summary": summary}
            finally:
                if worker.poll() is None:
                    worker.terminate()
                worker.wait(timeout=5)
                worker.stdout.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, help="New directory; existing directories are refused")
    args = parser.parse_args()
    directory = Path(args.output_dir).resolve()
    directory.mkdir(parents=True, exist_ok=False)
    trace = ROOT / "benchmarks/trace-demo.jsonl"
    trace_records = [json.loads(line) for line in trace.read_bytes().splitlines()]
    if len(trace_records) != 9 or trace_records[0].get("request_count") != 8:
        raise ValueError("this functional experiment requires the fixed 8-request demo trace")
    source_files = ["workers/mock/server.py", "benchmarks/client.py", "benchmarks/replayer.py",
                    "benchmarks/trace_generator.py", "benchmarks/run_m0_baseline.py"]
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                            capture_output=True, text=True, check=True).stdout.strip()
    manifest = {
        "experiment": "m0-sequential-functional-baseline", "state": "running",
        "python": platform.python_version(), "platform": platform.platform(), "git_commit": commit,
        "source_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in source_files},
        "trace_sha256": hashlib.sha256(trace.read_bytes()).hexdigest(),
        "mode": "sequential_closed_loop", "concurrency": 1, "warmup_requests": 0,
        "requests_per_case": 8, "normal_repetitions": 3,
        "limitations": ["mock only; no model/GPU", "planned arrival offsets unused",
                        "8 requests per run cannot establish stable P99", "client timeout does not stop worker sleep"],
        "runs": [],
    }
    manifest_path = directory / "manifest.json"
    write_json(manifest_path, manifest)
    base = {"ttft_ms": 200, "token_interval_ms": 50, "output_tokens": 4,
            "capacity": 2, "failure_mode": "none", "fail_after_tokens": 1}
    cases = [(f"normal-{index}", dict(base), 5.0, None) for index in range(1, 4)]
    cases += [
        ("http-error", {**base, "failure_mode": "http_error"}, 5.0, None),
        ("truncated", {**base, "failure_mode": "truncate_stream", "fail_after_tokens": 2}, 5.0, None),
        ("timeout", {**base, "ttft_ms": 300}, 0.05, None),
        ("cancelled", dict(base), 5.0, 2),
    ]
    try:
        for name, config, timeout, cancel in cases:
            run = run_case(directory, trace, name, config, timeout, cancel)
            manifest["runs"].append(run)
            write_json(manifest_path, manifest)
            print(json.dumps({"case": name, "counts": run["summary"]["counts"]}), flush=True)
        manifest["state"] = "complete"
        write_json(manifest_path, manifest)
    except BaseException:
        manifest["state"] = "incomplete"
        write_json(manifest_path, manifest)
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
