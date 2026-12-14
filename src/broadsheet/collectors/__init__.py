"""Shared collector runner, safe HTTP helper, and deterministic transcript coverage receipts."""

from __future__ import annotations

import concurrent.futures
import time
import urllib.error
import urllib.request
from typing import Any

from ..config import BroadsheetConfig, discover_collector_plugins
from ..schema import CollectorResult
from ..store import BroadsheetStore

USER_AGENT = "broadsheet/0.1 (local-first morning paper)"


def http_get(
    url: str,
    timeout: float = 15.0,
    max_bytes: int = 2_000_000,
    headers: dict[str, str] | None = None,
) -> bytes:
    """Bounded, timeout-enforced HTTP GET returning raw bytes."""
    req_headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(max_bytes)


def sample_transcript(text: str, max_chars: int = 60_000, chunks: int = 8) -> tuple[str, str, str]:
    """Deterministically trim long transcripts and stamp an unforgeable coverage receipt.

    Returns `(excerpt, coverage, coverage_detail)`:
    - Empty input -> `("","no_captions","0 chars available")`
    - Fits inside `max_chars` -> `(text, "full_captions", "full N chars")`
    - Exceeds `max_chars` -> evenly sampled across `chunks` windows with `coverage="sampled"`
      and exact char/window counts so models can never claim full coverage on a partial read.
    """
    cleaned = (text or "").strip()
    total = len(cleaned)
    if total == 0:
        return "", "no_captions", "0 chars available"
    if total <= max_chars:
        return cleaned, "full_captions", f"full {total:,} chars"
    chunk_size = max(500, max_chars // chunks)
    step = max(1, (total - chunk_size) // max(1, chunks - 1))
    parts: list[str] = []
    for i in range(chunks):
        start = min(total - chunk_size, i * step)
        parts.append(f"[segment {i + 1}/{chunks} @ char {start:,}]\n{cleaned[start : start + chunk_size]}")
    sampled = "\n\n".join(parts)
    detail = f"sampled {chunks} segments ({len(sampled):,} of {total:,} chars)"
    return sampled, "sampled", detail


def run_all_collectors(
    cfg: BroadsheetConfig,
    store: BroadsheetStore,
    run_date: str,
    only: set[str] | None = None,
    timeout_per_collector: float = 45.0,
) -> list[CollectorResult]:
    """Run all configured built-in + external plugin collectors in parallel.

    Every collector returns an honest CollectorResult and records its true status
    in SQLite — never swallowing crashes behind `|| true` or fake `"ok"`.
    """
    from . import arxiv, design, github, podcasts, rss, youtube

    builtins: list[tuple[str, Any]] = [
        ("rss", rss.collect),
        ("arxiv", arxiv.collect),
        ("github", github.collect),
        ("youtube", youtube.collect),
        ("podcasts", podcasts.collect),
        ("design", design.collect),
    ]
    tasks = list(builtins) + [(f"plugin:{name}", fn) for name, fn in discover_collector_plugins(cfg)]
    if only:
        tasks = [(name, fn) for name, fn in tasks if name in only]

    def _run_one(name: str, fn: Any) -> CollectorResult:
        t0 = time.monotonic()
        try:
            # Each worker thread opens its own SQLite connection (WAL allows safe concurrent writes).
            with BroadsheetStore(cfg.db_path) as worker_store:
                res: CollectorResult = fn(cfg, worker_store)
            res.duration_ms = int((time.monotonic() - t0) * 1000)
            return res
        except Exception as exc:
            return CollectorResult(
                collector=name,
                status="error",
                items=[],
                succeeded_sources=0,
                failed_sources=1,
                errors=[f"{type(exc).__name__}: {exc}"],
                duration_ms=int((time.monotonic() - t0) * 1000),
            )

    results: list[CollectorResult] = []
    if not tasks:
        return results

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(tasks))) as pool:
        future_map = {pool.submit(_run_one, name, fn): name for name, fn in tasks}
        for fut, name in future_map.items():
            try:
                res = fut.result(timeout=timeout_per_collector)
            except concurrent.futures.TimeoutError:
                res = CollectorResult(
                    collector=name,
                    status="error",
                    failed_sources=1,
                    errors=[f"Collector timed out after {timeout_per_collector:.0f}s"],
                    duration_ms=int(timeout_per_collector * 1000),
                )
            results.append(res)

    for res in results:
        if res.items:
            store.upsert_raw_items(res.items)
        store.record_collector_run(res, run_date=run_date)

    return results
