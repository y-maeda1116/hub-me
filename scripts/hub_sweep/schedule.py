"""The launchd job: what it runs, when, and how to register or remove it.

launchd starts the job every minute and once when it is loaded. The job's
script ends at once unless it is 9:00 or later on a day not swept yet; then it
clones hub-me afresh and starts `run.py run`.
"""
import json
import logging
import os
import plistlib
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from .collect import local_date
from .config import (
    AGENT_COMMAND, CHECK_INTERVAL_SECONDS, HUB_REPO, LAUNCHD_LABEL, OWNER, REPORT_ISSUE_TITLE, SCHEDULE_HOUR,
    SCHEDULE_MINUTE, paths,
)
from .git import LOCATION_VARS
from .report import REPORT_MARKER
from .sweep import STAMP_NAME, write_stamp

log = logging.getLogger("hub_sweep.schedule")

HUB_URL = f"https://github.com/{OWNER}/{HUB_REPO}.git"
LAUNCHD_LOG = "launchd.log"
# The day is over without a sweep (the clone never succeeded): written by the launchd script.
LOST_NAME = "day-lost"
CLONE_ATTEMPTS = 5
CLONE_PAUSE_SECONDS = 5 * 60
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


def _shell_body(template: str) -> str:
    """A shell word for `template`, with each {date} filled in by the shell."""
    today = "\"$(date '+%Y-%m-%d')\""
    return today.join(_quote(part) for part in template.split("{date}"))


def bootstrap_script(*, state: Path, python: str, url: str = HUB_URL, attempts: int = CLONE_ATTEMPTS,
                     pause: int = CLONE_PAUSE_SECONDS, hour: int = SCHEDULE_HOUR,
                     minute: int = SCHEDULE_MINUTE) -> str:
    """The shell script launchd runs: clone hub-me afresh, start run.py.

    Every day gets a new clone. The sweep's agent runs as this user and could
    have left a hook or a setting in yesterday's checkout; thrown away whole,
    nothing of it runs with the user's credentials the next morning.

    A day whose clone never succeeds is reported like any other failed day,
    through gh from here: there is no checkout with the sweep's code to do it.

    launchd starts the job every minute (see CHECK_INTERVAL_SECONDS): its clock
    trigger was not fired in the per-user domain this job lives in, while its
    interval trigger was. So the script decides itself, before it clones
    anything, whether today's sweep is due: from hour:minute, on a day whose
    stamp does not say today. A day that is over without a sweep (the clone
    never succeeded) is marked, so that the next minute does not start it again.
    """
    hub = f"{OWNER}/{HUB_REPO}"
    report = "\n".join([
        REPORT_MARKER.format(date="{date}"),
        "## {date} の巡回",
        "",
        "巡回が失敗しました。",
        "",
        f"hub-me を clone できなかったため ({attempts} 回試行)、巡回を開始できませんでした。",
        "GitHub の障害、ディスクの空き領域、書き込み権限を確認してください。",
        "",
        f"記録: `{state / 'logs' / LAUNCHD_LOG}`",
    ])
    return "\n".join([
        "set -eu",
        # Started by hand from a git hook, the script would clone into the
        # caller's repository. launchd gives none of these; a shell might.
        f"unset {' '.join(LOCATION_VARS)}",
        f"stamp={_quote(state / 'state' / STAMP_NAME)}",
        f"lost={_quote(state / 'state' / LOST_NAME)}",
        "today=$(date '+%Y-%m-%d')",
        '# Today is over without a sweep: the starts that follow must leave it alone.',
        'done_day() { [ "$(cat "$1" 2>/dev/null)" = "$today" ]; }',
        '# Before hour:minute, and on a day that is done or over, nothing is cloned.',
        'if done_day "$stamp" || done_day "$lost"; then exit 0; fi',
        f"if [ $((10#$(date +%H%M))) -lt $((10#{hour:02d}{minute:02d})) ]; then exit 0; fi",
        "report_failed_clone() {",
        "  # The open issue that holds the reports, found by its title; with none, nothing is posted.",
        "  number=$(gh issue list"
        f" -R {_quote(hub)} --state open --search {_quote(REPORT_ISSUE_TITLE + ' in:title')}"
        " --json number,title"
        f" --jq {_quote('.[] | select(.title == ' + json.dumps(REPORT_ISSUE_TITLE, ensure_ascii=False) + ') | .number')}"
        " 2>/dev/null | head -n 1 || true)",
        '  if [ -z "$number" ]; then return 0; fi',
        f"  gh issue comment \"$number\" -R {_quote(hub)} --body {_shell_body(report)} >/dev/null 2>&1 || true",
        "}",
        f"mkdir -p {_quote(state / 'logs')}",
        f"mark_lost() {{ mkdir -p {_quote(state / 'state')}; printf '%s\\n' \"$today\" > \"$lost\"; }}",
        f"repo={_quote(state / 'repo')}",
        'fresh="$repo.new"',
        "attempt=1",
        "# A failed clone is tried again: a short outage of GitHub must not cost the day.",
        "while :; do",
        '  rm -rf "$fresh"',
        f'  if git clone --quiet {_quote(url)} "$fresh"; then break; fi',
        "  if [ \"$attempt\" -ge "
        f"{attempts} ]; then",
        "    mark_lost",
        "    echo \"$(date '+%Y-%m-%d %H:%M:%S') cannot clone "
        f"{url} (attempt $attempt of {attempts}); hub-sweep did not run today\" >&2",
        "    report_failed_clone",
        "    exit 1",
        "  fi",
        "  echo \"$(date '+%Y-%m-%d %H:%M:%S') clone attempt $attempt of "
        f"{attempts} failed; trying again in {pause} s\" >&2",
        "  attempt=$((attempt + 1))",
        f"  sleep {pause}",
        "done",
        'rm -rf "$repo"',
        'mv "$fresh" "$repo"',
        'if [ ! -f "$repo/scripts/hub_sweep/run.py" ]; then',
        "  mark_lost",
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
        # A file in ~/Library/LaunchAgents belongs to the screen session (Aqua)
        # unless it says otherwise, and launchd then refuses it for the user's
        # domain: "134: Service cannot load in requested session".
        "LimitLoadToSessionType": "Background",
        "ProgramArguments": ["/bin/zsh", "-c", bootstrap_script(state=state, python=python)],
        "WorkingDirectory": str(state),
        # Not at a set time. launchd did not fire a StartCalendarInterval in the
        # per-user domain (two mornings in a row on a Mac reached only by ssh),
        # and did fire a StartInterval. The script tells an undue start at once.
        "StartInterval": CHECK_INTERVAL_SECONDS,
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


def domain() -> str:
    """The launchd domain the job lives in: the user's own, not the screen session's.

    Only a shell in the screen session (Terminal) can reach `gui/<uid>`. An ssh
    shell, and a tab of a tool started from one, cannot, and a Mac with no
    screen never logs in to the screen session at all. `user/<uid>` is reached
    from both.
    """
    return f"user/{os.getuid()}"


NO_USER_DOMAIN = "Domain does not support specified action"


def screen_domain() -> str:
    """The screen session's domain: where an earlier version registered the job.

    Only a shell in the screen session can reach it; from anywhere else
    launchctl answers that the domain does not support the action.
    """
    return f"gui/{os.getuid()}"


def _launchctl(*args: str) -> tuple[bool, str]:
    """Run a launchctl command: (it succeeded, what launchctl said otherwise)."""
    try:
        done = subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("launchctl %s could not run: %s", args[0], exc)
        return False, f"launchctl {args[0]} を実行できませんでした: {exc}"
    said = (done.stderr or done.stdout).strip()[:300]
    if done.returncode != 0:
        log.info("launchctl %s: rc=%s %s", args[0], done.returncode, said)
    return done.returncode == 0, said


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
    _launchctl("bootout", f"{domain()}/{LAUNCHD_LABEL}")
    _launchctl("bootout", f"{screen_domain()}/{LAUNCHD_LABEL}")
    loaded, said = _launchctl("bootstrap", domain(), str(target))
    if loaded:
        loaded, said = _launchctl("print", f"{domain()}/{LAUNCHD_LABEL}")
    if not loaded:
        # The job file stays where it is; nothing loads it until this is run again.
        sys.stderr.write(
            f"エラー: launchd に登録できませんでした: {said}\n"
            "ジョブ定義は書き込まれていますが、登録はまだです。\n"
            "launchctl は理由をこれ以上出しません。理由は launchd の記録にあります:\n"
            "/usr/bin/log show --last 1m --info --debug"
            " --predicate 'process == \"launchd\" AND eventMessage CONTAINS \"bootstrap\"'\n"
        )
        if NO_USER_DOMAIN in said:
            # This shell cannot see the user's domain (a tool's sandboxed tab).
            sys.stderr.write(
                "このセッションからは launchd の user 領域を操作できません。"
                "Mac に ssh でログインした shell で、次を実行してください:\n"
                f"launchctl bootstrap {domain()} {target}\n"
            )
        return 1
    when = f"{SCHEDULE_HOUR:02d}:{SCHEDULE_MINUTE:02d}"
    sys.stdout.write(
        f"{LAUNCHD_LABEL} を登録しました。毎日 {when} に巡回します。\n"
        + ("今日分は実行済みにしてあるので、最初の巡回は明日です。\n" if first else "")
        + f"ジョブ定義: {target}\nログ: {area.logs / LAUNCHD_LOG}\n"
    )
    return 0


def cmd_uninstall() -> int:
    """Unload the job and delete the job file. The sweep's working area stays.

    The file is deleted only once launchctl has confirmed that the job is gone.
    While it may still be loaded the file stays, for the operator to see and
    to try again from.
    """
    target = job_file()
    job = f"{domain()}/{LAUNCHD_LABEL}"
    unloaded, said = _launchctl("bootout", job)
    if not unloaded:
        loaded, more = _launchctl("print", job)
        unseen = NO_USER_DOMAIN in more  # this session cannot tell whether it is loaded
        if loaded or unseen:
            sys.stderr.write(
                f"エラー: launchd から解除できませんでした: {more if unseen else said}\n"
                f"ジョブ定義は残しています: {target}\n"
            )
            if unseen:
                sys.stderr.write(
                    "このセッションからは launchd の user 領域を操作できません。"
                    "Mac に ssh でログインした shell で実行してください。\n"
                )
            return 1
    # A registration the earlier version left in the screen session's domain is
    # not touched by removing the job from the user's domain. Take it out too; a
    # domain this shell cannot reach is not a registration left behind.
    screen_job = f"{screen_domain()}/{LAUNCHD_LABEL}"
    there, more = _launchctl("print", screen_job)
    if there or NO_USER_DOMAIN not in more:
        _launchctl("bootout", screen_job)
        still, more = _launchctl("print", screen_job)
        if still:
            sys.stderr.write(
                f"エラー: 画面セッションの領域 ({screen_job}) に登録が残っています: {more}\n"
                f"ジョブ定義は残しています: {target}\n"
            )
            return 1
    if target.exists():
        target.unlink()
        sys.stdout.write(f"{LAUNCHD_LABEL} の登録を解除し、{target} を削除しました。\n")
    else:
        sys.stdout.write(f"{LAUNCHD_LABEL} は登録されていません。\n")
    return 0
