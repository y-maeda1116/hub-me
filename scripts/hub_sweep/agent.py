"""Run one headless Claude Code session per target and read what it reported.

The agent only edits files in a worktree and writes a result file. Every
write to the outside world (push, pull request, comment) is left to run.py.
"""
import json
import logging
import os
import re
import signal
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from .config import AGENT_COMMAND, AGENT_MAX_TURNS

log = logging.getLogger("hub_sweep.agent")

SETTINGS_NAME = "agent-settings.json"
PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")
TASK_BLOCK = re.compile(r"<!-- task:(\w+) -->\n?(.*?)<!-- /task:\1 -->\n?", re.DOTALL)

KIND_LABELS = {"issue": "open issue への対応", "pr": "失敗している PR の修正"}

# Denied on top of the user's own settings. Read-only `gh run` and `gh label`
# stay available; the guard hook refuses their write subcommands.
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
    "Bash(gh issue create:*)",
    "Bash(gh issue close:*)",
    "Bash(gh issue comment:*)",
    "Bash(gh issue edit:*)",
    "Bash(gh issue delete:*)",
    "Bash(gh issue transfer:*)",
    "Bash(gh issue pin:*)",
    "Bash(gh api:*)",
    "Bash(gh secret:*)",
    "Bash(gh auth:*)",
    "Bash(gh repo:*)",
    "Bash(gh release:*)",
    "Bash(gh workflow:*)",
    "Bash(gh gist:*)",
    "Bash(npm publish:*)",
    "Bash(pnpm publish:*)",
    "Bash(yarn publish:*)",
    "Bash(docker push:*)",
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
    hook = f'"{python}" "{package_dir / "guard.py"}"'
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


def build_command(*, command: Sequence[str], max_turns: int, settings: Path) -> list[str]:
    """Command line of one headless run."""
    return [
        *command,
        "-p",
        "--permission-mode", "auto",
        "--strict-mcp-config",
        "--max-turns", str(max_turns),
        "--output-format", "json",
        "--settings", str(settings),
    ]


def _text(data: dict, key: str) -> str:
    value = data.get(key, "")
    return value.strip() if isinstance(value, str) else ""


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
    result = AgentResult(
        status=status,
        summary=_text(data, "summary"),
        reason=_text(data, "reason"),
        tests=tuple(str(item).strip() for item in data.get("tests", []) if str(item).strip())
        if isinstance(data.get("tests", []), list) else (),
        commit_subject=_text(data, "commit_subject"),
        commit_body=data.get("commit_body", "") if isinstance(data.get("commit_body", ""), str) else "",
        pr_title=_text(data, "pr_title"),
        pr_body=data.get("pr_body", "") if isinstance(data.get("pr_body", ""), str) else "",
    )
    if status == "skipped" and not result.reason:
        return error("skipped なのに reason がありません")
    if status == "done" and (not result.tests or not result.commit_subject):
        return error("done なのに tests または commit_subject がありません")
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
    if raw is None:
        return f"エージェントの出力を読めませんでした: {tail[-300:]}"
    subtype = str(raw.get("subtype") or "")
    if subtype == "error_max_turns":
        return "エージェントがターン数の上限に達して停止しました"
    message = str(raw.get("result") or "")[:300]
    return f"エージェントがエラーで終了しました ({subtype}): {message}"


def run_agent(
    *,
    worktree: Path,
    prompt: str,
    settings: Path,
    result_path: Path,
    timeout: int,
    command: Sequence[str] = AGENT_COMMAND,
    max_turns: int = AGENT_MAX_TURNS,
    popen=subprocess.Popen,
) -> tuple[AgentResult, dict | None]:
    """Run the agent in `worktree` and return its result and raw output.

    A run that does not finish within `timeout` seconds is killed with its
    whole process group and reported as an error.
    """
    argv = build_command(command=command, max_turns=max_turns, settings=settings)
    log.info("agent: %s", " ".join(argv[:3]))
    try:
        proc = popen(
            argv,
            cwd=worktree,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except OSError as exc:
        return AgentResult(status="error", detail=f"エージェントを起動できません: {exc}"), None
    try:
        stdout, stderr = proc.communicate(input=prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        log.warning("agent timed out after %s s", timeout)
        return AgentResult(status="error", detail=f"エージェントが {timeout // 60} 分以内に終了しませんでした"), None
    raw = parse_output(stdout or "")
    session_id = str(raw.get("session_id") or "") if raw else ""
    if result_path.exists():
        result = parse_result(result_path)
        return (replace(result, session_id=session_id) if session_id else result), raw
    return AgentResult(status="error", detail=_failure_detail(raw, (stderr or "") + (stdout or "")),
                       session_id=session_id), raw
