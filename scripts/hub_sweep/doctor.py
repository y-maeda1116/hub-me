"""Check that this Mac can run the sweep. Everything here only reads."""
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

from .agent import agent_env, build_command, parse_output, write_settings
from .config import AGENT_COMMAND, AGENT_MODEL, LAUNCHD_LABEL, PACKAGE_DIR, SweepPaths, paths
from .repos import parse_repo_table
from .schedule import domain
from .sweep import read_readme

log = logging.getLogger("hub_sweep.doctor")

PROBE_TIMEOUT_SECONDS = 120


def _probe(args: Sequence[str], timeout: int = 60) -> tuple[bool, str]:
    """Run a read-only command: whether it worked, and its last line of output."""
    try:
        done = subprocess.run(list(args), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"実行できません ({type(exc).__name__})"
    lines = [line.strip() for line in ((done.stdout or "") + (done.stderr or "")).splitlines() if line.strip()]
    return done.returncode == 0, lines[-1] if lines else f"rc={done.returncode}"


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        return os.access(path, os.W_OK)
    except OSError:
        return False


def _launchd() -> tuple[bool, str]:
    try:
        done = subprocess.run(
            ["launchctl", "print", f"{domain()}/{LAUNCHD_LABEL}"], capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"実行できません ({type(exc).__name__})"
    return (True, "登録済み") if done.returncode == 0 else (False, "未登録 (scripts/hub_sweep/launchd/install.sh)")


def probe_agent() -> tuple[bool, str]:
    """Start the agent once with a one-line prompt: the model answers, or it does not."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        try:
            settings = write_settings(PACKAGE_DIR, tmp, sys.executable)
            argv = build_command(command=AGENT_COMMAND, max_turns=1, settings=settings, model=AGENT_MODEL)
            done = subprocess.run(
                argv, cwd=tmp, env=agent_env(os.environ, tmp / "gh-config"),
                input="Reply with the single word ok.", capture_output=True, text=True, timeout=PROBE_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("agent probe could not run: %s", exc)
            return False, f"起動できませんでした ({type(exc).__name__}。詳細はログ)"
    raw = parse_output(done.stdout or "")
    models = sorted((raw or {}).get("modelUsage") or {})
    if raw and not raw.get("is_error") and AGENT_MODEL in models:
        return True, f"{AGENT_MODEL} で応答 ({time.monotonic() - started:.1f} 秒)"
    log.warning("agent probe answered: %s", str((raw or {}).get("result") or done.stderr)[-500:])
    return False, "応答しませんでした (詳細はログ)"


def doctor_checks() -> list[tuple[str, bool, str]]:
    """(name, ok, detail) for everything the sweep needs on this machine."""
    area: SweepPaths = paths()
    agent = shutil.which(AGENT_COMMAND[0])
    checks = [
        ("Python 3.13 以上", sys.version_info >= (3, 13), f"{sys.version.split()[0]} ({sys.executable})"),
        ("gh auth status", *_probe(["gh", "auth", "status"])),
        ("gh api user", *_probe(["gh", "api", "user", "--jq", ".login"])),
        ("cc-cloud", agent is not None, agent or "見つかりません (PATH を確認してください)"),
        ("git config user.name", *_probe(["git", "config", "--global", "user.name"])),
        ("作業領域への書き込み", _writable(area.root), str(area.root)),
    ]
    try:
        checks.append(("README の一覧", True, f"{len(parse_repo_table(read_readme()))} リポジトリ"))
    except (OSError, ValueError) as exc:
        checks.append(("README の一覧", False, str(exc)))
    checks.append((f"エージェントの起動 ({AGENT_MODEL})", *probe_agent()))
    checks.append(("LaunchAgent", *_launchd()))
    return checks


def cmd_doctor() -> int:
    """Print what works and what does not; 0 only when everything does."""
    failed = False
    for name, ok, detail in doctor_checks():
        if not ok:
            failed = True
        sys.stdout.write(f"[{'OK' if ok else 'NG'}] {name}: {detail}\n")
    return 1 if failed else 0
