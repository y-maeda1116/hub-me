"""Publish the agent's work: one commit, a push, a pull request, then CI.

Nothing leaves the machine unless the agent reported "done" with the tests it
ran, the changes commit cleanly, and no path looks like it holds a secret.
"""
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from .agent import AgentResult
from .config import CONVENTIONAL_SUBJECT, FIX_TRAILER, ISSUE_TRAILER, OWNER, PR_TITLE_PREFIX
from .gh import GhError, gh
from .git import GitError, check_bare, push, repo_url, squash_commit
from .rerun import wait_for_checks
from .safe_text import SECRET_PATTERN, for_public

log = logging.getLogger("hub_sweep.publish")


@dataclass(frozen=True)
class PublishResult:
    """status is "published" or "failed"; detail says what was done or why not."""

    status: str
    pr_url: str = ""
    pr_number: int = 0
    commit_sha: str = ""
    detail: str = ""


def build_pr_title(title: str) -> str:
    """The pull request's title. It goes out under the owner's name, so it is public text."""
    title = for_public(title)
    return title if title.startswith(PR_TITLE_PREFIX) else PR_TITLE_PREFIX + title


def _closes(issue_number: int) -> re.Pattern:
    words = "close|closes|closed|fix|fixes|fixed|resolve|resolves|resolved"
    return re.compile(rf"(?im)^\s*(?:{words})\s+#\s*{issue_number}(?!\d)")


# A closing keyword and the reference after it, anywhere in a line: "#6",
# "owner/repo#6", "GH-6" or an issue URL. GitHub closes what it refers to when
# the change is merged, so a line with one for any issue but the pull
# request's own must not go out. One keyword closes one reference, so every
# pair on the line is checked ("Fixes #5, fixes #6" closes both).
# The rule is checked in Lean: y-maeda1116/lean-proofs, HubMe/ClosingRefs.lean.
CLOSING_REF = re.compile(
    # ASCII boundaries: Python's \b counts Japanese letters as word letters, so
    # "修正しましたfixes #6" would slip through.
    r"(?i)(?<![A-Za-z0-9_])(?:close|closes|closed|fix|fixes|fixed|resolve|resolves|resolved)"
    r"(?![A-Za-z0-9_])\s*:?\s*"
    r"(?P<ref>(?:[\w.-]+/[\w.-]+)?#\s*\d+|gh-\d+|https?://\S+)"
)
OWN_REF = re.compile(r"#\s*(\d+)")
# Trailers GitHub shows and acts on. The sweep files its own trailer.
AGENT_TRAILER = re.compile(r"(?im)^\s*(?:co-authored-by|signed-off-by)\s*:[^\n]*\n?")


def _closes_other(line: str, issue_number: int | None) -> bool:
    """True when the line closes anything but #issue_number (with None, anything at all)."""
    for match in CLOSING_REF.finditer(line):
        own = OWN_REF.fullmatch(match.group("ref"))
        if issue_number is None or not own or int(own.group(1)) != issue_number:
            return True
    return False


def drop_closing_lines(text: str, issue_number: int | None) -> str:
    """Drop the lines that would close anything but #issue_number when merged."""
    # Split on "\n" only. splitlines would also split on U+2028 and the like,
    # leaving "fixes" and "#6" on different pieces, while CLOSING_REF's \s
    # (and maybe GitHub) reads them as one line.
    return "\n".join(line for line in text.split("\n") if not _closes_other(line, issue_number))


def build_pr_body(body: str, issue_number: int, trailer: str) -> str:
    text = for_public(drop_closing_lines(body, issue_number))
    if not _closes(issue_number).search(text):
        text = f"Closes #{issue_number}\n\n{text}" if text else f"Closes #{issue_number}"
    return f"{text}\n\n---\n\n自動巡回 (hub-sweep) による PR です。merge は管理者が行います。\n\n{trailer}"


def commit_message(result: AgentResult) -> str:
    """Subject and body as the agent wrote them, without trailer lines and without
    lines that close an issue; the sweep's own trailer is added by git."""
    body = drop_closing_lines(AGENT_TRAILER.sub("", result.commit_body), None)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    parts = [result.commit_subject.strip()]
    if body:
        parts.append(body)
    return "\n\n".join(parts)


def create_pr(*, repo: str, head: str, base: str, title: str, body: str) -> tuple[str, int]:
    """Open a pull request and return (url, number)."""
    out = gh([
        "pr", "create", "-R", f"{OWNER}/{repo}",
        "--base", base, "--head", head, "--title", title, "--body", body,
    ])
    match = re.search(r"/pull/(\d+)", out)
    if not match:
        raise GhError(f"gh pr create が pull request の URL を返しませんでした: {out[:200]}")
    return out.strip().splitlines()[-1].strip(), int(match.group(1))


def _why_not(result: AgentResult) -> str | None:
    """Why nothing may be published, or None when the result is publishable."""
    if result.status != "done":
        return result.detail or result.reason or f"status が done ではありません ({result.status})"
    if not result.tests:
        return "テスト結果がありません"
    if SECRET_PATTERN.search(f"{result.commit_subject}\n{result.commit_body}\n{result.pr_title}"):
        return "commit メッセージまたは PR タイトルにトークンらしき文字列が含まれるため公開しません"
    if not CONVENTIONAL_SUBJECT.fullmatch(result.commit_subject.strip()):
        return f"commit_subject が Conventional Commits の形式ではありません: {result.commit_subject!r}"
    return None


def publish_issue(
    *,
    worktree,
    bare,
    repo: str,
    issue_number: int,
    branch: str,
    base_ref: str,
    base_sha: str,
    result: AgentResult,
) -> PublishResult:
    """Commit the agent's changes on top of main and open a pull request for the issue."""
    problem = _why_not(result)
    if problem:
        return PublishResult("failed", detail=problem)
    trailer_line = f"{ISSUE_TRAILER}: {repo}#{issue_number}"
    url = repo_url(repo)
    try:
        check_bare(bare, url)
        sha, files = squash_commit(bare, worktree, base_sha, commit_message(result), trailer=trailer_line)
        push(bare, url, f"{sha}:refs/heads/{branch}")
        url, number = create_pr(
            repo=repo, head=branch, base=base_ref,
            title=build_pr_title(result.pr_title or result.commit_subject),
            body=build_pr_body(result.pr_body, issue_number, trailer_line),
        )
    except (GitError, GhError) as exc:
        return PublishResult("failed", detail=str(exc))
    return PublishResult("published", pr_url=url, pr_number=number, commit_sha=sha,
                         detail=f"{files} ファイルを変更")


def publish_fix(
    *,
    worktree,
    bare,
    repo: str,
    pr_number: int,
    branch: str,
    base_sha: str,
    result: AgentResult,
    protected: Sequence[str] = (),
) -> PublishResult:
    """Commit the fix on top of the pull request's head and push it to the same branch.

    `protected` names branches nothing is ever pushed to by a fix: the pull
    request's base and the repository's default branch.
    """
    if branch in protected:
        return PublishResult(
            "failed", detail=f"ブランチ {branch} には push しません (PR の base または default ブランチです)"
        )
    problem = _why_not(result)
    if problem:
        return PublishResult("failed", detail=problem)
    trailer_line = f"{FIX_TRAILER}: {repo}#{pr_number}"
    url = repo_url(repo)
    try:
        check_bare(bare, url)
        sha, files = squash_commit(bare, worktree, base_sha, commit_message(result), trailer=trailer_line)
        push(bare, url, f"{sha}:refs/heads/{branch}")
    except (GitError, GhError) as exc:
        return PublishResult("failed", detail=str(exc))
    return PublishResult("published", pr_number=pr_number, commit_sha=sha,
                         detail=f"{files} ファイルを変更")


def wait_ci(repo: str, number: int, *, timeout: int) -> str:
    """Final check state of a pull request, or the last one seen when the timeout passes."""
    return wait_for_checks(repo, number, timeout=timeout)
