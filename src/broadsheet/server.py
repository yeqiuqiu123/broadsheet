"""Lightweight localhost HTTP server for Broadsheet with strict Host/Origin/CSRF protection."""

from __future__ import annotations

import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import BroadsheetConfig
from .schema import stable_item_id
from .store import BroadsheetStore


def is_allowed_host(host_header: str, allowed_hosts: list[str]) -> bool:
    if not host_header:
        return True
    hostname = host_header.strip().lower().split(":", 1)[0].strip("[]")
    return hostname in {h.lower() for h in allowed_hosts}


def check_mutation_headers(headers: Any, allowed_hosts: list[str]) -> tuple[bool, str]:
    sec_site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sec_site in ("cross-site", "same-site"):
        return False, "Blocked cross-site mutation."
    sec_mode = (headers.get("Sec-Fetch-Mode") or "").strip().lower()
    if sec_mode == "no-cors":
        return False, "Blocked no-cors mutation."
    origin = (headers.get("Origin") or "").strip()
    if origin:
        parsed = urlparse(origin)
        if (parsed.hostname or "").lower() not in {h.lower() for h in allowed_hosts}:
            return False, "Origin not allowed."
    ctype = (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        return False, "Content-Type must be application/json."
    return True, ""


def make_handler(cfg: BroadsheetConfig) -> type[BaseHTTPRequestHandler]:
    site_root = cfg.site_dir.resolve()
    allowed = list(cfg.allowed_hosts)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # pragma: no cover
            pass

        def _send_json(self, code: int, data: Any) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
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
                hex_c = (qs.get("hex") or [""])[0]
                with BroadsheetStore(cfg.db_path, readonly=True) as store:
                    if hex_c:
                        try:
                            res = store.search_taste_by_color(hex_c)
                        except ValueError as exc:
                            self._send_json(400, {"error": str(exc)})
                            return
                        self._send_json(200, {"results": res})
                    else:
                        self._send_json(200, {"results": store.list_taste_finds()})
                return

            if path == "/api/status":
                with BroadsheetStore(cfg.db_path, readonly=True) as store:
                    self._send_json(200, {"collectors": store.recent_collector_runs(limit=15)})
                return

            rel = "index.html" if path in ("", "/") else path.lstrip("/")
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
            ok, err = check_mutation_headers(self.headers, allowed)
            if not ok:
                self._send_json(403, {"error": err})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 1_000_000:
                self._send_json(400, {"error": "Invalid body size"})
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "Invalid JSON"})
                return

            path = urlparse(self.path).path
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

            if path == "/api/taste/save":
                title = str(body.get("title") or "").strip()
                url = str(body.get("url") or "").strip()
                if not title or not url:
                    self._send_json(400, {"error": "title and url are required"})
                    return
                with BroadsheetStore(cfg.db_path) as store:
                    saved = store.save_taste_find(
                        find_id=stable_item_id("taste", url, title),
                        title=title,
                        url=url,
                        note=str(body.get("note") or ""),
                        technique=str(body.get("technique") or ""),
                        palette_hex=[str(c) for c in body.get("palette_hex", [])],
                    )
                self._send_json(200, {"saved": saved})
                return

            self._send_json(404, {"error": "Not found"})

    return Handler


def serve_forever(cfg: BroadsheetConfig, host: str | None = None, port: int | None = None) -> None:
    bind_host = host or cfg.server_host
    bind_port = port or cfg.server_port
    httpd = ThreadingHTTPServer((bind_host, bind_port), make_handler(cfg))
    print(f"Broadsheet serving {cfg.site_dir} at http://{bind_host}:{bind_port}/")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
