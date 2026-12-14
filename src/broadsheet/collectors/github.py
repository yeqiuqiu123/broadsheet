"""Deterministic GitHub release collector (public REST or authenticated GraphQL) with per-repo watermarks."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from ..config import BroadsheetConfig
from ..schema import CollectorResult, RawItem, clean_http_url, stable_item_id, utc_now_iso
from ..store import BroadsheetStore
from . import http_get

PRE_RE = re.compile(r"\b(?:alpha|beta|rc|canary|nightly)\b", re.I)


def collect(cfg: BroadsheetConfig, store: BroadsheetStore) -> CollectorResult:
    repos: list[str] = [str(r).strip() for r in cfg.sources.get("github_repos", []) if "/" in str(r)]
    if not repos:
        return CollectorResult(collector="github", status="skipped")

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    api_base = str(cfg.sources.get("github_api_base") or "https://api.github.com").rstrip("/")
    headers: dict[str, str] = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    items: list[RawItem] = []
    errors: list[str] = []
    succeeded = 0
    failed = 0

    for repo in repos:
        wm_key = f"github:{repo}"
        url = f"{api_base}/repos/{repo}/releases?per_page=5"
        try:
            raw = http_get(url, timeout=15.0, headers=headers)
            releases: list[dict[str, Any]] = json.loads(raw.decode("utf-8"))
            watermark = store.get_watermark(wm_key) or ""
            newest = watermark
            for rel in releases:
                if rel.get("draft"):
                    continue
                tag = str(rel.get("tag_name") or "")
                if rel.get("prerelease") or PRE_RE.search(tag):
                    continue
                pub = str(rel.get("published_at") or rel.get("created_at") or utc_now_iso())
                if pub > newest:
                    newest = pub
                if watermark and pub <= watermark:
                    continue
                html_url = clean_http_url(str(rel.get("html_url") or ""))
                title = f"{repo} {tag}: {rel.get('name') or tag}".strip()
                notes = str(rel.get("body") or "").strip()
                items.append(
                    RawItem(
                        id=stable_item_id("github", html_url, f"{repo}@{tag}"),
                        source=f"GitHub · {repo}",
                        collector="github",
                        lane="radar",
                        title=title[:240],
                        url=html_url,
                        published_at=pub,
                        summary=notes[:500] or f"New release {tag} published.",
                        body=notes[:4000],
                        author=str((rel.get("author") or {}).get("login") or ""),
                        coverage="full_text" if notes else "metadata_only",
                        coverage_detail=f"release {tag} ({len(notes)} chars)",
                    )
                )
            store.set_watermark_success(wm_key, newest or utc_now_iso())
            succeeded += 1
        except Exception as exc:
            failed += 1
            msg = f"GitHub '{repo}' failed: {type(exc).__name__}: {exc}"
            errors.append(msg)
            store.record_watermark_error(wm_key, msg)

    status = "ok" if failed == 0 else ("partial" if succeeded > 0 else "error")
    return CollectorResult(
        collector="github",
        status=status,
        items=items,
        succeeded_sources=succeeded,
        failed_sources=failed,
        errors=errors,
    )
