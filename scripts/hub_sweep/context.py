"""Write what the agent needs to know about its target into files.

The agent runs without GitHub credentials (see agent.agent_env), so run.py
reads the issue or the pull request with its own credentials first and hands
the result over as files under the target's run directory.
"""
import logging
import re
from pathlib import Path

from .config import OWNER, TRUSTED_COMMENT_AUTHORS
from .gh import GhError, gh, gh_json
from .git import slugify
from .rerun import Check

log = logging.getLogger("hub_sweep.context")

LOG_CAP = 300_000
ISSUE_FIELDS = "number,title,body,author,createdAt,labels,comments"
PR_FIELDS = "number,title,body,author,headRefName,baseRefName,comments,reviews,commits"
CHECK_FIELDS = "name,bucket,link,workflow"
ACTIONS_LINK = re.compile(r"/actions/runs/(\d+)(?:/job/(\d+))?")


def _login(node: dict) -> str:
    return (node.get("author") or {}).get("login") or "(不明)"


def _normalized(login: str) -> str:
    login = login.lower()
    login = login.removeprefix("app/")
    return login.removesuffix("[bot]")


def _trusted(node: dict) -> bool:
    login = (node.get("author") or {}).get("login") or ""
    return _normalized(login) in {_normalized(name) for name in TRUSTED_COMMENT_AUTHORS}


def _comments(title: str, comments: list[dict]) -> list[str]:
    """Format the comments written by trusted authors.

    The repositories are public, so anyone can comment. Text from others is
    not given to the agent (it could carry instructions); only how many were
    left out is noted.
    """
    if not comments:
        return []
    kept = [comment for comment in comments if _trusted(comment)]
    skipped = len(comments) - len(kept)
    lines = [f"## {title} ({len(kept)})", ""]
    if skipped:
        lines += [f"(信頼する作成者以外の{title} {skipped} 件は省略)", ""]
    for index, comment in enumerate(kept, 1):
        lines += [
            f"### {index}. {_login(comment)} — {comment.get('createdAt', '')}",
            "",
            comment.get("body") or "",
            "",
        ]
    return lines


def write_issue_context(*, repo: str, number: int, out_dir: Path) -> Path:
    """Write issue.md (body and comments) into out_dir and return out_dir."""
    issue = gh_json(["issue", "view", str(number), "-R", f"{OWNER}/{repo}", "--json", ISSUE_FIELDS])
    labels = ", ".join(label["name"] for label in issue.get("labels") or []) or "(なし)"
    lines = [
        f"#{issue['number']} {issue['title']}",
        f"- 作成者: {_login(issue)}",
        f"- 作成日: {issue.get('createdAt', '')}",
        f"- ラベル: {labels}",
        "",
        "## 本文",
        "",
        issue.get("body") or "(本文なし)",
        "",
        *_comments("コメント", issue.get("comments") or []),
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "issue.md").write_text(_capped("\n".join(lines)), encoding="utf-8")
    return out_dir


def _capped(text: str) -> str:
    """The start of `text` when it is longer than LOG_CAP. Anyone can open an
    issue, and the agent reads this file whole."""
    if len(text) <= LOG_CAP:
        return text
    return text[:LOG_CAP] + "\n\n(長いためここまでを切り詰めました)\n"


def _checks(repo: str, number: int) -> list[Check]:
    try:
        rows = gh_json(["pr", "checks", str(number), "-R", f"{OWNER}/{repo}", "--json", CHECK_FIELDS])
    except GhError as exc:
        log.warning("checks unavailable for %s#%s: %s", repo, number, exc)
        return []
    return [
        Check(name=row.get("name") or "", bucket=row.get("bucket") or "",
              link=row.get("link") or "", workflow=row.get("workflow") or "")
        for row in rows
    ]


def _failed_log(repo: str, check: Check) -> str:
    match = ACTIONS_LINK.search(check.link)
    if not match:
        return f"ログは取得できません (Actions のジョブ以外のチェック、または外部サービスです)。\nリンク: {check.link}\n"
    run_id, job_id = match.group(1), match.group(2)
    args = ["run", "view", run_id, *(["--job", job_id] if job_id else []),
            "-R", f"{OWNER}/{repo}", "--log-failed"]
    try:
        text = gh(args)
    except GhError as exc:
        return f"ログを取得できませんでした: {exc}\nリンク: {check.link}\n"
    if len(text) > LOG_CAP:
        text = f"(長いため末尾のみ)\n{text[-LOG_CAP:]}"
    return f"チェック: {check.name}\nリンク: {check.link}\n\n{text}\n"


def _commit_lines(commits: list[dict]) -> str:
    if not commits:
        return "(なし)"
    return "\n".join(
        "- " + (str(commit.get("messageHeadline") or commit.get("oid") or ""))[:120]
        for commit in commits
    )


def write_pr_context(*, repo: str, number: int, out_dir: Path, failed_checks: list[Check]) -> Path:
    """Write pr.md, checks.md and the failed jobs' logs into out_dir.

    Logs are fetched only for `failed_checks`; without any, no logs directory
    is created.
    """
    full = f"{OWNER}/{repo}"
    pr = gh_json(["pr", "view", str(number), "-R", full, "--json", PR_FIELDS])
    lines = [
        f"#{pr['number']} {pr['title']}",
        f"- 作成者: {_login(pr)}",
        f"- ブランチ: {pr.get('headRefName', '')} → {pr.get('baseRefName', '')}",
        "",
        "## 本文",
        "",
        pr.get("body") or "(本文なし)",
        "",
        "## Commits",
        "",
        _commit_lines(pr.get("commits") or []),
        "",
        *_comments("コメント", pr.get("comments") or []),
        *_comments("レビュー", pr.get("reviews") or []),
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "pr.md").write_text("\n".join(lines), encoding="utf-8")

    checks = _checks(repo, number)
    table = ["| チェック | 結果 | workflow | リンク |", "|---|---|---|---|"]
    table += [f"| {check.name} | {check.bucket} | {check.workflow} | {check.link} |" for check in checks]
    (out_dir / "checks.md").write_text("\n".join(table) + "\n", encoding="utf-8")

    if failed_checks:
        logs = out_dir / "logs"
        logs.mkdir(exist_ok=True)
        for index, check in enumerate(failed_checks, 1):
            name = f"{index:02d}-{slugify(check.name or 'check', 40)}.txt"
            (logs / name).write_text(_failed_log(repo, check), encoding="utf-8")
    return out_dir
