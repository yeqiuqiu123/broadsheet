#!/usr/bin/env python3
"""10,000-item synthetic SQLite FTS5 + CIE-Lab hex color latency benchmark for Broadsheet."""

from __future__ import annotations

import json
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from broadsheet.store import BroadsheetStore

WORDS = [
    "sandbox", "editorial", "terracotta", "obsidian", "typography", "compiler",
    "sqlite", "benchmark", "agent", "protocol", "serif", "minimal", "grid",
    "newspaper", "whisper", "captions", "diff", "pricing", "workflow", "rust",
]


def percentile(samples: list[float], pct: float) -> float:
    ordered = sorted(samples)
    idx = min(len(ordered) - 1, int(round((pct / 100.0) * (len(ordered) - 1))))
    return ordered[idx]


def run_benchmark(n_items: int = 10_000) -> int:
    rng = random.Random(42)
    with tempfile.TemporaryDirectory(prefix="broadsheet-store-bench-") as tmp:
        db_path = Path(tmp) / "broadsheet.db"
        with BroadsheetStore(db_path) as store:
            t_load0 = time.perf_counter()
            with store._conn:
                for i in range(n_items):
                    w1, w2, w3 = rng.sample(WORDS, 3)
                    hx1 = f"#{rng.randint(0, 255):02x}{rng.randint(0, 255):02x}{rng.randint(0, 255):02x}"
                    hx2 = f"#{rng.randint(0, 255):02x}{rng.randint(0, 255):02x}{rng.randint(0, 255):02x}"
                    fid = f"find-{i:05d}"
                    title = f"{w1.title()} {w2} specimen #{i}"
                    url = f"https://example.org/specimen/{i}"
                    note = f"Study of {w1}, {w2}, and {w3} composition."
                    store._conn.execute(
                        "INSERT INTO taste_finds(id, title, url, note, technique, image_url, palette_json, created_at) VALUES (?,?,?,?,?,?,?,?)",
                        (fid, title, url, note, w3, "", json.dumps([hx1, hx2]), "2026-12-14T00:00:00Z"),
                    )
                    from broadsheet.store import hex_to_lab

                    for rank, hx in enumerate((hx1, hx2)):
                        l_v, a_v, b_v = hex_to_lab(hx)
                        store._conn.execute(
                            "INSERT OR IGNORE INTO taste_colors(find_id, hex, l, a, b, rank) VALUES (?,?,?,?,?,?)",
                            (fid, hx, l_v, a_v, b_v, rank),
                        )
                    store._index_doc_tx(
                        doc_id=f"taste:{fid}",
                        kind="taste",
                        edition_date="2026-12-14",
                        title=title,
                        url=url,
                        summary=w3,
                        body=f"{note} {hx1} {hx2}",
                    )
            load_sec = time.perf_counter() - t_load0

            # Measure incremental 1-item ingest latency
            inc_times_ms: list[float] = []
            for j in range(20):
                t0 = time.perf_counter()
                store.save_taste_find(
                    find_id=f"inc-{j}",
                    title=f"Terracotta editorial grid {j}",
                    url=f"https://example.org/inc/{j}",
                    note="Warm bone paper with surgical vermilion accent.",
                    technique="hairline grid",
                    palette_hex=["#f6f4ef", "#c64927", "#171614"],
                )
                inc_times_ms.append((time.perf_counter() - t0) * 1000)

            # Measure FTS5 BM25 search latency
            fts_times_ms: list[float] = []
            for q in ("terracotta editorial", "sandbox protocol", "sqlite benchmark", "serif grid", "agent newspaper") * 10:
                t0 = time.perf_counter()
                hits = store.search(q, limit=10)
                fts_times_ms.append((time.perf_counter() - t0) * 1000)
                assert hits

            # Measure CIE-Lab hex perceptual color similarity latency
            color_times_ms: list[float] = []
            for hx in ("#c64927", "#f6f4ef", "#171614", "#2b59c3", "#d97706") * 10:
                t0 = time.perf_counter()
                chits = store.search_taste_by_color(hx, limit=10, max_delta_e=25.0)
                color_times_ms.append((time.perf_counter() - t0) * 1000)
                assert chits

            # Measure O(1) PRIMARY KEY doc_lookup latency
            doc_times_ms: list[float] = []
            for k in range(50):
                t0 = time.perf_counter()
                doc = store.get_doc(f"taste:find-{k * 100:05d}")
                doc_times_ms.append((time.perf_counter() - t0) * 1000)
                assert doc is not None

            db_mb = db_path.stat().st_size / (1024 * 1024)

    report = {
        "corpus_items": n_items,
        "load_seconds": round(load_sec, 3),
        "db_size_mb": round(db_mb, 2),
        "fts5_search_ms": {
            "p50": round(statistics.median(fts_times_ms), 3),
            "p99": round(percentile(fts_times_ms, 99), 3),
        },
        "color_lab_search_ms": {
            "p50": round(statistics.median(color_times_ms), 3),
            "p99": round(percentile(color_times_ms, 99), 3),
        },
        "doc_pk_lookup_ms": {
            "p50": round(statistics.median(doc_times_ms), 3),
            "p99": round(percentile(doc_times_ms, 99), 3),
        },
        "incremental_ingest_ms": {
            "p50": round(statistics.median(inc_times_ms), 3),
            "p99": round(percentile(inc_times_ms, 99), 3),
        },
    }
    print(json.dumps(report, indent=2))
    ok = (
        report["fts5_search_ms"]["p99"] < 15.0
        and report["color_lab_search_ms"]["p99"] < 15.0
        and report["doc_pk_lookup_ms"]["p99"] < 2.0
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(run_benchmark())
