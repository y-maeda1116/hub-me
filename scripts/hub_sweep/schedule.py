"""The launchd job: what it runs, when, and how to register or remove it.

launchd starts the job every day at 9:00 and once when it is loaded (at
login, or when the Mac wakes after sleeping through 9:00). The job brings a
private checkout of hub-me up to date and starts `run.py run`, which decides
by itself whether today's sweep is still due.
"""
import logging
import os
import plistlib
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from .collect import local_date
from .config import AGENT_COMMAND, HUB_REPO, LAUNCHD_LABEL, OWNER, SCHEDULE_HOUR, SCHEDULE_MINUTE, paths
from .sweep import STAMP_NAME, write_stamp

log = logging.getLogger("hub_sweep.schedule")

HUB_URL = f"https://github.com/{OWNER}/{HUB_REPO}.git"
LAUNCHD_LOG = "launchd.log"
# launchd gives a job almost no environment. These are added when they exist.
BASE_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")


def job_path(search_path: str, *, agent: str = "", base: Sequence[str] | None = None) -> str:
    """PATH for the job: the installing shell's PATH, then the base and the agent's directory.

    Duplicates and directories that do not exist are dropped, except for the
    agent's own directory, which was just found there. Order is kept, so the
    job picks the same python, node and go as a terminal does.
"""
    dirs = [d for d in search_path.split(":") if d and Path(d).is_dir()]
    dirs += [str(d) for d in (BASE_DIRS if base is None else base) if Path(d).is_dir()]
    if agent:
        dirs.append(str(Path(agent).parent))
    return ":".join(dict.fromkeys(dirs))


def _quote(text: str) -> str:
    """A shell word in single quotes, whatever it contains."""
    return "'" + str(text).replace("'", "'\"'\"'") + "'"


def bootstrap_script(*, state: Path, python: str) -> str:
    """The shell script launchd runs: update the private checkout, start run.py."""
    return "\n".join([
        "set -eu",
        f"mkdir -p {_quote(state / 'logs')}",
        f"repo={_quote(state / 'repo')}",
        'if [ ! -d "$repo/.git" ]; then',
        f'  git clone --quiet {HUB_URL} "$repo"',
        "fi",
        'git -C "$repo" reset --quiet --hard',
        'git -C "$repo" fetch --quiet origin main',
        'git -C "$repo" checkout --quiet --detach origin/main',
        'git -C "$repo" clean --quiet -fd',
        'if [ ! -f "$repo/scripts/hub_sweep/run.py" ]; then',
        '  echo "$(date \'+%Y-%m-%d %H:%M:%S\') hub-me main has no scripts/hub_sweep/run.py yet; nothing to do"',
        "  exit 0",
        "fi",
        f'exec {_quote(python)} "$repo/scripts/hub_sweep/run.py" run',
        "",
    ])


def build_job(*, python: str, agent: str, search_path: str, state: Path) -> dict:
    """The launchd job as a property list dictionary."""
    logs = state / "logs"
    return {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": ["/bin/zsh", "-c", bootstrap_script(state=state, python=python)],
        "WorkingDirectory": str(state),
        "StartCalendarInterval": {"Hour": SCHEDULE_HOUR, "Minute": SCHEDULE_MINUTE},
        "RunAtLoad": True,
        "EnvironmentVariables": {
            "PATH": job_path(search_path, agent=agent),
            "LANG": "en_US.UTF-8",
            "PYTHONUTF8": "1",
        },
        "StandardOutPath": str(logs / LAUNCHD_LOG),
        "StandardErrorPath": str(logs / LAUNCHD_LOG),
    }


def render_job(job: dict) -> str:
    return plistlib.dumps(job, fmt=plistlib.FMT_XML, sort_keys=True).decode("utf-8")


def python_is_new_enough(version_info: Sequence[int]) -> bool:
    return tuple(version_info[:2]) >= (3, 13)


def job_file() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str) -> bool:
    try:
        done = subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("launchctl %s could not run: %s", args[0], exc)
        return False
    if done.returncode != 0:
        log.info("launchctl %s: rc=%s %s", args[0], done.returncode, (done.stderr or done.stdout).strip()[:300])
    return done.returncode == 0


def cmd_install(*, print_only: bool = False) -> int:
    """Write the job file and load it. --print shows the job and touches nothing."""
    agent = shutil.which(AGENT_COMMAND[0])
    problems = []
    if not python_is_new_enough(sys.version_info):
        problems.append(f"Python 3.13 以上が必要です (この Python は {sys.version.split()[0]})")
    if agent is None:
        problems.append("cc-cloud が PATH に見つかりません (巡回のエージェントを起動できません)")
    if problems:
        sys.stderr.write("".join(f"エラー: {problem}\n" for problem in problems))
        return 1

    area = paths()
    job = build_job(
        python=sys.executable, agent=agent, search_path=os.environ.get("PATH", ""), state=area.root
    )
    if print_only:
        sys.stdout.write(render_job(job))
        return 0

    target = job_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".tmp")
    partial.write_text(render_job(job), encoding="utf-8")
    partial.replace(target)
    area.logs.mkdir(parents=True, exist_ok=True)

    # Loading starts the job at once, and a job whose day is not swept yet runs
    # a full sweep. A first load tends to happen in the middle of a day, so on
    # a first load today counts as done and the first sweep is tomorrow's.
    first = not (area.state / STAMP_NAME).exists()
    if first:
        write_stamp(area.state / STAMP_NAME, local_date())
    _launchctl("bootout", f"{_domain()}/{LAUNCHD_LABEL}")
    if not (_launchctl("bootstrap", _domain(), str(target))
            and _launchctl("print", f"{_domain()}/{LAUNCHD_LABEL}")):
        sys.stderr.write("エラー: launchd に登録できませんでした (詳細はログを参照)\n")
        return 1
    when = f"{SCHEDULE_HOUR:02d}:{SCHEDULE_MINUTE:02d}"
    sys.stdout.write(
        f"{LAUNCHD_LABEL} を登録しました。毎日 {when} に巡回します。\n"
        + ("今日分は実行済みにしてあるので、最初の巡回は明日です。\n" if first else "")
        + f"ジョブ定義: {target}\nログ: {area.logs / LAUNCHD_LOG}\n"
    )
    return 0


def cmd_uninstall() -> int:
    """Unload the job and delete the job file. The sweep's working area stays."""
    target = job_file()
    _launchctl("bootout", f"{_domain()}/{LAUNCHD_LABEL}")
    if target.exists():
        target.unlink()
        sys.stdout.write(f"{LAUNCHD_LABEL} の登録を解除し、{target} を削除しました。\n")
    else:
        sys.stdout.write(f"{LAUNCHD_LABEL} は登録されていません。\n")
    return 0
