"""Lightweight localhost HTTP server for Broadsheet Morning Paper + Taste Wall & Capture API."""

from __future__ import annotations

import email.parser
import email.policy
import hmac
import json
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .capture import (
    ALLOWED_VIDEO_EXTS,
    MAX_MEDIA_BYTES,
    capture_url_screenshot,
    extract_video_still,
    safe_media_file,
    save_data_url_image,
    save_image_bytes,
)
from .config import BroadsheetConfig
from .listen import build_podcast_rss, ingest_episode, parse_vtt, safe_listen_file
from .schema import clean_http_url, stable_item_id
from .store import BroadsheetStore


def is_allowed_host(host_header: str, allowed_hosts: list[str]) -> bool:
    if not host_header:
        return True
    hostname = host_header.strip().lower().split(":", 1)[0].strip("[]")
    return hostname in {h.lower() for h in allowed_hosts}


def is_extension_origin(origin: str) -> bool:
    return (origin or "").startswith(("chrome-extension://", "moz-extension://"))


def check_mutation_headers(headers: Any, allowed_hosts: list[str], allow_multipart: bool = False) -> tuple[bool, str]:
    token = os.environ.get("BROADSHEET_CAPTURE_TOKEN", "").strip()
    if token:
        auth = (headers.get("Authorization") or "").strip()
        if not auth.startswith("Bearer ") or not hmac.compare_digest(auth[7:].strip(), token):
            return False, "Missing or invalid Bearer token."

    origin = (headers.get("Origin") or "").strip()
    sec_site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sec_site in ("cross-site", "same-site") and not is_extension_origin(origin):
        return False, "Blocked cross-site mutation."
    sec_mode = (headers.get("Sec-Fetch-Mode") or "").strip().lower()
    if sec_mode == "no-cors":
        return False, "Blocked no-cors mutation."

    if origin and not is_extension_origin(origin):
        parsed = urlparse(origin)
        if (parsed.hostname or "").lower() not in {h.lower() for h in allowed_hosts}:
            return False, "Origin not allowed."

    ctype = (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if ctype == "application/json":
        return True, ""
    if allow_multipart and ctype == "multipart/form-data":
        client = (headers.get("X-Broadsheet-Client") or "").strip().lower()
        if client in ("web", "ios-shortcut", "extension", "cli") or is_extension_origin(origin):
            return True, ""
        return False, "Multipart capture requires X-Broadsheet-Client header."
    return False, "Content-Type must be application/json."


def _parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], tuple[str, bytes] | None]:
    raw_msg = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw_msg)
    fields: dict[str, str] = {}
    file_part: tuple[str, bytes] | None = None
    if msg.is_multipart():
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition") or ""
            fname = part.get_filename() or ""
            payload = part.get_payload(decode=True) or b""
            if fname and payload:
                file_part = (fname, payload)
            elif name:
                fields[name] = payload.decode("utf-8", errors="replace").strip()
    return fields, file_part


def _ingest_taste_payload(
    cfg: BroadsheetConfig,
    store: BroadsheetStore,
    title: str,
    url: str,
    note: str = "",
    technique: str = "",
    collection: str = "",
    palette_hex: list[str] | None = None,
    screenshot_data_url: str = "",
    file_part: tuple[str, bytes] | None = None,
    auto_screenshot: bool = False,
) -> dict[str, Any]:
    raw_url = (url or "").strip()
    clean_url = clean_http_url(raw_url)
    if raw_url and not clean_url:
        raise ValueError("Invalid URL: must be a valid http(s) address with no spaces.")
    clean_title = (title or clean_url or note[:60] or "Untitled find").strip()[:240]
    seed = clean_url or clean_title
    find_id = stable_item_id("taste", seed, note[:40])

    media_fname = ""
    extracted_palette: list[str] = list(palette_hex or [])
    if screenshot_data_url:
        media_fname, pal = save_data_url_image(cfg.taste_dir, find_id, screenshot_data_url)
        extracted_palette = extracted_palette or pal
    elif file_part:
        orig_name, raw_bytes = file_part
        ext = Path(orig_name).suffix.lower()
        if ext in ALLOWED_VIDEO_EXTS:
            media_fname, pal = extract_video_still(cfg.taste_dir, find_id, raw_bytes, ext_hint=ext)
        else:
            media_fname, pal = save_image_bytes(cfg.taste_dir, find_id, raw_bytes, ext_hint=ext)
        extracted_palette = extracted_palette or pal
    elif auto_screenshot and clean_url:
        media_fname, pal = capture_url_screenshot(cfg.taste_dir, find_id, clean_url)
        extracted_palette = extracted_palette or pal

    image_url = f"/taste/media/{media_fname}" if media_fname else ""
    return store.save_taste_find(
        find_id=find_id,
        title=clean_title,
        url=clean_url,
        note=note.strip()[:1000],
        technique=technique.strip()[:80],
        collection=collection.strip()[:64],
        media_path=media_fname,
        image_url=image_url,
        palette_hex=extracted_palette,
    )


def make_handler(cfg: BroadsheetConfig) -> type[BaseHTTPRequestHandler]:
    site_root = cfg.site_dir.resolve()
    allowed = list(cfg.allowed_hosts)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # pragma: no cover
            pass

        def _cors_headers(self) -> None:
            origin = (self.headers.get("Origin") or "").strip()
            if is_extension_origin(origin):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Broadsheet-Client")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")

        def _send_json(self, code: int, data: Any) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self._cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _guard_host(self) -> bool:
            if not is_allowed_host(self.headers.get("Host") or "", allowed):
                self._send_json(403, {"error": "Host not allowed"})
                return False
            return True

        def do_OPTIONS(self) -> None:
            if not self._guard_host():
                return
            self.send_response(204)
            self._cors_headers()
            self.end_headers()

        def do_GET(self) -> None:
            if not self._guard_host():
                return
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/api/search":
                q = (qs.get("q") or [""])[0]
                kind = (qs.get("kind") or [""])[0]
                with BroadsheetStore(cfg.db_path, readonly=True) as store:
                    self._send_json(200, {"results": store.search(q, kind_prefix=kind)})
                return

            if path == "/api/taste":
                hex_c = (qs.get("hex") or [""])[0].strip()
                q = (qs.get("q") or [""])[0].strip()
                col = (qs.get("collection") or [""])[0].strip()
                with BroadsheetStore(cfg.db_path, readonly=True) as store:
                    cols = store.list_taste_collections()
                    if hex_c:
                        try:
                            res = store.search_taste_by_color(hex_c, limit=40)
                        except ValueError as exc:
                            self._send_json(400, {"error": str(exc)})
                            return
                        self._send_json(200, {"results": res, "collections": cols})
                        return
                    if q:
                        hits = store.search(q, kind_prefix="taste", limit=40)
                        by_id = {f["id"]: f for f in store.list_taste_finds(limit=500)}
                        res = [by_id[h["doc_id"].removeprefix("taste:")] for h in hits if h["doc_id"].removeprefix("taste:") in by_id]
                        self._send_json(200, {"results": res, "collections": cols})
                        return
                    self._send_json(200, {"results": store.list_taste_finds(limit=200, collection=col), "collections": cols})
                return

            if path == "/api/status":
                with BroadsheetStore(cfg.db_path, readonly=True) as store:
                    self._send_json(200, {"collectors": store.recent_collector_runs(limit=15)})
                return

            if path == "/api/listen":
                with BroadsheetStore(cfg.db_path, readonly=True) as store:
                    eps = store.list_listen_episodes(limit=100)
                    for ep in eps:
                        if ep.get("vtt_path"):
                            vf = safe_listen_file(cfg.workspace, ep["vtt_path"])
                            ep["cues"] = parse_vtt(vf.read_text(encoding="utf-8", errors="replace")) if vf else []
                        else:
                            ep["cues"] = []
                    moms = store.list_listen_moments(limit=200)
                self._send_json(200, {"episodes": eps, "moments": moms})
                return

            if path == "/podcast.xml":
                host_hdr = self.headers.get("Host") or f"{cfg.server_host}:{cfg.server_port}"
                base_url = f"http://{host_hdr}"
                with BroadsheetStore(cfg.db_path, readonly=True) as store:
                    xml_str = build_podcast_rss(cfg.title, base_url, store.list_listen_episodes(limit=50), cfg.workspace)
                raw = xml_str.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/rss+xml; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if path.startswith("/listen/media/"):
                fname = unquote(path.removeprefix("/listen/media/"))
                target = safe_listen_file(cfg.workspace, fname)
                if not target:
                    self._send_json(404, {"error": "Audio or VTT not found"})
                    return
                ctype = "text/vtt; charset=utf-8" if target.suffix.lower() == ".vtt" else (mimetypes.guess_type(str(target))[0] or "application/octet-stream")
                total_size = target.stat().st_size
                range_hdr = (self.headers.get("Range") or "").strip()
                if range_hdr.startswith("bytes="):
                    spec = range_hdr[6:].split(",", 1)[0].strip()
                    start_s, _, end_s = spec.partition("-")
                    try:
                        start = int(start_s) if start_s else 0
                        end = int(end_s) if end_s else total_size - 1
                    except ValueError:
                        self.send_response(416)
                        self.end_headers()
                        return
                    if start < 0 or start >= total_size or end < start:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{total_size}")
                        self.end_headers()
                        return
                    end = min(end, total_size - 1)
                    chunk_len = end - start + 1
                    with target.open("rb") as fh:
                        fh.seek(start)
                        chunk = fh.read(chunk_len)
                    self.send_response(206)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                raw = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if path.startswith("/taste/media/"):
                fname = unquote(path.removeprefix("/taste/media/"))
                target = safe_media_file(cfg.taste_dir, fname)
                if not target:
                    self._send_json(404, {"error": "Media not found"})
                    return
                ctype, _ = mimetypes.guess_type(str(target))
                raw = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(raw)
                return

            rel = (
                "index.html" if path in ("", "/")
                else ("taste.html" if path in ("/taste", "/taste/")
                else ("listen.html" if path in ("/listen", "/listen/")
                else path.lstrip("/")))
            )
            target = (site_root / rel).resolve()
            if not str(target).startswith(str(site_root)) or not target.is_file():
                self._send_json(404, {"error": "Not found"})
                return
            ctype, _ = mimetypes.guess_type(str(target))
            raw = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            if not self._guard_host():
                return
            path = urlparse(self.path).path
            allow_mp = path in ("/api/taste/capture", "/api/taste/save")
            ok, err = check_mutation_headers(self.headers, allowed, allow_multipart=allow_mp)
            if not ok:
                self._send_json(403, {"error": err})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_MEDIA_BYTES:
                self._send_json(400, {"error": "Invalid body size"})
                return
            raw_body = self.rfile.read(length)
            ctype = (self.headers.get("Content-Type") or "").strip()

            if path in ("/api/taste/capture", "/api/taste/save"):
                try:
                    if ctype.lower().startswith("multipart/form-data"):
                        fields, file_part = _parse_multipart(ctype, raw_body)
                        with BroadsheetStore(cfg.db_path) as store:
                            saved = _ingest_taste_payload(
                                cfg, store,
                                title=fields.get("title", ""),
                                url=fields.get("url", ""),
                                note=fields.get("note", ""),
                                technique=fields.get("technique", ""),
                                collection=fields.get("collection", ""),
                                file_part=file_part,
                                auto_screenshot=file_part is None,
                            )
                    else:
                        body = json.loads(raw_body.decode("utf-8"))
                        with BroadsheetStore(cfg.db_path) as store:
                            saved = _ingest_taste_payload(
                                cfg, store,
                                title=str(body.get("title") or ""),
                                url=str(body.get("url") or ""),
                                note=str(body.get("note") or ""),
                                technique=str(body.get("technique") or ""),
                                collection=str(body.get("collection") or ""),
                                palette_hex=[str(c) for c in body.get("palette_hex", [])],
                                screenshot_data_url=str(body.get("screenshot_data_url") or ""),
                                auto_screenshot=bool(body.get("auto_screenshot", False)),
                            )
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self._send_json(200, {"saved": saved})
                return

            try:
                body = json.loads(raw_body.decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "Invalid JSON"})
                return

            if path == "/api/action":
                with BroadsheetStore(cfg.db_path) as store:
                    store.record_action(
                        action_type=str(body.get("action") or "open")[:40],
                        doc_id=str(body.get("doc_id") or "")[:120],
                        title=str(body.get("title") or "")[:240],
                        url=str(body.get("url") or "")[:500],
                    )
                self._send_json(200, {"ok": True})
                return

            if path == "/api/listen/add":
                src = str(body.get("url") or "").strip()
                if not src:
                    self._send_json(400, {"error": "url is required"})
                    return
                try:
                    ing = ingest_episode(
                        cfg.workspace,
                        source=src,
                        title=str(body.get("title") or ""),
                        channel=str(body.get("channel") or ""),
                        note=str(body.get("note") or ""),
                        vtt_text=str(body.get("vtt_text") or ""),
                        download_audio=bool(body.get("download_audio", False)),
                    )
                    with BroadsheetStore(cfg.db_path) as store:
                        saved = store.save_listen_episode(ing, transcript_plain=ing.get("transcript_plain", ""))
                    saved["cues"] = ing.get("cues", [])
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self._send_json(200, {"episode": saved})
                return

            if path == "/api/listen/progress":
                ep_id = str(body.get("id") or "").strip()
                if not ep_id:
                    self._send_json(400, {"error": "id is required"})
                    return
                with BroadsheetStore(cfg.db_path) as store:
                    updated = store.update_listen_progress(
                        ep_id,
                        position_sec=float(body.get("position_sec") or 0),
                        delta_listened_sec=float(body.get("delta_listened_sec") or 0),
                        played=body.get("played"),
                    )
                if not updated:
                    self._send_json(404, {"error": "Episode not found"})
                    return
                self._send_json(200, {"episode": updated})
                return

            if path == "/api/listen/moments":
                ep_id = str(body.get("episode_id") or "").strip()
                t_sec = float(body.get("time_sec") or 0)
                quote = str(body.get("quote") or "")
                note = str(body.get("note") or "")
                if not ep_id:
                    self._send_json(400, {"error": "episode_id is required"})
                    return
                mid = stable_item_id("moment", f"{ep_id}@{int(t_sec)}", quote[:40])
                try:
                    with BroadsheetStore(cfg.db_path) as store:
                        moment = store.add_listen_moment(mid, ep_id, t_sec, quote=quote, note=note)
                except ValueError as exc:
                    self._send_json(404, {"error": str(exc)})
                    return
                self._send_json(200, {"moment": moment})
                return

            self._send_json(404, {"error": "Not found"})

        def do_PATCH(self) -> None:
            if not self._guard_host():
                return
            ok, err = check_mutation_headers(self.headers, allowed)
            if not ok:
                self._send_json(403, {"error": err})
                return
            path = urlparse(self.path).path
            if not path.startswith("/api/taste/"):
                self._send_json(404, {"error": "Not found"})
                return
            find_id = unquote(path.removeprefix("/api/taste/"))
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 200_000:
                self._send_json(400, {"error": "Invalid body size"})
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "Invalid JSON"})
                return
            with BroadsheetStore(cfg.db_path) as store:
                updated = store.update_taste_find(
                    find_id,
                    title=body.get("title"),
                    note=body.get("note"),
                    collection=body.get("collection"),
                    technique=body.get("technique"),
                )
            if not updated:
                self._send_json(404, {"error": "Find not found"})
                return
            self._send_json(200, {"saved": updated})

        def do_DELETE(self) -> None:
            if not self._guard_host():
                return
            ok, err = check_mutation_headers(self.headers, allowed)
            if not ok:
                self._send_json(403, {"error": err})
                return
            path = urlparse(self.path).path
            if path.startswith("/api/taste/"):
                find_id = unquote(path.removeprefix("/api/taste/"))
                with BroadsheetStore(cfg.db_path) as store:
                    deleted = store.delete_taste_find(find_id)
                if not deleted:
                    self._send_json(404, {"error": "Find not found"})
                    return
                self._send_json(200, {"deleted": find_id})
                return
            if path.startswith("/api/listen/moments/"):
                mid = unquote(path.removeprefix("/api/listen/moments/"))
                with BroadsheetStore(cfg.db_path) as store:
                    deleted = store.delete_listen_moment(mid)
                if not deleted:
                    self._send_json(404, {"error": "Moment not found"})
                    return
                self._send_json(200, {"deleted": mid})
                return
            if path.startswith("/api/listen/"):
                ep_id = unquote(path.removeprefix("/api/listen/"))
                with BroadsheetStore(cfg.db_path) as store:
                    deleted = store.delete_listen_episode(ep_id)
                if not deleted:
                    self._send_json(404, {"error": "Episode not found"})
                    return
                self._send_json(200, {"deleted": ep_id})
                return
            self._send_json(404, {"error": "Not found"})

    return Handler


def serve_forever(cfg: BroadsheetConfig, host: str | None = None, port: int | None = None) -> None:
    bind_host = host or cfg.server_host
    bind_port = port or cfg.server_port
    httpd = ThreadingHTTPServer((bind_host, bind_port), make_handler(cfg))
    print(f"Broadsheet serving {cfg.site_dir} at http://{bind_host}:{bind_port}/ (Taste Wall at /taste)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
