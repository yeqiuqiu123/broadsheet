"""Broadsheet CLI: init -> fetch -> run -> build -> serve in under 60 seconds."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date

from . import __version__
from .agent import compile_edition
from .capture import capture_url_screenshot, save_image_bytes
from .collectors import run_all_collectors
from .config import init_workspace, load_config
from .listen import build_podcast_rss, ingest_episode
from .mcp_server import run_stdio_mcp
from .render import publish_site
from .sandbox import detect_sandbox_backend
from .schema import stable_item_id
from .server import serve_forever
from .shortcuts import write_taste_shortcut
from .store import BroadsheetStore


def _today_iso() -> str:
    return date.today().isoformat()


def cmd_init(args: argparse.Namespace) -> int:
    ws = init_workspace(args.dir, force=args.force)
    print(f"Initialized Broadsheet workspace at {ws}")
    print("Next steps:")
    print(f"  broadsheet --dir {ws} fetch")
    print(f"  broadsheet --dir {ws} run")
    print(f"  broadsheet --dir {ws} serve")
    return 0


def cmd_fetch(args: argparse.Namespace) -> int:
    cfg = load_config(args.dir)
    only = set(args.only.split(",")) if args.only else None
    with BroadsheetStore(cfg.db_path) as store:
        results = run_all_collectors(cfg, store, run_date=args.date or _today_iso(), only=only)
    any_error = False
    for r in results:
        if r.status == "skipped":
            continue
        if r.status == "error":
            any_error = True
        err_suffix = f" ({r.errors[0]})" if r.errors else ""
        print(
            f"[{r.status.upper():7}] {r.collector:12} items={len(r.items):3} "
            f"ok={r.succeeded_sources} fail={r.failed_sources} {r.duration_ms}ms{err_suffix}"
        )
    return 1 if (any_error and args.strict) else 0


def cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config(args.dir)
    ed_date = args.date or _today_iso()
    with BroadsheetStore(cfg.db_path) as store:
        results = None
        if not args.skip_fetch:
            only = set(args.only.split(",")) if args.only else None
            results = run_all_collectors(cfg, store, run_date=ed_date, only=only)
        edition = compile_edition(
            cfg,
            store,
            edition_date=ed_date,
            collector_results=results,
            runner_override=args.runner,
            allow_unsandboxed=args.no_sandbox,
        )
    site = publish_site(cfg, edition=edition)
    print(
        f"Compiled {edition.edition_date}: {edition.raw_count} raw -> "
        f"{'quiet morning' if edition.quiet_day else f'{edition.total_items} picks'}"
    )
    print(f"Published: {site / 'index.html'} (plus llms.txt, feed.json, edition.md)")
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    cfg = load_config(args.dir)
    site = publish_site(cfg)
    print(f"Published static edition to {site}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    cfg = load_config(args.dir)
    if not (cfg.site_dir / "index.html").exists():
        publish_site(cfg)
    serve_forever(cfg, host=args.host, port=args.port)
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    cfg = load_config(args.dir)
    with BroadsheetStore(cfg.db_path, readonly=True) as store:
        hits = store.search(args.query, kind_prefix=args.kind or "", limit=args.limit)
    print(json.dumps(hits, indent=2, ensure_ascii=False))
    return 0


def cmd_taste(args: argparse.Namespace) -> int:
    cfg = load_config(args.dir)
    if args.taste_cmd == "save":
        fid = stable_item_id("taste", args.url, args.title)
        palette = [c.strip() for c in (args.palette or "").split(",") if c.strip()]
        media_fname = ""
        if args.image:
            from pathlib import Path

            img_path = Path(args.image).expanduser()
            media_fname, pal = save_image_bytes(cfg.taste_dir, fid, img_path.read_bytes(), ext_hint=img_path.suffix)
            palette = palette or pal
        elif args.screenshot:
            media_fname, pal = capture_url_screenshot(cfg.taste_dir, fid, args.url)
            palette = palette or pal
        with BroadsheetStore(cfg.db_path) as store:
            saved = store.save_taste_find(
                find_id=fid,
                title=args.title,
                url=args.url,
                note=args.note or "",
                technique=args.technique or "",
                collection=args.collection or "",
                media_path=media_fname,
                image_url=f"/taste/media/{media_fname}" if media_fname else "",
                palette_hex=palette,
            )
        print(json.dumps(saved, indent=2, ensure_ascii=False))
        return 0
    if args.taste_cmd == "find":
        with BroadsheetStore(cfg.db_path, readonly=True) as store:
            if args.hex:
                hits = store.search_taste_by_color(args.hex, limit=args.limit)
            elif args.query:
                hits = store.search(args.query, kind_prefix="taste", limit=args.limit)
            else:
                hits = store.list_taste_finds(limit=args.limit, collection=args.collection or "")
        print(json.dumps(hits, indent=2, ensure_ascii=False))
        return 0
    return 2


def cmd_shortcut(args: argparse.Namespace) -> int:
    from pathlib import Path

    cfg = load_config(args.dir)
    base_url = args.url or f"http://{cfg.server_host}:{cfg.server_port}"
    out = Path(args.out).expanduser() if args.out else (cfg.workspace / "Broadsheet-Taste-unsigned.shortcut")
    written = write_taste_shortcut(out, base_url=base_url, name=args.name, token=args.token or "")
    print(f"Wrote unsigned Apple Shortcut: {written}")
    print("Sign on macOS for iPhone Share Sheet:")
    print(f"  shortcuts sign --mode anyone --input {written} --output {written.with_name('Broadsheet-Taste.shortcut')}")
    return 0


def cmd_listen(args: argparse.Namespace) -> int:
    from pathlib import Path

    cfg = load_config(args.dir)
    if args.listen_cmd == "add":
        vtt_p = Path(args.vtt).expanduser() if args.vtt else None
        ing = ingest_episode(
            cfg.workspace,
            source=args.source,
            title=args.title or "",
            channel=args.channel or "",
            note=args.note or "",
            vtt_file=vtt_p,
            download_audio=bool(args.download),
        )
        with BroadsheetStore(cfg.db_path) as store:
            saved = store.save_listen_episode(ing, transcript_plain=ing.get("transcript_plain", ""))
        print(json.dumps(saved, indent=2, ensure_ascii=False))
        return 0
    if args.listen_cmd == "list":
        with BroadsheetStore(cfg.db_path, readonly=True) as store:
            eps = store.list_listen_episodes(limit=args.limit)
        print(json.dumps(eps, indent=2, ensure_ascii=False))
        return 0
    if args.listen_cmd == "feed":
        base = args.base_url or f"http://{cfg.server_host}:{cfg.server_port}"
        with BroadsheetStore(cfg.db_path, readonly=True) as store:
            xml_str = build_podcast_rss(cfg.title, base, store.list_listen_episodes(limit=50), cfg.workspace)
        out = cfg.site_dir / "podcast.xml"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(xml_str, encoding="utf-8")
        print(f"Wrote private podcast RSS feed: {out}")
        return 0
    return 2


def cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config(args.dir)
    backend = detect_sandbox_backend() or "none (install bwrap on Linux or use macOS sandbox-exec)"
    print(f"Workspace: {cfg.workspace}")
    print(f"Sandbox:   {backend}")
    if cfg.db_path.exists():
        with BroadsheetStore(cfg.db_path, readonly=True) as store:
            runs = store.recent_collector_runs(limit=10)
            for r in runs:
                print(
                    f"  {r['run_date']} {r['collector']:10} {r['status']:7} "
                    f"items={r['item_count']} ok={r['succeeded_sources']} fail={r['failed_sources']}"
                )
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    cfg = load_config(args.dir)
    run_stdio_mcp(cfg)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="broadsheet",
        description="Prompt-injection-proof, local-first morning paper & taste engine for coding agents.",
    )
    p.add_argument("--version", action="version", version=f"broadsheet {__version__}")
    p.add_argument("--dir", default=None, help="Workspace directory (default: $BROADSHEET_HOME or cwd)")
    sub = p.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Create starter broadsheet.toml and workspace directories")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing broadsheet.toml")
    p_init.set_defaults(func=cmd_init)

    p_fetch = sub.add_parser("fetch", help="Run deterministic zero-LLM collectors into SQLite")
    p_fetch.add_argument("--only", default=None, help="Comma-separated collector names")
    p_fetch.add_argument("--date", default=None, help="Override run date (YYYY-MM-DD)")
    p_fetch.add_argument("--strict", action="store_true", help="Exit 1 if any collector errored")
    p_fetch.set_defaults(func=cmd_fetch)

    p_run = sub.add_parser("run", help="Fetch, synthesize today's finishable edition, and build site")
    p_run.add_argument("--runner", default=None, help="deterministic | codex | claude | gemini | openai-http")
    p_run.add_argument("--only", default=None, help="Comma-separated collector names")
    p_run.add_argument("--date", default=None, help="Override edition date (YYYY-MM-DD)")
    p_run.add_argument("--skip-fetch", action="store_true", help="Compile from already-fetched items")
    p_run.add_argument("--no-sandbox", action="store_true", help="Allow unsandboxed local custom runner")
    p_run.set_defaults(func=cmd_run)

    p_build = sub.add_parser("build", help="Rebuild static index.html, llms.txt, feed.json, and edition.md")
    p_build.set_defaults(func=cmd_build)

    p_serve = sub.add_parser("serve", help="Serve the local static edition and search API")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.set_defaults(func=cmd_serve)

    p_search = sub.add_parser("search", help="BM25 full-text search over local editions and Taste")
    p_search.add_argument("query")
    p_search.add_argument("--kind", default=None)
    p_search.add_argument("--limit", type=int, default=10)
    p_search.set_defaults(func=cmd_search)

    p_taste = sub.add_parser("taste", help="Save or search visual Taste finds by text or hex color")
    tsub = p_taste.add_subparsers(dest="taste_cmd", required=True)
    tsave = tsub.add_parser("save", help="Save a visual find with optional hex swatches")
    tsave.add_argument("title")
    tsave.add_argument("url")
    tsave.add_argument("--note", default="")
    tsave.add_argument("--technique", default="")
    tsave.add_argument("--collection", default="", help="Optional collection name (e.g. Typography, Motion)")
    tsave.add_argument("--image", default="", help="Local image file to copy into Taste media + extract palette")
    tsave.add_argument("--screenshot", action="store_true", help="Auto-capture 1440px Chromium screenshot of URL")
    tsave.add_argument("--palette", default="", help="Comma-separated #rrggbb hex codes")
    tfind = tsub.add_parser("find", help="Search Taste finds by text, collection, or perceptual hex color")
    tfind.add_argument("query", nargs="?", default="")
    tfind.add_argument("--hex", default="", help="Match visually similar palettes to #rrggbb")
    tfind.add_argument("--collection", default="", help="Filter by collection name")
    tfind.add_argument("--limit", type=int, default=8)
    p_taste.set_defaults(func=cmd_taste)

    p_sc = sub.add_parser("shortcut", help="Generate an Apple Shortcut (.shortcut) for iPhone Share Sheet & macOS")
    p_sc.add_argument("--url", default="", help="Base URL of your Broadsheet server (e.g. https://host:8452)")
    p_sc.add_argument("--name", default="Save to Broadsheet", help="Shortcut display name")
    p_sc.add_argument("--token", default="", help="Optional Bearer token if BROADSHEET_CAPTURE_TOKEN is set")
    p_sc.add_argument("--out", default="", help="Output path (default: <workspace>/Broadsheet-Taste-unsigned.shortcut)")
    p_sc.set_defaults(func=cmd_shortcut)

    p_ls = sub.add_parser("listen", help="Queue audio/YouTube talks, synced VTT transcripts, and /podcast.xml")
    lsub = p_ls.add_subparsers(dest="listen_cmd", required=True)
    ladd = lsub.add_parser("add", help="Add an audio URL, YouTube link, or local audio file to Listen")
    ladd.add_argument("source", help="Audio URL, YouTube link, or local file path")
    ladd.add_argument("--title", default="")
    ladd.add_argument("--channel", default="")
    ladd.add_argument("--note", default="")
    ladd.add_argument("--vtt", default="", help="Optional local .vtt transcript file")
    ladd.add_argument("--download", action="store_true", help="Download audio locally (uses yt-dlp for YouTube)")
    llist = lsub.add_parser("list", help="List queued Listen episodes")
    llist.add_argument("--limit", type=int, default=30)
    lfeed = lsub.add_parser("feed", help="Regenerate site/podcast.xml RSS feed")
    lfeed.add_argument("--base-url", default="", help="Public/Tailscale base URL for podcast enclosures")
    p_ls.set_defaults(func=cmd_listen)

    p_status = sub.add_parser("status", help="Show sandbox capability and recent collector health")
    p_status.set_defaults(func=cmd_status)

    p_mcp = sub.add_parser("mcp", help="Start zero-dependency JSON-RPC 2.0 stdio MCP server")
    p_mcp.set_defaults(func=cmd_mcp)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
