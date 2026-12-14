"""Configuration loader, starter workspace generator, and external plugin discovery."""

from __future__ import annotations

import importlib.util
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

DEFAULT_CONFIG_TOML = """# Broadsheet configuration — edit sources, watch rules, and agent runner freely.
[edition]
title = "Broadsheet"
subtitle = "Daily Morning Paper"
max_shifts = 5
max_deep = 2
max_radar = 4
max_taste = 6
max_wire = 18
max_echoes = 3
wire_retention_days = 90
quiet_when_empty = true

[agent]
# Supported: "codex", "claude", "gemini", "openai-http", "deterministic"
runner = "deterministic"
model = ""
command = []
timeout_seconds = 180
sandbox = true

[server]
host = "127.0.0.1"
port = 8452
allowed_hosts = ["127.0.0.1", "localhost"]

# Plain-English exception rules — surfaced shifts & radar items cite which rule matched.
[[rules]]
id = "breaking-release"
label = "Breaking release or major version"
match = "major release, breaking change, security advisory, or new SDK"

[[rules]]
id = "benchmark-with-code"
label = "Paper with reproducible code"
match = "new paper with open weights, benchmark numbers, and runnable code"

[[rules]]
id = "pricing-or-policy"
label = "Pricing or terms change"
match = "pricing tier change, rate-limit change, or API deprecation"

[sources]
github_repos = [
  "openai/codex",
  "anthropics/claude-code",
  "astral-sh/uv",
  "BurntSushi/ripgrep",
]

[[sources.rss]]
name = "Simon Willison"
url = "https://simonwillison.net/atom/everything/"
lane = "wire"

[[sources.rss]]
name = "GitHub Changelog"
url = "https://github.blog/changelog/feed/"
lane = "radar"

[[sources.rss]]
name = "OpenAI News"
url = "https://openai.com/news/rss.xml"
lane = "radar"

[[sources.rss]]
name = "Hacker News Best"
url = "https://hnrss.org/best?count=15"
lane = "wire"

[sources.arxiv]
enabled = true
max_results = 10
categories = ["cs.SE", "cs.AI", "cs.CL", "cs.HC", "cs.CR"]
include_terms = [
  "coding agent",
  "software engineering agent",
  "tool use",
  "prompt injection",
  "context engineering",
  "model context protocol",
  "sandbox",
]
exclude_terms = ["clinical", "radiology", "agriculture", "genomics"]

[[sources.youtube]]
name = "Fireship"
channel_id = "UCsBjURrPoezykLs9EqgamOA"

[[sources.podcasts]]
name = "The Changelog"
url = "https://changelog.com/podcast/feed"
max_minutes = 120

[[sources.design]]
name = "Codrops"
url = "https://tympanus.net/codrops/feed/"

# Watch public changelog/pricing pages for meaningful text diffs.
[[sources.watch_pages]]
name = "SQLite Release Notes"
url = "https://sqlite.org/changes.html"
min_text_chars = 250
"""


@dataclass(slots=True)
class WatchRule:
    id: str
    label: str
    match: str


@dataclass(slots=True)
class BroadsheetConfig:
    workspace: Path
    title: str = "Broadsheet"
    subtitle: str = "Daily Morning Paper"
    max_shifts: int = 5
    max_deep: int = 2
    max_radar: int = 4
    max_taste: int = 6
    max_wire: int = 18
    max_echoes: int = 3
    wire_retention_days: int = 90
    quiet_when_empty: bool = True
    agent_runner: str = "deterministic"
    agent_model: str = ""
    agent_command: list[str] = field(default_factory=list)
    agent_timeout_seconds: int = 180
    sandbox: bool = True
    server_host: str = "127.0.0.1"
    server_port: int = 8452
    allowed_hosts: list[str] = field(default_factory=lambda: ["127.0.0.1", "localhost"])
    rules: list[WatchRule] = field(default_factory=list)
    sources: dict[str, Any] = field(default_factory=dict)

    @property
    def db_path(self) -> Path:
        return self.workspace / "broadsheet.db"

    @property
    def editions_dir(self) -> Path:
        return self.workspace / "editions"

    @property
    def site_dir(self) -> Path:
        return self.workspace / "site"

    @property
    def taste_dir(self) -> Path:
        return self.workspace / "taste"

    @property
    def plugins_dir(self) -> Path:
        env = os.environ.get("BROADSHEET_PLUGINS_DIR")
        if env:
            return Path(env).expanduser()
        return self.workspace / "plugins"


def resolve_workspace(path: str | Path | None = None) -> Path:
    if path:
        return Path(path).expanduser().resolve()
    env = os.environ.get("BROADSHEET_HOME")
    if env:
        return Path(env).expanduser().resolve()
    return Path.cwd().resolve()


def init_workspace(path: str | Path | None = None, force: bool = False) -> Path:
    ws = resolve_workspace(path)
    ws.mkdir(parents=True, exist_ok=True)
    for sub in ("editions", "site", "taste", "plugins"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    cfg_path = ws / "broadsheet.toml"
    if force or not cfg_path.exists():
        cfg_path.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
    return ws


def load_config(path: str | Path | None = None) -> BroadsheetConfig:
    ws = resolve_workspace(path)
    cfg_path = ws / "broadsheet.toml"
    raw: dict[str, Any] = {}
    if cfg_path.exists():
        raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    ed = raw.get("edition", {})
    ag = raw.get("agent", {})
    srv = raw.get("server", {})
    rules = [
        WatchRule(
            id=str(r.get("id") or f"rule-{i}"),
            label=str(r.get("label") or r.get("id") or "Rule"),
            match=str(r.get("match") or ""),
        )
        for i, r in enumerate(raw.get("rules", []), 1)
    ]
    return BroadsheetConfig(
        workspace=ws,
        title=str(ed.get("title", "Broadsheet")),
        subtitle=str(ed.get("subtitle", "Daily Morning Paper")),
        max_shifts=int(ed.get("max_shifts", 5)),
        max_deep=int(ed.get("max_deep", 2)),
        max_radar=int(ed.get("max_radar", 4)),
        max_taste=int(ed.get("max_taste", 6)),
        max_wire=int(ed.get("max_wire", 18)),
        max_echoes=int(ed.get("max_echoes", 3)),
        wire_retention_days=int(ed.get("wire_retention_days", 90)),
        quiet_when_empty=bool(ed.get("quiet_when_empty", True)),
        agent_runner=str(ag.get("runner", "deterministic")),
        agent_model=str(ag.get("model", "")),
        agent_command=[str(x) for x in ag.get("command", [])],
        agent_timeout_seconds=int(ag.get("timeout_seconds", 180)),
        sandbox=bool(ag.get("sandbox", True)),
        server_host=str(srv.get("host", "127.0.0.1")),
        server_port=int(srv.get("port", 8452)),
        allowed_hosts=[str(h) for h in srv.get("allowed_hosts", ["127.0.0.1", "localhost"])],
        rules=rules,
        sources=dict(raw.get("sources", {})),
    )


def discover_collector_plugins(cfg: BroadsheetConfig) -> list[tuple[str, Callable[..., Any]]]:
    """Load optional private user collectors from `<workspace>/plugins/*.py`.

    Each plugin exposes `collect(cfg, store, since_iso) -> CollectorResult`.
    Keeping private/custom sources outside the core repo lets users dogfood
    Broadsheet privately without ever committing personal collectors.
    """
    pdir = cfg.plugins_dir
    if not pdir.is_dir():
        return []
    loaded: list[tuple[str, Callable[..., Any]]] = []
    for py_file in sorted(pdir.glob("*.py")):
        if py_file.name.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"broadsheet_plugin_{py_file.stem}", py_file)
        if not spec or not spec.loader:
            continue
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn = getattr(mod, "collect", None)
        if callable(fn):
            loaded.append((py_file.stem, fn))
    return loaded
