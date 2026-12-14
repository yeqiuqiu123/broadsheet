"""Visual design & Taste feed collector with optional Pillow dominant-palette extraction & similarity matching."""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
from typing import Any

from ..config import BroadsheetConfig
from ..schema import CollectorResult, RawItem, clean_http_url, stable_item_id, utc_now_iso
from ..store import BroadsheetStore
from . import http_get
from .rss import parse_date_iso, strip_html

IMG_RE = re.compile(r'(?:src|url)=["\'](https?://[^"\']+?\.(?:jpe?g|png|webp|gif)(?:\?[^"\']*)?)["\']', re.I)
ATOM = "{http://www.w3.org/2005/Atom}"
MEDIA = "{http://search.yahoo.com/mrss/}"


def extract_palette_hex(image_bytes: bytes, max_colors: int = 5) -> list[str]:
    """Extract dominant hex swatches when Pillow is installed; graceful empty list otherwise."""
    try:
        from PIL import Image
    except ImportError:
        return []
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            rgb = img.convert("RGB").resize((64, 64))
            quant = rgb.quantize(colors=max_colors, method=Image.Quantize.MEDIANCUT)
            palette = quant.getpalette() or []
            counts = sorted(quant.getcolors() or [], reverse=True)
            out: list[str] = []
            for _, idx in counts[:max_colors]:
                r, g, b = palette[idx * 3 : idx * 3 + 3]
                out.append(f"#{r:02x}{g:02x}{b:02x}")
            return out
    except Exception:
        return []


def collect(cfg: BroadsheetConfig, store: BroadsheetStore) -> CollectorResult:
    feeds: list[dict[str, Any]] = list(cfg.sources.get("design", []))
    if not feeds:
        return CollectorResult(collector="design", status="skipped")

    items: list[RawItem] = []
    errors: list[str] = []
    succeeded = 0
    failed = 0

    for feed in feeds:
        name = str(feed.get("name") or feed.get("url") or "Design")
        url = clean_http_url(str(feed.get("url") or ""))
        wm_key = f"design:{url}"
        if not url:
            failed += 1
            errors.append(f"Invalid design feed URL for {name}")
            continue
        try:
            xml_bytes = http_get(url, timeout=15.0)
            root = ET.fromstring(xml_bytes)
            watermark = store.get_watermark(wm_key) or ""
            newest = watermark
            entries = root.findall("./channel/item") or root.findall(f"{ATOM}entry")
            for entry in entries[:10]:
                title = strip_html(
                    entry.findtext("title") or entry.findtext(f"{ATOM}title") or "", 240
                )
                link = clean_http_url(entry.findtext("link") or "")
                if not link:
                    lk = entry.find(f"{ATOM}link")
                    if lk is not None:
                        link = clean_http_url(lk.attrib.get("href", ""))
                pub = parse_date_iso(
                    entry.findtext("pubDate")
                    or entry.findtext(f"{ATOM}published")
                    or entry.findtext(f"{ATOM}updated")
                    or ""
                )
                if pub > newest:
                    newest = pub
                if watermark and pub <= watermark:
                    continue
                raw_xml = ET.tostring(entry, encoding="unicode")
                img_match = IMG_RE.search(raw_xml)
                image_url = clean_http_url(img_match.group(1)) if img_match else ""
                palette: list[str] = []
                similar_to = ""
                if image_url and feed.get("extract_palette", True):
                    try:
                        img_bytes = http_get(image_url, timeout=8.0, max_bytes=1_500_000)
                        palette = extract_palette_hex(img_bytes)
                    except Exception:
                        palette = []
                if palette:
                    matches = store.search_taste_by_color(palette[0], limit=1, max_delta_e=22.0)
                    if matches:
                        similar_to = matches[0]["title"]
                desc = strip_html(
                    entry.findtext("description") or entry.findtext(f"{ATOM}summary") or "", 600
                )
                items.append(
                    RawItem(
                        id=stable_item_id("design", link, title),
                        source=name,
                        collector="design",
                        lane="design",
                        title=title or link,
                        url=link,
                        published_at=pub,
                        summary=desc,
                        body=desc,
                        coverage="visual_sheet" if image_url else "metadata_only",
                        image_url=image_url,
                        palette_hex=palette,
                        meta={"similar_to": similar_to} if similar_to else {},
                    )
                )
            store.set_watermark_success(wm_key, newest or utc_now_iso())
            succeeded += 1
        except Exception as exc:
            failed += 1
            msg = f"Design '{name}' failed: {type(exc).__name__}: {exc}"
            errors.append(msg)
            store.record_watermark_error(wm_key, msg)

    status = "ok" if failed == 0 else ("partial" if succeeded > 0 else "error")
    return CollectorResult(
        collector="design",
        status=status,
        items=items,
        succeeded_sources=succeeded,
        failed_sources=failed,
        errors=errors,
    )
