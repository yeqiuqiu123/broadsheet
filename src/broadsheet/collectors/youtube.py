"""Zero-API-key YouTube RSS + caption collector with strictly per-channel watermarks & coverage receipts."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from typing import Any

from ..config import BroadsheetConfig
from ..schema import CollectorResult, RawItem, clean_http_url, stable_item_id, utc_now_iso
from ..store import BroadsheetStore
from . import http_get, sample_transcript

ATOM = "{http://www.w3.org/2005/Atom}"
YT = "{http://www.youtube.com/xml/schemas/2015}"
MEDIA = "{http://search.yahoo.com/mrss/}"
CHANNEL_ID_RE = re.compile(r'"channelId":"(UC[a-zA-Z0-9_-]{20,})"')
CAPTION_URL_RE = re.compile(r'"captionTracks":\[\{"baseUrl":"(https://www\.youtube\.com/api/timedtext[^"]+)"')


def resolve_channel_id(handle: str, timeout: float = 12.0) -> str:
    clean = handle.strip().lstrip("@")
    page = http_get(f"https://www.youtube.com/@{clean}", timeout=timeout).decode("utf-8", errors="replace")
    m = CHANNEL_ID_RE.search(page)
    if not m:
        raise ValueError(f"Could not resolve channelId for @{clean}")
    return m.group(1)


def fetch_timedtext_captions(video_id: str, timeout: float = 12.0) -> str:
    """Best-effort public timed-text XML caption pull (no API key, no yt-dlp required)."""
    watch_html = http_get(f"https://www.youtube.com/watch?v={video_id}", timeout=timeout).decode(
        "utf-8", errors="replace"
    )
    m = CAPTION_URL_RE.search(watch_html)
    if not m:
        return ""
    caption_url = m.group(1).replace("\\u0026", "&")
    xml_bytes = http_get(caption_url, timeout=timeout)
    root = ET.fromstring(xml_bytes)
    lines: list[str] = []
    for node in root.findall(".//text"):
        start = float(node.attrib.get("start", "0") or 0)
        mm, ss = divmod(int(start), 60)
        txt = html.unescape("".join(node.itertext())).replace("\n", " ").strip()
        if txt:
            lines.append(f"[{mm:02d}:{ss:02d}] {txt}")
    return "\n".join(lines)


def parse_youtube_feed(
    xml_bytes: bytes,
    channel_name: str,
    watermark: str = "",
    fetch_captions: bool = False,
) -> tuple[list[RawItem], str]:
    root = ET.fromstring(xml_bytes)
    items: list[RawItem] = []
    newest = watermark

    for entry in root.findall(f"{ATOM}entry"):
        vid = (entry.findtext(f"{YT}videoId") or "").strip()
        title = (entry.findtext(f"{ATOM}title") or "").strip()
        pub = (entry.findtext(f"{ATOM}published") or utc_now_iso()).strip()
        if pub > newest:
            newest = pub
        if watermark and pub <= watermark:
            continue
        link = f"https://www.youtube.com/watch?v={vid}" if vid else ""
        desc = (entry.findtext(f"{MEDIA}group/{MEDIA}description") or "").strip()
        transcript_raw = ""
        if fetch_captions and vid:
            try:
                transcript_raw = fetch_timedtext_captions(vid)
            except Exception:
                transcript_raw = ""
        excerpt, coverage, detail = sample_transcript(transcript_raw)
        if not excerpt and desc:
            excerpt = desc[:1500]
        items.append(
            RawItem(
                id=stable_item_id("youtube", link, vid or title),
                source=f"YouTube · {channel_name}",
                collector="youtube",
                lane="deep",
                title=title or link,
                url=clean_http_url(link),
                published_at=pub,
                summary=desc[:400] or title,
                body=excerpt,
                author=channel_name,
                coverage=coverage,
                coverage_detail=detail,
                meta={"video_id": vid},
            )
        )
    return items, newest or utc_now_iso()


def collect(cfg: BroadsheetConfig, store: BroadsheetStore) -> CollectorResult:
    channels: list[dict[str, Any]] = list(cfg.sources.get("youtube", []))
    if not channels:
        return CollectorResult(collector="youtube", status="skipped")

    items: list[RawItem] = []
    errors: list[str] = []
    succeeded = 0
    failed = 0

    for ch in channels:
        name = str(ch.get("name") or ch.get("handle") or ch.get("channel_id") or "YouTube")
        feed_url = clean_http_url(str(ch.get("feed_url") or ""))
        channel_id = str(ch.get("channel_id") or "").strip()
        handle = str(ch.get("handle") or "").strip()
        fetch_captions = bool(ch.get("fetch_captions", False))
        wm_key = f"youtube:{feed_url or channel_id or handle or name}"

        try:
            if not feed_url:
                if not channel_id and handle:
                    channel_id = resolve_channel_id(handle)
                if not channel_id:
                    raise ValueError(f"Channel '{name}' missing feed_url, channel_id, or handle")
                feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"

            xml_bytes = http_get(feed_url, timeout=15.0)
            watermark = store.get_watermark(wm_key) or ""
            ch_items, newest = parse_youtube_feed(
                xml_bytes,
                channel_name=name,
                watermark=watermark,
                fetch_captions=fetch_captions,
            )
            items.extend(ch_items[:5])
            # Strictly per-channel watermark: ONLY advances after this channel succeeded.
            store.set_watermark_success(wm_key, newest)
            succeeded += 1
        except Exception as exc:
            failed += 1
            msg = f"YouTube '{name}' failed: {type(exc).__name__}: {exc}"
            errors.append(msg)
            store.record_watermark_error(wm_key, msg)

    status = "ok" if failed == 0 else ("partial" if succeeded > 0 else "error")
    return CollectorResult(
        collector="youtube",
        status=status,
        items=items,
        succeeded_sources=succeeded,
        failed_sources=failed,
        errors=errors,
    )
