"""Run one headless Claude Code session per target and read what it reported.

The agent only edits files in a worktree and writes a result file. It runs
without GitHub credentials (see agent_env), and every write to the outside
world (push, pull request, comment) is left to run.py.
"""
import json
import logging
import os
import re
import signal
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from .config import AGENT_COMMAND, AGENT_MAX_TURNS, AGENT_MODEL, CONVENTIONAL_SUBJECT

log = logging.getLogger("hub_sweep.agent")

SETTINGS_NAME = "agent-settings.json"
GH_CONFIG_DIRNAME = "gh-config"
SUBJECT_MAX = 72
TITLE_MAX = 256
PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")
TASK_BLOCK = re.compile(r"<!-- task:(\w+) -->\n?(.*?)<!-- /task:\1 -->\n?", re.DOTALL)

KIND_LABELS = {"issue": "open issue への対応", "pr": "失敗している PR の修正"}
# How long to wait for the killed agent's output after the kill.
KILL_WAIT_SECONDS = 30

# Whole families the agent has no use for. Whatever session started the sweep
# by hand (CLAUDE*, HERDR_*): a launchd run has none of it, and the agent's run
# must not depend on how the sweep was started. gh and GitHub, git, ssh and
# gpg: with the user's SSH agent or GIT_SSH_COMMAND, "git push" over ssh would
# simply work. The few gh and git variables the agent does need are set below.
DROPPED_PREFIXES = ("CLAUDE", "HERDR_", "GH_", "GITHUB_", "GIT_", "SSH_", "GPG")
# Anything that is a credential by name. The model's own settings (ANTHROPIC_*)
# are the one exception: without them the agent cannot run at all.
CREDENTIAL = re.compile(
    r"TOKEN|SECRET|PASSW(?:OR)?D|CREDENTIAL|API[_-]?KEY|ACCESS[_-]?KEY|PRIVATE[_-]?KEY", re.IGNORECASE
)

# Denied on top of the user's own settings. This is the second layer behind
# agent_env: the agent has no GitHub credentials to misuse in the first place.
DENY_RULES = (
    "Bash(git push:*)",
    "Bash(git remote:*)",
    "Bash(gh pr create:*)",
    "Bash(gh pr merge:*)",
    "Bash(gh pr close:*)",
    "Bash(gh pr comment:*)",
    "Bash(gh pr edit:*)",
    "Bash(gh pr review:*)",
    "Bash(gh pr ready:*)",
    "Bash(gh pr reopen:*)",
    "Bash(gh pr lock:*)",
    "Bash(gh issue create:*)",
    "Bash(gh issue close:*)",
    "Bash(gh issue comment:*)",
    "Bash(gh issue edit:*)",
    "Bash(gh issue delete:*)",
    "Bash(gh issue transfer:*)",
    "Bash(gh issue pin:*)",
    "Bash(gh issue reopen:*)",
    "Bash(gh issue lock:*)",
    "Bash(gh api:*)",
    "Bash(gh secret:*)",
    "Bash(gh auth:*)",
    "Bash(gh repo:*)",
    "Bash(gh release:*)",
    "Bash(gh workflow:*)",
    "Bash(gh gist:*)",
    "Bash(gh project:*)",
    "Bash(gh config:*)",
    "Bash(gh alias:*)",
    "Bash(gh extension:*)",
    "Bash(gh ssh-key:*)",
    "Bash(gh gpg-key:*)",
    "Bash(gh codespace:*)",
    "Bash(gh cache:*)",
    "Bash(gh artifact:*)",
    "Bash(gh attestation:*)",
    "Bash(gh run rerun:*)",
    "Bash(gh run cancel:*)",
    "Bash(gh run delete:*)",
    "Bash(gh run download:*)",
    "Bash(gh run watch:*)",
    "Bash(gh label create:*)",
    "Bash(gh label edit:*)",
    "Bash(gh label delete:*)",
    "Bash(npm publish:*)",
    "Bash(pnpm publish:*)",
    "Bash(yarn publish:*)",
    "Bash(docker push:*)",
    "Bash(ssh:*)",
    "Bash(scp:*)",
    "Bash(sftp:*)",
    "Bash(rsync:*)",
    "Bash(git config:*)",
    "Bash(git -c:*)",
    "Read(~/.config/gh/**)",
    "Read(~/.ssh/**)",
    "Read(~/.gitconfig)",
    "Read(~/.git-credentials)",
    "Read(~/.aws/**)",
    "Read(~/.netrc)",
    "Read(~/.npmrc)",
)


@dataclass(frozen=True)
class AgentResult:
    """What the agent reported for one target.

    status is "done" (changes are ready to commit), "skipped" (nothing was
    changed, see reason) or "error" (the run failed, see detail).
    """

    status: str
    summary: str = ""
    reason: str = ""
    tests: tuple[str, ...] = ()
    commit_subject: str = ""
    commit_body: str = ""
    pr_title: str = ""
    pr_body: str = ""
    session_id: str = ""
    detail: str = ""


def agent_env(base: Mapping[str, str], gh_config_dir: Path) -> dict[str, str]:
    """The agent's environment: `base` without anything that could write to GitHub.

    gh looks for its login in an empty GH_CONFIG_DIR, git gets no global or
    system config and an empty credential helper, and neither may prompt. No
    key agent, no token and no other credential of the sweep's own process is
    passed on.
    """
    env = {
        key: value for key, value in base.items()
        if not key.startswith(DROPPED_PREFIXES)
        and not (CREDENTIAL.search(key) and not key.startswith("ANTHROPIC_"))
    }
    env.update(
        GH_CONFIG_DIR=str(gh_config_dir),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="credential.helper",
        GIT_CONFIG_VALUE_0="",
        GIT_TERMINAL_PROMPT="0",
    )
    return env


def render_prompt(template: str, values: dict[str, str]) -> str:
    """Fill every {{key}} of the template. An unknown key raises ValueError."""
    def fill(match: re.Match) -> str:
        key = match.group(1)
        if key not in values:
            raise ValueError(f"prompt の {{{{{key}}}}} に値がありません")
        return str(values[key])

    return PLACEHOLDER.sub(fill, template)


def select_task_block(template: str, kind: str) -> str:
    """Keep only the `<!-- task:<kind> -->` block of the prompt template."""
    def keep(match: re.Match) -> str:
        return match.group(2) if match.group(1) == kind else ""

    return TASK_BLOCK.sub(keep, template)


def load_prompt(package_dir: Path, kind: str, values: dict[str, str]) -> str:
    """Render prompt.md for one target."""
    template = (package_dir / "prompt.md").read_text(encoding="utf-8")
    return render_prompt(select_task_block(template, kind), values)


def write_settings(package_dir: Path, out_dir: Path, python: str) -> Path:
    """Write the agent's settings.json next to the run and return its path.

    The hook needs absolute paths, so the file cannot live in the repository.
    """
    settings = out_dir / SETTINGS_NAME
    # Quoted the JSON way: a quote in a path must not break the file, and with it the hook.
    hook = f"{json.dumps(str(python))} {json.dumps(str(package_dir / 'guard.py'))}"
    settings.write_text(
        json.dumps(
            {
                "permissions": {"deny": list(DENY_RULES)},
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "Bash", "hooks": [{"type": "command", "command": hook, "timeout": 10}]}
                    ]
                },
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return settings


def build_command(
    *, command: Sequence[str], max_turns: int, settings: Path, model: str = AGENT_MODEL
) -> list[str]:
    """Command line of one headless run. An empty `model` leaves the choice to the command."""
    return [
        *command,
        "-p",
        *(["--model", model] if model else []),
        "--permission-mode", "auto",
        "--strict-mcp-config",
        "--max-turns", str(max_turns),
        "--output-format", "json",
        "--settings", str(settings),
    ]


def _text(data: dict, key: str) -> str:
    value = data.get(key, "")
    return value.strip() if isinstance(value, str) else ""


def _body(data: dict, key: str) -> str:
    value = data.get(key, "")
    return value if isinstance(value, str) else ""


def is_single_line(text: str, limit: int) -> bool:
    return bool(text) and len(text) <= limit and "\n" not in text and "\r" not in text


def valid_commit_subject(subject: str) -> bool:
    """One line, at most SUBJECT_MAX characters, in Conventional Commits form."""
    return (
        is_single_line(subject, SUBJECT_MAX)
        and not subject.startswith("#")
        and CONVENTIONAL_SUBJECT.fullmatch(subject) is not None
    )


def valid_pr_title(title: str) -> bool:
    return is_single_line(title, TITLE_MAX) and not title.startswith("#")


def parse_result(path: Path) -> AgentResult:
    """Read the agent's result file. Anything unusable becomes an error result."""
    def error(detail: str) -> AgentResult:
        return AgentResult(status="error", detail=detail)

    if not path.exists():
        return error("エージェントが結果ファイルを書きませんでした")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return error("結果ファイルを JSON として読めませんでした")
    if not isinstance(data, dict) or data.get("status") not in ("done", "skipped"):
        return error("結果ファイルの status が done / skipped ではありません")
    status = data["status"]
    tests = data.get("tests", [])
    result = AgentResult(
        status=status,
        summary=_text(data, "summary"),
        reason=_text(data, "reason"),
        # Only strings are commands the agent ran; a number or null is not one.
        tests=tuple(item.strip() for item in tests if isinstance(item, str) and item.strip())
        if isinstance(tests, list) else (),
        commit_subject=_text(data, "commit_subject"),
        commit_body=_body(data, "commit_body"),
        pr_title=_text(data, "pr_title"),
        pr_body=_body(data, "pr_body"),
    )
    if status == "skipped" and not result.reason:
        return error("skipped なのに reason がありません")
    if status == "done" and not result.tests:
        return error("done なのに tests がありません")
    if status == "done" and not valid_commit_subject(result.commit_subject):
        return error(f"commit_subject が要件を満たしません (1 行、{SUBJECT_MAX} 文字以内、Conventional Commits)")
    if status == "done" and result.pr_title and not valid_pr_title(result.pr_title):
        return error(f"pr_title が要件を満たしません (1 行、{TITLE_MAX} 文字以内)")
    return result


def parse_output(stdout: str) -> dict | None:
    """The JSON result object in the agent's stdout, or None."""
    lines = [line for line in stdout.splitlines() if line.startswith("{")]
    for line in reversed(lines):
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


def _failure_detail(raw: dict | None, tail: str) -> str:
    """A fixed message per outcome. What the agent printed stays in the log,
    because the report is public and agent output can hold anything."""
    if raw is None:
        log.warning("agent output unreadable: %s", tail[-2000:])
        return "エージェントの出力を読めませんでした (詳細は巡回のログを参照)"
    subtype = str(raw.get("subtype") or "")
    if subtype == "error_max_turns":
        return "エージェントがターン数の上限に達して停止しました"
    log.warning("agent ended with %s: %s", subtype, str(raw.get("result") or "")[-2000:])
    # The subtype stays in the log: the report is public, and this is the agent's output.
    return "エージェントがエラーで終了しました。詳細は巡回のログを参照"


def _ended_in_error(raw: dict | None) -> bool:
    """True when the agent's own final message says the run failed."""
    if not raw:
        return False
    return bool(raw.get("is_error")) or str(raw.get("subtype") or "").startswith("error")


def _kill_group(proc: subprocess.Popen) -> None:
    """Kill the agent with every process it started in its process group."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # it ended in the moment between the timeout and the signal


def run_agent(
    *,
    worktree: Path,
    prompt: str,
    settings: Path,
    result_path: Path,
    timeout: int,
    command: Sequence[str] = AGENT_COMMAND,
    max_turns: int = AGENT_MAX_TURNS,
    model: str = AGENT_MODEL,
    popen=subprocess.Popen,
) -> tuple[AgentResult, dict | None]:
    """Run the agent in `worktree` and return its result and raw output.

    The agent gets no GitHub credentials. A run that does not finish within
    `timeout` seconds is killed with its whole process group and reported as
    an error.
    """
    argv = build_command(command=command, max_turns=max_turns, settings=settings, model=model)
    gh_config_dir = result_path.parent / GH_CONFIG_DIRNAME
    gh_config_dir.mkdir(parents=True, exist_ok=True)
    log.info("agent: %s", " ".join(argv[:3]))
    try:
        proc = popen(
            argv,
            cwd=worktree,
            env=agent_env(os.environ, gh_config_dir),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except OSError as exc:
        return AgentResult(status="error", detail=f"エージェントを起動できません: {exc.strerror}"), None
    try:
        stdout, stderr = proc.communicate(input=prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        try:
            # The agent is dead, but something it started on its own may still
            # hold the pipes. It is not waited for: that held the day's lock for good.
            proc.communicate(timeout=KILL_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            log.warning("agent: something it started still holds its output open")
        log.warning("agent timed out after %s s", timeout)
        return AgentResult(status="error", detail=f"エージェントが {timeout // 60} 分以内に終了しませんでした"), None
    raw = parse_output(stdout or "")
    session_id = str(raw.get("session_id") or "") if raw else ""
    # A result file is this run's result only when the run ended well. After
    # writing "done" the agent may have gone on changing the worktree.
    if result_path.exists() and not _ended_in_error(raw):
        result = parse_result(result_path)
        return (replace(result, session_id=session_id) if session_id else result), raw
    return AgentResult(status="error", detail=_failure_detail(raw, (stderr or "") + (stdout or "")),
                       session_id=session_id), raw
