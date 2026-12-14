"""Deterministic Podcast RSS collector with pre-download duration guards and per-show watermarks."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

from ..config import BroadsheetConfig
from ..schema import CollectorResult, RawItem, clean_http_url, stable_item_id, utc_now_iso
from ..store import BroadsheetStore
from . import http_get
from .rss import parse_date_iso, strip_html

ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"


def parse_duration_seconds(raw: str) -> int:
    text = (raw or "").strip()
    if not text:
        return 0
    if text.isdigit():
        return int(text)
    parts = [p for p in text.split(":") if p.isdigit()]
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + int(parts[1])
    return 0


def collect(cfg: BroadsheetConfig, store: BroadsheetStore) -> CollectorResult:
    shows: list[dict[str, Any]] = list(cfg.sources.get("podcasts", []))
    if not shows:
        return CollectorResult(collector="podcasts", status="skipped")

    items: list[RawItem] = []
    errors: list[str] = []
    succeeded = 0
    failed = 0

    for show in shows:
        name = str(show.get("name") or show.get("url") or "Podcast")
        url = clean_http_url(str(show.get("url") or ""))
        max_sec = int(show.get("max_minutes", 90)) * 60
        wm_key = f"podcast:{url}"
        if not url:
            failed += 1
            errors.append(f"Invalid podcast URL for {name}")
            continue
        try:
            xml_bytes = http_get(url, timeout=20.0, max_bytes=16_000_000)
            root = ET.fromstring(xml_bytes)
            watermark = store.get_watermark(wm_key) or ""
            newest = watermark
            for ep in root.findall("./channel/item")[:5]:
                title = strip_html(ep.findtext("title") or "", 240)
                pub = parse_date_iso(ep.findtext("pubDate") or "")
                if pub > newest:
                    newest = pub
                if watermark and pub <= watermark:
                    continue
                dur_sec = parse_duration_seconds(ep.findtext(f"{ITUNES}duration") or "")
                # Pre-check duration BEFORE any audio download/transcription!
                if max_sec > 0 and dur_sec > max_sec:
                    continue
                link = clean_http_url(ep.findtext("link") or "")
                enc = ep.find("enclosure")
                audio_url = clean_http_url(enc.attrib.get("url", "")) if enc is not None else ""
                desc = strip_html(ep.findtext("description") or ep.findtext(f"{ITUNES}summary") or "", 2000)
                target_url = link or audio_url
                if not title and not target_url:
                    continue
                items.append(
                    RawItem(
                        id=stable_item_id("podcast", target_url, title),
                        source=f"Podcast · {name}",
                        collector="podcasts",
                        lane="deep",
                        title=title or target_url,
                        url=target_url,
                        published_at=pub,
                        summary=desc[:500],
                        body=desc,
                        author=name,
                        coverage="metadata_only",
                        coverage_detail=f"show notes ({dur_sec // 60}m)" if dur_sec else "show notes",
                        meta={"audio_url": audio_url, "duration_sec": dur_sec},
                    )
                )
            store.set_watermark_success(wm_key, newest or utc_now_iso())
            succeeded += 1
        except Exception as exc:
            failed += 1
            msg = f"Podcast '{name}' failed: {type(exc).__name__}: {exc}"
            errors.append(msg)
            store.record_watermark_error(wm_key, msg)

    status = "ok" if failed == 0 else ("partial" if succeeded > 0 else "error")
    return CollectorResult(
        collector="podcasts",
        status=status,
        items=items,
        succeeded_sources=succeeded,
        failed_sources=failed,
        errors=errors,
    )
