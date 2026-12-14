#!/usr/bin/env python3
"""Repeatable cold-start, LOC, dependency, and zero-leak benchmark for Broadsheet."""

from __future__ import annotations

import http.server
import json
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "broadsheet"
sys.path.insert(0, str(ROOT / "src"))

from broadsheet.agent import compile_edition
from broadsheet.collectors import run_all_collectors
from broadsheet.config import init_workspace, load_config
from broadsheet.mcp_server import BroadsheetMCPServer
from broadsheet.render import publish_site
from broadsheet.store import BroadsheetStore

LEAK_PATTERNS = [
    re.compile(r"/home/yeqiuqiu", re.I),
    re.compile(r"taile9551f", re.I),
    re.compile(r"\bfaloren\b", re.I),
    re.compile(r"\bhelm-rs\b", re.I),
    re.compile(r"\bavasa\b", re.I),
    re.compile(r"/mnt/nvme-data", re.I),
]

FIXTURE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Fixture Feed</title>
<item>
  <title>Major release v2.0 ships sandboxed tool execution and breaking SDK changes</title>
  <link>https://example.org/posts/v2-release</link>
  <pubDate>Mon, 14 Dec 2026 07:00:00 GMT</pubDate>
  <description>Release v2.0 cuts cold start latency by 80% with a breaking SDK migration and full read-only sandbox support.</description>
</item>
<item>
  <title>Why finishable morning briefings beat infinite read-it-later backlogs</title>
  <link>https://example.org/posts/finishable-editions</link>
  <pubDate>Mon, 14 Dec 2026 06:30:00 GMT</pubDate>
  <description>Hard per-slot caps and a deliberate End of Edition card remove unread guilt while preserving signal density.</description>
</item>
</channel></rss>"""

FIXTURE_ARXIV = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry>
  <id>https://arxiv.org/abs/2612.01234</id>
  <title>Sandboxed Coding Agents for Reliable Tool Use with Open Weights and Code</title>
  <published>2026-12-14T05:00:00Z</published>
  <summary>We evaluate prompt injection defenses for coding agent sandboxes and release runnable benchmark code improving reliability by 42%.</summary>
  <author><name>A. Researcher</name></author>
</entry>
</feed>"""

FIXTURE_DESIGN = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Design Fixture</title>
<item>
  <title>Editorial Print Grid Specimen with Hairline Rules</title>
  <link>https://example.org/design/editorial-grid</link>
  <pubDate>Mon, 14 Dec 2026 06:00:00 GMT</pubDate>
  <description>Monochrome bone paper layout with surgical terracotta accents and tabular figures.</description>
</item>
</channel></rss>"""


class _FixtureHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_: object) -> None:
        pass

    def do_GET(self) -> None:
        if self.path == "/rss.xml":
            data = FIXTURE_RSS
        elif self.path == "/arxiv.xml":
            data = FIXTURE_ARXIV
        elif self.path == "/design.xml":
            data = FIXTURE_DESIGN
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def count_core_loc() -> tuple[int, dict[str, int]]:
    per_file: dict[str, int] = {}
    total = 0
    for py in sorted(SRC.rglob("*.py")):
        n = len(py.read_text(encoding="utf-8").splitlines())
        per_file[str(py.relative_to(ROOT))] = n
        total += n
    return total, per_file


def check_zero_leaks() -> list[str]:
    hits: list[str] = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file() or any(p in path.parts for p in (".git", "__pycache__", ".venv", "dist", "build")):
            continue
        if path.name == "cold_start.py" or path.name == "run_gauntlet.py":
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for pat in LEAK_PATTERNS:
            if pat.search(text):
                hits.append(f"{path.relative_to(ROOT)} matched {pat.pattern}")
    return hits


def run_benchmark() -> int:
    total_loc, per_file = count_core_loc()
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = pyproject["project"].get("dependencies", [])
    leaks = check_zero_leaks()

    with socketserver.TCPServer(("127.0.0.1", 0), _FixtureHandler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            t0 = time.perf_counter()
            with tempfile.TemporaryDirectory(prefix="broadsheet-bench-") as tmp:
                ws = init_workspace(tmp)
                (ws / "broadsheet.toml").write_text(
                    f"""[edition]
title = "Broadsheet"
subtitle = "Daily Morning Paper"
max_shifts = 5
max_deep = 2
max_radar = 4
max_taste = 6
max_wire = 18

[agent]
runner = "deterministic"

[[rules]]
id = "breaking-release"
label = "Breaking release or major version"
match = "major release, breaking change, sandboxed"

[[sources.rss]]
name = "Fixture Feed"
url = "http://127.0.0.1:{port}/rss.xml"
lane = "wire"

[sources.arxiv]
enabled = true
api_url = "http://127.0.0.1:{port}/arxiv.xml"
include_terms = ["coding agent", "prompt injection", "sandbox"]
exclude_terms = ["clinical"]

[[sources.design]]
name = "Design Fixture"
url = "http://127.0.0.1:{port}/design.xml"
extract_palette = false
""",
                    encoding="utf-8",
                )
                cfg = load_config(ws)
                with BroadsheetStore(cfg.db_path) as store:
                    results = run_all_collectors(cfg, store, run_date="2026-12-14")
                    ed = compile_edition(cfg, store, edition_date="2026-12-14", collector_results=results)
                site = publish_site(cfg, edition=ed)
                mcp = BroadsheetMCPServer(cfg)
                resources = mcp.list_resources()
                elapsed = time.perf_counter() - t0

                html_ok = (site / "index.html").is_file() and "End of" in (site / "index.html").read_text(encoding="utf-8")
                taste_ok = (site / "taste.html").is_file()
                listen_ok = (site / "listen.html").is_file()
                podcast_ok = (site / "podcast.xml").is_file()
                llms_ok = (site / "llms.txt").is_file()
                feed_json = json.loads((site / "feed.json").read_text(encoding="utf-8"))
                feed_ok = feed_json.get("version") == "https://jsonfeed.org/version/1.1"
        finally:
            httpd.shutdown()

    summary = {
        "core_python_loc": total_loc,
        "loc_budget_ok": total_loc <= 5000,
        "core_dependencies": len(deps),
        "cold_start_seconds": round(elapsed, 4),
        "cold_start_under_2s": elapsed < 2.0,
        "zero_leak_hits": len(leaks),
        "leaks": leaks,
        "outputs": {
            "html_with_end_card": html_ok,
            "taste_wall_html": taste_ok,
            "listen_player_html": listen_ok,
            "podcast_rss_xml": podcast_ok,
            "llms_txt": llms_ok,
            "json_feed_1_1": feed_ok,
            "mcp_resources_count": len(resources),
        },
        "files": per_file,
    }
    print(json.dumps(summary, indent=2))
    ok = (
        total_loc <= 5000
        and len(deps) <= 2
        and elapsed < 2.0
        and len(leaks) == 0
        and html_ok
        and taste_ok
        and listen_ok
        and podcast_ok
        and llms_ok
        and feed_ok
        and len(resources) >= 6
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(run_benchmark())
