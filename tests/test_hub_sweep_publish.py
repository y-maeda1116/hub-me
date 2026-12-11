"""Tests for hub_sweep publish module."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep.agent import AgentResult
from hub_sweep.gh import GhError
from hub_sweep.git import LOCATION_VARS, GitError, ensure_bare_clone, prepare_worktree, remote_head
from hub_sweep.publish import (
    PublishResult,
    build_pr_body,
    build_pr_title,
    commit_message,
    create_pr,
    publish_fix,
    publish_issue,
    wait_ci,
)

IDENTITY = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}
PR_URL = "https://github.com/y-maeda1116/alpha/pull/7"


def git_in(cwd, *args):
    # No GIT_DIR and the like from the caller's environment: test discovery
    # started from a git hook would make the fixture act on that repository.
    env = {**{key: value for key, value in os.environ.items() if key not in LOCATION_VARS}, **IDENTITY}
    return subprocess.run(
        ["git", "-c", "init.defaultBranch=main", *args],
        cwd=cwd, check=True, capture_output=True, text=True, env=env,
    ).stdout.strip()


def done_result(**overrides) -> AgentResult:
    values = dict(
        status="done", summary="要約", tests=("npm test",),
        commit_subject="fix: guard require", commit_body="変更の説明",
        pr_title="kanji-puzzle.js を直す", pr_body="変更内容。",
    )
    return AgentResult(**{**values, **overrides})


class TestPrText(unittest.TestCase):
    def test_title_prefix_added_once(self):
        self.assertEqual(build_pr_title("題名"), "[auto] 題名")
        self.assertEqual(build_pr_title("[auto] 題名"), "[auto] 題名")

    def test_title_is_posted_as_public_text(self):
        # It goes out under the owner's name: no mention to notify, no token.
        self.assertEqual(build_pr_title("cc @someone"), "[auto] cc `@someone`")
        self.assertEqual(build_pr_title("key ghp_" + "a" * 30), "[auto] key ***")

    def test_body_gets_closes_when_missing(self):
        body = build_pr_body("変更内容。", 40, "Hub-Sweep-Issue: alpha#40")
        self.assertTrue(body.startswith("Closes #40\n\n変更内容。"))
        self.assertTrue(body.rstrip().endswith("Hub-Sweep-Issue: alpha#40"))
        self.assertIn("自動巡回", body)

    def test_body_mentions_are_neutralized(self):
        body = build_pr_body("cc @someone です。", 40, "Hub-Sweep-Issue: alpha#40")
        self.assertIn("`@someone`", body)
        self.assertNotIn(" @someone", body)

    def test_body_keeps_existing_closes(self):
        body = build_pr_body("Closes #40\n\n変更内容。", 40, "Hub-Sweep-Issue: alpha#40")
        self.assertEqual(body.count("Closes #40"), 1)

    def test_body_cannot_close_another_issue(self):
        # "Closes #5" would close issue 5 when the owner merges this pull request.
        body = build_pr_body("Closes #5\n\n変更内容。\nfixes #6", 40, "Hub-Sweep-Issue: alpha#40")
        self.assertTrue(body.startswith("Closes #40\n\n変更内容。"))
        self.assertNotIn("#5", body)
        self.assertNotIn("#6", body)

    def test_body_cannot_close_another_issue_in_any_form(self):
        # Each of these was left in by the old rule, which looked only at a
        # keyword at the start of the line and at the first "#" after it.
        # Checked in Lean: y-maeda1116/lean-proofs, HubMe/ClosingRefs.lean.
        for line in (
            "Fixes #40, fixes #6",                       # a second keyword on the line
            "This also fixes #6",                        # a keyword in the middle
            "- resolves: #6",                            # a list item, with a colon
            "Fixes y-maeda1116/other#40",                # another repository, same number
            "Fixes https://github.com/y-maeda1116/other/issues/6",  # a URL
            "Closes GH-6",
            "Fixes #401",                                # a longer number
            "修正しましたfixes #6",                       # Japanese right before the keyword
            "fixes\u2028#6",                              # a Unicode line separator
        ):
            with self.subTest(line=line):
                body = build_pr_body(f"変更内容。\n{line}\n", 40, "Hub-Sweep-Issue: alpha#40")
                self.assertNotIn(line, body)
                self.assertTrue(body.startswith("Closes #40\n\n変更内容。"))

    def test_body_keeps_lines_that_close_nothing_else(self):
        text = "Fixes #40\n\nclose the menu on blur\nthe width of #5 is fixed\nprefixes #6\n"
        body = build_pr_body(text, 40, "Hub-Sweep-Issue: alpha#40")
        self.assertTrue(body.startswith(text.rstrip("\n")))
        self.assertEqual(body.count("#40"), 2)  # the closing line and the trailer


class TestCommitText(unittest.TestCase):
    def test_trailers_and_closing_lines_do_not_reach_the_commit(self):
        # A Co-authored-by trailer is shown as a co-author and notifies; a
        # closing line acts on another issue when the change is merged.
        result = done_result(commit_body=(
            "変更の説明\n\nCo-authored-by: Victim <1234+victim@users.noreply.github.com>\n"
            "Closes #5\nThis also fixes owner/other#6\n\nほかの説明\n\nSigned-off-by: Someone <s@example.com>"
        ))
        self.assertEqual(commit_message(result), "fix: guard require\n\n変更の説明\n\nほかの説明")

    def test_ordinary_lines_stay(self):
        # A line that starts with a closing keyword and holds "#5" is dropped on
        # purpose: GitHub may read it as closing issue 5.
        result = done_result(commit_body="close the menu on blur\nthe width of #5 is fixed\nrefix of x")
        self.assertEqual(
            commit_message(result), "fix: guard require\n\nclose the menu on blur\nthe width of #5 is fixed\nrefix of x"
        )


class TestCreatePr(unittest.TestCase):
    @patch("hub_sweep.publish.gh", return_value=f"{PR_URL}\n")
    def test_create_pr_returns_url_and_number(self, gh_mock):
        url, number = create_pr(repo="alpha", head="auto/issue-40-x", base="main",
                                title="[auto] 題名", body="本文")
        self.assertEqual((url, number), (PR_URL, 7))
        gh_mock.assert_called_once_with([
            "pr", "create", "-R", "y-maeda1116/alpha", "--base", "main",
            "--head", "auto/issue-40-x", "--title", "[auto] 題名", "--body", "本文",
        ])

    @patch("hub_sweep.publish.gh", return_value="something unexpected")
    def test_unexpected_output_raises(self, _gh_mock):
        with self.assertRaises(GhError):
            create_pr(repo="alpha", head="b", base="main", title="t", body="b")


class RepoCase(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, IDENTITY)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.origin = self.tmp / "origin"
        self.origin.mkdir()
        git_in(self.origin, "init", "-q")
        (self.origin / "README.md").write_text("hello\n")
        git_in(self.origin, "add", "-A")
        git_in(self.origin, "commit", "-q", "-m", "chore: init")
        self.bare = self.tmp / "alpha.git"
        ensure_bare_clone(self.origin.as_uri(), self.bare)
        self.worktree = self.tmp / "work" / "alpha"
        # the clones are of a local "origin", which stands in for GitHub
        url = patch("hub_sweep.publish.repo_url", return_value=self.origin.as_uri())
        url.start()
        self.addCleanup(url.stop)

    def change(self, name="a.txt", text="a\n"):
        (self.worktree / name).write_text(text)


@patch("hub_sweep.publish.create_pr", return_value=(PR_URL, 7))
class TestPublishIssue(RepoCase):
    def publish(self, result, **kwargs):
        values = dict(worktree=self.worktree, bare=self.bare, repo="alpha", issue_number=40,
                      branch="auto/issue-40-x", base_ref="main", base_sha=self.base, result=result)
        return publish_issue(**{**values, **kwargs})

    def setUp(self):
        super().setUp()
        self.base = prepare_worktree(self.bare, self.worktree, remote_head(self.bare, "main"))

    def test_push_destination_changed_in_the_clone_is_not_published(self, create_pr_mock):
        # The agent works as this user and can write into the bare clone.
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        git_in(elsewhere, "init", "-q", "--bare")
        git_in(self.bare, "config", "remote.origin.pushurl", elsewhere.as_uri())
        self.change()
        result = self.publish(done_result())
        self.assertEqual(result.status, "failed")
        self.assertIn("remote.origin.pushurl", result.detail)
        create_pr_mock.assert_not_called()
        self.assertEqual(git_in(elsewhere, "branch", "--list", "auto/issue-40-x"), "")
        self.assertEqual(git_in(self.origin, "branch", "--list", "auto/issue-40-x"), "")

    def test_issue_publishes_branch_and_pr(self, create_pr_mock):
        self.change()
        result = self.publish(done_result())
        self.assertEqual(result.status, "published")
        self.assertEqual((result.pr_url, result.pr_number), (PR_URL, 7))
        # Pushes reach the upstream, which "origin" stands in for.
        self.assertEqual(git_in(self.origin, "rev-parse", "auto/issue-40-x"), result.commit_sha)
        message = git_in(self.origin, "log", "-1", "--format=%B", result.commit_sha)
        self.assertIn("fix: guard require", message)
        self.assertIn("Hub-Sweep-Issue: alpha#40", message)
        args = create_pr_mock.call_args.kwargs
        self.assertEqual(args["title"], "[auto] kanji-puzzle.js を直す")
        self.assertTrue(args["body"].startswith("Closes #40\n\n"))
        self.assertEqual((args["base"], args["head"]), ("main", "auto/issue-40-x"))

    def test_done_without_tests_is_failed(self, create_pr_mock):
        self.change()
        result = self.publish(done_result(tests=()))
        self.assertEqual(result.status, "failed")
        create_pr_mock.assert_not_called()
        self.assertEqual(git_in(self.origin, "branch", "--list", "auto/issue-40-x"), "")

    def test_done_with_bad_subject_is_failed(self, create_pr_mock):
        self.change()
        result = self.publish(done_result(commit_subject="修正"))
        self.assertEqual(result.status, "failed")
        create_pr_mock.assert_not_called()

    def test_skipped_never_publishes(self, create_pr_mock):
        self.change()
        result = self.publish(AgentResult(status="skipped", reason="方針が未決"))
        self.assertEqual(result.status, "failed")
        self.assertIn("方針が未決", result.detail)
        create_pr_mock.assert_not_called()

    def test_nothing_changed_is_failed(self, create_pr_mock):
        result = self.publish(done_result())
        self.assertEqual(result.status, "failed")
        create_pr_mock.assert_not_called()

    def test_token_in_commit_text_or_title_is_never_published(self, create_pr_mock):
        token = "ghp_" + "a" * 30
        for field, value in (
            ("commit_subject", f"fix: use {token}"),
            ("commit_body", f"token: {token}"),
            ("pr_title", f"see {token}"),
        ):
            with self.subTest(field=field):
                self.change(f"{field}.txt")
                result = self.publish(done_result(**{field: value}))
                self.assertEqual(result.status, "failed")
                self.assertIn("トークン", result.detail)
                create_pr_mock.assert_not_called()
                self.assertEqual(git_in(self.origin, "branch", "--list", "auto/issue-40-x"), "")

    @patch("hub_sweep.publish.push", side_effect=GitError("rejected"))
    def test_rejected_push_is_reported_as_failed(self, _push_mock, create_pr_mock):
        self.change()
        result = self.publish(done_result())
        self.assertEqual(result.status, "failed")
        self.assertIn("rejected", result.detail)
        create_pr_mock.assert_not_called()



class TestPublishFix(RepoCase):
    def setUp(self):
        super().setUp()
        git_in(self.origin, "branch", "pr-12")
        ensure_bare_clone(self.origin.as_uri(), self.bare)
        self.base = prepare_worktree(self.bare, self.worktree, remote_head(self.bare, "pr-12"))

    def publish(self, result):
        return publish_fix(worktree=self.worktree, bare=self.bare, repo="alpha", pr_number=12,
                           branch="pr-12", base_sha=self.base, result=result)

    def test_fix_publishes_commit_to_pr_branch(self):
        self.change()
        result = self.publish(done_result(commit_subject="fix: ci", pr_title="", pr_body=""))
        self.assertEqual(result.status, "published")
        self.assertEqual(result.pr_number, 12)
        self.assertEqual(git_in(self.origin, "rev-parse", "pr-12"), result.commit_sha)
        message = git_in(self.origin, "log", "-1", "--format=%B", result.commit_sha)
        self.assertIn("fix: ci", message)
        self.assertIn("Hub-Sweep-Fix: alpha#12", message)

    def test_fix_is_never_pushed_to_a_protected_branch(self):
        # The pull request's base or the repository's default branch: a push
        # there would change main without a review.
        main = git_in(self.origin, "rev-parse", "main")
        self.change()
        result = publish_fix(worktree=self.worktree, bare=self.bare, repo="alpha", pr_number=12, branch="main",
                             base_sha=self.base, result=done_result(commit_subject="fix: ci"),
                             protected=("main",))
        self.assertEqual(result.status, "failed")
        self.assertIn("push しません", result.detail)
        self.assertEqual(git_in(self.origin, "rev-parse", "main"), main)
        self.assertEqual(git_in(self.worktree, "status", "--porcelain").strip(), "?? a.txt")

    def test_skipped_fix_is_not_pushed(self):
        self.change()
        result = self.publish(AgentResult(status="skipped", reason="外部サービスの障害"))
        self.assertEqual(result.status, "failed")
        self.assertEqual(git_in(self.origin, "rev-parse", "pr-12"), self.base)


class TestWaitCi(unittest.TestCase):
    @patch("hub_sweep.publish.wait_for_checks", return_value="SUCCESS")
    def test_delegates_to_wait_for_checks(self, wait_mock):
        self.assertEqual(wait_ci("alpha", 12, timeout=60), "SUCCESS")
        wait_mock.assert_called_once_with("alpha", 12, timeout=60)


if __name__ == "__main__":
    unittest.main()
