"""Visual capture helpers for Broadsheet Taste: safe media storage, screenshots, video stills & hex palettes."""

from __future__ import annotations

import base64
import re
import shutil
import subprocess
from pathlib import Path

from .collectors.design import extract_palette_hex

DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|jpg|webp|gif);base64,([A-Za-z0-9+/=\s]+)$", re.I)
SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")
ALLOWED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
ALLOWED_VIDEO_EXTS = frozenset({".mp4", ".mov", ".webm", ".m4v"})
MAX_MEDIA_BYTES = 25 * 1024 * 1024  # 25 MB hard cap


def media_dir(taste_dir: Path) -> Path:
    d = taste_dir / "media"
    d.mkdir(parents=True, exist_ok=True)
    return d


def safe_media_file(taste_dir: Path, filename: str) -> Path | None:
    """Resolve a filename strictly inside `<taste_dir>/media` — blocks any path traversal."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        return None
    root = media_dir(taste_dir).resolve()
    target = (root / filename).resolve()
    if target.parent != root or not target.is_file():
        return None
    return target


def _ext_from_bytes(raw: bytes, fallback: str = ".png") -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if raw.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ".webp"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    return fallback


def save_image_bytes(taste_dir: Path, find_id: str, raw: bytes, ext_hint: str = "") -> tuple[str, list[str]]:
    """Save image bytes safely under `<taste_dir>/media/<find_id><ext>` and extract dominant hex swatches."""
    if not SAFE_ID_RE.match(find_id):
        raise ValueError("Invalid find_id")
    if not raw or len(raw) > MAX_MEDIA_BYTES:
        raise ValueError(f"Media payload empty or exceeds {MAX_MEDIA_BYTES // (1024 * 1024)} MB limit")
    ext = ext_hint.lower() if ext_hint.lower() in ALLOWED_IMAGE_EXTS else _ext_from_bytes(raw)
    fname = f"{find_id}{ext}"
    dest = media_dir(taste_dir) / fname
    dest.write_bytes(raw)
    palette = extract_palette_hex(raw)
    return fname, palette


def save_data_url_image(taste_dir: Path, find_id: str, data_url: str) -> tuple[str, list[str]]:
    m = DATA_URL_RE.match((data_url or "").strip())
    if not m:
        raise ValueError("Unsupported image data URL")
    ext = ".jpg" if m.group(1).lower() in ("jpg", "jpeg") else f".{m.group(1).lower()}"
    raw = base64.b64decode(m.group(2), validate=False)
    return save_image_bytes(taste_dir, find_id, raw, ext_hint=ext)


def extract_video_still(taste_dir: Path, find_id: str, video_bytes: bytes, ext_hint: str = ".mp4") -> tuple[str, list[str]]:
    """Save uploaded video and extract a crisp PNG still via ffmpeg (strict 20s timeout)."""
    if not SAFE_ID_RE.match(find_id):
        raise ValueError("Invalid find_id")
    if not video_bytes or len(video_bytes) > MAX_MEDIA_BYTES:
        raise ValueError("Video payload empty or too large")
    ext = ext_hint.lower() if ext_hint.lower() in ALLOWED_VIDEO_EXTS else ".mp4"
    vid_path = media_dir(taste_dir) / f"{find_id}{ext}"
    vid_path.write_bytes(video_bytes)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return "", []
    still_name = f"{find_id}.png"
    still_path = media_dir(taste_dir) / still_name
    proc = subprocess.run(
        [ffmpeg, "-y", "-ss", "00:00:01", "-i", str(vid_path), "-frames:v", "1", "-vf", "scale=1280:-1", str(still_path)],
        capture_output=True,
        timeout=20.0,
        check=False,
    )
    if proc.returncode != 0 or not still_path.is_file():
        return "", []
    return still_name, extract_palette_hex(still_path.read_bytes())


def capture_url_screenshot(taste_dir: Path, find_id: str, url: str, timeout: float = 20.0) -> tuple[str, list[str]]:
    """Best-effort 1440px headless Chromium screenshot for bare URLs (optional; never fails ingest)."""
    if not SAFE_ID_RE.match(find_id) or not url.startswith(("http://", "https://")):
        return "", []
    browser = shutil.which("chromium") or shutil.which("google-chrome") or shutil.which("chromium-browser")
    if not browser:
        return "", []
    fname = f"{find_id}.png"
    dest = media_dir(taste_dir) / fname
    try:
        proc = subprocess.run(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--hide-scrollbars",
                "--window-size=1440,960",
                f"--screenshot={dest}",
                url,
            ],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode == 0 and dest.is_file() and dest.stat().st_size > 1000:
            return fname, extract_palette_hex(dest.read_bytes())
    except Exception:
        pass
    return "", []
