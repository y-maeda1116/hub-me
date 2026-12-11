"""Decide what the sweep works on: open issues and failing pull requests."""
import datetime as dt
import re
from collections.abc import Mapping
from dataclasses import dataclass

from .config import (
    ALLOWED_ISSUE_AUTHORS,
    ALLOWED_PR_AUTHORS,
    BRANCH_PREFIX,
    EXCLUDE_LABELS,
    FAILING_ROLLUP_STATES,
    FIX_ATTEMPT_LIMIT,
    FIX_TRAILER,
    ISSUE_ATTEMPT_LIMIT,
    ISSUE_CAP,
    OWNER,
    PR_CAP,
)
from .gh import graphql
from .repos import parse_repo_table

BASE_URL = f"https://github.com/{OWNER}"

# Node budgets: GitHub caps a query at 500,000 possible nodes, so the nested
# `first` sizes here add up to about 376,000. Raise one and the query is
# rejected as a whole.
QUERY = """
query($owner: String!, $cursor: String) {
  user(login: $owner) {
    repositories(first: 100, ownerAffiliations: OWNER, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        name
        isArchived
        defaultBranchRef { name }
        issues(states: OPEN, first: 50, orderBy: {field: CREATED_AT, direction: ASC}) {
          totalCount
          nodes {
            number
            title
            url
            createdAt
            author { login __typename }
            labels(first: 20) { nodes { name } }
          }
        }
        closedPullRequests: pullRequests(states: CLOSED, first: 50, orderBy: {field: CREATED_AT, direction: DESC}) {
          nodes { number headRefName isCrossRepository author { login __typename } }
        }
        pullRequests(states: OPEN, first: 50, orderBy: {field: CREATED_AT, direction: ASC}) {
          totalCount
          nodes {
            number
            title
            body
            url
            createdAt
            isDraft
            headRefName
            baseRefName
            isCrossRepository
            author { login __typename }
            closingIssuesReferences(first: 20) { nodes { number } }
            commits(last: 30) {
              nodes {
                commit {
                  oid
                  messageHeadline
                  messageBody
                  statusCheckRollup { state }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""

# "#40" as a reference, not "/issues/40", "#401" or "text#40". At most nine
# digits: GitHub numbers are far below that, and a longer run must not reach int().
MENTION = re.compile(r"(?<![A-Za-z0-9_/\-#])#([0-9]{1,9})(?![0-9])")
AUTO_BRANCH = re.compile(rf"^{re.escape(BRANCH_PREFIX)}(\d+)-")


@dataclass(frozen=True)
class Issue:
    repo: str
    number: int
    title: str
    url: str
    created_at: str
    author: str
    labels: tuple[str, ...]
    auto_rejected: bool = False  # a sweep PR for this issue was closed without a merge


@dataclass(frozen=True)
class PullRequest:
    repo: str
    number: int
    title: str
    url: str
    head: str
    base: str
    author: str
    created_at: str
    head_sha: str
    rollup: str
    closes: tuple[int, ...]
    mentions: tuple[int, ...]
    fix_commits: int
    draft: bool
    cross_repository: bool = False  # the head branch lives in a fork
    default_branch: str = ""  # the repository's default branch, or "" when unknown


@dataclass(frozen=True)
class Target:
    kind: str  # "issue" or "pr"
    repo: str
    number: int
    title: str
    url: str


@dataclass(frozen=True)
class Excluded:
    kind: str
    repo: str
    number: int
    title: str
    reason: str


@dataclass
class Sweep:
    date: str
    repos: list[str]
    issues: list[Issue]
    prs: list[PullRequest]
    targets: list[Target]
    excluded: list[Excluded]

    @property
    def issue_targets(self) -> list[Target]:
        return [t for t in self.targets if t.kind == "issue"]

    @property
    def pr_targets(self) -> list[Target]:
        return [t for t in self.targets if t.kind == "pr"]

    def issue(self, repo: str, number: int) -> Issue:
        return next(i for i in self.issues if i.repo == repo and i.number == number)

    def pr(self, repo: str, number: int) -> PullRequest:
        return next(p for p in self.prs if p.repo == repo and p.number == number)


def local_date() -> str:
    """Today's date in the machine's local timezone."""
    return dt.datetime.now().astimezone().date().isoformat()


def fetch_owner_repos(owner: str = OWNER) -> list[dict]:
    """Fetch every repository node of the owner, following pagination."""
    nodes: list[dict] = []
    cursor: str | None = None
    while True:
        data = graphql(QUERY, {"owner": owner, "cursor": cursor})
        repositories = data["user"]["repositories"]
        nodes.extend(repositories["nodes"])
        if not repositories["pageInfo"]["hasNextPage"]:
            return nodes
        cursor = repositories["pageInfo"]["endCursor"]


def _login(node: dict, key: str = "author") -> str:
    """Who wrote a node. GraphQL names bots without the "[bot]" that gh and the
    REST API show ("dependabot"), so it is put back and the names compare equal."""
    who = node.get(key) or {}
    login = who.get("login") or ""
    if who.get("__typename") == "Bot" and login and not login.endswith("[bot]"):
        login += "[bot]"
    return login


def _rejected_issues(node: dict, allowed_authors: frozenset[str]) -> set[int]:
    """Issue numbers whose sweep pull request was closed without a merge.

    That is how the maintainer says "no" to an automated change, so the issue
    is left alone from then on. Only a pull request from a branch of this
    repository, opened by an allowed author, counts: a stranger's fork branch
    with a similar name must not be able to switch the sweep off.
    """
    rejected: set[int] = set()
    for pr in (node.get("closedPullRequests") or {}).get("nodes", []):
        author = _login(pr)
        match = AUTO_BRANCH.match(pr.get("headRefName") or "")
        if match and not pr.get("isCrossRepository") and author in allowed_authors:
            rejected.add(int(match.group(1)))
    return rejected


def _issue_from_node(repo: str, node: dict, rejected: set[int]) -> Issue:
    labels = node.get("labels") or {}
    return Issue(
        repo=repo,
        number=node["number"],
        title=node.get("title") or "",
        url=node.get("url") or f"{BASE_URL}/{repo}/issues/{node['number']}",
        created_at=node.get("createdAt") or "",
        author=_login(node),
        labels=tuple(sorted(label["name"] for label in labels.get("nodes", []) if label.get("name"))),
        auto_rejected=node["number"] in rejected,
    )


def _pr_from_node(repo: str, node: dict, default_branch: str = "") -> PullRequest:
    number = node["number"]
    text = f"{node.get('title') or ''}\n{node.get('body') or ''}"
    closes = tuple(
        ref["number"] for ref in (node.get("closingIssuesReferences") or {}).get("nodes", [])
        if ref.get("number") is not None
    )
    mentions = tuple(dict.fromkeys(int(m) for m in MENTION.findall(text)))
    commits = (node.get("commits") or {}).get("nodes", [])
    trailer = re.compile(rf"^{FIX_TRAILER}:\s*{re.escape(repo)}#{number}\s*$", re.MULTILINE | re.IGNORECASE)
    fix_commits = sum(
        1 for c in commits
        if trailer.search(f"{c['commit'].get('messageHeadline') or ''}\n{c['commit'].get('messageBody') or ''}")
    )
    head = commits[-1]["commit"] if commits else {}
    rollup = (head.get("statusCheckRollup") or {}).get("state") or ""
    return PullRequest(
        repo=repo,
        number=number,
        title=node.get("title") or "",
        url=node.get("url") or f"{BASE_URL}/{repo}/pull/{number}",
        head=node.get("headRefName") or "",
        base=node.get("baseRefName") or "",
        author=_login(node),
        created_at=node.get("createdAt") or "",
        head_sha=head.get("oid") or "",
        rollup=rollup,
        closes=closes,
        mentions=mentions,
        fix_commits=fix_commits,
        draft=bool(node.get("isDraft")),
        cross_repository=bool(node.get("isCrossRepository")),
        default_branch=default_branch,
    )


def parse_nodes(
    nodes: list[dict],
    repo_names: list[str],
    *,
    allowed_authors: frozenset[str] = ALLOWED_PR_AUTHORS,
) -> tuple[list[Issue], list[PullRequest]]:
    """Turn repository nodes into issues and pull requests of the listed repos."""
    listed = {name.lower() for name in repo_names}
    issues: list[Issue] = []
    prs: list[PullRequest] = []
    for node in nodes:
        name = node.get("name") or ""
        if name.lower() not in listed or node.get("isArchived"):
            continue
        rejected = _rejected_issues(node, allowed_authors)
        default_branch = ((node.get("defaultBranchRef") or {}).get("name") or "")
        for issue_node in (node.get("issues") or {}).get("nodes", []):
            issues.append(_issue_from_node(name, issue_node, rejected))
        for pr_node in (node.get("pullRequests") or {}).get("nodes", []):
            prs.append(_pr_from_node(name, pr_node, default_branch))
    return issues, prs


def covering_prs(
    issue: Issue,
    prs: list[PullRequest],
    *,
    allowed_authors: frozenset[str] = ALLOWED_PR_AUTHORS,
) -> list[PullRequest]:
    """Open pull requests of the same repository that already work on the issue.

    A closing reference counts for any author: whoever opened it means to fix
    the issue. A bare mention counts only for the allowed authors, so a third
    party cannot silence the sweep by writing "#40" in a pull request body.
    """
    return [
        pr for pr in prs
        if pr.repo == issue.repo
        and (issue.number in pr.closes or (pr.author in allowed_authors and issue.number in pr.mentions))
    ]


def issue_is_covered(
    issue: Issue,
    prs: list[PullRequest],
    *,
    allowed_authors: frozenset[str] = ALLOWED_PR_AUTHORS,
) -> bool:
    """True when covering_prs is not empty."""
    return bool(covering_prs(issue, prs, allowed_authors=allowed_authors))


def _sort_key(item: Issue | PullRequest) -> tuple:
    return (item.created_at, item.repo.lower(), item.number)


def build_sweep(
    issues: list[Issue],
    prs: list[PullRequest],
    *,
    repos: list[str],
    date: str,
    issue_cap: int = ISSUE_CAP,
    pr_cap: int = PR_CAP,
    fix_limit: int = FIX_ATTEMPT_LIMIT,
    issue_limit: int = ISSUE_ATTEMPT_LIMIT,
    issue_failures: Mapping[tuple[str, int], int] | None = None,
    exclude_labels: frozenset[str] = EXCLUDE_LABELS,
    allowed_authors: frozenset[str] = ALLOWED_PR_AUTHORS,
    allowed_issue_authors: frozenset[str] = ALLOWED_ISSUE_AUTHORS,
) -> Sweep:
    """Apply the sweep's rules and pick what this run works on.

    `issue_failures` is (repository in lower case, issue number) → sweeps that
    failed on it (see attempts.py); an issue at `issue_limit` is left alone.
    """
    failures = issue_failures or {}
    targets: list[Target] = []
    excluded: list[Excluded] = []
    selected = 0
    for issue in sorted(issues, key=_sort_key):
        hit = sorted(set(issue.labels) & set(exclude_labels))
        covering = covering_prs(issue, prs, allowed_authors=allowed_authors)
        if issue.author not in allowed_issue_authors:
            excluded.append(Excluded("issue", issue.repo, issue.number, issue.title,
                                     f"作成者が対象外: {issue.author or '(不明)'}"))
        elif hit:
            excluded.append(Excluded("issue", issue.repo, issue.number, issue.title,
                                     f"除外ラベル: {', '.join(hit)}"))
        elif issue.auto_rejected:
            excluded.append(Excluded("issue", issue.repo, issue.number, issue.title,
                                     "前回の自動 PR が merge されずに close されています"))
        elif failures.get((issue.repo.lower(), issue.number), 0) >= issue_limit:
            excluded.append(Excluded(
                "issue", issue.repo, issue.number, issue.title,
                f"失敗回数の上限 ({issue_limit} 回) に到達 "
                f"(state/attempts/{issue.repo}-{issue.number} を消すと再挑戦します)",
            ))
        elif covering:
            numbers = ", ".join(f"#{pr.number}" for pr in covering[:3])
            excluded.append(Excluded("issue", issue.repo, issue.number, issue.title,
                                     f"参照する open PR あり: {numbers}"))
        elif selected >= issue_cap:
            excluded.append(Excluded("issue", issue.repo, issue.number, issue.title,
                                     f"1 回の上限 ({issue_cap} 件) を超えたため翌日へ"))
        else:
            selected += 1
            targets.append(Target("issue", issue.repo, issue.number, issue.title, issue.url))
    selected = 0
    failing = [pr for pr in prs
               if pr.author in allowed_authors and pr.rollup in FAILING_ROLLUP_STATES]
    for pr in sorted(failing, key=_sort_key):
        # The fix goes to a branch of this repository by the head branch's
        # name. For a fork that name belongs to someone else's branch, or to
        # a branch of this repository that has nothing to do with the pull
        # request (its default branch, say), so forks are left to a person.
        if pr.cross_repository:
            excluded.append(Excluded("pr", pr.repo, pr.number, pr.title, "fork からの PR"))
        elif pr.draft:
            excluded.append(Excluded("pr", pr.repo, pr.number, pr.title, "draft"))
        elif pr.head in (pr.base, pr.default_branch):
            # The fix goes to the branch with the head's name. That is the base
            # or the default branch: nothing may be pushed there, so there is
            # nothing the sweep can do, today or any day.
            excluded.append(Excluded(
                "pr", pr.repo, pr.number, pr.title,
                f"head ブランチ ({pr.head}) は base または default ブランチのため修正を push できません",
            ))
        elif pr.fix_commits >= fix_limit:
            excluded.append(Excluded("pr", pr.repo, pr.number, pr.title, f"修正回数の上限 ({fix_limit} 回) に到達"))
        elif selected >= pr_cap:
            excluded.append(Excluded("pr", pr.repo, pr.number, pr.title,
                                     f"1 回の上限 ({pr_cap} 件) を超えたため翌日へ"))
        else:
            selected += 1
            targets.append(Target("pr", pr.repo, pr.number, pr.title, pr.url))
    return Sweep(
        date=date,
        repos=sorted(repos),
        issues=issues,
        prs=prs,
        targets=targets,
        excluded=excluded,
    )


def collect(
    readme: str, *, date: str | None = None, failures: Mapping[tuple[str, int], int] | None = None
) -> Sweep:
    """Read the hub-me README and GitHub, and decide today's targets."""
    names = parse_repo_table(readme)
    nodes = fetch_owner_repos()
    issues, prs = parse_nodes(nodes, names)
    return build_sweep(issues, prs, repos=names, date=date or local_date(), issue_failures=failures)
