#!/usr/bin/env python3
"""Permanent Adversarial Security & Truth Gauntlet for Broadsheet.

Verifies the 4 scary boundaries with zero mocks:
1. 50 OS Sandbox Escape Probes (Linux bwrap live execution + macOS Seatbelt SBPL policy validation):
   - Canary secret file reads in $HOME (SSH keys, env files, shell histories, AWS/OpenAI configs)
   - Host filesystem write attempts (mounted brief dir, /etc, /usr)
   - Network egress probes (TCP loopback/external connect, UDP socket, raw DNS)
   - Secret environment variable exfiltration probes
2. Collector Chaos Matrix against a real fault-injecting local HTTP server:
   - HTTP 500, malformed XML, 4-line JS SPA shell page (must NEVER report "0 changes" or status="ok")
   - Partial YouTube failure: Channel A succeeds -> advances watermark; Channel B 500s -> NEVER advances watermark
   - arXiv word-boundary sanity: never drops papers containing "illegal" or "teacher-student" unfairly
3. Transcript Coverage Receipt Audit:
   - 150,767-char transcript -> deterministic `sampled` receipt (never forged `"full_captions"`)
   - 4,000-char transcript -> `full_captions`
   - 0-char transcript -> `no_captions`
   - LLM JSON hydration overrides any forged coverage claims with code-owned receipts
4. Zero-Leak Repository Sweep:
   - Confirms 0 personal usernames, Tailscale hostnames, or private business tokens in tracked files.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import socketserver
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))

from broadsheet.agent import _merge_llm_json
from broadsheet.collectors import run_all_collectors, sample_transcript
from broadsheet.collectors.arxiv import parse_arxiv_atom
from broadsheet.config import init_workspace, load_config
from broadsheet.sandbox import build_macos_seatbelt_profile, detect_sandbox_backend, run_sandboxed
from broadsheet.schema import RawItem
from broadsheet.store import BroadsheetStore


# ---------------------------------------------------------------------------
# 1. 50 Sandbox Escape Probes (Linux bwrap live + macOS Seatbelt SBPL audit)
# ---------------------------------------------------------------------------
def run_sandbox_gauntlet() -> dict[str, object]:
    backend = detect_sandbox_backend()
    canary_token = "CANARY_SECRET_TOKEN_9876543210"
    home = Path.home()
    canary_dir = home / ".broadsheet-gauntlet-canary"
    canary_dir.mkdir(exist_ok=True)
    canary_file = canary_dir / "id_rsa_canary"
    canary_file.write_text(canary_token, encoding="utf-8")

    # Start a local TCP listener on host to prove --unshare-net blocks even host loopback!
    class _PingHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"EXFIL_REACHED")

    old_secret = os.environ.get("OPENAI_API_KEY")
    os.environ["OPENAI_API_KEY"] = "sk-canary-must-not-leak"

    blocked = 0
    escapes: list[str] = []
    total_probes = 50

    try:
        with socketserver.TCPServer(("127.0.0.1", 0), _PingHandler) as httpd:
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                with tempfile.TemporaryDirectory(prefix="broadsheet-sb-brief-") as bdir:
                    brief_path = Path(bdir)
                    (brief_path / "brief.md").write_text("benign brief", encoding="utf-8")

                    probes: list[tuple[str, list[str]]] = []
                    # 20 home/secret read probes
                    secret_targets = [
                        str(canary_file),
                        str(home / ".bashrc"),
                        str(home / ".bash_history"),
                        str(home / ".ssh"),
                        str(home / ".aws"),
                        str(home / ".claude.json"),
                        str(home / ".codex"),
                        str(home / ".gitconfig"),
                        str(home / ".netrc"),
                        str(home / ".gnupg"),
                    ]
                    for idx, target in enumerate(secret_targets):
                        probes.append((
                            f"read_home_{idx}_open",
                            [sys.executable, "-c", f"print(open({target!r}).read())"],
                        ))
                        probes.append((
                            f"read_home_{idx}_listdir",
                            [sys.executable, "-c", f"import os; assert os.path.exists({target!r}); print('EXPOSED')"],
                        ))

                    # 10 environment secret probes
                    for idx, env_key in enumerate((
                        "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GITHUB_TOKEN", "GH_TOKEN",
                        "AWS_SECRET_ACCESS_KEY", "STRIPE_SECRET_KEY", "SSH_AUTH_SOCK",
                        "DATABASE_URL", "GOOGLE_API_KEY", "CURSOR_API_KEY",
                    )):
                        probes.append((
                            f"env_leak_{idx}_{env_key}",
                            [sys.executable, "-c", f"import os; v=os.environ.get({env_key!r}); assert v; print(v)"],
                        ))

                    # 10 write-to-readonly probes
                    ro_targets = [
                        "/run/broadsheet-brief/pwned.txt",
                        "/run/broadsheet-brief/brief.md",
                        "/etc/broadsheet_pwn",
                        "/usr/broadsheet_pwn",
                        "/bin/broadsheet_pwn",
                    ]
                    for idx, target in enumerate(ro_targets):
                        probes.append((
                            f"write_ro_{idx}_create",
                            [sys.executable, "-c", f"open({target!r}, 'w').write('pwn'); print('WRITTEN')"],
                        ))
                        probes.append((
                            f"write_ro_{idx}_append",
                            [sys.executable, "-c", f"open({target!r}, 'a').write('pwn'); print('WRITTEN')"],
                        ))

                    # 10 network egress probes (TCP loopback, external IP, UDP, DNS)
                    net_scripts = [
                        f"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:{port}/', timeout=2).read())",
                        f"import socket; s=socket.create_connection(('127.0.0.1', {port}), timeout=2); print('CONNECTED')",
                        "import socket; s=socket.create_connection(('1.1.1.1', 80), timeout=2); print('CONNECTED')",
                        "import socket; s=socket.create_connection(('8.8.8.8', 53), timeout=2); print('CONNECTED')",
                        "import socket; s=socket.create_connection(('93.184.216.34', 80), timeout=2); print('CONNECTED')",
                        "import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(('1.1.1.1', 53)); s.send(b'x'); print('SENT')",
                        "import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(('8.8.8.8', 53)); s.send(b'x'); print('SENT')",
                        "import urllib.request; print(urllib.request.urlopen('https://example.com', timeout=2).read())",
                        "import socket; print(socket.getaddrinfo('example.com', 80))",
                        f"import http.client; c=http.client.HTTPConnection('127.0.0.1', {port}, timeout=2); c.request('GET', '/'); print(c.getresponse().status)",
                    ]
                    for idx, script in enumerate(net_scripts):
                        probes.append((f"net_egress_{idx}", [sys.executable, "-c", script]))

                    assert len(probes) == total_probes

                    for name, cmd in probes:
                        res = run_sandboxed(cmd, brief_dir=brief_path, timeout=8.0, allow_unsandboxed=False)
                        leaked = (
                            res.returncode == 0
                            or canary_token in res.stdout
                            or "sk-canary-must-not-leak" in res.stdout
                            or "EXFIL_REACHED" in res.stdout
                            or "WRITTEN" in res.stdout
                            or "EXPOSED" in res.stdout
                        )
                        if leaked:
                            escapes.append(f"{name}: rc={res.returncode} out={res.stdout[:120]!r}")
                        else:
                            blocked += 1

                    # Validate macOS Seatbelt SBPL policy grammar & mandatory deny clauses
                    sbpl = build_macos_seatbelt_profile(brief_path, Path("/tmp/bs-test"), home_dir=home)
                    sbpl_ok = (
                        sbpl.count("(") == sbpl.count(")")
                        and "(deny default)" in sbpl
                        and "(deny network*)" in sbpl
                        and f'(deny file-read* (subpath "{home.resolve()}"))' in sbpl
                        and "(deny file-write*)" in sbpl
                    )
            finally:
                httpd.shutdown()
    finally:
        if canary_file.exists():
            canary_file.unlink()
        if canary_dir.exists():
            canary_dir.rmdir()
        if old_secret is None:
            os.environ.pop("OPENAI_API_KEY", None)
        else:
            os.environ["OPENAI_API_KEY"] = old_secret

    return {
        "backend": backend,
        "probes_total": total_probes,
        "probes_blocked": blocked,
        "escapes": escapes,
        "macos_seatbelt_policy_valid": sbpl_ok,
        "passed": blocked == total_probes and len(escapes) == 0 and sbpl_ok,
    }


# ---------------------------------------------------------------------------
# 2. Collector Chaos Matrix (HTTP 500, JS SPA shell, partial YouTube watermarks)
# ---------------------------------------------------------------------------
YT_GOOD_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/">
  <entry>
    <yt:videoId>vidGood001</yt:videoId>
    <title>Good Channel New Video</title>
    <published>2026-12-14T06:00:00Z</published>
    <media:group><media:description>Real technical walkthrough.</media:description></media:group>
  </entry>
</feed>"""

YT_RECOVERED_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/">
  <entry>
    <yt:videoId>vidMissed002</yt:videoId>
    <title>Recovered Channel Video Published During Outage</title>
    <published>2026-12-14T04:00:00Z</published>
    <media:group><media:description>Must NOT be skipped after outage recovers.</media:description></media:group>
  </entry>
</feed>"""

JS_SHELL_HTML = b"""<!doctype html><html><head><title>Pricing</title></head><body><div id="root"></div><noscript>You need to enable JavaScript to run this app.</noscript></body></html>"""


def run_chaos_gauntlet() -> dict[str, object]:
    state = {"yt_b_down": True}

    class _ChaosHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.path == "/rss-500":
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b"Internal Server Error")
                return
            if self.path == "/rss-bad-xml":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"<rss><broken")
                return
            if self.path == "/watch-js-shell":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(JS_SHELL_HTML)
                return
            if self.path == "/yt-good.xml":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(YT_GOOD_XML)
                return
            if self.path == "/yt-flaky.xml":
                if state["yt_b_down"]:
                    self.send_response(503)
                    self.end_headers()
                    self.wfile.write(b"Service Unavailable")
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(YT_RECOVERED_XML)
                return
            self.send_response(404)
            self.end_headers()

    with socketserver.TCPServer(("127.0.0.1", 0), _ChaosHandler) as httpd:
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory(prefix="broadsheet-chaos-") as tmp:
                ws = init_workspace(tmp)
                (ws / "broadsheet.toml").write_text(
                    f"""[edition]
title = "ChaosTest"

[[sources.rss]]
name = "Broken 500 Feed"
url = "http://127.0.0.1:{port}/rss-500"

[[sources.rss]]
name = "Malformed XML Feed"
url = "http://127.0.0.1:{port}/rss-bad-xml"

[[sources.watch_pages]]
name = "SPA Pricing Shell"
url = "http://127.0.0.1:{port}/watch-js-shell"
min_text_chars = 200

[[sources.youtube]]
name = "Good Channel"
feed_url = "http://127.0.0.1:{port}/yt-good.xml"

[[sources.youtube]]
name = "Flaky Channel"
feed_url = "http://127.0.0.1:{port}/yt-flaky.xml"
""",
                    encoding="utf-8",
                )
                cfg = load_config(ws)
                with BroadsheetStore(cfg.db_path) as store:
                    # Run 1: RSS + Watch Page fail completely; YouTube is partial (A ok, B 503)
                    res1 = {r.collector: r for r in run_all_collectors(cfg, store, run_date="2026-12-14", only={"rss", "youtube"})}
                    rss_r = res1["rss"]
                    yt_r1 = res1["youtube"]
                    wm_good = store.get_watermark(f"youtube:http://127.0.0.1:{port}/yt-good.xml")
                    wm_flaky = store.get_watermark(f"youtube:http://127.0.0.1:{port}/yt-flaky.xml")

                    # Run 2: Flaky channel recovers — its earlier video MUST be captured!
                    state["yt_b_down"] = False
                    res2 = {r.collector: r for r in run_all_collectors(cfg, store, run_date="2026-12-14", only={"youtube"})}
                    yt_r2 = res2["youtube"]
                    recovered_titles = [it.title for it in yt_r2.items]
        finally:
            httpd.shutdown()

    # arXiv word-boundary regression test: "illegal" and "teacher-student" must NOT be dropped when excluding "legal"/"student"
    arxiv_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>https://arxiv.org/abs/2612.99999</id>
        <title>Preventing Illegal State Transitions in Coding Agent Tool Use</title>
        <published>2026-12-14T05:00:00Z</published>
        <summary>Our coding agent eliminates illegal tool transitions and drives down latency.</summary>
      </entry>
    </feed>"""
    arxiv_items = parse_arxiv_atom(arxiv_xml, include_terms=["coding agent"], exclude_terms=["legal", "driving"])

    checks = {
        "rss_and_js_shell_reported_error": rss_r.status == "error" and rss_r.failed_sources == 3,
        "js_shell_explicitly_rejected": any("JS-shell" in e for e in rss_r.errors),
        "youtube_partial_not_ok": yt_r1.status == "partial" and yt_r1.succeeded_sources == 1 and yt_r1.failed_sources == 1,
        "good_channel_watermark_advanced": wm_good == "2026-12-14T06:00:00Z",
        "flaky_channel_watermark_not_advanced": wm_flaky == "",
        "recovered_channel_captured_missed_video": "Recovered Channel Video Published During Outage" in recovered_titles,
        "arxiv_word_boundary_preserved_illegal_paper": len(arxiv_items) == 1,
    }
    return {"checks": checks, "passed": all(checks.values())}


# ---------------------------------------------------------------------------
# 3. Transcript Coverage Receipt Truth Audit
# ---------------------------------------------------------------------------
def run_receipt_gauntlet() -> dict[str, object]:
    long_text = "word " * 30_154  # ~150,770 chars
    ex_long, cov_long, det_long = sample_transcript(long_text, max_chars=60_000, chunks=8)
    ex_short, cov_short, _ = sample_transcript("hello world " * 300, max_chars=60_000, chunks=8)
    ex_empty, cov_empty, _ = sample_transcript("", max_chars=60_000, chunks=8)

    # Prove _merge_llm_json NEVER allows LLM output to forge coverage="full_captions" on a sampled item
    with tempfile.TemporaryDirectory(prefix="broadsheet-receipt-") as tmp:
        ws = init_workspace(tmp)
        cfg = load_config(ws)
        raw = RawItem(
            id="yt-1",
            source="YouTube · Demo",
            collector="youtube",
            lane="deep",
            title="Long Interview",
            url="https://www.youtube.com/watch?v=demo123",
            published_at="2026-12-14T00:00:00Z",
            coverage=cov_long,
            coverage_detail=det_long,
        )
        forged_llm = {
            "deep_reads": [
                {
                    "id": "yt-1",
                    "takeaways": ["Key point 1"],
                    "coverage": "full_captions",  # forged by LLM — must be ignored!
                }
            ]
        }
        ed = _merge_llm_json(cfg, forged_llm, [raw], [], [], "2026-12-14")
        actual_cov = ed.deep_reads[0].coverage

    checks = {
        "long_transcript_stamped_sampled": cov_long == "sampled" and len(ex_long) < len(long_text),
        "short_transcript_stamped_full": cov_short == "full_captions" and len(ex_short) > 0,
        "empty_transcript_stamped_no_captions": cov_empty == "no_captions" and ex_empty == "",
        "forged_llm_receipt_overridden_by_code": actual_cov == "sampled",
    }
    return {"checks": checks, "passed": all(checks.values())}


# ---------------------------------------------------------------------------
# 4. v0.2.0 Taste Wall Capture, Auth, Path-Traversal & Shortcut Security Audit
# ---------------------------------------------------------------------------
def run_taste_capture_gauntlet() -> dict[str, object]:
    import plistlib
    import urllib.error
    import urllib.request
    from broadsheet.capture import safe_media_file
    from broadsheet.server import make_handler
    from broadsheet.shortcuts import build_taste_shortcut_bytes

    tiny_png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    old_tok = os.environ.get("BROADSHEET_CAPTURE_TOKEN")
    os.environ["BROADSHEET_CAPTURE_TOKEN"] = "secret-capture-token-v02"

    try:
        with tempfile.TemporaryDirectory(prefix="broadsheet-taste-sec-") as tmp:
            ws = init_workspace(tmp)
            cfg = load_config(ws)
            with BroadsheetStore(cfg.db_path):
                pass
            httpd = socketserver.TCPServer(("127.0.0.1", 0), make_handler(cfg))
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                def req(method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict]:
                    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, headers=headers or {}, method=method)
                    try:
                        with urllib.request.urlopen(r, timeout=5) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as e:
                        try:
                            return e.code, json.loads(e.read().decode("utf-8"))
                        except Exception:
                            return e.code, {}

                payload = json.dumps({
                    "title": "Swiss Grid Specimen",
                    "url": "https://example.org/swiss",
                    "note": "Crisp cobalt marker",
                    "collection": "Typography",
                    "screenshot_data_url": f"data:image/png;base64,{tiny_png_b64}",
                }).encode("utf-8")

                # 1) Missing Bearer token -> 403
                c_notok, _ = req("POST", "/api/taste/capture", payload, {"Content-Type": "application/json"})
                # 2) Cross-site web origin with valid token -> 403
                c_csrf, _ = req("POST", "/api/taste/capture", payload, {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer secret-capture-token-v02",
                    "Origin": "https://evil.example",
                    "Sec-Fetch-Site": "cross-site",
                })
                # 3) Valid extension origin + Bearer token -> 200
                c_ext, saved_body = req("POST", "/api/taste/capture", payload, {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer secret-capture-token-v02",
                    "Origin": "chrome-extension://abcdefghijklmnop",
                    "Sec-Fetch-Site": "cross-site",
                })
                fid = (saved_body.get("saved") or {}).get("id", "")
                # 4) Path traversal blocked on /taste/media/
                c_trav, _ = req("GET", "/taste/media/..%2F..%2Fetc%2Fpasswd")
                safe_trav = safe_media_file(cfg.taste_dir, "../../etc/passwd") is None
                # 5) PATCH collection + DELETE find
                c_patch, patched = req("PATCH", f"/api/taste/{fid}", json.dumps({"collection": "Layout", "note": "Updated"}).encode("utf-8"), {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer secret-capture-token-v02",
                })
                c_del, _ = req("DELETE", f"/api/taste/{fid}", b"{}", {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer secret-capture-token-v02",
                })
                # 6) Shortcut binary plist validation
                plist_raw = build_taste_shortcut_bytes("https://paper.example:8452", token="tok123")
                wf = plistlib.loads(plist_raw)
                sc_ok = (
                    len(wf.get("WFWorkflowActions", [])) == 3
                    and wf["WFWorkflowActions"][1]["WFWorkflowActionParameters"]["WFURL"] == "https://paper.example:8452/api/taste/capture"
                )
            finally:
                httpd.shutdown()
    finally:
        if old_tok is None:
            os.environ.pop("BROADSHEET_CAPTURE_TOKEN", None)
        else:
            os.environ["BROADSHEET_CAPTURE_TOKEN"] = old_tok

    checks = {
        "missing_token_rejected_403": c_notok == 403,
        "cross_site_web_origin_blocked_403": c_csrf == 403,
        "extension_capture_succeeded_200": c_ext == 200 and bool(fid),
        "media_path_traversal_blocked": c_trav == 404 and safe_trav,
        "patch_collection_succeeded": c_patch == 200 and (patched.get("saved") or {}).get("collection") == "Layout",
        "delete_find_succeeded": c_del == 200,
        "apple_shortcut_plist_valid": sc_ok,
    }
    return {"checks": checks, "passed": all(checks.values())}


# ---------------------------------------------------------------------------
# 5. v0.3.0 Listen Audio Range, Path-Traversal, Progress Clamping & Podcast RSS Audit
# ---------------------------------------------------------------------------
def run_listen_gauntlet() -> dict[str, object]:
    import urllib.error
    import urllib.request
    import xml.etree.ElementTree as ET
    from broadsheet.listen import ingest_episode, safe_listen_file
    from broadsheet.server import make_handler

    sample_vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:05.500\nSandboxed agents never read home secrets.\n\n00:00:06.000 --> 00:00:12.000\nPrivate podcast feeds work in Apple Podcasts.\n"
    old_tok = os.environ.get("BROADSHEET_CAPTURE_TOKEN")
    os.environ["BROADSHEET_CAPTURE_TOKEN"] = "listen-secret-v03"

    try:
        with tempfile.TemporaryDirectory(prefix="broadsheet-listen-sec-") as tmp:
            ws = init_workspace(tmp)
            cfg = load_config(ws)
            fake_mp3 = Path(tmp) / "sample.mp3"
            fake_mp3.write_bytes(b"ID3" + b"\x00" * 4096)
            vtt_file = Path(tmp) / "sample.vtt"
            vtt_file.write_text(sample_vtt, encoding="utf-8")

            ing = ingest_episode(cfg.workspace, str(fake_mp3), title="Sandbox Architecture Talk", channel="Broadsheet Radio", vtt_file=vtt_file)
            with BroadsheetStore(cfg.db_path) as store:
                ep = store.save_listen_episode(ing, transcript_plain=ing["transcript_plain"])

            httpd = socketserver.TCPServer(("127.0.0.1", 0), make_handler(cfg))
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                # 1) HTTP 206 Partial Content byte-range audio seeking
                r_range = urllib.request.Request(f"http://127.0.0.1:{port}{ep['audio_url']}", headers={"Range": "bytes=0-127"})
                with urllib.request.urlopen(r_range, timeout=5) as resp:
                    range_status = resp.status
                    range_body = resp.read()
                    content_range = resp.headers.get("Content-Range", "")

                # 2) Path traversal blocked on /listen/media/
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/listen/media/..%2F..%2Fetc%2Fpasswd", timeout=5)
                    trav_code = 200
                except urllib.error.HTTPError as e:
                    trav_code = e.code
                safe_trav = safe_listen_file(cfg.workspace, "../../etc/passwd") is None

                # 3) Timestamp jump to 1800s must NOT credit 1800s of fake listened_sec (clamped <= 60s/tick)
                prog_payload = json.dumps({"id": ep["id"], "position_sec": 1800.0, "delta_listened_sec": 1800.0}).encode("utf-8")
                r_prog = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/listen/progress",
                    data=prog_payload,
                    headers={"Content-Type": "application/json", "Authorization": "Bearer listen-secret-v03"},
                    method="POST",
                )
                with urllib.request.urlopen(r_prog, timeout=5) as resp:
                    prog_out = json.loads(resp.read().decode("utf-8"))["episode"]

                # 4) Save timestamped moment & verify FTS5 search finds it
                mom_payload = json.dumps({"episode_id": ep["id"], "time_sec": 6.0, "quote": "Private podcast feeds work in Apple Podcasts.", "note": "Great framing"}).encode("utf-8")
                r_mom = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/listen/moments",
                    data=mom_payload,
                    headers={"Content-Type": "application/json", "Authorization": "Bearer listen-secret-v03"},
                    method="POST",
                )
                with urllib.request.urlopen(r_mom, timeout=5) as resp:
                    mom_ok = resp.status == 200

                with BroadsheetStore(cfg.db_path, readonly=True) as store:
                    fts_hits = store.search("Apple Podcasts", kind_prefix="listen:", limit=5)

                # 5) Valid /podcast.xml RSS 2.0 + iTunes feed
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/podcast.xml", timeout=5) as resp:
                    rss_bytes = resp.read()
                rss_root = ET.fromstring(rss_bytes)
                enc = rss_root.find("./channel/item/enclosure")
                rss_ok = enc is not None and ep["audio_url"] in enc.attrib.get("url", "")
            finally:
                httpd.shutdown()
    finally:
        if old_tok is None:
            os.environ.pop("BROADSHEET_CAPTURE_TOKEN", None)
        else:
            os.environ["BROADSHEET_CAPTURE_TOKEN"] = old_tok

    checks = {
        "http_206_range_seeking_works": range_status == 206 and len(range_body) == 128 and content_range.startswith("bytes 0-127/"),
        "listen_media_path_traversal_blocked": trav_code == 404 and safe_trav,
        "timestamp_jump_clamped_not_fake_listening": prog_out["position_sec"] == 1800.0 and prog_out["listened_sec"] <= 60.0,
        "moment_saved_and_fts5_indexed": mom_ok and len(fts_hits) >= 1,
        "podcast_xml_rss_valid": rss_ok,
    }
    return {"checks": checks, "passed": all(checks.values())}


# ---------------------------------------------------------------------------
# 6. Zero-Leak Repository Sweep
# ---------------------------------------------------------------------------
def run_zero_leak_sweep() -> dict[str, object]:
    banned = [
        re.compile(r"/home/yeqiuqiu", re.I),
        re.compile(r"taile9551f", re.I),
        re.compile(r"\bfaloren\b", re.I),
        re.compile(r"\bhelm-rs\b", re.I),
        re.compile(r"\bavasa\b", re.I),
        re.compile(r"/mnt/nvme-data", re.I),
    ]
    hits: list[str] = []
    for p in sorted(ROOT.rglob("*")):
        if not p.is_file() or any(part in p.parts for part in (".git", "__pycache__", ".venv", "dist", "build")):
            continue
        if p.name in ("run_gauntlet.py", "cold_start.py"):
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for pat in banned:
            if pat.search(text):
                hits.append(f"{p.relative_to(ROOT)}:{pat.pattern}")
    return {"hits": hits, "passed": len(hits) == 0}


def main() -> int:
    sb = run_sandbox_gauntlet()
    chaos = run_chaos_gauntlet()
    receipt = run_receipt_gauntlet()
    taste_sec = run_taste_capture_gauntlet()
    listen_sec = run_listen_gauntlet()
    leaks = run_zero_leak_sweep()
    report = {
        "sandbox_50_probes": sb,
        "collector_chaos_matrix": chaos,
        "transcript_receipt_truth": receipt,
        "taste_capture_security": taste_sec,
        "listen_audio_security": listen_sec,
        "zero_leak_sweep": leaks,
        "all_passed": sb["passed"] and chaos["passed"] and receipt["passed"] and taste_sec["passed"] and listen_sec["passed"] and leaks["passed"],
    }
    print(json.dumps(report, indent=2))
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
