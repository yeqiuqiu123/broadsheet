# Broadsheet

**A prompt-injection-proof, local-first morning paper & visual taste engine for Codex, Claude Code, and Gemini.**

![Broadsheet Demo](https://github.com/yeqiuqiu123/broadsheet/releases/download/v0.3.0/broadsheet-demo.gif)

[Watch the 1080p launch film (36s)](https://github.com/yeqiuqiu123/broadsheet/releases/download/v0.3.0/broadsheet-launch-16x9.mp4) · [Latest Release (`v0.3.0`)](https://github.com/yeqiuqiu123/broadsheet/releases/tag/v0.3.0)

Broadsheet fetches, dedupes, diffs, and shrinks your daily technical, research, and design feeds deterministically in pure Python **before a model spends a single token**, synthesizes a **finishable morning edition** with your own coding agent, and publishes plain git-friendly files (`index.html`, `llms.txt`, JSON Feed 1.1 `feed.json`, `edition.md`) plus a zero-dependency local MCP server.

- **Zero required runtime dependencies** — pure Python 3.11+ stdlib + one SQLite WAL database. No Docker, no Meilisearch, no SaaS lock-in.
- **Prompt-injection-hardened by default** — untrusted feed content is fenced (`[UNTRUSTED_FEED_DATA]`) and isolated inside a read-only, zero-network OS sandbox (`bwrap` on Linux, Apple Seatbelt `sandbox-exec` on macOS).
- **Finishable, never an unread graveyard** — hard per-slot caps end every morning in an explicit **End of Today's Edition** card, wire items expire after 90 days, and quiet mornings proudly say *"Nothing broke your thresholds today."*
- **Honest collector health & coverage receipts** — per-channel watermarks advance only on verified success, JS-shell pages are caught instead of reporting fake "0 changes," and truncated transcripts stamp `sampled` receipts in code (never trusting LLM-printed `"verified"`).
- **Associative Taste & Color MCP** — save visual references with extracted dominant hex palettes and query them by text or CIE-Lab perceptual color similarity in <5ms directly from Codex, Claude Code, or Gemini.

## 60-Second Quickstart

```bash
pip install -e .

broadsheet init --dir ./my-paper
broadsheet --dir ./my-paper run
broadsheet --dir ./my-paper serve
```

Open `http://127.0.0.1:8452/` to read today's edition, or point any coding agent at:
- `./my-paper/site/llms.txt` — compact index for LLM context windows
- `./my-paper/site/feed.json` — JSON Feed 1.1 with stable item IDs
- `./my-paper/site/edition.md` — clean Markdown edition

## Bring Your Own Coding Agent

Switch `[agent].runner` in `broadsheet.toml` (or pass `--runner`):

```bash
broadsheet --dir ./my-paper run --runner codex        # OpenAI Codex CLI (read-only sandbox)
broadsheet --dir ./my-paper run --runner claude       # Claude Code CLI (tools disabled)
broadsheet --dir ./my-paper run --runner gemini       # Gemini CLI
broadsheet --dir ./my-paper run --runner openai-http  # Any OpenAI-compatible endpoint
broadsheet --dir ./my-paper run --runner deterministic # Offline zero-LLM compiler
```

## Taste Wall, Browser Extension & iPhone Shortcuts (`v0.2.0`)

![Broadsheet Taste Wall CIE-Lab Color Match](https://github.com/yeqiuqiu123/broadsheet/releases/download/v0.3.0/taste-poster.png)

Open `http://127.0.0.1:8452/taste` (or `./my-paper/site/taste.html` offline) to browse your visual Taste Wall, filter by collection or perceptual CIE-Lab hex color, paste/drop screenshots, and inspect finds in a keyboard lightbox.

- **Chrome / Brave Extension:** Load `extensions/chromium/` as an unpacked extension (`chrome://extensions` -> Developer Mode -> Load unpacked) and press `Alt+Shift+T` on any site to capture a tab screenshot, note, and collection straight to Broadsheet.
- **iPhone Share Sheet & macOS Quick Action:** Generate a ready-to-sign Apple Shortcut pointing at your Broadsheet host:

```bash
broadsheet --dir ./my-paper shortcut --url https://your-broadsheet-host:8452
# On macOS, sign for iOS sharing:
shortcuts sign --mode anyone --input Broadsheet-Taste-unsigned.shortcut --output Broadsheet-Taste.shortcut
```

Set `BROADSHEET_CAPTURE_TOKEN` in your environment to require Bearer authentication on remote capture requests.

## Listen Player & Private Podcast RSS (`v0.3.0`)

![Broadsheet Listen Player and Private Podcast Feed](https://github.com/yeqiuqiu123/broadsheet/releases/download/v0.3.0/listen-poster.png)

Open `http://127.0.0.1:8452/listen` to play queued podcast episodes or YouTube talks alongside a synced `.vtt` transcript, tap any spoken line to seek straight to that timestamp, save timestamped moments directly into SQLite FTS5 & MCP, and subscribe from **Apple Podcasts, Overcast, or Pocket Casts** using `/podcast.xml`.

```bash
broadsheet --dir ./my-paper listen add "https://www.youtube.com/watch?v=..." --title "Architecture Deep Dive"
broadsheet --dir ./my-paper listen feed --base-url https://your-broadsheet-host:8452
```

## Connect to Codex / Claude Code / Gemini via MCP

```json
{
  "mcpServers": {
    "broadsheet": {
      "command": "broadsheet",
      "args": ["--dir", "/path/to/my-paper", "mcp"]
    }
  }
}
```

Exposes typed resources (`broadsheet://editions/latest`, `broadsheet://dossiers`, `broadsheet://echoes`, `broadsheet://taste`) and tools (`search_broadsheet`, `get_broadsheet_doc`, `taste_find` with `#rrggbb` color similarity, `taste_save`).

## Private Collector Plugins

Keep personal or proprietary feeds out of your fork by dropping Python files into `<workspace>/plugins/*.py` exporting `collect(cfg, store) -> CollectorResult`.

## Verify Security & Benchmarks

```bash
python3 tests/gauntlet/run_gauntlet.py   # 50 sandbox escape probes + collector chaos + receipt truth + zero-leak sweep
python3 benchmarks/cold_start.py         # Core LOC, dependency count, cold-start wall time
python3 benchmarks/storage_bench.py      # 10,000-item SQLite FTS5 + CIE-Lab color p99 latency
```

## License

MIT
