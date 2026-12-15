"""Property-based tests for the sweep's choice of targets (collect.py).

The repositories are public, so anyone can open issues and pull requests, and
the sweep hands what it picks to an agent that runs commands. The properties
were checked separately on a model of build_sweep; here build_sweep itself is
compared with a plain model of the rules.
"""
import os
import sys
import unittest

from hypothesis import given, settings
from hypothesis import strategies as st

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep.collect import Issue, PullRequest, build_sweep, covering_prs, issue_is_covered  # noqa: E402

SETTINGS = settings(max_examples=150, deadline=None, database=None)

REPOS = ["alpha", "beta", "Alpha"]
OWNER = "y-maeda1116"
# Weighted (by repeating) so that most issues and pull requests pass most rules
# and the caps and limits are reached.
AUTHORS = [OWNER] * 5 + ["dependabot[bot]"] * 3 + ["stranger", "other-bot"]
ISSUE_AUTHORS = frozenset({OWNER})
PR_AUTHORS = frozenset({OWNER, "dependabot[bot]"})
EXCLUDE = frozenset({"question", "manual"})
LABELS = ["bug"] * 4 + ["question", "manual", "enhancement"]
BRANCHES = ["main", "develop", "feature", "fix"]
HEADS = ["feature", "fix", "feature", "fix", "main", "develop"]
ROLLUPS = ["FAILURE"] * 4 + ["ERROR", "SUCCESS", "PENDING", ""]
FAILING = frozenset({"FAILURE", "ERROR"})
BASE = "https://github.com/y-maeda1116"

# Numbers are small so that issues, closing references and mentions collide.
numbers = st.integers(1, 6)


CREATED = st.sampled_from(["2026-11-01", "2026-11-02", "2026-11-03"])
ISSUE_SPEC = st.tuples(st.sampled_from(REPOS), CREATED, st.sampled_from(AUTHORS),
                       st.lists(st.sampled_from(LABELS), max_size=2), st.sampled_from([False] * 4 + [True]))
RANDOM_PR_SPEC = st.tuples(
    st.sampled_from(REPOS), CREATED, st.sampled_from(AUTHORS),
    st.sampled_from(HEADS), st.sampled_from(BRANCHES[:2]), st.sampled_from(BRANCHES[:2]),
    st.sampled_from(ROLLUPS), st.lists(numbers, max_size=2), st.lists(numbers, max_size=2),
    st.integers(0, 3), st.sampled_from([False] * 4 + [True]), st.sampled_from([False] * 4 + [True]),
)
# A pull request that passes every rule, with at most one rule broken: the rules
# are then checked one at a time, which random values rarely do.
CLEAN_PR = ("alpha", "2026-11-01", OWNER, "feature", "main", "main", "FAILURE", [], [], 0, False, False)
BREAKS = [
    {},
    {2: "stranger"},                      # author
    {6: "SUCCESS"},                       # not failing
    {11: True},                           # fork
    {10: True},                           # draft
    {3: "main"},                          # head is the base branch
    {3: "develop", 4: "main", 5: "develop"},   # head is the default branch, not the base
    {9: 99},                              # fix commits at the limit or over
]


def one_break(spec_and_break):
    repo, created, change = spec_and_break
    spec = list(CLEAN_PR)
    spec[0], spec[1] = repo, created
    for index, value in change.items():
        spec[index] = value
    return tuple(spec)


PR_SPEC = st.one_of(
    RANDOM_PR_SPEC,
    st.tuples(st.sampled_from(REPOS), CREATED, st.sampled_from(BREAKS)).map(one_break),
)


def make_issue(n, spec):
    repo, created, author, labels, rejected = spec
    return Issue(repo=repo, number=n, title=f"issue {n}", url=f"{BASE}/{repo}/issues/{n}",
                 created_at=created, author=author, labels=tuple(labels), auto_rejected=rejected)


def make_pr(n, spec):
    repo, created, author, head, base, default, rollup, closes, mentions, fixes, draft, cross = spec
    return PullRequest(repo=repo, number=n, title=f"PR {n}", url=f"{BASE}/{repo}/pull/{n}",
                       head=head, base=base, author=author, created_at=created, head_sha="0" * 40,
                       rollup=rollup, closes=tuple(closes), mentions=tuple(mentions), fix_commits=fixes,
                       draft=draft, cross_repository=cross, default_branch=default)


def make_world(issue_specs, pr_specs, failure_counts, issue_cap, pr_cap, fix_limit, issue_limit):
    issue_list = [make_issue(n, spec) for n, spec in enumerate(issue_specs, 1)]
    return {
        "issues": issue_list,
        "prs": [make_pr(100 + n, spec) for n, spec in enumerate(pr_specs)],
        # -1: no record for the issue
        "failures": {(i.repo.lower(), i.number): c for i, c in zip(issue_list, failure_counts) if c >= 0},
        "issue_cap": issue_cap, "pr_cap": pr_cap, "fix_limit": fix_limit, "issue_limit": issue_limit,
    }


WORLDS = st.builds(
    make_world,
    st.lists(ISSUE_SPEC, max_size=8), st.lists(PR_SPEC, max_size=8),
    st.lists(st.sampled_from([-1, -1, 0, 1, 2, 3]), min_size=8, max_size=8),
    st.integers(0, 3), st.integers(0, 3), st.sampled_from([1, 2, 3, 3, 0]), st.integers(0, 3),
)
ONE_ISSUE = st.builds(make_issue, st.just(3), ISSUE_SPEC)
SOME_PRS = st.lists(st.builds(make_pr, st.just(100), PR_SPEC), max_size=5)


def sweep(world):
    return build_sweep(
        world["issues"], world["prs"], repos=REPOS, date="2026-12-01",
        issue_cap=world["issue_cap"], pr_cap=world["pr_cap"],
        fix_limit=world["fix_limit"], issue_limit=world["issue_limit"],
        issue_failures=world["failures"], exclude_labels=EXCLUDE,
        allowed_authors=PR_AUTHORS, allowed_issue_authors=ISSUE_AUTHORS,
    )


# The model: the rules as a list of conditions, written independently of build_sweep.
def model_covering(issue, pr_list):
    return [
        p for p in pr_list
        if p.repo == issue.repo
        and (issue.number in p.closes or (p.author in PR_AUTHORS and issue.number in p.mentions))
    ]


def issue_ok(world, issue):
    return (
        issue.author in ISSUE_AUTHORS
        and not set(issue.labels) & EXCLUDE
        and not issue.auto_rejected
        and world["failures"].get((issue.repo.lower(), issue.number), 0) < world["issue_limit"]
        and not model_covering(issue, world["prs"])
    )


def pr_ok(world, pr):
    return (
        pr.author in PR_AUTHORS
        and pr.rollup in FAILING
        and not pr.cross_repository
        and not pr.draft
        and pr.head != pr.base
        and pr.head != pr.default_branch
        and pr.fix_commits < world["fix_limit"]
    )


def key(item):
    return (item.created_at, item.repo.lower(), item.number)


def pick(ok, cap, items):
    out = []
    for item in items:
        if ok(item) and len(out) < cap:
            out.append(item)
    return out


class TestSelection(unittest.TestCase):
    @SETTINGS
    @given(WORLDS)
    def test_selected_issues(self, world):
        result = sweep(world)
        picked = [t for t in result.targets if t.kind == "issue"]
        self.assertLessEqual(len(picked), world["issue_cap"])
        by_id = {(i.repo, i.number): i for i in world["issues"]}
        for target in picked:
            issue = by_id[(target.repo, target.number)]
            self.assertIn(issue.author, ISSUE_AUTHORS)
            self.assertFalse(set(issue.labels) & EXCLUDE)
            self.assertFalse(issue.auto_rejected)
            self.assertLess(world["failures"].get((issue.repo.lower(), issue.number), 0), world["issue_limit"])
            self.assertEqual(model_covering(issue, world["prs"]), [])
        expected = pick(lambda i: issue_ok(world, i), world["issue_cap"], sorted(world["issues"], key=key))
        self.assertEqual([(t.repo, t.number) for t in picked], [(i.repo, i.number) for i in expected])

    @SETTINGS
    @given(WORLDS)
    def test_selected_prs(self, world):
        result = sweep(world)
        picked = [t for t in result.targets if t.kind == "pr"]
        self.assertLessEqual(len(picked), world["pr_cap"])
        by_id = {(p.repo, p.number): p for p in world["prs"]}
        for target in picked:
            p = by_id[(target.repo, target.number)]
            self.assertIn(p.author, PR_AUTHORS)
            self.assertIn(p.rollup, FAILING)
            self.assertFalse(p.cross_repository)
            self.assertFalse(p.draft)
            self.assertNotEqual(p.head, p.base)
            self.assertNotEqual(p.head, p.default_branch)
            self.assertLess(p.fix_commits, world["fix_limit"])
        expected = pick(lambda p: pr_ok(world, p), world["pr_cap"], sorted(world["prs"], key=key))
        self.assertEqual([(t.repo, t.number) for t in picked], [(p.repo, p.number) for p in expected])

    @SETTINGS
    @given(WORLDS)
    def test_every_issue_is_selected_or_excluded_once(self, world):
        result = sweep(world)
        seen = [("issue", t.repo, t.number) for t in result.targets if t.kind == "issue"]
        seen += [("issue", e.repo, e.number) for e in result.excluded if e.kind == "issue"]
        self.assertEqual(sorted(seen), sorted(("issue", i.repo, i.number) for i in world["issues"]))

    @SETTINGS
    @given(WORLDS)
    def test_covering_matches_model(self, world):
        for issue in world["issues"]:
            self.assertEqual(
                covering_prs(issue, world["prs"], allowed_authors=PR_AUTHORS),
                model_covering(issue, world["prs"]),
            )

    @SETTINGS
    @given(ONE_ISSUE, SOME_PRS)
    def test_a_stranger_cannot_cover_an_issue_by_mentioning_it(self, issue, pr_list):
        """Only a closing reference (any author) or an allowed author's mention counts."""
        for p in covering_prs(issue, pr_list, allowed_authors=PR_AUTHORS):
            self.assertTrue(issue.number in p.closes or p.author in PR_AUTHORS)
        strangers = [p for p in pr_list if p.author not in PR_AUTHORS and issue.number not in p.closes]
        self.assertFalse(issue_is_covered(issue, strangers, allowed_authors=PR_AUTHORS))

    def test_boundaries(self):
        """Edge values that random draws rarely produce together."""
        base = dict(repo="alpha", title="t", url=f"{BASE}/alpha/issues/1",
                    created_at="2026-11-01", author=OWNER, labels=())
        issue = Issue(number=40, **base)
        stranger_close = PullRequest(
            repo="alpha", number=9, title="p", url="u", head="x", base="main", author="stranger",
            created_at="2026-11-01", head_sha="0" * 40, rollup="SUCCESS", closes=(40,), mentions=(),
            fix_commits=0, draft=False)
        stranger_mention = PullRequest(
            repo="alpha", number=9, title="p", url="u", head="x", base="main", author="stranger",
            created_at="2026-11-01", head_sha="0" * 40, rollup="SUCCESS", closes=(), mentions=(40,),
            fix_commits=0, draft=False)
        self.assertTrue(issue_is_covered(issue, [stranger_close], allowed_authors=PR_AUTHORS))
        self.assertFalse(issue_is_covered(issue, [stranger_mention], allowed_authors=PR_AUTHORS))


if __name__ == "__main__":
    unittest.main()
