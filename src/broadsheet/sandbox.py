"""Dual-OS read-only, zero-network sandbox for prompt-injection-proof feed processing.

- Linux: Bubblewrap (`bwrap`) with `--unshare-net`, `--unshare-pid`, `--die-with-parent`,
  `--tmpfs $HOME`, `--clearenv`, and read-only system + brief mounts.
- macOS: Apple Seatbelt (`sandbox-exec`) generating a strict `(deny default) (deny network*)`
  SBPL profile blocking `$HOME` reads and all outbound sockets.
- Fail-closed by default: if no OS sandbox is available, refuses to run unless the caller
  explicitly opts into `allow_unsandboxed=True` (`--no-sandbox`).
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TERM")


@dataclass(slots=True)
class SandboxResult:
    returncode: int
    stdout: str
    stderr: str
    backend: str  # "bwrap" | "seatbelt" | "unsandboxed"


def detect_sandbox_backend() -> str | None:
    sys_name = platform.system().lower()
    if sys_name == "linux" and shutil.which("bwrap"):
        return "bwrap"
    if sys_name == "darwin" and shutil.which("sandbox-exec"):
        return "seatbelt"
    if shutil.which("bwrap"):
        return "bwrap"
    return None


def _sbpl_escape(path: str) -> str:
    return path.replace("\\", "\\\\").replace('"', '\\"')


def build_macos_seatbelt_profile(brief_dir: Path, tmp_dir: Path, home_dir: Path | None = None) -> str:
    """Build a strict macOS Seatbelt SBPL profile: zero network, zero $HOME reads, read-only brief."""
    home = _sbpl_escape(str((home_dir or Path.home()).resolve()))
    brief = _sbpl_escape(str(brief_dir.resolve()))
    tmp = _sbpl_escape(str(tmp_dir.resolve()))
    return "\n".join(
        [
            "(version 1)",
            "(deny default)",
            "(deny network*)",
            "(allow process-exec process-fork sysctl-read mach-lookup)",
            '(allow file-read-metadata)',
            '(allow file-read*',
            '  (subpath "/usr")',
            '  (subpath "/bin")',
            '  (subpath "/System")',
            '  (subpath "/Library")',
            '  (subpath "/opt/homebrew")',
            '  (subpath "/private/var/select")',
            f'  (subpath "{brief}")',
            f'  (subpath "{tmp}")',
            ")",
            f'(deny file-read* (subpath "{home}"))',
            f'(allow file-read* (subpath "{brief}"))',
            "(deny file-write*)",
            f'(allow file-write* (subpath "{tmp}"))',
            '(allow file-write* (literal "/dev/null"))',
        ]
    )


def build_bwrap_argv(
    cmd: list[str],
    brief_dir: Path,
    extra_ro_binds: list[Path] | None = None,
    mount_point: str = "/run/broadsheet-brief",
    allow_network: bool = False,
) -> list[str]:
    """Assemble an airtight Bubblewrap command line hiding $HOME and dropping all secrets."""
    home = str(Path.home().resolve())
    argv = [
        shutil.which("bwrap") or "bwrap",
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
    ]
    if not allow_network:
        argv.append("--unshare-net")

    for sys_dir in ("/usr", "/bin", "/lib", "/lib64", "/etc"):
        if Path(sys_dir).exists():
            argv.extend(["--ro-bind", sys_dir, sys_dir])

    argv.extend(
        [
            "--proc", "/proc",
            "--dev", "/dev",
            "--tmpfs", "/tmp",
            "--tmpfs", "/run",
            "--tmpfs", home,
            "--ro-bind", str(brief_dir.resolve()), mount_point,
        ]
    )

    for ro in extra_ro_binds or []:
        rp = ro.resolve()
        if rp.exists():
            argv.extend(["--ro-bind", str(rp), str(rp)])

    # Wipe environment cleanly so API keys / tokens / SSH agents never leak into untrusted processing.
    argv.append("--clearenv")
    for key in SAFE_ENV_KEYS:
        val = os.environ.get(key)
        if val:
            argv.extend(["--setenv", key, val])
    argv.extend(
        [
            "--setenv", "HOME", home,
            "--setenv", "BROADSHEET_SANDBOX", "1",
            "--setenv", "BROADSHEET_BRIEF_DIR", mount_point,
            "--chdir", mount_point,
            "--",
            *cmd,
        ]
    )
    return argv


def run_sandboxed(
    cmd: list[str],
    brief_dir: Path,
    stdin_text: str = "",
    timeout: float = 60.0,
    extra_ro_binds: list[Path] | None = None,
    allow_unsandboxed: bool = False,
) -> SandboxResult:
    """Execute a command inside a read-only, zero-network OS sandbox."""
    backend = detect_sandbox_backend()

    if backend == "bwrap":
        argv = build_bwrap_argv(cmd, brief_dir=brief_dir, extra_ro_binds=extra_ro_binds, allow_network=False)
        proc = subprocess.run(
            argv,
            input=stdin_text,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        return SandboxResult(proc.returncode, proc.stdout, proc.stderr, "bwrap")

    if backend == "seatbelt":
        with tempfile.TemporaryDirectory(prefix="broadsheet-sb-") as tmp:
            tmp_path = Path(tmp)
            profile = build_macos_seatbelt_profile(brief_dir=brief_dir, tmp_dir=tmp_path)
            clean_env = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
            clean_env["HOME"] = str(tmp_path)
            clean_env["BROADSHEET_SANDBOX"] = "1"
            clean_env["BROADSHEET_BRIEF_DIR"] = str(brief_dir.resolve())
            proc = subprocess.run(
                ["sandbox-exec", "-p", profile, *cmd],
                input=stdin_text,
                text=True,
                capture_output=True,
                timeout=timeout,
                cwd=str(brief_dir.resolve()),
                env=clean_env,
                check=False,
            )
            return SandboxResult(proc.returncode, proc.stdout, proc.stderr, "seatbelt")

    if not allow_unsandboxed:
        raise RuntimeError(
            "No OS sandbox available (need `bwrap` on Linux or `sandbox-exec` on macOS). "
            "Install bubblewrap or pass --no-sandbox explicitly."
        )

    clean_env = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
    clean_env["BROADSHEET_SANDBOX"] = "0"
    proc = subprocess.run(
        cmd,
        input=stdin_text,
        text=True,
        capture_output=True,
        timeout=timeout,
        cwd=str(brief_dir.resolve()),
        env=clean_env,
        check=False,
    )
    return SandboxResult(proc.returncode, proc.stdout, proc.stderr, "unsandboxed")
