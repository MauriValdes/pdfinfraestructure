#!/usr/bin/env python3
"""Small, isolated A27 driver: synthetic multipart corpus + Vegeta + DB drain."""

from __future__ import annotations

import argparse
import base64
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import threading
import time


PROJECT = "stage7b1-a27-20261204"
BOUNDARY = "A27Boundary7f1b4d9e"
DB_QUERY = r"""
import json, os, sys
from pymongo import MongoClient
checksums = json.load(sys.stdin)
db = MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000).get_default_database()
fields = {"checksum": 1, "status": 1, "attempt_count": 1, "created_at": 1,
          "processing_cycle_started_at": 1, "completed_at": 1}
docs = list(db.processed_pdfs.find({"checksum": {"$in": checksums}}, fields))
def iso(x): return x.replace(tzinfo=__import__("datetime").timezone.utc).isoformat() if x and x.tzinfo is None else (x.isoformat() if x else None)
print(json.dumps([{"checksum": d.get("checksum"), "status": d.get("status"),
 "attempt_count": d.get("attempt_count", 0), "created_at": iso(d.get("created_at")),
 "processing_cycle_started_at": iso(d.get("processing_cycle_started_at")),
 "completed_at": iso(d.get("completed_at"))} for d in docs]))
"""


def run(args: list[str], *, input_text: str | None = None) -> str:
    proc = subprocess.run(
        args, input=input_text, text=True, capture_output=True, check=False
    )
    if proc.returncode:
        raise RuntimeError(f"command failed ({proc.returncode}): {args[0]} {args[1] if len(args)>1 else ''}\n{proc.stderr[-2000:]}")
    return proc.stdout


def make_pdf(comment: str) -> bytes:
    prefix = (
        b"%PDF-1.4\n"
        + f"% A27 synthetic; {comment}\n".encode("ascii")
        + b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        + b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
        + b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << >> >>\nendobj\n"
    )
    xref = len(prefix)
    body = prefix + b"xref\n0 4\n0000000000 65535 f \n"
    for offset in (
        prefix.index(b"1 0 obj"),
        prefix.index(b"2 0 obj"),
        prefix.index(b"3 0 obj"),
    ):
        body += f"{offset:010d} 00000 n \n".encode("ascii")
    body += (
        b"trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n"
        + str(xref).encode("ascii")
        + b"\n%%EOF\n"
    )
    return body


def generate(args: argparse.Namespace) -> None:
    root = Path(args.output)
    root.mkdir(parents=True, exist_ok=False)
    (root / "D").mkdir()
    (root / "I").mkdir()
    items = []
    for i in range(args.distinct):
        data = make_pdf(f"D-{args.run_id}-{i:05d}")
        path = root / "D" / f"d-{i:05d}.pdf"
        path.write_bytes(data)
        items.append({"mode": "D", "file": str(path.relative_to(root)), "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
    identical = make_pdf(f"I-identical-{args.run_id}")
    for i in range(args.identical):
        path = root / "I" / f"i-{i:05d}.pdf"
        path.write_bytes(identical)
        items.append({"mode": "I", "file": str(path.relative_to(root)), "sha256": hashlib.sha256(identical).hexdigest(), "size": len(identical)})
    (root / "manifest.json").write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"run_id": args.run_id, "distinct": args.distinct, "identical_copies": args.identical,
                      "distinct_checksums": len({x["sha256"] for x in items if x["mode"] == "D"}),
                      "identical_checksum_count": len({x["sha256"] for x in items if x["mode"] == "I"})}))


def create_targets(corpus: Path, mode: str, base_url: str, out: Path, expected_unique: int = 0) -> list[str]:
    manifest = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    chosen = [x for x in manifest if x["mode"] == mode]
    if not chosen:
        raise ValueError(f"empty {mode} corpus")
    if mode == "I":
        chosen = chosen[:1]
    elif expected_unique:
        chosen = chosen[:expected_unique]
    checksums = sorted({x["sha256"] for x in chosen})
    rows = []
    for item in chosen:
        pdf = (corpus / item["file"]).read_bytes()
        filename = Path(item["file"]).name
        multipart = (
            f"--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
            "Content-Type: application/pdf\r\n\r\n"
        ).encode() + pdf + f"\r\n--{BOUNDARY}--\r\n".encode()
        target = {
            "method": "POST",
            "url": base_url.rstrip("/") + "/documents/",
            "header": {"Content-Type": [f"multipart/form-data; boundary={BOUNDARY}"]},
            "body": base64.b64encode(multipart).decode("ascii"),
        }
        rows.append(json.dumps(target, separators=(",", ":")))
    out.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return checksums


def db_snapshot(checksums: list[str]) -> list[dict]:
    name = f"{PROJECT}-crud-service-1"
    out = run(
        ["docker", "exec", "-i", name, "uv", "run", "--no-sync", "python", "-c", DB_QUERY],
        input_text=json.dumps(checksums),
    )
    return json.loads(out)


def parse_bytes(value: str) -> int:
    match = re.match(r"([\d.]+)\s*([KMGT]?i?B)", value)
    if not match:
        return 0
    units = {"B": 1, "KB": 1000, "MB": 1000**2, "GB": 1000**3,
             "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}
    return int(float(match.group(1)) * units[match.group(2)])


def ms2_event_counts(since: str) -> dict[str, dict[str, int]]:
    names = run([
        "docker", "ps", "--filter", f"label=com.docker.compose.project={PROJECT}",
        "--filter", "label=com.docker.compose.service=extract-service",
        "--format", "{{.Names}}",
    ]).splitlines()
    counts = {}
    for name in names:
        logs = run(["docker", "logs", "--since", since, name])
        counts[name] = {
            "extraction_completed": len(re.findall(r'"event"\s*:\s*"extraction\.completed"', logs)),
            "extraction_failed": len(re.findall(r'"event"\s*:\s*"extraction\.failed"', logs)),
        }
    return counts


def worker_event_counts(since: str) -> dict[str, dict[str, object]]:
    names = run([
        "docker", "ps", "--filter", f"label=com.docker.compose.project={PROJECT}",
        "--filter", "label=com.docker.compose.service=worker",
        "--format", "{{.Names}}",
    ]).splitlines()
    counts = {}
    for name in names:
        logs = run(["docker", "logs", "--since", since, name])
        events = Counter()
        outcomes = Counter()
        for line in logs.splitlines():
            match = re.search(r"\{.*\}\s*$", line)
            if not match:
                continue
            try:
                event = json.loads(match.group(0))
            except json.JSONDecodeError:
                continue
            kind = event.get("event")
            if kind in ("document.processing.started", "document.processing.finished"):
                events[kind] += 1
                outcome = event.get("outcome")
                if kind.endswith(".finished") and outcome:
                    outcomes[str(outcome)] += 1
        counts[name] = {"events": dict(events), "finished_outcomes": dict(outcomes)}
    return counts


class Sampler:
    def __init__(self, checksums: list[str], interval: float = 2.0):
        self.checksums = checksums
        self.interval = interval
        self.samples: list[dict] = []
        self.errors = 0
        self.stop_event = threading.Event()
        self.previous_cpu: tuple[int, int] | None = None
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def host_snapshot(self) -> dict:
        cpu = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
        values = [int(value) for value in cpu]
        total = sum(values)
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        usage = None
        if self.previous_cpu:
            old_total, old_idle = self.previous_cpu
            total_delta, idle_delta = total - old_total, idle - old_idle
            if total_delta > 0:
                usage = round(100 * (1 - idle_delta / total_delta), 2)
        self.previous_cpu = (total, idle)
        mem = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, raw = line.split(":", 1)
            if key in ("MemTotal", "MemAvailable"):
                mem[key] = int(raw.strip().split()[0]) * 1024
        return {
            "cpu_percent": usage,
            "memory_total_bytes": mem.get("MemTotal"),
            "memory_available_bytes": mem.get("MemAvailable"),
            "memory_used_bytes": mem.get("MemTotal", 0) - mem.get("MemAvailable", 0),
        }

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            sample = {"at": datetime.now(timezone.utc).isoformat()}
            try:
                sample["host"] = self.host_snapshot()
            except Exception:
                self.errors += 1
            try:
                docs = db_snapshot(self.checksums)
                sample["queue"] = dict(Counter(d.get("status", "unknown") for d in docs))
            except Exception:
                self.errors += 1
            try:
                raw = run(["docker", "stats", "--no-stream", "--format", "{{json .}}"])
                containers = []
                for line in raw.splitlines():
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if item.get("Name", "").startswith(PROJECT + "-"):
                        containers.append({
                            "name": item.get("Name"),
                            "cpu_percent": float(item.get("CPUPerc", "0%").rstrip("%") or 0),
                            "memory_bytes": parse_bytes(item.get("MemUsage", "").split("/")[0]),
                        })
                sample["containers"] = containers
            except Exception:
                self.errors += 1
            self.samples.append(sample)
            self.stop_event.wait(self.interval)

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 30
        while not self.samples and time.monotonic() < deadline:
            time.sleep(0.05)
        if not self.samples:
            raise RuntimeError("resource/queue sampler did not produce its initial sample")

    def close(self) -> None:
        self.stop_event.set()
        self.thread.join(timeout=10)


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * p
    low = math.floor(pos)
    high = math.ceil(pos)
    return ordered[low] if low == high else ordered[low] * (high - pos) + ordered[high] * (pos - low)


def parse_vegeta(path: Path) -> list[dict]:
    data = run(["vegeta", "encode", "-to=json", str(path)])
    return [json.loads(line) for line in data.splitlines() if line.strip()]


def read_receipt(result: dict) -> dict | None:
    raw = result.get("body") or ""
    try:
        body = json.loads(base64.b64decode(raw))
        return body if isinstance(body, dict) else None
    except Exception:
        return None


def run_attack(args: argparse.Namespace) -> None:
    corpus = Path(args.corpus)
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=False)
    targets = out / "targets.jsonl"
    checksums = create_targets(corpus, args.mode, args.base_url, targets, args.expected_unique)
    before = db_snapshot(checksums)
    if before:
        raise RuntimeError("corpus checksum already exists in isolated Mongo; refusing duplicate measurement")
    sampler = Sampler(checksums, args.sample_interval)
    sampler.start()
    log_since = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    result_file = out / "results.bin"
    interrupt = None
    command = [
        "vegeta", "attack", "-format=json", "-targets", str(targets),
        "-rate", args.rate, "-duration", args.duration,
        "-workers", str(args.workers), "-max-workers", str(args.max_workers),
        "-connections", str(args.connections), "-timeout", args.timeout,
        "-max-body", "65536", "-output", str(result_file),
    ]
    process = subprocess.Popen(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        try:
            if args.interrupt_container:
                time.sleep(args.interrupt_after)
                run(["docker", "stop", "--time", str(args.stop_grace_seconds), args.interrupt_container])
                interrupt = {"container": args.interrupt_container, "stopped": True}
                time.sleep(args.interrupt_for)
                run(["docker", "start", args.interrupt_container])
                interrupt["restored"] = True
        finally:
            if interrupt and not interrupt.get("restored"):
                run(["docker", "start", args.interrupt_container])
                interrupt["restored"] = True
        stdout, stderr = process.communicate()
        if process.returncode:
            raise RuntimeError(f"vegeta attack exited {process.returncode}: {stderr[-2000:]}")
        if stdout.strip():
            (out / "vegeta-stdout.txt").write_text(stdout, encoding="utf-8")
        if stderr.strip():
            (out / "vegeta-stderr.txt").write_text(stderr, encoding="utf-8")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
        attack_seconds = time.monotonic() - started
    if interrupt:
        interrupt["duration_seconds"] = args.interrupt_for
        (out / "interruption.json").write_text(json.dumps(interrupt, indent=2) + "\n", encoding="utf-8")
    run(["vegeta", "report", "-type=json", "-output", str(out / "vegeta-report.json"), str(result_file)])
    native_report = json.loads((out / "vegeta-report.json").read_text(encoding="utf-8"))
    results = parse_vegeta(result_file)
    latencies_ms = [int(r.get("latency", 0)) / 1e6 for r in results]
    codes = Counter(str(r.get("code", 0)) for r in results)
    errors = Counter(str(r.get("error", "")) for r in results if r.get("error"))
    ids = set()
    for result in results:
        receipt = read_receipt(result)
        if receipt and receipt.get("document_id"):
            ids.add(receipt["document_id"])

    deadline = time.monotonic() + args.drain_timeout
    docs = []
    while time.monotonic() < deadline:
        docs = db_snapshot(checksums)
        if docs and len(docs) == len(checksums) and all(d.get("status") in ("completed", "failed") for d in docs):
            break
        time.sleep(args.poll_interval)
    run_elapsed = time.monotonic() - started
    sampler.close()
    if len(docs) != len(checksums):
        raise RuntimeError(f"not all unique input checksums persisted: expected {len(checksums)}, observed {len(docs)}")

    queue_samples = [s.get("queue", {}) for s in sampler.samples if "queue" in s]
    depths = [q.get("pending", 0) + q.get("processing", 0) for q in queue_samples]
    queue_wait = []
    processing_total = []
    retries = 0
    for doc in docs:
        retries += max(0, int(doc.get("attempt_count", 0)) - 1)
        try:
            created = datetime.fromisoformat(doc["created_at"])
            started_at = datetime.fromisoformat(doc["processing_cycle_started_at"])
            queue_wait.append((started_at - created).total_seconds() * 1000)
        except (TypeError, KeyError, ValueError):
            pass
        try:
            created = datetime.fromisoformat(doc["created_at"])
            completed = datetime.fromisoformat(doc["completed_at"])
            processing_total.append((completed - created).total_seconds() * 1000)
        except (TypeError, KeyError, ValueError):
            pass
    containers = {}
    for sample in sampler.samples:
        for item in sample.get("containers", []):
            entry = containers.setdefault(item["name"], {"cpu_percent_max": 0.0, "memory_bytes_max": 0})
            entry["cpu_percent_max"] = max(entry["cpu_percent_max"], item["cpu_percent"])
            entry["memory_bytes_max"] = max(entry["memory_bytes_max"], item["memory_bytes"])
    replica_counts = {
        "extract_service": sum(name.startswith(PROJECT + "-extract-service-") for name in containers),
        "worker": sum(name.startswith(PROJECT + "-worker-") for name in containers),
    }
    statuses = Counter(d.get("status", "unknown") for d in docs)
    extraction_by_replica = ms2_event_counts(log_since)
    workers_by_replica = worker_event_counts(log_since)
    expected_unique = len(checksums)
    created_times = []
    completed_times = []
    for doc in docs:
        try:
            created_times.append(datetime.fromisoformat(doc["created_at"]).timestamp())
            if doc.get("status") == "completed" and doc.get("completed_at"):
                completed_times.append(datetime.fromisoformat(doc["completed_at"]).timestamp())
        except (TypeError, KeyError, ValueError):
            pass
    completion_window = (
        max(completed_times) - min(created_times)
        if completed_times and created_times and max(completed_times) > min(created_times)
        else None
    )
    summary = {
        "profile": args.profile, "mode": args.mode, "rate": args.rate, "duration": args.duration,
        "interruption": interrupt,
        "attack_elapsed_seconds": round(attack_seconds, 3), "requests": len(results),
        "run_elapsed_until_snapshot_seconds": round(run_elapsed, 3),
        "vegeta_report_duration_seconds": native_report.get("duration", 0) / 1e9,
        "responses_per_second": native_report.get("throughput"),
        "http_codes": dict(codes), "transport_errors": dict(errors),
        "http_latency_ms": {f"p{p}": percentile(latencies_ms, p / 100) for p in (50, 95, 99)},
        "accepted_receipts": sum(codes.get(str(code), 0) for code in (200, 202)),
        "http_receive_throughput_per_second": native_report.get("throughput"),
        "unique_receipt_ids": len(ids), "expected_unique_checksums": expected_unique,
        "persisted_unique_documents": len(docs), "terminal_states": dict(statuses),
        "completed_documents_per_second": round(statuses.get("completed", 0) / completion_window, 3) if completion_window else None,
        "completion_window_seconds": round(completion_window, 3) if completion_window else None,
        "retries": retries, "queue_depth_peak": max(depths, default=0),
        "queue_depth_before": 0,
        "queue_depth_after": sum(d.get("status") in ("pending", "processing") for d in docs),
        "queue_wait_ms": {f"p{p}": percentile(queue_wait, p / 100) for p in (50, 95, 99)} if queue_wait else None,
        "created_to_completed_ms": {f"p{p}": percentile(processing_total, p / 100) for p in (50, 95, 99)} if processing_total else None,
        "extraction_duration_ms": None,
        "ms2_extraction_events_by_replica": extraction_by_replica,
        "worker_events_by_replica": workers_by_replica,
        "replica_counts_observed": replica_counts,
        "resource_max": containers, "resource_sample_count": len(sampler.samples),
        "host_cpu_percent_max": max((s["host"]["cpu_percent"] for s in sampler.samples if s.get("host", {}).get("cpu_percent") is not None), default=None),
        "host_memory_used_bytes_max": max((s["host"]["memory_used_bytes"] for s in sampler.samples if "memory_used_bytes" in s.get("host", {})), default=None),
        "resource_sample_errors": sampler.errors,
        "drained": all(d.get("status") in ("completed", "failed") for d in docs) and not any(d.get("status") in ("pending", "processing") for d in docs),
        "states_source": "MongoDB document fields; queue_wait=processing_cycle_started_at-created_at; total=completed_at-created_at",
        "http_source": "Vegeta result stream; response throughput excludes drain phase",
        "extraction_duration_note": "No reliable per-extraction start/end timestamps are exposed by this candidate; not measured.",
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out / "samples.json").write_text(json.dumps(sampler.samples, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("generate")
    gen.add_argument("--output", required=True)
    gen.add_argument("--run-id", required=True)
    gen.add_argument("--distinct", type=int, default=60)
    gen.add_argument("--identical", type=int, default=1)
    gen.set_defaults(func=generate)
    attack = sub.add_parser("attack")
    attack.add_argument("--corpus", required=True)
    attack.add_argument("--output", required=True)
    attack.add_argument("--profile", required=True)
    attack.add_argument("--mode", choices=("D", "I"), default="D")
    attack.add_argument("--base-url", default="http://127.0.0.1:18080")
    attack.add_argument("--rate", required=True)
    attack.add_argument("--duration", required=True)
    attack.add_argument("--workers", type=int, default=4)
    attack.add_argument("--max-workers", type=int, default=16)
    attack.add_argument("--connections", type=int, default=16)
    attack.add_argument("--expected-unique", type=int, default=0)
    attack.add_argument("--timeout", default="45s")
    attack.add_argument("--drain-timeout", type=int, default=300)
    attack.add_argument("--poll-interval", type=float, default=1.0)
    attack.add_argument("--sample-interval", type=float, default=1.0)
    attack.add_argument("--interrupt-container")
    attack.add_argument("--interrupt-after", type=float, default=5.0)
    attack.add_argument("--interrupt-for", type=float, default=5.0)
    attack.add_argument("--stop-grace-seconds", type=int, default=5)
    attack.set_defaults(func=run_attack)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
