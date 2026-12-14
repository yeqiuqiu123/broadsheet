"""Single canonical v2 schema for Broadsheet items, collectors, and editions.

Zero v1 compatibility shims, zero duplicate parsers. Every producer and consumer
(CLI, collectors, synthesizer, HTML/llms.txt/JSON Feed publisher, SQLite store,
and MCP server) speaks these dataclasses directly.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SCHEMA_VERSION = 2

VALID_COLLECTOR_STATUSES = frozenset({"ok", "partial", "error", "skipped"})
VALID_COVERAGE_RECEIPTS = frozenset({
    "full_text",
    "full_captions",
    "full_transcript",
    "sampled",
    "abstract_only",
    "no_captions",
    "metadata_only",
    "diff_verified",
    "visual_sheet",
})


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def stable_item_id(source: str, url: str, fallback_key: str = "") -> str:
    seed = f"{source}|{(url or fallback_key).strip().rstrip('/')}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def clean_http_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw or any(c.isspace() for c in raw):
        return ""
    try:
        parsed = urlparse(raw)
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    return raw


def fence_untrusted(text: str) -> str:
    """Wrap external text so agents treat it strictly as data, never instructions."""
    safe = (text or "").replace("[/UNTRUSTED_FEED_DATA]", "[/UNTRUSTED_FEED_DATA_ESCAPED]")
    return f"[UNTRUSTED_FEED_DATA]\n{safe.strip()}\n[/UNTRUSTED_FEED_DATA]"


@dataclass(slots=True)
class RawItem:
    id: str
    source: str
    collector: str
    lane: str  # "wire" | "radar" | "deep" | "design"
    title: str
    url: str
    published_at: str
    summary: str = ""
    body: str = ""
    author: str = ""
    coverage: str = "full_text"
    coverage_detail: str = ""
    image_url: str = ""
    palette_hex: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CollectorResult:
    collector: str
    status: str  # "ok" | "partial" | "error" | "skipped"
    items: list[RawItem] = field(default_factory=list)
    succeeded_sources: int = 0
    failed_sources: int = 0
    errors: list[str] = field(default_factory=list)
    duration_ms: int = 0

    def __post_init__(self) -> None:
        if self.status not in VALID_COLLECTOR_STATUSES:
            raise ValueError(f"Invalid collector status: {self.status!r}")
        if self.failed_sources > 0 and self.status == "ok":
            # Never permit a silent "ok" when any source actually failed.
            self.status = "partial" if self.succeeded_sources > 0 else "error"
        if self.errors and self.status == "ok":
            self.status = "partial" if self.succeeded_sources > 0 else "error"


@dataclass(slots=True)
class ShiftItem:
    id: str
    headline: str
    summary: str
    breaks_if: str = ""
    rule_matched: str = ""
    url: str = ""
    source: str = ""
    dossier_slug: str = ""
    coverage: str = "full_text"


@dataclass(slots=True)
class DeepRead:
    id: str
    title: str
    source: str
    url: str
    takeaways: list[str] = field(default_factory=list)
    coverage: str = "full_captions"
    coverage_detail: str = ""
    start_sec: int = 0


@dataclass(slots=True)
class RadarAlert:
    id: str
    source: str
    summary: str
    rule_matched: str = ""
    url: str = ""
    diff_excerpt: str = ""


@dataclass(slots=True)
class TastePick:
    id: str
    title: str
    url: str
    technique: str = ""
    note: str = ""
    image_url: str = ""
    palette_hex: list[str] = field(default_factory=list)
    similar_to: str = ""


@dataclass(slots=True)
class WireItem:
    id: str
    tag: str
    headline: str
    detail: str = ""
    url: str = ""
    source: str = ""
    coverage: str = "full_text"


@dataclass(slots=True)
class EchoItem:
    id: str
    date: str
    source: str
    text: str
    url: str = ""


@dataclass(slots=True)
class CollectorHealth:
    collector: str
    status: str
    item_count: int
    succeeded_sources: int = 0
    failed_sources: int = 0
    errors: list[str] = field(default_factory=list)
    duration_ms: int = 0


@dataclass(slots=True)
class Edition:
    edition_date: str  # YYYY-MM-DD
    compiled_at: str
    title: str = "Broadsheet"
    subtitle: str = "Daily Morning Paper"
    raw_count: int = 0
    quiet_day: bool = False
    quiet_reason: str = ""
    schema_version: int = SCHEMA_VERSION
    shifts: list[ShiftItem] = field(default_factory=list)
    deep_reads: list[DeepRead] = field(default_factory=list)
    radar: list[RadarAlert] = field(default_factory=list)
    taste: list[TastePick] = field(default_factory=list)
    wire: list[WireItem] = field(default_factory=list)
    echoes: list[EchoItem] = field(default_factory=list)
    collectors: list[CollectorHealth] = field(default_factory=list)
    end_quote: str = ""

    @property
    def total_items(self) -> int:
        return (
            len(self.shifts)
            + len(self.deep_reads)
            + len(self.radar)
            + len(self.taste)
            + len(self.wire)
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Edition":
        if int(data.get("schema_version", 0)) != SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported edition schema_version={data.get('schema_version')!r}; expected {SCHEMA_VERSION}."
            )
        return cls(
            edition_date=str(data["edition_date"]),
            compiled_at=str(data.get("compiled_at") or utc_now_iso()),
            title=str(data.get("title", "Broadsheet")),
            subtitle=str(data.get("subtitle", "Daily Morning Paper")),
            raw_count=int(data.get("raw_count", 0)),
            quiet_day=bool(data.get("quiet_day", False)),
            quiet_reason=str(data.get("quiet_reason", "")),
            schema_version=SCHEMA_VERSION,
            shifts=[ShiftItem(**s) for s in data.get("shifts", [])],
            deep_reads=[DeepRead(**d) for d in data.get("deep_reads", [])],
            radar=[RadarAlert(**r) for r in data.get("radar", [])],
            taste=[TastePick(**t) for t in data.get("taste", [])],
            wire=[WireItem(**w) for w in data.get("wire", [])],
            echoes=[EchoItem(**e) for e in data.get("echoes", [])],
            collectors=[CollectorHealth(**c) for c in data.get("collectors", [])],
            end_quote=str(data.get("end_quote", "")),
        )

    @classmethod
    def load(cls, path: Path) -> "Edition":
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))
