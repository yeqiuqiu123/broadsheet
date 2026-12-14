"""Zero-dependency JSON-RPC 2.0 stdio MCP server exposing Broadsheet editions, dossiers, echoes, and Taste."""

from __future__ import annotations

import json
import sys
from typing import Any

from . import __version__
from .config import BroadsheetConfig
from .render import render_edition_markdown
from .schema import Edition, stable_item_id
from .store import BroadsheetStore


class BroadsheetMCPServer:
    def __init__(self, cfg: BroadsheetConfig) -> None:
        self.cfg = cfg

    def list_resources(self) -> list[dict[str, Any]]:
        return [
            {
                "uri": "broadsheet://editions/latest",
                "name": "Latest Morning Edition (Markdown)",
                "mimeType": "text/markdown",
                "annotations": {"audience": ["user", "assistant"], "priority": 1.0},
            },
            {
                "uri": "broadsheet://editions/latest.json",
                "name": "Latest Morning Edition (JSON v2)",
                "mimeType": "application/json",
                "annotations": {"audience": ["assistant"], "priority": 0.9},
            },
            {
                "uri": "broadsheet://dossiers",
                "name": "Standing Dossiers",
                "mimeType": "application/json",
                "annotations": {"audience": ["assistant"], "priority": 0.8},
            },
            {
                "uri": "broadsheet://echoes",
                "name": "Spaced-Recall Echoes",
                "mimeType": "application/json",
                "annotations": {"audience": ["user", "assistant"], "priority": 0.6},
            },
            {
                "uri": "broadsheet://taste",
                "name": "Saved Taste Finds & Palettes",
                "mimeType": "application/json",
                "annotations": {"audience": ["assistant"], "priority": 0.85},
            },
            {
                "uri": "broadsheet://listen",
                "name": "Listen Audio Queue & Saved Moments",
                "mimeType": "application/json",
                "annotations": {"audience": ["user", "assistant"], "priority": 0.75},
            },
        ]

    def read_resource(self, uri: str) -> dict[str, Any]:
        if uri in ("broadsheet://editions/latest", "broadsheet://editions/latest.json"):
            files = sorted(self.cfg.editions_dir.glob("*.json"), reverse=True)
            if not files:
                return {"uri": uri, "mimeType": "text/plain", "text": "No editions compiled yet."}
            ed = Edition.load(files[0])
            if uri.endswith(".json"):
                return {"uri": uri, "mimeType": "application/json", "text": json.dumps(ed.to_dict(), indent=2)}
            return {"uri": uri, "mimeType": "text/markdown", "text": render_edition_markdown(ed)}

        with BroadsheetStore(self.cfg.db_path) as store:
            if uri == "broadsheet://dossiers":
                return {"uri": uri, "mimeType": "application/json", "text": json.dumps(store.list_dossiers(), indent=2)}
            if uri == "broadsheet://echoes":
                ed_files = sorted(self.cfg.editions_dir.glob("*.json"), reverse=True)
                today = ed_files[0].stem if ed_files else "2099-01-01"
                return {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(store.pick_echo_candidates(today, limit=10), indent=2),
                }
            if uri == "broadsheet://taste":
                return {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(store.list_taste_finds(limit=50), indent=2),
                }
            if uri == "broadsheet://listen":
                return {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(
                        {"episodes": store.list_listen_episodes(limit=50), "moments": store.list_listen_moments(limit=100)},
                        indent=2,
                    ),
                }
        raise ValueError(f"Unknown resource URI: {uri}")

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "search_broadsheet",
                "description": "Search indexed editions, shifts, papers, and Taste finds using SQLite FTS5 BM25.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "kind": {"type": "string", "description": "Optional prefix: edition:, raw:, taste"},
                        "limit": {"type": "integer", "default": 10},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "get_broadsheet_doc",
                "description": "Fetch one document by doc_id via O(1) PRIMARY KEY lookup.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"doc_id": {"type": "string"}},
                    "required": ["doc_id"],
                },
            },
            {
                "name": "taste_find",
                "description": "Search saved visual Taste finds by text query and/or perceptual hex color similarity (CIE-Lab).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "default": ""},
                        "hex_color": {"type": "string", "description": "Optional #rrggbb swatch to match visually"},
                        "limit": {"type": "integer", "default": 8},
                    },
                },
            },
            {
                "name": "taste_save",
                "description": "Save a visual design find with note, technique, and hex palette into Broadsheet.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "url": {"type": "string"},
                        "note": {"type": "string", "default": ""},
                        "technique": {"type": "string", "default": ""},
                        "collection": {"type": "string", "default": ""},
                        "palette_hex": {"type": "array", "items": {"type": "string"}, "default": []},
                    },
                    "required": ["title", "url"],
                },
            },
        ]

    def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        with BroadsheetStore(self.cfg.db_path) as store:
            if name == "search_broadsheet":
                hits = store.search(
                    str(args.get("query") or ""),
                    kind_prefix=str(args.get("kind") or ""),
                    limit=int(args.get("limit", 10)),
                )
                return {"results": hits}
            if name == "get_broadsheet_doc":
                return {"doc": store.get_doc(str(args.get("doc_id") or ""))}
            if name == "taste_find":
                hex_c = str(args.get("hex_color") or "").strip()
                q = str(args.get("query") or "").strip()
                lim = int(args.get("limit", 8))
                if hex_c:
                    return {"results": store.search_taste_by_color(hex_c, limit=lim)}
                if q:
                    return {"results": store.search(q, kind_prefix="taste", limit=lim)}
                return {"results": store.list_taste_finds(limit=lim)}
            if name == "taste_save":
                title = str(args["title"])
                url = str(args["url"])
                saved = store.save_taste_find(
                    find_id=stable_item_id("taste", url, title),
                    title=title,
                    url=url,
                    note=str(args.get("note") or ""),
                    technique=str(args.get("technique") or ""),
                    collection=str(args.get("collection") or ""),
                    palette_hex=[str(c) for c in args.get("palette_hex", [])],
                )
                return {"saved": saved}
        raise ValueError(f"Unknown tool: {name}")

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if method == "notifications/initialized":
            return None

        try:
            if method == "initialize":
                result: Any = {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {"resources": {}, "tools": {}},
                    "serverInfo": {"name": "broadsheet", "version": __version__},
                }
            elif method == "resources/list":
                result = {"resources": self.list_resources()}
            elif method == "resources/read":
                result = {"contents": [self.read_resource(str(params.get("uri") or ""))]}
            elif method == "tools/list":
                result = {"tools": self.list_tools()}
            elif method == "tools/call":
                out = self.call_tool(str(params.get("name") or ""), dict(params.get("arguments") or {}))
                result = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=2)}]}
            else:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)}}


def run_stdio_mcp(cfg: BroadsheetConfig) -> None:
    srv = BroadsheetMCPServer(cfg)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = srv.handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
