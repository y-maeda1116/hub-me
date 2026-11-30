"""Work one target: give the agent a checkout, then publish what it reported.

A target is one open issue (the agent implements it and a pull request is
opened) or one failing pull request (the agent fixes it and the fix is pushed
to the pull request's own branch). Nothing is published unless the agent
reported tests it ran and a Conventional Commits subject; publish.py checks.
"""
import logging
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .agent import KIND_LABELS, load_prompt, run_agent, write_settings
from .collect import Sweep, Target
from .config import (
    AGENT_TIMEOUT_SECONDS,
    BRANCH_PREFIX,
    CI_SETTLE_SECONDS,
    CI_WAIT_SECONDS,
    PACKAGE_DIR,
    SweepPaths,
)
from .context import write_issue_context, write_pr_context
from .gh import GhError
from .git import (
    GitError,
    clear_worktree,
    default_branch,
    discard,
    ensure_bare_clone,
    git,
    prepare_worktree,
    remote_head,
    repo_url,
    slugify,
)
from .publish import publish_fix, publish_issue
from .report import CREATED, FAILED, FIXED, SKIPPED, Row, ci_label
from .rerun import Check, failed_check_names, fetch_checks, wait_for_checks

log = logging.getLogger("hub_sweep.target")

BRANCH_TRIES = 50
UNCHECKED = "未確認"


@dataclass(frozen=True)
class Outcome:
    """What became of one target: its report row and the agent's session id."""

    row: Row
    session_id: str = ""


def _ref_exists(bare: Path, ref: str) -> bool:
    return bool(git("rev-parse", "--verify", "--quiet", f"refs/heads/{ref}", cwd=bare, check=False).strip())


def branch_name(bare: Path, number: int, title: str) -> str:
    """auto/issue-<number>-<slug>, with -2, -3, ... when the name is taken.

    An existing branch is never replaced: its pull request may still be open.
    The search is bounded, so a repository full of such branches is an error
    rather than a loop that never ends.
    """
    base = f"{BRANCH_PREFIX}{number}-{slugify(title)}"
    candidate = base
    for suffix in range(2, BRANCH_TRIES + 2):
        if not _ref_exists(bare, candidate):
            return candidate
        candidate = f"{base}-{suffix}"
    raise GitError(f"{base} に使えるブランチ名がありません")


def _settle() -> None:
    """Give GitHub a moment to register the checks of what was just pushed."""
    time.sleep(CI_SETTLE_SECONDS)


def _final_state(repo: str, number: int, *, wait_ci: bool) -> str:
    """The last check state of a pull request the sweep just pushed to."""
    if not wait_ci:
        return UNCHECKED
    _settle()
    try:
        return ci_label(wait_for_checks(repo, number, timeout=CI_WAIT_SECONDS)) or UNCHECKED
    except GhError as exc:
        log.warning("checks of %s#%s unavailable: %s", repo, number, exc)
        return UNCHECKED


def _work(
    target: Target,
    *,
    worktree: Path,
    bare: Path,
    run_dir: Path,
    base_ref: str,
    base_sha: str,
    branch: str,
    wait_ci: bool,
    protected: tuple[str, ...] = (),
) -> Outcome:
    """Hand the prepared worktree to the agent, then publish what it reported."""
    kind, repo, number = target.kind, target.repo, target.number

    def failed(detail: str, session_id: str = "") -> Outcome:
        return Outcome(Row(kind, repo, number, FAILED, detail=detail), session_id)

    run_dir.mkdir(parents=True, exist_ok=True)
    context_dir = run_dir / "context"
    # A second run of the day (--force --only) uses the same directory. What
    # the earlier run left must not be read as this run's result.
    for stale in (run_dir / "result.json", run_dir / "prompt.md", context_dir):
        discard(stale)
    failed_checks: list[Check] = []
    if kind == "issue":
        write_issue_context(repo=repo, number=number, out_dir=context_dir)
        start_point = f"作業ツリーは {base_ref} の最新の状態で、変更はここに積む。"
    else:
        failed_checks = [check for check in fetch_checks(repo, number) if check.bucket == "fail"]
        write_pr_context(repo=repo, number=number, out_dir=context_dir, failed_checks=failed_checks)
        start_point = f"作業ツリーはこの PR の head ({base_sha[:12]}) の状態。"
    result_path = run_dir / "result.json"
    prompt = load_prompt(PACKAGE_DIR, kind, {
        "kind_label": KIND_LABELS[kind],
        "repo": repo,
        "number": str(number),
        "title": " ".join(target.title.split()),  # one line: it must not add list items to the prompt
        "url": target.url,
        "start_point": start_point,
        "context_dir": str(context_dir),
        "head": branch,
        "head_sha": base_sha,
        "base": base_ref,
        "failed_checks": ", ".join(failed_check_names(failed_checks)) or "(なし)",
        "result_path": str(result_path),
    })
    (run_dir / "prompt.md").write_text(prompt, encoding="utf-8")
    settings = write_settings(PACKAGE_DIR, run_dir, sys.executable)
    result, _ = run_agent(
        worktree=worktree,
        prompt=prompt,
        settings=settings,
        result_path=result_path,
        timeout=AGENT_TIMEOUT_SECONDS[kind],
    )
    session_id = result.session_id

    if result.status == "error":
        return failed(result.detail, session_id)
    if result.status == "skipped":
        return Outcome(Row(kind, repo, number, SKIPPED, detail=result.reason), session_id)
    if kind == "issue":
        published = publish_issue(
            worktree=worktree, bare=bare, repo=repo, issue_number=number,
            branch=branch, base_ref=base_ref, base_sha=base_sha, result=result,
        )
        outcome, pull_number = CREATED, published.pr_number
    else:
        published = publish_fix(
            worktree=worktree, bare=bare, repo=repo, pr_number=number, branch=branch,
            base_sha=base_sha, result=result, protected=protected,
        )
        outcome, pull_number = FIXED, number
    if published.status != "published":
        return failed(published.detail, session_id)
    summary = " ".join(part for part in (result.summary, f"({published.detail})" if published.detail else "") if part)
    return Outcome(
        Row(kind, repo, number, outcome, link=published.pr_url,
            ci=_final_state(repo, pull_number, wait_ci=wait_ci), detail=summary),
        session_id,
    )


def process_target(
    target: Target, *, sweep: Sweep, area: SweepPaths, date: str, wait_ci: bool = True
) -> Outcome:
    """Run the agent on one target and publish what it did.

    A git failure (no clone, no branch) becomes a failed row like an agent
    failure does. The worktree is removed either way; the run directory,
    with the prompt and the agent's result, is kept.
    """
    kind, repo, number = target.kind, target.repo, target.number
    bare = area.repos / repo
    worktree = area.work / repo
    run_dir = area.runs / date / f"{kind}-{repo}-{number}"
    protected: tuple[str, ...] = ()
    try:
        ensure_bare_clone(repo_url(repo), bare)
        if kind == "issue":
            base_ref = default_branch(bare)
            branch = branch_name(bare, number, target.title)
            base_sha = remote_head(bare, base_ref)
        else:
            pull = sweep.pr(repo, number)
            base_ref, branch = pull.base, pull.head
            default = default_branch(bare)
            # A fix is pushed to the branch with the pull request's head name.
            # If that is the base or the default branch, the push would change
            # the repository's main line without a review.
            if branch in (pull.base, default):
                return Outcome(Row(
                    kind, repo, number, FAILED,
                    detail=f"PR の head ブランチ ({branch}) は base または default ブランチと同じため、修正を push しません",
                ))
            base_sha = remote_head(bare, branch)
            protected = (pull.base, default)
            # The failure was judged on this head. A newer one may not fail.
            if pull.head_sha and base_sha != pull.head_sha:
                return Outcome(Row(
                    kind, repo, number, SKIPPED, detail="巡回の開始後に PR が更新されたため、今日は何もしません",
                ))
        prepare_worktree(bare, worktree, base_sha)
    except GitError as exc:
        return Outcome(Row(kind, repo, number, FAILED, detail=str(exc)))
    try:
        return _work(
            target, worktree=worktree, bare=bare, run_dir=run_dir,
            base_ref=base_ref, base_sha=base_sha, branch=branch, wait_ci=wait_ci, protected=protected,
        )
    finally:
        # Whatever became of the target, nothing the agent may have left in the
        # clone is used again: a changed clone is discarded here.
        try:
            clear_worktree(bare, worktree, repo_url(repo))
        except GitError as exc:
            log.warning("cannot remove worktree %s: %s", worktree, exc)
