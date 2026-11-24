"""Measure real image-description calls without importing or modifying documents.

Uses the application's effective vision configuration and exact describe() call.
Only the requested JSON report is written; no DB, MinIO or index writes occur.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
from queue import Queue
import statistics
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
for logger in ("httpx", "httpcore", "openai"):
    logging.getLogger(logger).setLevel(logging.ERROR)

from sqlalchemy import func, select
from app.config import get_settings
from app.database import make_sessions
from app.integrations.models import create_vision_model
from app.models import Task
from app.operations_model_config import resolve_model_settings
from app.workflows.ingestion.markdown_images import (
    IMAGE_MIME_TYPES, attachment_name, image_references,
)
from app.workflows.ingestion.nodes.process_markdown_images import (
    CONTEXT_LENGTH, ProcessMarkdownImages, VISION_OUTPUT_TOKENS,
    VISION_RETRY_OUTPUT_TOKENS,
)


def error_info(error):
    status = getattr(error, "status_code", None)
    code = getattr(error, "code", None)
    return {"exception": type(error).__name__,
            "http_status": status if isinstance(status, int) else None,
            "code": code if isinstance(code, str) and code.startswith("VISION_") else None}


class MeteredModel:
    def __init__(self, model):
        self.model = model
        self.calls = []

    def invoke(self, *args, **kwargs):
        started = time.perf_counter()
        record = {"max_tokens": kwargs.get("max_tokens")}
        try:
            result = self.model.invoke(*args, **kwargs)
            metadata = getattr(result, "response_metadata", None) or {}
            record["finish_reason"] = metadata.get("finish_reason")
            usage = getattr(result, "usage_metadata", None) or {}
            record["usage"] = {key: usage[key] for key in
                               ("input_tokens", "output_tokens", "total_tokens")
                               if isinstance(usage.get(key), int)}
            headers = {str(k).lower(): v for k, v in metadata.get("headers", {}).items()}
            record["quota_headers"] = {
                key: headers[key] for key in (
                    "x-ratelimit-limit-requests", "x-ratelimit-remaining-requests",
                    "x-ratelimit-limit-tokens", "x-ratelimit-remaining-tokens",
                    "ratelimit-limit", "ratelimit-remaining", "retry-after",
                ) if key in headers and str(headers[key]).replace(".", "", 1).isdigit()
            }
            return result
        except Exception as error:
            record["error"] = error_info(error)
            raise
        finally:
            record["seconds"] = round(time.perf_counter() - started, 3)
            self.calls.append(record)


def load_images(markdown):
    text = markdown.read_text(encoding="utf-8-sig")
    directory = (markdown.parent / "images").resolve()
    images = {}
    for start, end, target in image_references(text):
        name = attachment_name(target)
        if name is None or name in images:
            continue
        path = (directory / name).resolve()
        if not path.is_relative_to(directory) or path.suffix.lower() not in IMAGE_MIME_TYPES:
            raise ValueError("Unsupported or unsafe image path")
        content = path.read_bytes()
        images[name] = dict(name=name, content=content, mime=IMAGE_MIME_TYPES[path.suffix.lower()],
                            before=text[max(0, start - CONTEXT_LENGTH):start],
                            after=text[end:end + CONTEXT_LENGTH], sha256=hashlib.sha256(content).hexdigest())
    if not images:
        raise ValueError("No local image references found")
    return list(images.values())


def require_idle(sessions):
    with sessions() as db:
        active = db.scalar(select(func.count()).select_from(Task).where(Task.status.in_(("queued", "running"))))
    if active:
        raise RuntimeError("Active application tasks; benchmark stopped to avoid interference")


def measure(images, concurrency, clients, label):
    available = Queue()
    for client in clients[:concurrency]:
        available.put(client)
    worker = threading.local()
    lock = threading.Lock()
    active = 0
    peak = 0

    def initialize():
        worker.model = available.get_nowait()

    def run(item):
        nonlocal active, peak
        model = MeteredModel(worker.model)
        started = time.perf_counter()
        record = {"image": item["name"]}
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            description = ProcessMarkdownImages.describe(
                model, item["content"], item["mime"], item["before"], item["after"])
            record.update(ok=bool(description), description_chars=len(description))
        except Exception as error:
            record.update(ok=False, error=error_info(error))
        finally:
            with lock:
                active -= 1
        record.update(seconds=round(time.perf_counter() - started, 3), calls=model.calls)
        return record

    print(json.dumps({"event": "started", "label": label, "concurrency": concurrency,
                      "images": len(images)}, ensure_ascii=False), flush=True)
    started = time.perf_counter()
    rows = []
    with ThreadPoolExecutor(max_workers=concurrency, initializer=initialize) as pool:
        futures = [pool.submit(run, item) for item in images]
        for future in as_completed(futures):
            row = future.result()
            rows.append(row)
            print(json.dumps({"event": "progress", "label": label, "concurrency": concurrency,
                              "done": len(rows), "total": len(images), "ok": row["ok"]}), flush=True)
    elapsed = time.perf_counter() - started
    latencies = sorted(row["seconds"] for row in rows)
    calls = [call for row in rows for call in row["calls"]]
    failed = sum(not row["ok"] for row in rows)
    result = dict(label=label, concurrency=concurrency, images=len(rows), failed=failed,
                  wall_seconds=round(elapsed, 3), images_per_second=round((len(rows) - failed) / elapsed, 3),
                  latency_median=round(statistics.median(latencies), 3), latency_max=max(latencies),
                  observed_peak=peak, model_calls=len(calls),
                  rate_limits=sum(call.get("error", {}).get("http_status") == 429 for call in calls),
                  input_tokens=sum(call.get("usage", {}).get("input_tokens", 0) for call in calls),
                  output_tokens=sum(call.get("usage", {}).get("output_tokens", 0) for call in calls),
                  rows=rows)
    print(json.dumps({key: value for key, value in result.items() if key != "rows"}, ensure_ascii=False), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--markdown", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--levels", type=int, nargs="+", default=[1, 2, 4, 8])
    parser.add_argument("--sample-size", type=int, default=12)
    parser.add_argument("--confirm-all", action="store_true")
    args = parser.parse_args()
    levels = sorted(set(args.levels))
    if not levels or levels[0] < 1 or levels[-1] > 16 or args.sample_size < max(levels[-1], 2):
        parser.error("Use concurrency 1..16 and sample-size >= max concurrency (and >= 2)")
    images = load_images(args.markdown.resolve())
    ordered = sorted(images, key=lambda item: (len(item["content"]), item["name"]))
    n = min(args.sample_size, len(ordered))
    sample = [ordered[round(i * (len(ordered) - 1) / (n - 1))] for i in range(n)] if n > 1 else ordered
    settings = get_settings()
    sessions = make_sessions(settings)
    require_idle(sessions)
    with sessions() as db:
        settings = resolve_model_settings(db, settings, "vision")
    clients = [create_vision_model(settings) for _ in range(max(levels))]
    for client in clients:
        if hasattr(client, "include_response_headers"):
            client.include_response_headers = True
    report = dict(started_at=datetime.now(timezone.utc).isoformat(), model=settings.vision_model,
                  markdown=str(args.markdown.resolve()), total_images=len(images), sample_size=n,
                  levels=levels, scope="Direct production describe() calls; no import/storage/index writes",
                  output_tokens=VISION_OUTPUT_TOKENS, retry_output_tokens=VISION_RETRY_OUTPUT_TOKENS,
                  selection_rule="Lowest error-free concurrency within 10% of fastest sample wall time",
                  sample=[dict(image=item["name"], bytes=len(item["content"]), sha256=item["sha256"]) for item in sample],
                  production_node_sha256=hashlib.sha256((ROOT / "backend/app/workflows/ingestion/nodes/process_markdown_images.py").read_bytes()).hexdigest(),
                  rounds=[], recommended_concurrency=None)
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def save():
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    save()
    for concurrency in levels:
        require_idle(sessions)
        result = measure(sample, concurrency, clients, "comparison")
        report["rounds"].append(result)
        save()
        if result["failed"] or result["rate_limits"]:
            report["stopped_higher_levels_after_failure"] = concurrency
            break
    clean = [row for row in report["rounds"] if not row["failed"] and not row["rate_limits"]]
    if clean:
        fastest = min(row["wall_seconds"] for row in clean)
        candidate = min(row["concurrency"] for row in clean if row["wall_seconds"] <= fastest * 1.10)
        report["candidate_concurrency"] = candidate
        if args.confirm_all:
            require_idle(sessions)
            confirmation = measure(images, candidate, clients, "full_document_confirmation")
            report["confirmation"] = confirmation
            if not confirmation["failed"] and not confirmation["rate_limits"]:
                report["recommended_concurrency"] = candidate
        else:
            report["recommended_concurrency"] = candidate
    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    save()
    print(json.dumps({"event": "finished", "recommended_concurrency": report["recommended_concurrency"],
                      "report": str(args.output.resolve())}, ensure_ascii=False), flush=True)
    return 0 if report["recommended_concurrency"] is not None else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        # Never print SDK exception text, endpoints, credentials, prompts or image data.
        print(json.dumps({"event": "stopped", **error_info(error)}), flush=True)
        raise SystemExit(2) from None
