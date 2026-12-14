"""Broadsheet Listen: audio & synced VTT transcript ingestion + private /podcast.xml RSS builder."""

from __future__ import annotations

import html
import re
import shutil
import subprocess
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any

from .collectors import http_get
from .collectors.youtube import CAPTION_URL_RE
from .schema import clean_http_url, stable_item_id, utc_now_iso

SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")
YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})")
VTT_TS_RE = re.compile(
    r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?\s*-->\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?"
)
ALLOWED_AUDIO_EXTS = frozenset({".mp3", ".m4a", ".ogg", ".opus", ".wav", ".aac", ".vtt"})


def listen_media_dir(workspace: Path) -> Path:
    d = workspace / "listen" / "media"
    d.mkdir(parents=True, exist_ok=True)
    return d


def safe_listen_file(workspace: Path, filename: str) -> Path | None:
    """Resolve a filename strictly inside `<workspace>/listen/media` — blocks path traversal."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        return None
    root = listen_media_dir(workspace).resolve()
    target = (root / filename).resolve()
    if target.parent != root or not target.is_file():
        return None
    return target


def _ts_to_seconds(h: str | None, m: str, s: str, ms: str | None) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + (int((ms or "0").ljust(3, "0")[:3]) / 1000.0)


def _fmt_vtt_ts(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def parse_vtt(vtt_text: str) -> list[dict[str, Any]]:
    """Parse WEBVTT text into structured `[{start, end, text}]` cues."""
    cues: list[dict[str, Any]] = []
    lines = (vtt_text or "").replace("\r\n", "\n").splitlines()
    i = 0
    while i < len(lines):
        m = VTT_TS_RE.search(lines[i])
        if m:
            start = _ts_to_seconds(m.group(1), m.group(2), m.group(3), m.group(4))
            end = _ts_to_seconds(m.group(5), m.group(6), m.group(7), m.group(8))
            i += 1
            buf: list[str] = []
            while i < len(lines) and lines[i].strip():
                clean = re.sub(r"<[^>]+>", "", lines[i]).strip()
                if clean:
                    buf.append(html.unescape(clean))
                i += 1
            text = " ".join(buf).strip()
            if text:
                cues.append({"start": round(start, 2), "end": round(end, 2), "text": text})
        else:
            i += 1
    return cues


def extract_youtube_id(url: str) -> str:
    m = YT_ID_RE.search(url or "")
    return m.group(1) if m else ""


def fetch_youtube_vtt(video_id: str, timeout: float = 12.0) -> str:
    """Pull free YouTube timed-text captions and format them as standard WEBVTT."""
    watch_html = http_get(f"https://www.youtube.com/watch?v={video_id}", timeout=timeout).decode("utf-8", errors="replace")
    m = CAPTION_URL_RE.search(watch_html)
    if not m:
        return ""
    caption_url = m.group(1).replace("\\u0026", "&")
    xml_bytes = http_get(caption_url, timeout=timeout)
    root = ET.fromstring(xml_bytes)
    out = ["WEBVTT", ""]
    for node in root.findall(".//text"):
        start = float(node.attrib.get("start", "0") or 0)
        dur = float(node.attrib.get("dur", "3") or 3)
        txt = html.unescape("".join(node.itertext())).replace("\n", " ").strip()
        if txt:
            out.append(f"{_fmt_vtt_ts(start)} --> {_fmt_vtt_ts(start + max(0.5, dur))}")
            out.append(txt)
            out.append("")
    return "\n".join(out) if len(out) > 2 else ""


def probe_duration_seconds(path: Path) -> int:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe or not path.is_file():
        return 0
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return max(0, int(round(float(proc.stdout.strip()))))
    except Exception:
        pass
    return 0


def ingest_episode(
    workspace: Path,
    source: str,
    title: str = "",
    channel: str = "",
    note: str = "",
    vtt_text: str = "",
    vtt_file: Path | None = None,
    download_audio: bool = False,
) -> dict[str, Any]:
    """Ingest a URL or local audio file into `<workspace>/listen/media/` with honest status & VTT cues."""
    mdir = listen_media_dir(workspace)
    raw_src = (source or "").strip()
    is_url = raw_src.startswith(("http://", "https://"))
    clean_url = clean_http_url(raw_src) if is_url else ""
    if is_url and not clean_url:
        raise ValueError("Invalid URL: must be a valid http(s) address with no spaces.")

    local_src = Path(raw_src).expanduser() if not is_url else None
    if local_src is not None and not local_src.is_file():
        raise FileNotFoundError(f"Audio file not found: {local_src}")

    ep_id = stable_item_id("listen", clean_url or str(local_src), title)
    ep_title = (title or (local_src.stem if local_src else "") or clean_url).strip()[:240]
    ep_channel = (channel or (urllib.parse.urlparse(clean_url).hostname or "" if clean_url else "Local")).strip()[:120]

    audio_fname = ""
    audio_url = ""
    duration_sec = 0
    status = "ready"
    error_msg = ""

    if local_src is not None:
        ext = local_src.suffix.lower() if local_src.suffix.lower() in ALLOWED_AUDIO_EXTS else ".mp3"
        audio_fname = f"{ep_id}{ext}"
        dest = mdir / audio_fname
        shutil.copy2(local_src, dest)
        audio_url = f"/listen/media/{audio_fname}"
        duration_sec = probe_duration_seconds(dest)
    else:
        yt_id = extract_youtube_id(clean_url)
        if yt_id:
            if not vtt_text and not vtt_file:
                try:
                    vtt_text = fetch_youtube_vtt(yt_id)
                except Exception:
                    vtt_text = ""
            ytdlp = shutil.which("yt-dlp")
            if download_audio and ytdlp:
                out_tpl = str(mdir / f"{ep_id}.%(ext)s")
                proc = subprocess.run(
                    [ytdlp, "-x", "--audio-format", "m4a", "--audio-quality", "64K", "--no-playlist", "-o", out_tpl, clean_url],
                    capture_output=True,
                    text=True,
                    timeout=180.0,
                    check=False,
                )
                cand = mdir / f"{ep_id}.m4a"
                if proc.returncode == 0 and cand.is_file():
                    audio_fname = cand.name
                    audio_url = f"/listen/media/{audio_fname}"
                    duration_sec = probe_duration_seconds(cand)
                else:
                    status = "error"
                    error_msg = (proc.stderr or "yt-dlp failed").strip()[:300]
            else:
                audio_url = clean_url
        else:
            audio_url = clean_url
            if download_audio and any(clean_url.lower().split("?")[0].endswith(ext) for ext in (".mp3", ".m4a", ".ogg", ".wav")):
                try:
                    ext = Path(urllib.parse.urlparse(clean_url).path).suffix.lower() or ".mp3"
                    raw_audio = http_get(clean_url, timeout=30.0, max_bytes=80_000_000)
                    audio_fname = f"{ep_id}{ext}"
                    dest = mdir / audio_fname
                    dest.write_bytes(raw_audio)
                    audio_url = f"/listen/media/{audio_fname}"
                    duration_sec = probe_duration_seconds(dest)
                except Exception as exc:
                    status = "error"
                    error_msg = f"Audio download failed: {exc}"[:300]

    vtt_fname = ""
    raw_vtt = vtt_text
    if not raw_vtt and vtt_file and vtt_file.is_file():
        raw_vtt = vtt_file.read_text(encoding="utf-8", errors="replace")
    if raw_vtt and raw_vtt.strip():
        vtt_fname = f"{ep_id}.vtt"
        (mdir / vtt_fname).write_text(raw_vtt, encoding="utf-8")

    cues = parse_vtt(raw_vtt)
    transcript_plain = " ".join(c["text"] for c in cues)[:40_000]
    if duration_sec == 0 and cues:
        duration_sec = int(round(cues[-1]["end"]))

    return {
        "id": ep_id,
        "title": ep_title,
        "channel": ep_channel,
        "source_url": clean_url,
        "audio_url": audio_url,
        "audio_path": audio_fname,
        "vtt_path": vtt_fname,
        "vtt_url": f"/listen/media/{vtt_fname}" if vtt_fname else "",
        "duration_sec": duration_sec,
        "status": status,
        "error_msg": error_msg,
        "note": note.strip()[:1000],
        "transcript_plain": transcript_plain,
        "cues": cues,
        "created_at": utc_now_iso(),
    }


def build_podcast_rss(title: str, base_url: str, episodes: list[dict[str, Any]], workspace: Path) -> str:
    """Build a standards-compliant RSS 2.0 + iTunes + Podcasting 2.0 transcript `/podcast.xml` feed."""
    base = base_url.rstrip("/")
    now_rfc = format_datetime(datetime.now(timezone.utc))
    items_xml: list[str] = []

    for ep in episodes[:50]:
        if ep.get("status") == "error":
            continue
        raw_audio = str(ep.get("audio_url") or "")
        if not raw_audio:
            continue
        enc_url = f"{base}{raw_audio}" if raw_audio.startswith("/") else raw_audio
        ext = Path(urllib.parse.urlparse(enc_url).path).suffix.lower()
        mime = {".m4a": "audio/mp4", ".ogg": "audio/ogg", ".wav": "audio/wav", ".opus": "audio/opus"}.get(ext, "audio/mpeg")
        size = 0
        if ep.get("audio_path"):
            p = safe_listen_file(workspace, ep["audio_path"])
            if p:
                size = p.stat().st_size
        try:
            dt = datetime.fromisoformat(str(ep.get("created_at") or utc_now_iso()).replace("Z", "+00:00"))
            pub_rfc = format_datetime(dt)
        except Exception:
            pub_rfc = now_rfc
        vtt_tag = ""
        if ep.get("vtt_path"):
            vtt_url = f"{base}/listen/media/{urllib.parse.quote(ep['vtt_path'])}"
            vtt_tag = f'      <podcast:transcript url="{html.escape(vtt_url, quote=True)}" type="text/vtt" />\n'
        dur = int(ep.get("duration_sec") or 0)
        desc = ep.get("note") or f"{ep.get('channel') or 'Broadsheet'} — {ep.get('title')}"
        link_url = ep.get("source_url") or f"{base}/listen"
        items_xml.append(
            "    <item>\n"
            f"      <guid isPermaLink=\"false\">broadsheet-listen:{html.escape(str(ep['id']))}</guid>\n"
            f"      <title>{html.escape(str(ep['title']))}</title>\n"
            f"      <link>{html.escape(str(link_url))}</link>\n"
            f"      <pubDate>{pub_rfc}</pubDate>\n"
            f"      <description>{html.escape(str(desc))}</description>\n"
            f"      <itunes:author>{html.escape(str(ep.get('channel') or title))}</itunes:author>\n"
            f"      <itunes:duration>{dur}</itunes:duration>\n"
            f'      <enclosure url="{html.escape(enc_url, quote=True)}" length="{size}" type="{mime}" />\n'
            f"{vtt_tag}"
            "    </item>"
        )

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:podcast="https://podcastindex.org/namespace/1.0">\n'
        "  <channel>\n"
        f"    <title>{html.escape(title)} · Listen</title>\n"
        f"    <link>{html.escape(base)}/listen</link>\n"
        "    <description>Local-first personal audio queue published by Broadsheet.</description>\n"
        "    <language>en-us</language>\n"
        f"    <lastBuildDate>{now_rfc}</lastBuildDate>\n"
        "    <itunes:explicit>false</itunes:explicit>\n"
        + ("\n".join(items_xml) + "\n" if items_xml else "")
        + "  </channel>\n"
        "</rss>\n"
    )
