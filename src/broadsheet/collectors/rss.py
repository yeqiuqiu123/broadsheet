"""Deterministic RSS/Atom collector and JS-shell-aware changelog/pricing page diff watcher."""

from __future__ import annotations

import difflib
import email.utils
import hashlib
import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

from ..config import BroadsheetConfig
from ..schema import CollectorResult, RawItem, clean_http_url, stable_item_id, utc_now_iso
from ..store import BroadsheetStore
from . import http_get

ATOM_NS = "{http://www.w3.org/2005/Atom}"
TAG_RE = re.compile(r"<[^>]+>")
SCRIPT_STYLE_RE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.I | re.S)
WS_RE = re.compile(r"\s+")
JS_SHELL_MARKERS = (
    "enable javascript",
    "you need to enable javascript",
    "please enable cookies",
    "just a moment...",
    "checking your browser",
    "access denied",
)


def strip_html(raw: str, max_chars: int = 4000) -> str:
    cleaned = SCRIPT_STYLE_RE.sub(" ", raw or "")
    cleaned = TAG_RE.sub(" ", html.unescape(cleaned))
    return WS_RE.sub(" ", cleaned).strip()[:max_chars]


def parse_date_iso(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return utc_now_iso()
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    except Exception:
        return utc_now_iso()


def parse_feed_xml(xml_bytes: bytes, source_name: str, lane: str = "wire", collector: str = "rss") -> list[RawItem]:
    root = ET.fromstring(xml_bytes)
    items: list[RawItem] = []

    # RSS 2.0
    for entry in root.findall("./channel/item"):
        title = strip_html(entry.findtext("title") or "", 300)
        link = clean_http_url(entry.findtext("link") or "")
        desc = strip_html(entry.findtext("description") or "", 2000)
        pub = parse_date_iso(entry.findtext("pubDate") or "")
        author = strip_html(entry.findtext("author") or "", 120)
        if not title and not link:
            continue
        items.append(
            RawItem(
                id=stable_item_id(source_name, link, title),
                source=source_name,
                collector=collector,
                lane=lane,
                title=title or link,
                url=link,
                published_at=pub,
                summary=desc[:500],
                body=desc,
                author=author,
                coverage="full_text" if len(desc) > 120 else "metadata_only",
            )
        )

    # Atom
    if not items:
        for entry in root.findall(f"{ATOM_NS}entry"):
            title = strip_html(entry.findtext(f"{ATOM_NS}title") or "", 300)
            link = ""
            for lk in entry.findall(f"{ATOM_NS}link"):
                href = lk.attrib.get("href", "")
                rel = lk.attrib.get("rel", "alternate")
                if rel == "alternate" and href:
                    link = clean_http_url(href)
                    break
                if not link and href:
                    link = clean_http_url(href)
            body_raw = entry.findtext(f"{ATOM_NS}content") or entry.findtext(f"{ATOM_NS}summary") or ""
            desc = strip_html(body_raw, 2000)
            pub = parse_date_iso(
                entry.findtext(f"{ATOM_NS}published") or entry.findtext(f"{ATOM_NS}updated") or ""
            )
            author = strip_html(entry.findtext(f"{ATOM_NS}author/{ATOM_NS}name") or "", 120)
            if not title and not link:
                continue
            items.append(
                RawItem(
                    id=stable_item_id(source_name, link, title),
                    source=source_name,
                    collector=collector,
                    lane=lane,
                    title=title or link,
                    url=link,
                    published_at=pub,
                    summary=desc[:500],
                    body=desc,
                    author=author,
                    coverage="full_text" if len(desc) > 120 else "metadata_only",
                )
            )
    return items


def check_watch_page(
    name: str,
    url: str,
    store: BroadsheetStore,
    min_text_chars: int = 200,
    timeout: float = 15.0,
) -> tuple[RawItem | None, str | None]:
    """Fetch a public changelog/pricing page, reject empty JS-shell responses, and emit a real diff alert."""
    raw = http_get(url, timeout=timeout).decode("utf-8", errors="replace")
    visible = strip_html(raw, max_chars=80_000)
    lower = visible.lower()

    # Catch SPA/Cloudflare shells so we NEVER falsely report "0 pricing changes" on a 4-line stub!
    if len(visible) < min_text_chars or any(marker in lower for marker in JS_SHELL_MARKERS):
        return None, (
            f"Watch page '{name}' returned unusable/JS-shell content "
            f"({len(visible)} visible chars < min {min_text_chars}); diff skipped."
        )

    lines = [ln.strip() for ln in re.split(r"[.\n]", visible) if len(ln.strip()) > 20]
    normalized = "\n".join(lines)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    prev = store.get_page_snapshot(url)
    store.save_page_snapshot(url=url, name=name, content_hash=digest, text_body=normalized)

    if not prev or prev["content_hash"] == digest:
        return None, None

    diff_lines = [
        ln
        for ln in difflib.unified_diff(
            prev["text_body"].splitlines(),
            normalized.splitlines(),
            lineterm="",
            n=0,
        )
        if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))
    ]
    if not diff_lines:
        return None, None

    excerpt = "\n".join(diff_lines[:20])[:1500]
    item = RawItem(
        id=stable_item_id("watch", url, digest[:12]),
        source=name,
        collector="rss",
        lane="radar",
        title=f"{name} updated ({len(diff_lines)} changed lines)",
        url=url,
        published_at=utc_now_iso(),
        summary=excerpt[:400],
        body=excerpt,
        coverage="diff_verified",
        coverage_detail=f"{len(diff_lines)} diff lines across {len(visible):,} chars",
    )
    return item, None


def collect(cfg: BroadsheetConfig, store: BroadsheetStore) -> CollectorResult:
    rss_sources: list[dict[str, Any]] = list(cfg.sources.get("rss", []))
    watch_pages: list[dict[str, Any]] = list(cfg.sources.get("watch_pages", []))
    if not rss_sources and not watch_pages:
        return CollectorResult(collector="rss", status="skipped")

    items: list[RawItem] = []
    errors: list[str] = []
    succeeded = 0
    failed = 0

    for src in rss_sources:
        name = str(src.get("name") or src.get("url") or "RSS")
        url = clean_http_url(str(src.get("url") or ""))
        lane = str(src.get("lane") or "wire")
        wm_key = f"rss:{url}"
        if not url:
            failed += 1
            errors.append(f"Invalid RSS URL for {name}")
            continue
        try:
            xml_bytes = http_get(url, timeout=15.0)
            parsed = parse_feed_xml(xml_bytes, source_name=name, lane=lane, collector="rss")
            watermark = store.get_watermark(wm_key) or ""
            fresh = [it for it in parsed if not watermark or it.published_at > watermark]
            items.extend(fresh[:25])
            newest = max((it.published_at for it in parsed), default=utc_now_iso())
            store.set_watermark_success(wm_key, newest)
            succeeded += 1
        except Exception as exc:
            failed += 1
            msg = f"RSS '{name}' failed: {type(exc).__name__}: {exc}"
            errors.append(msg)
            store.record_watermark_error(wm_key, msg)

    for page in watch_pages:
        name = str(page.get("name") or page.get("url") or "Watch Page")
        url = clean_http_url(str(page.get("url") or ""))
        min_chars = int(page.get("min_text_chars", 200))
        wm_key = f"watch:{url}"
        if not url:
            failed += 1
            errors.append(f"Invalid watch page URL for {name}")
            continue
        try:
            diff_item, err = check_watch_page(name, url, store, min_text_chars=min_chars)
            if err:
                failed += 1
                errors.append(err)
                store.record_watermark_error(wm_key, err)
            else:
                if diff_item:
                    items.append(diff_item)
                store.set_watermark_success(wm_key)
                succeeded += 1
        except Exception as exc:
            failed += 1
            msg = f"Watch page '{name}' failed: {type(exc).__name__}: {exc}"
            errors.append(msg)
            store.record_watermark_error(wm_key, msg)

    status = "ok" if failed == 0 else ("partial" if succeeded > 0 else "error")
    return CollectorResult(
        collector="rss",
        status=status,
        items=items,
        succeeded_sources=succeeded,
        failed_sources=failed,
        errors=errors,
    )
