# Broadsheet Philosophy

A calm, local-first morning paper synthesized by your own coding agent — built to be **finished**, **trusted**, and **read by both humans and agents**.

## Five Non-Negotiables

1. **Deterministic first, LLM last.** Fetch, dedupe, diff, caption, and shrink raw feeds in plain Python before a model ever spends a token. Every collector reports its real status (`ok`, `partial`, `error`) and advances per-source watermarks only on success.
2. **Untrusted text never sees your machine.** Every feed item, abstract, and transcript is fenced as untrusted data and handed to your agent inside a read-only, network-isolated OS sandbox (Bubblewrap on Linux, Seatbelt on macOS).
3. **Finishable by design.** No infinite scroll, no guilt streaks, no unread graveyard. Hard per-slot caps end every edition with a deliberate **End of Today's Edition** card, and unactioned wire items expire after 90 days.
4. **Silence is a valid morning.** Users write plain-English watch rules; every surfaced alert prints the rule that triggered it. When nothing breaks your thresholds, Broadsheet proudly delivers a quiet morning instead of padding filler.
5. **Plain files and one SQLite DB.** Every edition compiles to static `index.html`, `llms.txt`, JSON Feed 1.1 `feed.json`, and `edition.md` — backed by a single SQLite FTS5 + color-palette database and a zero-dependency stdio MCP server. Zero Docker, zero external search daemon, zero SaaS lock-in.
