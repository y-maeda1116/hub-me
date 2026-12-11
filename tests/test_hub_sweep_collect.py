"""Tests for hub_sweep collect module."""
import os
import sys
import unittest
from dataclasses import replace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep.collect import (
    QUERY,
    Issue,
    PullRequest,
    build_sweep,
    collect,
    fetch_owner_repos,
    issue_is_covered,
    parse_nodes,
)

BASE = "https://github.com/y-maeda1116"


def issue(n, *, repo="alpha", created="2026-11-01T00:00:00Z", labels=(), auto_rejected=False,
          author="y-maeda1116"):
    return Issue(
        repo=repo,
        number=n,
        title=f"issue {n}",
        url=f"{BASE}/{repo}/issues/{n}",
        created_at=created,
        author=author,
        labels=tuple(labels),
        auto_rejected=auto_rejected,
    )


def pr(n, *, repo="alpha", created="2026-11-01T00:00:00Z", author="y-maeda1116",
       rollup="FAILURE", closes=(), mentions=(), fix_commits=0, draft=False, head=None, base="main"):
    return PullRequest(
        repo=repo,
        number=n,
        title=f"PR {n}",
        url=f"{BASE}/{repo}/pull/{n}",
        head=head if head is not None else f"pr-{n}",
        base=base,
        author=author,
        created_at=created,
        head_sha="0" * 40,
        rollup=rollup,
        closes=tuple(closes),
        mentions=tuple(mentions),
        fix_commits=fix_commits,
        draft=draft,
    )


def commit(oid, headline, body="", state="FAILURE"):
    return {
        "commit": {
            "oid": oid,
            "messageHeadline": headline,
            "messageBody": body,
            "statusCheckRollup": {"state": state},
        }
    }


def pr_node(n, *, body="", closes=(), commits=None, author="y-maeda1116", draft=False):
    return {
        "number": n,
        "title": f"PR {n}",
        "body": body,
        "url": f"{BASE}/alpha/pull/{n}",
        "createdAt": "2026-11-01T00:00:00Z",
        "headRefName": f"pr-{n}",
        "baseRefName": "main",
        "isDraft": draft,
        "author": {"login": author},
        "closingIssuesReferences": {"nodes": [{"number": c} for c in closes]},
        "commits": {"nodes": commits if commits is not None else [commit("a" * 40, "feat: x")]},
    }


def closed_pr(head, *, author="y-maeda1116", cross_repo=False, number=7):
    return {"number": number, "headRefName": head, "isCrossRepository": cross_repo,
            "author": {"login": author}}


def repo_node(name="alpha", *, archived=False, issues=(), prs=(), closed_prs=()):
    return {
        "name": name,
        "isArchived": archived,
        "defaultBranchRef": {"name": "main"},
        "issues": {
            "nodes": [
                {
                    "number": n,
                    "title": f"issue {n}",
                    "url": f"{BASE}/{name}/issues/{n}",
                    "createdAt": "2026-11-01T00:00:00Z",
                    "author": {"login": "y-maeda1116"},
                    "labels": {"nodes": [{"name": label} for label in labels]},
                }
                for n, labels in issues
            ]
        },
        "pullRequests": {"nodes": list(prs)},
        "closedPullRequests": {"nodes": list(closed_prs)},
    }


def page(names, *, has_next=False, cursor="c1"):
    return {
        "user": {
            "repositories": {
                "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                "nodes": names,
            }
        }
    }


class TestBuildSweep(unittest.TestCase):
    def setUp(self):
        self.date = "2026-11-30"

    def test_oldest_issues_selected_up_to_cap(self):
        issues = [issue(n, created=f"2026-11-0{n + 1}T00:00:00Z") for n in range(1, 6)]
        sweep = build_sweep(issues, [], repos=["alpha"], date=self.date)
        self.assertEqual([t.number for t in sweep.issue_targets], [1, 2, 3])
        self.assertEqual(
            [e.reason for e in sweep.excluded],
            ["1 回の上限 (3 件) を超えたため翌日へ"] * 2,
        )

    def test_excluded_label_skipped(self):
        issues = [issue(1, labels=["question"]), issue(2, labels=["bug"])]
        sweep = build_sweep(issues, [], repos=["alpha"], date=self.date)
        self.assertEqual([t.number for t in sweep.targets], [2])
        self.assertEqual(sweep.excluded[0].reason, "除外ラベル: question")

    def test_issue_by_other_author_is_not_worked_on(self):
        # Anyone can open an issue on a public repository; the agent must not
        # take instructions from a stranger.
        issues = [issue(1, author="stranger"), issue(2, author="dependabot[bot]"), issue(3)]
        sweep = build_sweep(issues, [], repos=["alpha"], date=self.date)
        self.assertEqual([t.number for t in sweep.targets], [3])
        self.assertEqual(
            [e.reason for e in sweep.excluded],
            ["作成者が対象外: stranger", "作成者が対象外: dependabot[bot]"],
        )

    def test_issue_without_author_is_not_worked_on(self):
        sweep = build_sweep([issue(1, author="")], [], repos=["alpha"], date=self.date)
        self.assertEqual(sweep.targets, [])
        self.assertEqual(sweep.excluded[0].reason, "作成者が対象外: (不明)")

    def test_coverage_requires_exact_number(self):
        mention_other = pr(10, mentions=(401,))
        close_it = pr(11, closes=(40,))
        self.assertTrue(issue_is_covered(issue(40), [close_it]))
        self.assertFalse(issue_is_covered(issue(40), [mention_other]))

    def test_mention_by_other_author_does_not_cover(self):
        stranger = pr(10, author="stranger", mentions=(40,))
        self.assertFalse(issue_is_covered(issue(40), [stranger]))

    def test_closing_reference_from_any_author_covers(self):
        stranger = pr(10, author="stranger", closes=(40,))
        self.assertTrue(issue_is_covered(issue(40), [stranger]))

    def test_covered_reason_names_pr(self):
        sweep = build_sweep([issue(40)], [pr(11, closes=(40,))], repos=["alpha"], date=self.date)
        self.assertEqual(sweep.excluded[0].reason, "参照する open PR あり: #11")

    def test_auto_rejected_issue_excluded(self):
        sweep = build_sweep([issue(40, auto_rejected=True)], [], repos=["alpha"], date=self.date)
        self.assertEqual(sweep.targets, [])
        self.assertEqual(sweep.excluded[0].reason, "前回の自動 PR が merge されずに close されています")

    def test_issue_that_failed_too_often_no_longer_takes_a_slot(self):
        # Three issues the agent can never finish would take all three slots
        # every day, and nothing newer would be looked at.
        sweep = build_sweep([issue(40), issue(41), issue(42), issue(43)], [], repos=["alpha"], date=self.date,
                            issue_failures={("alpha", 40): 2, ("alpha", 41): 1})
        self.assertEqual([t.number for t in sweep.targets], [41, 42, 43])
        self.assertEqual(sweep.excluded[0].number, 40)
        self.assertIn("失敗回数の上限 (2 回) に到達", sweep.excluded[0].reason)
        self.assertIn("state/attempts/alpha-40", sweep.excluded[0].reason)

    def test_failures_of_another_issue_do_not_count(self):
        sweep = build_sweep([issue(40)], [], repos=["alpha"], date=self.date, issue_failures={("beta", 40): 5})
        self.assertEqual([t.number for t in sweep.targets], [40])

    def test_covered_issue_excluded(self):
        sweep = build_sweep([issue(40), issue(41)], [pr(10, closes=(40,))],
                            repos=["alpha"], date=self.date)
        self.assertEqual([t.number for t in sweep.issue_targets], [41])
        self.assertEqual(sweep.excluded[0].reason, "参照する open PR あり: #10")

    def test_pr_by_other_author_ignored(self):
        sweep = build_sweep([], [pr(10, author="stranger")], repos=["alpha"], date=self.date)
        self.assertEqual(sweep.pr_targets, [])

    def test_pr_fix_limit(self):
        sweep = build_sweep([], [pr(10, fix_commits=2), pr(11, fix_commits=1)],
                            repos=["alpha"], date=self.date)
        self.assertEqual([t.number for t in sweep.pr_targets], [11])
        self.assertEqual(sweep.excluded[0].reason, "修正回数の上限 (2 回) に到達")

    def test_pr_whose_head_branch_cannot_be_pushed_to_is_not_a_target(self):
        # A fix is pushed to the branch that has the pull request's head name.
        # When that is the base or the default branch, nothing may be pushed:
        # it would be a failed row every day, and exit code 1 every day.
        sweep = build_sweep([], [pr(10, head="main"), pr(11, head="develop", base="develop"), pr(12)],
                            repos=["alpha"], date=self.date)
        self.assertEqual([t.number for t in sweep.pr_targets], [12])
        self.assertEqual([e.reason for e in sweep.excluded], [
            "head ブランチ (main) は base または default ブランチのため修正を push できません",
            "head ブランチ (develop) は base または default ブランチのため修正を push できません",
        ])

    def test_prs_sorted_oldest_first_after_issues(self):
        issues = [issue(5, created="2026-11-10T00:00:00Z")]
        prs = [
            pr(20, created="2026-11-09T00:00:00Z"),
            pr(10, created="2026-11-02T00:00:00Z"),
            pr(30, created="2026-11-05T00:00:00Z"),
        ]
        sweep = build_sweep(issues, prs, repos=["alpha"], date=self.date)
        self.assertEqual([(t.kind, t.number) for t in sweep.targets],
                         [("issue", 5), ("pr", 10), ("pr", 30), ("pr", 20)])

    def test_pr_not_failing_ignored(self):
        prs = [pr(10, rollup="SUCCESS"), pr(11, rollup="PENDING"), pr(12, rollup="")]
        sweep = build_sweep([], prs, repos=["alpha"], date=self.date)
        self.assertEqual(sweep.pr_targets, [])

    def test_error_rollup_counts_as_failing(self):
        sweep = build_sweep([], [pr(10, rollup="ERROR")], repos=["alpha"], date=self.date)
        self.assertEqual([t.number for t in sweep.pr_targets], [10])

    def test_dependabot_pr_included(self):
        sweep = build_sweep([], [pr(10, author="dependabot[bot]")], repos=["alpha"], date=self.date)
        self.assertEqual([t.number for t in sweep.pr_targets], [10])

    def test_a_failing_dependabot_pr_from_github_is_a_target(self):
        # GraphQL names the bot "dependabot", without the "[bot]" that gh and
        # the REST API show. Unchanged, it matched no allowed author, and a
        # failing Dependabot pull request was never looked at.
        node = repo_node(prs=[{**pr_node(10), "author": {"login": "dependabot", "__typename": "Bot"}}])
        issues, prs = parse_nodes([node], ["alpha"])
        self.assertEqual(prs[0].author, "dependabot[bot]")
        self.assertEqual([t.number for t in build_sweep(issues, prs, repos=["alpha"], date=self.date).pr_targets], [10])
        # every author is asked what it is
        self.assertEqual(QUERY.count("author { login __typename }"), 3)

    def test_other_names_are_left_alone(self):
        node = repo_node(
            issues=[(1, ())],
            prs=[{**pr_node(10), "author": {"login": "someone", "__typename": "User"}},
                 {**pr_node(11), "author": {"login": "renovate", "__typename": "Bot"}},
                 pr_node(12)],
        )
        issues, prs = parse_nodes([node], ["alpha"])
        self.assertEqual(issues[0].author, "y-maeda1116")
        self.assertEqual([p.author for p in prs], ["someone", "renovate[bot]", "y-maeda1116"])

    def test_draft_pr_excluded(self):
        sweep = build_sweep([], [pr(10, draft=True)], repos=["alpha"], date=self.date)
        self.assertEqual(sweep.pr_targets, [])
        self.assertEqual(sweep.excluded[0].reason, "draft")

    def test_fork_pull_request_is_not_a_fix_target(self):
        # Its head branch lives in another repository: the same name may be a
        # branch here (even the default one), and a push would land there.
        fork = replace(pr(9), cross_repository=True)
        sweep = build_sweep([], [fork], repos=["alpha"], date=self.date)
        self.assertEqual(sweep.pr_targets, [])
        self.assertEqual([(e.repo, e.number, e.reason) for e in sweep.excluded],
                         [("alpha", 9, "fork からの PR")])

    def test_pr_cap(self):
        prs = [pr(n) for n in (1, 2, 3, 4)]
        sweep = build_sweep([], prs, repos=["alpha"], date=self.date)
        self.assertEqual([t.number for t in sweep.pr_targets], [1, 2, 3])
        self.assertEqual(sweep.excluded[0].reason, "1 回の上限 (3 件) を超えたため翌日へ")


class TestParseNodes(unittest.TestCase):
    def test_counts_fix_commits_by_trailer(self):
        commits = [
            commit("1" * 40, "fix: a"),
            commit("2" * 40, "fix: b", "Hub-Sweep-Fix: Alpha#12\n"),
            commit("3" * 40, "fix: c", "Hub-Sweep-Fix: beta#12\n", "PENDING"),
        ]
        _, prs = parse_nodes([repo_node(prs=[pr_node(12, commits=commits)])], ["alpha"])
        self.assertEqual(len(prs), 1)
        self.assertEqual(prs[0].fix_commits, 1)
        self.assertEqual(prs[0].head_sha, "3" * 40)
        self.assertEqual(prs[0].rollup, "PENDING")

    def test_collects_closes_and_mentions(self):
        node = pr_node(12, body="Fixes #40 and mentions #41, see /issues/42", closes=(40,))
        _, prs = parse_nodes([repo_node(prs=[node])], ["alpha"])
        self.assertEqual(prs[0].closes, (40,))
        self.assertEqual(prs[0].mentions, (40, 41))

    def test_auto_rejected_pr_detected(self):
        # Only a closed, unmerged pull request from this repository, opened by
        # an allowed author on a sweep branch, counts as the maintainer's "no".
        node = repo_node(
            issues=[(40, ()), (41, ()), (42, ()), (43, ()), (44, ())],
            closed_prs=[
                closed_pr("auto/issue-40-fix"),
                closed_pr("auto/issue-41-x", author="stranger", cross_repo=True),
                closed_pr("auto/issue-42-x", author="stranger"),
                closed_pr("auto/issue-43-x", author="dependabot[bot]"),
                closed_pr("feat/manual"),
            ],
        )
        issues, _ = parse_nodes([node], ["alpha"])
        self.assertEqual([(i.number, i.auto_rejected) for i in issues],
                         [(40, True), (41, False), (42, False), (43, True), (44, False)])

    def test_auto_rejected_only_for_allowed_authors(self):
        node = repo_node(issues=[(40, ())], closed_prs=[closed_pr("auto/issue-40-x", author="dependabot[bot]")])
        issues, _ = parse_nodes([node], ["alpha"], allowed_authors=frozenset({"y-maeda1116"}))
        self.assertFalse(issues[0].auto_rejected)

    def test_reads_whether_a_pull_request_comes_from_a_fork(self):
        node = repo_node(prs=[{**pr_node(3), "isCrossRepository": True}, pr_node(4)])
        _, prs = parse_nodes([node], ["alpha"])
        self.assertEqual([p.cross_repository for p in prs], [True, False])

    def test_query_asks_whether_a_pull_request_comes_from_a_fork(self):
        self.assertIn("isCrossRepository", QUERY)

    def test_the_default_branch_of_a_repository_is_read(self):
        node = {**repo_node(prs=[pr_node(3)]), "defaultBranchRef": {"name": "trunk"}}
        _, prs = parse_nodes([node], ["alpha"])
        self.assertEqual(prs[0].default_branch, "trunk")
        self.assertIn("defaultBranchRef { name }", QUERY)

    def test_long_digit_run_does_not_crash(self):
        body = "see #" + "9" * 5000 + " and #40"
        _, prs = parse_nodes([repo_node(prs=[pr_node(12, body=body)])], ["alpha"])
        self.assertEqual(prs[0].mentions, (40,))

    def test_archived_and_unlisted_repos_ignored(self):
        nodes = [
            repo_node("alpha", issues=[(1, ("bug",))]),
            repo_node("beta", archived=True, issues=[(2, ())], prs=[pr_node(7)]),
            repo_node("gamma", issues=[(3, ())]),
        ]
        issues, prs = parse_nodes(nodes, ["alpha", "BETA"])
        self.assertEqual([(i.repo, i.number, i.labels) for i in issues], [("alpha", 1, ("bug",))])
        self.assertEqual(prs, [])

    def test_labels_are_sorted(self):
        issues, _ = parse_nodes([repo_node(issues=[(1, ("enhancement", "bug"))])], ["alpha"])
        self.assertEqual(issues[0].labels, ("bug", "enhancement"))


class TestFetchOwnerRepos(unittest.TestCase):
    @patch("hub_sweep.collect.graphql")
    def test_follows_pagination(self, gql):
        gql.side_effect = [
            page([repo_node("alpha")], has_next=True, cursor="CUR"),
            page([repo_node("beta")], has_next=False),
        ]
        nodes = fetch_owner_repos("y-maeda1116")
        self.assertEqual([n["name"] for n in nodes], ["alpha", "beta"])
        self.assertEqual(gql.call_count, 2)
        self.assertEqual(gql.call_args_list[0].args[1], {"owner": "y-maeda1116", "cursor": None})
        self.assertEqual(gql.call_args_list[1].args[1], {"owner": "y-maeda1116", "cursor": "CUR"})


class TestCollect(unittest.TestCase):
    README = (
        "<!-- REPO_STATUS_TABLE -->\n"
        "| Repository | Latest Release | Build Status | Open Issues | Open PRs |\n"
        "|---|---|---|---|---|\n"
        "| [alpha](https://github.com/y-maeda1116/alpha) | `N/A` | x | 1 | 1 |\n"
        "| [beta](https://github.com/y-maeda1116/beta) | `N/A` | x | 0 | 0 |\n"
        "<!-- /REPO_STATUS_TABLE -->\n"
    )

    @patch("hub_sweep.collect.fetch_owner_repos")
    def test_collect_keeps_listed_repos(self, fetch):
        fetch.return_value = [
            repo_node("alpha", issues=[(1, ())], prs=[pr_node(10)]),
            repo_node("zeta", issues=[(9, ())]),
        ]
        sweep = collect(self.README, date="2026-11-30")
        self.assertEqual(sweep.repos, ["alpha", "beta"])
        self.assertEqual(sweep.date, "2026-11-30")
        self.assertEqual([(t.kind, t.repo, t.number) for t in sweep.targets],
                         [("issue", "alpha", 1), ("pr", "alpha", 10)])

    @patch("hub_sweep.collect.fetch_owner_repos")
    def test_recorded_failures_decide_before_the_cap(self, fetch):
        fetch.return_value = [repo_node("alpha", issues=[(40, ()), (41, ())])]
        sweep = collect(self.README, date="2026-11-30", failures={("alpha", 40): 2})
        self.assertEqual([t.number for t in sweep.targets], [41])

    @patch("hub_sweep.collect.fetch_owner_repos")
    def test_broken_readme_raises_before_fetching(self, fetch):
        with self.assertRaises(ValueError):
            collect("# broken", date="2026-11-30")
        fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
