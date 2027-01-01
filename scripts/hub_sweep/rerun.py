"""Separate flaky checks from real failures by re-running failed jobs once."""
import logging
import re
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path

from .config import OWNER, POLL_INTERVAL_SECONDS
from .gh import GhError, gh, gh_json

log = logging.getLogger("hub_sweep.rerun")

PASSED_CONCLUSIONS = frozenset({"SUCCESS", "SKIPPED", "NEUTRAL", "STALE"})
FAILURE_CONCLUSIONS = frozenset({"TIMED_OUT", "STARTUP_FAILURE"})
# Buckets of `gh pr checks` whose workflow runs are re-run, in this order.
RERUN_BUCKETS = ("cancel", "fail")


@dataclass(frozen=True)
class Check:
    name: str
    bucket: str  # pass, fail, pending, skipping or cancel (gh's wording)
    link: str
    workflow: str


def fetch_checks(repo: str, number: int) -> list[Check]:
    """List the checks of a pull request. An empty list when it has none."""
    try:
        rows = gh_json(
            ["pr", "checks", str(number), "-R", f"{OWNER}/{repo}", "--json", "name,bucket,link,workflow"]
        )
    except GhError as exc:
        log.warning("checks unavailable for %s#%s: %s", repo, number, exc)
        return []
    return [
        Check(
            name=row.get("name") or "",
            bucket=row.get("bucket") or "",
            link=row.get("link") or "",
            workflow=row.get("workflow") or "",
        )
        for row in rows
    ]


def failed_check_names(checks: list[Check]) -> list[str]:
    """Names of the failed checks, for the report and the agent's prompt."""
    return sorted({check.name for check in checks if check.bucket == "fail"})


def failed_run_ids(repo: str, checks: list[Check]) -> list[str]:
    """Workflow run ids behind failed or cancelled checks. Check runs and
    external services have no workflow run to re-run, so they are skipped.

    Cancelled runs come first. A job GitHub could not give a runner (macOS is
    often short of them) ends as cancelled, and a Dependabot auto-merge check
    then fails because of it. Re-running only the auto-merge check would fail
    again while the cancelled job stays cancelled; it has to be re-run too,
    before the auto-merge check starts waiting for it.
    """
    link = re.compile(rf"^https://github\.com/{OWNER}/{re.escape(repo)}/actions/runs/(\d+)(/|$)")
    ids: list[str] = []
    for bucket in RERUN_BUCKETS:
        for check in checks:
            match = link.match(check.link) if check.bucket == bucket else None
            if match and match.group(1) not in ids:
                ids.append(match.group(1))
    return ids


def rerun_checks(repo: str, checks: list[Check], run_ids: Collection[str]) -> list[Check]:
    """The failed or cancelled checks that re-running `run_ids` replaces."""
    return [
        check for check in checks
        if check.bucket in RERUN_BUCKETS and set(failed_run_ids(repo, [check])) & set(run_ids)
    ]


def rerun_failed(repo: str, number: int, head_sha: str, *, state_dir: Path) -> list[str]:
    """Re-run the failed jobs of a pull request once per head commit.

    Returns the run ids that were re-run now; an empty list means there was
    nothing to re-run or it was already done for this head commit.
    """
    marker = state_dir / "rerun" / f"{repo}-{number}-{head_sha}"
    if marker.exists():
        return []
    run_ids = failed_run_ids(repo, fetch_checks(repo, number))
    rerun: list[str] = []
    for run_id in run_ids:
        try:
            gh(["run", "rerun", run_id, "--failed", "-R", f"{OWNER}/{repo}"])
        except GhError as exc:
            log.warning("cannot rerun run %s of %s#%s: %s", run_id, repo, number, exc)
            continue
        rerun.append(run_id)
    if rerun:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    return rerun


def summarize_rollup(checks: list[dict]) -> str:
    """Fold `statusCheckRollup` entries into one state.

    PENDING while anything is still running, otherwise the first state that
    is not a pass, or SUCCESS. An empty list gives "".
    """
    states: list[str] = []
    for check in checks:
        if check.get("__typename") == "StatusContext":
            state = check.get("state") or "PENDING"
        elif check.get("status") != "COMPLETED":
            state = "PENDING"
        else:
            conclusion = check.get("conclusion") or ""
            state = "FAILURE" if conclusion in FAILURE_CONCLUSIONS else conclusion
        states.append(state)
    if not states:
        return ""
    if any(state in ("PENDING", "EXPECTED") for state in states):
        return "PENDING"
    return next((state for state in states if state not in PASSED_CONCLUSIONS), "SUCCESS")


def _awaits_rerun(rollup: list[dict], replaced: Collection[Check]) -> bool:
    """Whether a re-run check is still missing, or still shows its old job.

    A re-run job gets a new id, so its link changes.
    """
    links = {check.get("detailsUrl") for check in rollup}
    present = {(check.get("workflowName"), check.get("name")) for check in rollup}
    return any(check.link in links or (check.workflow, check.name) not in present for check in replaced)


def rollup_state(repo: str, number: int, *, replaced: Collection[Check] = ()) -> str:
    """One state for all checks of a pull request: see summarize_rollup.

    `replaced` are the checks that were just re-run. PENDING until each of
    them has its new result in the rollup.
    """
    data = gh_json(["pr", "view", str(number), "-R", f"{OWNER}/{repo}", "--json", "statusCheckRollup"])
    rollup = data.get("statusCheckRollup") or []
    return "PENDING" if _awaits_rerun(rollup, replaced) else summarize_rollup(rollup)


def wait_for_checks(
    repo: str,
    number: int,
    *,
    timeout: int,
    interval: int = POLL_INTERVAL_SECONDS,
    replaced: Collection[Check] = (),
    sleep: Callable[[float], object] | None = None,
    clock: Callable[[], float] | None = None,
) -> str:
    """Wait until no check is pending or the timeout passes. Returns the last state.

    `replaced` are the checks that were just re-run. For a moment after a
    re-run GitHub still reports the old result, or leaves the check out, so
    that the checks that passed are all that is left.
    """
    pause = sleep or time.sleep
    now = clock or time.monotonic
    deadline = now() + timeout
    state = rollup_state(repo, number, replaced=replaced)
    while state == "PENDING" and now() < deadline:
        pause(interval)
        state = rollup_state(repo, number, replaced=replaced)
    return state
