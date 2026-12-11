"""Settings for the hub-sweep scripts."""
import os
import re
from dataclasses import dataclass
from pathlib import Path

OWNER = "y-maeda1116"
HUB_REPO = "hub-me"
LAUNCHD_LABEL = "com.y-maeda1116.hub-sweep"

ISSUE_CAP = 3
PR_CAP = 3
FIX_ATTEMPT_LIMIT = 2
# Sweeps that may fail on one issue (the agent timed out, reported an error,
# or produced nothing publishable) before it is left alone.
ISSUE_ATTEMPT_LIMIT = 2
EXCLUDE_LABELS = frozenset({"question", "wontfix", "invalid", "duplicate", "manual"})
ALLOWED_PR_AUTHORS = frozenset({"y-maeda1116", "dependabot[bot]"})
# Issues are tasks for an agent that runs commands on this machine. The
# repositories are public, so anyone can open an issue there: only issues the
# owner opened are worked on.
ALLOWED_ISSUE_AUTHORS = frozenset({OWNER})
# Comments and reviews the agent may read. Others are left out of the context
# so a stranger cannot hand the agent instructions. Names are compared without
# "app/" and "[bot]" (gh and GraphQL spell bots differently).
TRUSTED_COMMENT_AUTHORS = frozenset({OWNER, "dependabot"})
FAILING_ROLLUP_STATES = frozenset({"FAILURE", "ERROR"})

SCHEDULE_HOUR = 9
SCHEDULE_MINUTE = 0
# How often launchd starts the job. The job's script looks at the clock and the
# day's stamp and ends at once unless today's sweep is due.
CHECK_INTERVAL_SECONDS = 60
AGENT_TIMEOUT_SECONDS = {"issue": 45 * 60, "pr": 30 * 60}
AGENT_MAX_TURNS = 150
AGENT_COMMAND = ("cc-cloud",)
# Passed to the agent as --model. GLM-5.4 has no flash variant on api.z.ai
# (glm-5.4-flash is rejected as an unknown model): the flash model of the
# Coding Plan is GLM-5.3-Flash, at about a quarter of GLM-5.4's credits.
AGENT_MODEL = "glm-5.3-flash"
CI_WAIT_SECONDS = 20 * 60
# GitHub registers the checks of a new push a few seconds later. Waiting this
# long before the first poll keeps an empty rollup from reading as "no checks".
CI_SETTLE_SECONDS = 45
RERUN_WAIT_SECONDS = 20 * 60
RUN_DEADLINE_SECONDS = 4 * 60 * 60
POLL_INTERVAL_SECONDS = 60

REPORT_ISSUE_TITLE = "自動巡回レポート (hub-sweep)"
PR_TITLE_PREFIX = "[auto] "
BRANCH_PREFIX = "auto/issue-"
ISSUE_TRAILER = "Hub-Sweep-Issue"
FIX_TRAILER = "Hub-Sweep-Fix"
CONVENTIONAL_SUBJECT = re.compile(
    r"^(feat|fix|refactor|test|docs|chore|ci|build|perf)(\([^)\s]+\))?!?: \S.*"
)

# This package, and the hub-me checkout it is part of (where README.md is).
PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parents[1]


@dataclass(frozen=True)
class SweepPaths:
    """Directories the sweep reads and writes on this machine."""

    root: Path
    repo: Path
    repos: Path
    work: Path
    runs: Path
    state: Path
    logs: Path


def state_root() -> Path:
    """Root of the sweep's working area. HUB_SWEEP_HOME overrides it."""
    override = os.environ.get("HUB_SWEEP_HOME")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "hub-sweep"


def paths() -> SweepPaths:
    """Resolve every directory the sweep uses from state_root()."""
    root = state_root()
    return SweepPaths(
        root=root,
        repo=root / "repo",
        repos=root / "repos",
        work=root / "work",
        runs=root / "runs",
        state=root / "state",
        logs=root / "logs",
    )
