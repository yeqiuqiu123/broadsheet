"""Deterministic arXiv paper collector using word-boundary filters (never brittle substring bans)."""

from __future__ import annotations

import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

from ..config import BroadsheetConfig
from ..schema import CollectorResult, RawItem, clean_http_url, stable_item_id, utc_now_iso
from ..store import BroadsheetStore
from . import http_get

ATOM = "{http://www.w3.org/2005/Atom}"
WS_RE = re.compile(r"\s+")


def _word_boundary_pattern(terms: list[str]) -> re.Pattern[str] | None:
    clean = [re.escape(t.strip()) for t in terms if t and t.strip()]
    if not clean:
        return None
    return re.compile(r"\b(?:" + "|".join(clean) + r")\b", re.I)


def parse_arxiv_atom(
    xml_bytes: bytes,
    include_terms: list[str],
    exclude_terms: list[str],
    max_results: int = 10,
) -> list[RawItem]:
    root = ET.fromstring(xml_bytes)
    inc_re = _word_boundary_pattern(include_terms)
    exc_re = _word_boundary_pattern(exclude_terms)
    scored: list[tuple[int, RawItem]] = []

    for entry in root.findall(f"{ATOM}entry"):
        title = WS_RE.sub(" ", (entry.findtext(f"{ATOM}title") or "")).strip()
        abstract = WS_RE.sub(" ", (entry.findtext(f"{ATOM}summary") or "")).strip()
        link = clean_http_url(entry.findtext(f"{ATOM}id") or "")
        pub = (entry.findtext(f"{ATOM}published") or utc_now_iso()).strip()
        authors = [
            (a.findtext(f"{ATOM}name") or "").strip()
            for a in entry.findall(f"{ATOM}author")
        ]
        blob = f"{title}\n{abstract}"
        # Strict word-boundary exclusion avoids dropping "illegal" on "legal" or "teacher-student" unfairly.
        if exc_re and exc_re.search(blob):
            continue
        score = len(inc_re.findall(blob)) if inc_re else 1
        if inc_re and score == 0:
            continue
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", abstract) if s.strip()]
        short_abs = " ".join(sentences[:2])[:500]
        scored.append(
            (
                score,
                RawItem(
                    id=stable_item_id("arxiv", link, title),
                    source="arXiv",
                    collector="arxiv",
                    lane="wire",
                    title=title,
                    url=link,
                    published_at=pub,
                    summary=short_abs,
                    body=abstract,
                    author=", ".join(a for a in authors[:3] if a),
                    coverage="abstract_only",
                    coverage_detail=f"abstract {len(abstract)} chars (word-match score {score})",
                ),
            )
        )

    scored.sort(key=lambda pair: (pair[0], pair[1].published_at), reverse=True)
    return [item for _, item in scored[:max_results]]


def collect(cfg: BroadsheetConfig, store: BroadsheetStore) -> CollectorResult:
    acfg: dict[str, Any] = dict(cfg.sources.get("arxiv", {}))
    if not acfg.get("enabled", False):
        return CollectorResult(collector="arxiv", status="skipped")

    cats = [str(c) for c in acfg.get("categories", ["cs.SE", "cs.AI"])]
    include_terms = [str(t) for t in acfg.get("include_terms", [])]
    exclude_terms = [str(t) for t in acfg.get("exclude_terms", [])]
    max_results = int(acfg.get("max_results", 10))
    api_url = str(acfg.get("api_url") or "")

    if not api_url:
        cat_query = " OR ".join(f"cat:{c}" for c in cats)
        qs = urllib.parse.urlencode(
            {
                "search_query": f"({cat_query})",
                "sortBy": "submittedDate",
                "sortOrder": "descending",
                "max_results": str(max(30, max_results * 4)),
            }
        )
        api_url = f"https://export.arxiv.org/api/query?{qs}"

    wm_key = "arxiv:feed"
    try:
        xml_bytes = http_get(api_url, timeout=20.0)
        parsed = parse_arxiv_atom(xml_bytes, include_terms, exclude_terms, max_results=max_results)
        watermark = store.get_watermark(wm_key) or ""
        fresh = [it for it in parsed if not watermark or it.published_at > watermark]
        newest = max((it.published_at for it in parsed), default=utc_now_iso())
        store.set_watermark_success(wm_key, newest)
        return CollectorResult(
            collector="arxiv",
            status="ok",
            items=fresh,
            succeeded_sources=1,
            failed_sources=0,
        )
    except Exception as exc:
        msg = f"arXiv fetch failed: {type(exc).__name__}: {exc}"
        store.record_watermark_error(wm_key, msg)
        return CollectorResult(
            collector="arxiv",
            status="error",
            succeeded_sources=0,
            failed_sources=1,
            errors=[msg],
        )
