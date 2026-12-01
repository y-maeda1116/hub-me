#!/usr/bin/env python3
"""PreToolUse hook: refuse shell commands that write to the outside world.

The sweep's agent works locally only. Pushes, pull requests, comments and
reruns are done by run.py after it has checked the agent's result. This hook
is the third layer, behind agent.agent_env (the agent has no GitHub
credentials), the prompt and permissions.deny. It looks only at commands in
command position, so a quoted or otherwise hidden command can pass it. It
stops an agent that goes off script; it is not a sandbox.
"""
import json
import re
import sys

# A command position: the start of the input, or right after a separator,
# a pipe, a command substitution, or a newline.
SEGMENT_START = r"(?:^|[;&|(`\n]|\$\()\s*"
WORD = r"(?:\"[^\"]*\"|'[^']*'|[^\s;&|]+)"
ENV_PREFIX = r"(?:[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|[^\s;&|]+)\s+)*"
WRAPPERS = r"(?:(?:sudo|command|exec|nohup|time|env|xargs)\s+)*"
# Options git takes before its subcommand: -C <dir>, -c <k>=<v>, --git-dir=<x>,
# --no-pager. A value that is a separate word never starts with "-", so the
# same command cannot be split into options in many ways.
GIT_OPTIONS = (
    "(?:"
    + r"|-{1,2}[A-Za-z][A-Za-z0-9-]*=" + WORD  # --git-dir=/x
    + r"|-{1,2}[A-Za-z][A-Za-z0-9-]*\s+(?!-)" + WORD  # -C /x
    + r"|-{1,2}[A-Za-z][A-Za-z0-9-]*(?![=\w-])"  # --no-pager, -p
    + r")\s+"
)
GIT_OPTIONS = f"(?:{GIT_OPTIONS})*"
FORBIDDEN = (
    rf"git\s+{GIT_OPTIONS}(?:push|remote)\b",
    rf"git\s+{GIT_OPTIONS}config\b",  # an alias or a helper set here could hide a push
    rf"git\s+{GIT_OPTIONS}(?:-c|--config-env)\b",  # configuration given inline, for the same reason
    r"(?:git-push|git-remote)\b",
    r"gh\s+pr\s+(?:create|merge|close|comment|edit|review|ready|reopen|lock|unlock)\b",
    r"gh\s+issue\s+(?:create|close|comment|edit|delete|transfer|pin|reopen|lock|unlock)\b",
    r"gh\s+(?:api|secret|auth|repo|release|workflow|gist|project|extension|config|alias"
    r"|ssh-key|gpg-key|codespace|cache|artifact|attestation)\b",
    r"gh\s+run\s+(?:rerun|cancel|delete|download|watch)\b",
    r"gh\s+label\s+(?:create|edit|delete)\b",
    r"(?:npm|pnpm|yarn)\s+publish\b",
    r"docker\s+push\b",
    # Nothing in a sweep talks to another machine by hand.
    r"(?:ssh|scp|sftp|rsync|nc|ncat|netcat)\b",
    # An inline script hides whatever it runs.
    r"(?:ba|z|da)?sh\s+-c\b",
    r"eval\b",
)
FORBIDDEN_COMMAND = re.compile(SEGMENT_START + ENV_PREFIX + WRAPPERS + "(?:" + "|".join(FORBIDDEN) + ")")

REFUSED = (
    "hub-sweep: 「{hit}」は許可されていません。"
    "外部への書き込み (push、PR の作成・merge・close、コメント、再実行) は巡回スクリプトが行います。"
    "ローカルでの調査と修正だけをしてください。\n"
)


def forbidden_command(command: str) -> str | None:
    """The part of `command` that writes outward, or None when it does not."""
    match = FORBIDDEN_COMMAND.search(command)
    return match.group(0).strip() if match else None


def main() -> int:
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, OSError, ValueError):
        return 0
    if not isinstance(payload, dict) or payload.get("tool_name") != "Bash":
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return 0
    hit = forbidden_command(command)
    if hit:
        sys.stderr.write(REFUSED.format(hit=hit))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
