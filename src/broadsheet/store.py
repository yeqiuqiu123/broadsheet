"""Single SQLite WAL store: items, watermarks, dossiers, echoes, Taste + CIE-Lab color & FTS5."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .schema import CollectorResult, Edition, RawItem, utc_now_iso

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS watermarks (
    source_key TEXT PRIMARY KEY, last_success_at TEXT NOT NULL, last_error TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collector_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_date TEXT NOT NULL, collector TEXT NOT NULL, status TEXT NOT NULL,
    item_count INTEGER NOT NULL DEFAULT 0, succeeded_sources INTEGER NOT NULL DEFAULT 0, failed_sources INTEGER NOT NULL DEFAULT 0,
    errors_json TEXT NOT NULL DEFAULT '[]', duration_ms INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_collector_runs_date ON collector_runs(run_date, collector);
CREATE TABLE IF NOT EXISTS raw_items (
    id TEXT PRIMARY KEY, source TEXT NOT NULL, collector TEXT NOT NULL, lane TEXT NOT NULL, title TEXT NOT NULL,
    url TEXT NOT NULL, published_at TEXT NOT NULL, fetched_at TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '', coverage TEXT NOT NULL DEFAULT 'full_text',
    coverage_detail TEXT NOT NULL DEFAULT '', image_url TEXT NOT NULL DEFAULT '', palette_json TEXT NOT NULL DEFAULT '[]',
    meta_json TEXT NOT NULL DEFAULT '{}', seen_in_edition TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_raw_items_lane_pub ON raw_items(lane, published_at DESC);
CREATE INDEX IF NOT EXISTS idx_raw_items_fetched ON raw_items(fetched_at DESC);
CREATE TABLE IF NOT EXISTS page_snapshots (
    url TEXT PRIMARY KEY, name TEXT NOT NULL, content_hash TEXT NOT NULL, text_body TEXT NOT NULL, checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dossiers (
    slug TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT NOT NULL, updated_at TEXT NOT NULL, entry_count INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS echoes (
    id TEXT PRIMARY KEY, edition_date TEXT NOT NULL, source TEXT NOT NULL, text TEXT NOT NULL, url TEXT NOT NULL DEFAULT '',
    last_shown_at TEXT NOT NULL DEFAULT '', times_shown INTEGER NOT NULL DEFAULT 0, dismissed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS taste_finds (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', technique TEXT NOT NULL DEFAULT '',
    collection TEXT NOT NULL DEFAULT '', media_path TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '', palette_json TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS taste_colors (
    find_id TEXT NOT NULL, hex TEXT NOT NULL, l REAL NOT NULL, a REAL NOT NULL, b REAL NOT NULL, rank INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (find_id, hex), FOREIGN KEY (find_id) REFERENCES taste_finds(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_taste_colors_lab ON taste_colors(l, a, b);
CREATE TABLE IF NOT EXISTS doc_lookup (
    doc_id TEXT PRIMARY KEY, kind TEXT NOT NULL, edition_date TEXT NOT NULL DEFAULT '', title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_doc_lookup_url ON doc_lookup(url);
CREATE INDEX IF NOT EXISTS idx_doc_lookup_kind ON doc_lookup(kind, edition_date DESC);
CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(doc_id UNINDEXED, kind UNINDEXED, title, summary, body, tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, action_type TEXT NOT NULL, doc_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_actions_created ON actions(created_at DESC);
CREATE TABLE IF NOT EXISTS listen_episodes (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, channel TEXT NOT NULL DEFAULT '', source_url TEXT NOT NULL DEFAULT '',
    audio_url TEXT NOT NULL DEFAULT '', audio_path TEXT NOT NULL DEFAULT '', vtt_path TEXT NOT NULL DEFAULT '',
    duration_sec INTEGER NOT NULL DEFAULT 0, position_sec REAL NOT NULL DEFAULT 0, listened_sec REAL NOT NULL DEFAULT 0,
    played INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'ready', error_msg TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, last_played_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS listen_moments (
    id TEXT PRIMARY KEY, episode_id TEXT NOT NULL, time_sec REAL NOT NULL, quote TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
    FOREIGN KEY (episode_id) REFERENCES listen_episodes(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_listen_moments_ep ON listen_moments(episode_id, time_sec ASC);
"""

HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
TOKEN_RE = re.compile(r"[a-zA-Z0-9_#-]{2,}")


def parse_hex_color(raw: str) -> str | None:
    m = HEX_RE.match((raw or "").strip())
    return f"#{m.group(1).lower()}" if m else None


def hex_to_lab(hex_color: str) -> tuple[float, float, float]:
    h = parse_hex_color(hex_color)
    if not h:
        raise ValueError(f"Invalid hex color: {hex_color!r}")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (1, 3, 5))
    lin = lambda c: c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    rl, gl, bl = lin(r), lin(g), lin(b)
    x = (rl * 0.4124564 + gl * 0.3575761 + bl * 0.1804375) / 0.95047
    y = rl * 0.2126729 + gl * 0.7151522 + bl * 0.0721750
    z = (rl * 0.0193339 + gl * 0.1191920 + bl * 0.9503041) / 1.08883
    f = lambda t: t ** (1.0 / 3.0) if t > 0.008856 else (7.787 * t) + (16.0 / 116.0)
    fx, fy, fz = f(x), f(y), f(z)
    return (116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz))


def fts_match_query(raw: str) -> str:
    tokens = [t.strip("#-") for t in TOKEN_RE.findall(raw or "") if len(t.strip("#-")) >= 2][:10]
    return " OR ".join(f'"{t}"' for t in tokens)


class BroadsheetStore:
    def __init__(self, db_path: Path, readonly: bool = False) -> None:
        self.db_path = Path(db_path)
        self.readonly = readonly
        if readonly:
            self._conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=10.0)
            self._conn.row_factory = sqlite3.Row
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA_SQL)
        # Idempotent migration for v0.1.0 databases upgrading to v0.2.0 Taste Wall columns.
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(taste_finds)").fetchall()}
        if "collection" not in cols:
            self._conn.execute("ALTER TABLE taste_finds ADD COLUMN collection TEXT NOT NULL DEFAULT ''")
        if "media_path" not in cols:
            self._conn.execute("ALTER TABLE taste_finds ADD COLUMN media_path TEXT NOT NULL DEFAULT ''")
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "BroadsheetStore":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def get_watermark(self, source_key: str) -> str | None:
        row = self._conn.execute("SELECT last_success_at FROM watermarks WHERE source_key = ?", (source_key,)).fetchone()
        return str(row["last_success_at"]) if row else None

    def set_watermark_success(self, source_key: str, timestamp_iso: str | None = None) -> None:
        ts = timestamp_iso or utc_now_iso()
        with self._conn:
            self._conn.execute(
                """INSERT INTO watermarks(source_key, last_success_at, last_error, updated_at) VALUES (?, ?, '', ?)
                   ON CONFLICT(source_key) DO UPDATE SET last_success_at=excluded.last_success_at, last_error='', updated_at=excluded.updated_at""",
                (source_key, ts, utc_now_iso()),
            )

    def record_watermark_error(self, source_key: str, error: str) -> None:
        now = utc_now_iso()
        with self._conn:
            if self._conn.execute("SELECT 1 FROM watermarks WHERE source_key = ?", (source_key,)).fetchone():
                self._conn.execute("UPDATE watermarks SET last_error=?, updated_at=? WHERE source_key=?", (error[:500], now, source_key))
            else:
                self._conn.execute("INSERT INTO watermarks(source_key, last_success_at, last_error, updated_at) VALUES (?, '', ?, ?)", (source_key, error[:500], now))

    def record_collector_run(self, result: CollectorResult, run_date: str) -> None:
        with self._conn:
            self._conn.execute(
                """INSERT INTO collector_runs(run_date, collector, status, item_count, succeeded_sources, failed_sources, errors_json, duration_ms, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (run_date, result.collector, result.status, len(result.items), result.succeeded_sources, result.failed_sources, json.dumps(result.errors[:20], ensure_ascii=False), result.duration_ms, utc_now_iso()),
            )

    def recent_collector_runs(self, run_date: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        sql = "SELECT run_date, collector, status, item_count, succeeded_sources, failed_sources, errors_json, duration_ms, created_at FROM collector_runs"
        rows = self._conn.execute(f"{sql} WHERE run_date=? ORDER BY id DESC LIMIT ?", (run_date, limit)).fetchall() if run_date else self._conn.execute(f"{sql} ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{**dict(r), "errors": json.loads(r["errors_json"] or "[]")} for r in rows]

    def upsert_raw_items(self, items: list[RawItem]) -> int:
        if not items:
            return 0
        now, count = utc_now_iso(), 0
        with self._conn:
            for it in items:
                cur = self._conn.execute(
                    """INSERT INTO raw_items(id, source, collector, lane, title, url, published_at, fetched_at, summary, body, author, coverage, coverage_detail, image_url, palette_json, meta_json)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET
                         summary=CASE WHEN length(excluded.summary)>length(raw_items.summary) THEN excluded.summary ELSE raw_items.summary END,
                         body=CASE WHEN length(excluded.body)>length(raw_items.body) THEN excluded.body ELSE raw_items.body END,
                         coverage=excluded.coverage, coverage_detail=excluded.coverage_detail""",
                    (it.id, it.source, it.collector, it.lane, it.title, it.url, it.published_at, now, it.summary, it.body, it.author, it.coverage, it.coverage_detail, it.image_url, json.dumps(it.palette_hex), json.dumps(it.meta, ensure_ascii=False)),
                )
                count += int(bool(cur.rowcount))
                self._index_doc_tx(f"raw:{it.id}", f"raw:{it.collector}", (it.published_at or now)[:10], it.title, it.url, it.summary, it.body[:12000])
        return count

    def list_pending_raw_items(self, limit: int = 200) -> list[RawItem]:
        rows = self._conn.execute("SELECT * FROM raw_items WHERE seen_in_edition='' ORDER BY published_at DESC, fetched_at DESC LIMIT ?", (limit,)).fetchall()
        return [
            RawItem(
                id=r["id"], source=r["source"], collector=r["collector"], lane=r["lane"], title=r["title"], url=r["url"],
                published_at=r["published_at"], summary=r["summary"], body=r["body"], author=r["author"], coverage=r["coverage"],
                coverage_detail=r["coverage_detail"], image_url=r["image_url"], palette_hex=json.loads(r["palette_json"] or "[]"),
                meta=json.loads(r["meta_json"] or "{}"),
            )
            for r in rows
        ]

    def mark_items_seen(self, item_ids: list[str], edition_date: str) -> None:
        if item_ids:
            with self._conn:
                self._conn.executemany("UPDATE raw_items SET seen_in_edition=? WHERE id=?", [(edition_date, i) for i in item_ids])

    def expire_old_wire(self, retention_days: int = 90) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat().replace("+00:00", "Z")
        with self._conn:
            return self._conn.execute("DELETE FROM raw_items WHERE lane='wire' AND fetched_at < ?", (cutoff,)).rowcount

    def get_page_snapshot(self, url: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT url, name, content_hash, text_body, checked_at FROM page_snapshots WHERE url=?", (url,)).fetchone()
        return dict(row) if row else None

    def save_page_snapshot(self, url: str, name: str, content_hash: str, text_body: str) -> None:
        with self._conn:
            self._conn.execute(
                """INSERT INTO page_snapshots(url, name, content_hash, text_body, checked_at) VALUES (?,?,?,?,?)
                   ON CONFLICT(url) DO UPDATE SET name=excluded.name, content_hash=excluded.content_hash, text_body=excluded.text_body, checked_at=excluded.checked_at""",
                (url, name, content_hash, text_body[:200_000], utc_now_iso()),
            )

    def index_edition(self, edition: Edition) -> None:
        with self._conn:
            for s in edition.shifts:
                self._index_doc_tx(f"edition:{edition.edition_date}:shift:{s.id}", "edition:shift", edition.edition_date, s.headline, s.url, s.summary, f"{s.breaks_if} {s.rule_matched}".strip())
                if s.dossier_slug:
                    self._conn.execute(
                        """INSERT INTO dossiers(slug, title, summary, updated_at, entry_count) VALUES (?,?,?,?,1)
                           ON CONFLICT(slug) DO UPDATE SET summary=excluded.summary, updated_at=excluded.updated_at, entry_count=dossiers.entry_count+1""",
                        (s.dossier_slug, s.headline[:120], s.summary[:500], edition.compiled_at),
                    )
                self._conn.execute("INSERT OR IGNORE INTO echoes(id, edition_date, source, text, url) VALUES (?,?,?,?,?)", (f"{edition.edition_date}:{s.id}", edition.edition_date, s.source or "Shift", s.headline, s.url))
            for d in edition.deep_reads:
                self._index_doc_tx(f"edition:{edition.edition_date}:deep:{d.id}", "edition:deep", edition.edition_date, d.title, d.url, " ".join(d.takeaways[:3]), f"{d.coverage} {d.coverage_detail}".strip())
            for r in edition.radar:
                self._index_doc_tx(f"edition:{edition.edition_date}:radar:{r.id}", "edition:radar", edition.edition_date, f"{r.source}: {r.summary[:100]}", r.url, r.summary, r.diff_excerpt)
            for w in edition.wire:
                self._index_doc_tx(f"edition:{edition.edition_date}:wire:{w.id}", "edition:wire", edition.edition_date, w.headline, w.url, w.detail, w.tag)

    def list_dossiers(self, limit: int = 20) -> list[dict[str, Any]]:
        return [dict(r) for r in self._conn.execute("SELECT slug, title, summary, updated_at, entry_count FROM dossiers ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()]

    def pick_echo_candidates(self, today_date: str, limit: int = 3) -> list[dict[str, Any]]:
        today = datetime.strptime(today_date, "%Y-%m-%d").date()
        rows = self._conn.execute(
            "SELECT id, edition_date, source, text, url, times_shown FROM echoes WHERE dismissed=0 AND edition_date BETWEEN ? AND ? ORDER BY times_shown ASC, edition_date DESC LIMIT ?",
            ((today - timedelta(days=30)).isoformat(), (today - timedelta(days=3)).isoformat(), limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_echoes_shown(self, echo_ids: list[str], today_date: str) -> None:
        if echo_ids:
            with self._conn:
                self._conn.executemany("UPDATE echoes SET times_shown=times_shown+1, last_shown_at=? WHERE id=?", [(today_date, eid) for eid in echo_ids])

    def save_taste_find(
        self,
        find_id: str,
        title: str,
        url: str,
        note: str = "",
        technique: str = "",
        image_url: str = "",
        palette_hex: list[str] | None = None,
        collection: str = "",
        media_path: str = "",
    ) -> dict[str, Any]:
        clean = [h for h in (parse_hex_color(c) for c in (palette_hex or [])) if h][:6]
        col = (collection or "").strip()[:64]
        now = utc_now_iso()
        with self._conn:
            self._conn.execute(
                """INSERT INTO taste_finds(id, title, url, note, technique, collection, media_path, image_url, palette_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                     title=excluded.title, note=excluded.note, technique=excluded.technique,
                     collection=CASE WHEN excluded.collection!='' THEN excluded.collection ELSE taste_finds.collection END,
                     media_path=CASE WHEN excluded.media_path!='' THEN excluded.media_path ELSE taste_finds.media_path END,
                     image_url=CASE WHEN excluded.image_url!='' THEN excluded.image_url ELSE taste_finds.image_url END,
                     palette_json=CASE WHEN excluded.palette_json!='[]' THEN excluded.palette_json ELSE taste_finds.palette_json END""",
                (find_id, title, url, note, technique, col, media_path, image_url, json.dumps(clean), now),
            )
            if clean:
                self._conn.execute("DELETE FROM taste_colors WHERE find_id=?", (find_id,))
                for rank, h in enumerate(clean):
                    lv, av, bv = hex_to_lab(h)
                    self._conn.execute("INSERT OR IGNORE INTO taste_colors(find_id, hex, l, a, b, rank) VALUES (?,?,?,?,?,?)", (find_id, h, lv, av, bv, rank))
            self._index_doc_tx(f"taste:{find_id}", "taste", now[:10], title, url, f"{col} {technique}".strip(), f"{note} {' '.join(clean)}".strip())
        return {
            "id": find_id, "title": title, "url": url, "note": note, "technique": technique,
            "collection": col, "media_path": media_path, "image_url": image_url, "palette_hex": clean, "created_at": now,
        }

    def update_taste_find(self, find_id: str, note: str | None = None, collection: str | None = None, technique: str | None = None, title: str | None = None) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM taste_finds WHERE id=?", (find_id,)).fetchone()
        if not row:
            return None
        new_title = title.strip()[:240] if title is not None and title.strip() else row["title"]
        new_note = note.strip()[:1000] if note is not None else row["note"]
        new_col = collection.strip()[:64] if collection is not None else row["collection"]
        new_tech = technique.strip()[:80] if technique is not None else row["technique"]
        pal = json.loads(row["palette_json"] or "[]")
        with self._conn:
            self._conn.execute(
                "UPDATE taste_finds SET title=?, note=?, collection=?, technique=? WHERE id=?",
                (new_title, new_note, new_col, new_tech, find_id),
            )
            self._index_doc_tx(f"taste:{find_id}", "taste", row["created_at"][:10], new_title, row["url"], f"{new_col} {new_tech}".strip(), f"{new_note} {' '.join(pal)}".strip())
        return {
            "id": find_id, "title": new_title, "url": row["url"], "note": new_note, "technique": new_tech,
            "collection": new_col, "media_path": row["media_path"], "image_url": row["image_url"],
            "palette_hex": pal, "created_at": row["created_at"],
        }

    def delete_taste_find(self, find_id: str) -> bool:
        with self._conn:
            cur = self._conn.execute("DELETE FROM taste_finds WHERE id=?", (find_id,))
            self._conn.execute("DELETE FROM doc_lookup WHERE doc_id=?", (f"taste:{find_id}",))
            self._conn.execute("DELETE FROM docs_fts WHERE doc_id=?", (f"taste:{find_id}",))
        return cur.rowcount > 0

    def list_taste_collections(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT CASE WHEN collection='' THEN 'Unsorted' ELSE collection END AS name, COUNT(*) AS count FROM taste_finds GROUP BY name ORDER BY count DESC, name ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def list_taste_finds(self, limit: int = 100, collection: str = "") -> list[dict[str, Any]]:
        if collection == "Unsorted":
            rows = self._conn.execute("SELECT * FROM taste_finds WHERE collection='' ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        elif collection:
            rows = self._conn.execute("SELECT * FROM taste_finds WHERE lower(collection)=lower(?) ORDER BY created_at DESC LIMIT ?", (collection, limit)).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM taste_finds ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [
            {
                "id": r["id"], "title": r["title"], "url": r["url"], "note": r["note"], "technique": r["technique"],
                "collection": r["collection"], "media_path": r["media_path"], "image_url": r["image_url"],
                "palette_hex": json.loads(r["palette_json"] or "[]"), "created_at": r["created_at"],
            }
            for r in rows
        ]

    def search_taste_by_color(self, target_hex: str, limit: int = 20, max_delta_e: float = 35.0) -> list[dict[str, Any]]:
        norm = parse_hex_color(target_hex)
        if not norm:
            raise ValueError(f"Invalid hex color: {target_hex!r}")
        tl, ta, tb = hex_to_lab(norm)
        rows = self._conn.execute(
            """SELECT tf.id, tf.title, tf.url, tf.note, tf.technique, tf.collection, tf.media_path, tf.image_url, tf.palette_json, tc.hex AS matched_hex,
                      MIN((tc.l-?)*(tc.l-?) + (tc.a-?)*(tc.a-?) + (tc.b-?)*(tc.b-?)) AS de_sq
               FROM taste_colors tc JOIN taste_finds tf ON tf.id = tc.find_id
               WHERE tc.l BETWEEN ? AND ? AND tc.a BETWEEN ? AND ? AND tc.b BETWEEN ? AND ?
                 AND ((tc.l-?)*(tc.l-?) + (tc.a-?)*(tc.a-?) + (tc.b-?)*(tc.b-?)) <= ?
               GROUP BY tf.id ORDER BY de_sq ASC LIMIT ?""",
            (tl, tl, ta, ta, tb, tb, tl - max_delta_e, tl + max_delta_e, ta - max_delta_e, ta + max_delta_e, tb - max_delta_e, tb + max_delta_e, tl, tl, ta, ta, tb, tb, max_delta_e * max_delta_e, limit),
        ).fetchall()
        return [
            {
                "id": r["id"], "title": r["title"], "url": r["url"], "note": r["note"], "technique": r["technique"],
                "collection": r["collection"], "media_path": r["media_path"], "image_url": r["image_url"],
                "matched_hex": r["matched_hex"], "delta_e": round(math.sqrt(max(0.0, float(r["de_sq"]))), 2),
                "palette_hex": json.loads(r["palette_json"] or "[]"),
            }
            for r in rows
        ]

    def _index_doc_tx(self, doc_id: str, kind: str, edition_date: str, title: str, url: str, summary: str, body: str) -> None:
        self._conn.execute(
            """INSERT INTO doc_lookup(doc_id, kind, edition_date, title, url, summary, body, updated_at) VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(doc_id) DO UPDATE SET kind=excluded.kind, edition_date=excluded.edition_date, title=excluded.title, url=excluded.url, summary=excluded.summary, body=excluded.body, updated_at=excluded.updated_at""",
            (doc_id, kind, edition_date, title, url, summary, body, utc_now_iso()),
        )
        self._conn.execute("DELETE FROM docs_fts WHERE doc_id=?", (doc_id,))
        self._conn.execute("INSERT INTO docs_fts(doc_id, kind, title, summary, body) VALUES (?,?,?,?,?)", (doc_id, kind, title, summary, body))

    def get_doc(self, doc_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT doc_id, kind, edition_date, title, url, summary, body, updated_at FROM doc_lookup WHERE doc_id=?", (doc_id,)).fetchone()
        return dict(row) if row else None

    def search(self, query: str, kind_prefix: str = "", limit: int = 12) -> list[dict[str, Any]]:
        q = fts_match_query(query)
        if not q:
            return []
        base = "SELECT d.doc_id, d.kind, d.edition_date, d.title, d.url, d.summary, bm25(docs_fts, 10.0, 4.0, 1.0) AS score FROM docs_fts JOIN doc_lookup d ON d.doc_id = docs_fts.doc_id WHERE docs_fts MATCH ?"
        if kind_prefix:
            rows = self._conn.execute(f"{base} AND d.kind LIKE ? ORDER BY score ASC LIMIT ?", (q, f"{kind_prefix}%", limit)).fetchall()
        else:
            rows = self._conn.execute(f"{base} ORDER BY score ASC LIMIT ?", (q, limit)).fetchall()
        return [dict(r) for r in rows]

    def record_action(self, action_type: str, doc_id: str, title: str = "", url: str = "") -> None:
        with self._conn:
            self._conn.execute("INSERT INTO actions(action_type, doc_id, title, url, created_at) VALUES (?,?,?,?,?)", (action_type, doc_id, title, url, utc_now_iso()))

    def recent_actions(self, days: int = 14, limit: int = 50) -> list[dict[str, Any]]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat().replace("+00:00", "Z")
        return [dict(r) for r in self._conn.execute("SELECT action_type, doc_id, title, url, created_at FROM actions WHERE created_at >= ? ORDER BY created_at DESC LIMIT ?", (cutoff, limit)).fetchall()]

    # -- Listen episodes & timestamped moments (real listened_sec tracking + FTS5 indexing) --

    def save_listen_episode(self, ep: dict[str, Any], transcript_plain: str = "") -> dict[str, Any]:
        now = ep.get("created_at") or utc_now_iso()
        with self._conn:
            self._conn.execute(
                """INSERT INTO listen_episodes(id, title, channel, source_url, audio_url, audio_path, vtt_path, duration_sec, status, error_msg, note, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                     title=excluded.title, channel=excluded.channel, audio_url=excluded.audio_url,
                     audio_path=CASE WHEN excluded.audio_path!='' THEN excluded.audio_path ELSE listen_episodes.audio_path END,
                     vtt_path=CASE WHEN excluded.vtt_path!='' THEN excluded.vtt_path ELSE listen_episodes.vtt_path END,
                     duration_sec=CASE WHEN excluded.duration_sec>0 THEN excluded.duration_sec ELSE listen_episodes.duration_sec END,
                     status=excluded.status, error_msg=excluded.error_msg, note=excluded.note""",
                (
                    ep["id"], ep["title"], ep.get("channel", ""), ep.get("source_url", ""),
                    ep.get("audio_url", ""), ep.get("audio_path", ""), ep.get("vtt_path", ""),
                    int(ep.get("duration_sec") or 0), ep.get("status", "ready"), ep.get("error_msg", ""),
                    ep.get("note", ""), now,
                ),
            )
            self._index_doc_tx(
                f"listen:{ep['id']}", "listen:episode", now[:10], ep["title"],
                ep.get("source_url") or ep.get("audio_url") or "",
                f"{ep.get('channel', '')} {ep.get('note', '')}".strip(),
                (transcript_plain or ep.get("note") or "")[:20_000],
            )
        return self.get_listen_episode(ep["id"]) or ep

    def get_listen_episode(self, ep_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM listen_episodes WHERE id=?", (ep_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["vtt_url"] = f"/listen/media/{d['vtt_path']}" if d.get("vtt_path") else ""
        return d

    def list_listen_episodes(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM listen_episodes ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["vtt_url"] = f"/listen/media/{d['vtt_path']}" if d.get("vtt_path") else ""
            out.append(d)
        return out

    def update_listen_progress(self, ep_id: str, position_sec: float, delta_listened_sec: float = 0.0, played: bool | None = None) -> dict[str, Any] | None:
        """Record playback position separately from real listened seconds so timestamp jumps never fake listening."""
        row = self._conn.execute("SELECT * FROM listen_episodes WHERE id=?", (ep_id,)).fetchone()
        if not row:
            return None
        pos = max(0.0, float(position_sec))
        # Clamp delta per tick to <= 60s so seeking to 30:00 cannot credit 1800s of fake listening.
        delta = min(60.0, max(0.0, float(delta_listened_sec)))
        new_played = int(played) if played is not None else int(row["played"])
        now = utc_now_iso()
        with self._conn:
            self._conn.execute(
                "UPDATE listen_episodes SET position_sec=?, listened_sec=listened_sec+?, played=?, last_played_at=? WHERE id=?",
                (pos, delta, new_played, now, ep_id),
            )
        return self.get_listen_episode(ep_id)

    def delete_listen_episode(self, ep_id: str) -> bool:
        with self._conn:
            cur = self._conn.execute("DELETE FROM listen_episodes WHERE id=?", (ep_id,))
            self._conn.execute("DELETE FROM doc_lookup WHERE doc_id=?", (f"listen:{ep_id}",))
            self._conn.execute("DELETE FROM docs_fts WHERE doc_id=?", (f"listen:{ep_id}",))
        return cur.rowcount > 0

    def add_listen_moment(self, moment_id: str, episode_id: str, time_sec: float, quote: str = "", note: str = "") -> dict[str, Any]:
        ep = self.get_listen_episode(episode_id)
        if not ep:
            raise ValueError("Episode not found")
        now = utc_now_iso()
        t_sec = max(0.0, float(time_sec))
        with self._conn:
            self._conn.execute(
                """INSERT INTO listen_moments(id, episode_id, time_sec, quote, note, created_at) VALUES (?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET quote=excluded.quote, note=excluded.note""",
                (moment_id, episode_id, t_sec, quote.strip()[:1000], note.strip()[:1000], now),
            )
            mm, ss = divmod(int(t_sec), 60)
            self._index_doc_tx(
                f"moment:{moment_id}", "listen:moment", now[:10],
                f"{ep['title']} [{mm:02d}:{ss:02d}]", ep.get("source_url") or "",
                quote.strip()[:400], note.strip()[:1000],
            )
        return {"id": moment_id, "episode_id": episode_id, "time_sec": t_sec, "quote": quote.strip(), "note": note.strip(), "created_at": now}

    def list_listen_moments(self, episode_id: str = "", limit: int = 200) -> list[dict[str, Any]]:
        if episode_id:
            rows = self._conn.execute("SELECT * FROM listen_moments WHERE episode_id=? ORDER BY time_sec ASC LIMIT ?", (episode_id, limit)).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM listen_moments ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def delete_listen_moment(self, moment_id: str) -> bool:
        with self._conn:
            cur = self._conn.execute("DELETE FROM listen_moments WHERE id=?", (moment_id,))
            self._conn.execute("DELETE FROM doc_lookup WHERE doc_id=?", (f"moment:{moment_id}",))
            self._conn.execute("DELETE FROM docs_fts WHERE doc_id=?", (f"moment:{moment_id}",))
        return cur.rowcount > 0
