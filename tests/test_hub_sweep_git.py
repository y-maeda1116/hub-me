"""Tests for hub_sweep git module."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep.git import (
    GitError,
    default_branch,
    ensure_bare_clone,
    prepare_worktree,
    push,
    remote_head,
    repo_url,
    sensitive_paths,
    slugify,
    squash_commit,
)

# GIT_CONFIG_GLOBAL=/dev/null keeps the user's global git config out of the test.
IDENTITY = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def git_in(cwd, *args):
    env = {**os.environ, **IDENTITY}
    return subprocess.run(
        ["git", "-c", "init.defaultBranch=main", *args],
        cwd=cwd, check=True, capture_output=True, text=True, env=env,
    ).stdout.strip()


class TestSensitivePaths(unittest.TestCase):
    def test_env_and_keys_flagged(self):
        flagged = [
            ".env", "config/.env.production", ".env.local",
            "certs/server.pem", "id_ed25519", "id_rsa", ".npmrc", ".netrc",
            "auth/service-account.key", "cert.p12", "secret.pfx",
            "settings/credentials.json", "gcp/secrets.yaml",
            ".aws/credentials", ".config/gh/hosts.yml",
        ]
        self.assertEqual(sensitive_paths(flagged), flagged)

    def test_normal_files_pass(self):
        normal = [
            "src/app.ts", "docs/ENVIRONMENT.md", ".github/workflows/ci.yml",
            "src/env.ts", "src/credentials.ts", ".env.example", ".env.sample",
            "keys/README.md", "package-lock.json",
        ]
        self.assertEqual(sensitive_paths(normal), [])


class TestSlugify(unittest.TestCase):
    def test_keeps_ascii_words(self):
        self.assertEqual(slugify("Fix: Bad__URL handling!!"), "fix-bad-url-handling")

    def test_japanese_only_title_falls_back(self):
        self.assertEqual(slugify("子供の日々の成長を抽出する"), "issue")

    def test_mixed_title_keeps_ascii_part(self):
        self.assertEqual(slugify("kanji-puzzle.js がブラウザで即死する（未ガuard require）"), "kanji-puzzle.js-uard-require")

    def test_truncates(self):
        self.assertEqual(len(slugify("a" * 60)), 40)


class GitRepoTestCase(unittest.TestCase):
    """A local "origin" with one commit on main, cloned as a bare repository."""

    def setUp(self):
        self.env = {**os.environ, **IDENTITY}
        self._env_patch = unittest.mock.patch.dict(os.environ, self.env)
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)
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


class TestBareClone(GitRepoTestCase):
    def test_repo_url(self):
        self.assertEqual(repo_url("alpha"), "https://github.com/y-maeda1116/alpha.git")

    def test_default_branch(self):
        self.assertEqual(default_branch(self.bare), "main")

    def test_ensure_bare_clone_fetches_new_commits(self):
        before = remote_head(self.bare, "main")
        (self.origin / "README.md").write_text("changed\n")
        git_in(self.origin, "commit", "-qam", "feat: change")
        ensure_bare_clone(self.origin.as_uri(), self.bare)
        self.assertNotEqual(remote_head(self.bare, "main"), before)

    def test_remote_head_missing_ref_raises(self):
        with self.assertRaises(GitError):
            remote_head(self.bare, "nope")

    def test_clone_twice_reuses_existing(self):
        ensure_bare_clone(self.origin.as_uri(), self.bare)
        self.assertEqual(len(list(self.tmp.glob("alpha*"))), 1)


class TestWorktree(GitRepoTestCase):
    def test_checks_out_start_commit(self):
        worktree = self.tmp / "work" / "alpha"
        head = prepare_worktree(self.bare, worktree, remote_head(self.bare, "main"))
        self.assertEqual(head, remote_head(self.bare, "main"))
        self.assertEqual((worktree / "README.md").read_text(), "hello\n")

    def test_recreates_a_dirty_worktree(self):
        worktree = self.tmp / "work" / "alpha"
        base = remote_head(self.bare, "main")
        prepare_worktree(self.bare, worktree, base)
        (worktree / "README.md").write_text("dirty\n")
        (worktree / "scratch.txt").write_text("scratch\n")
        prepare_worktree(self.bare, worktree, base)
        self.assertEqual((worktree / "README.md").read_text(), "hello\n")
        self.assertFalse((worktree / "scratch.txt").exists())

    def test_refuses_to_remove_directory_that_is_not_ours(self):
        stranger = self.tmp / "stranger"
        stranger.mkdir()
        (stranger / "keep.txt").write_text("keep\n")
        with self.assertRaises(GitError):
            prepare_worktree(self.bare, stranger, remote_head(self.bare, "main"))
        self.assertTrue((stranger / "keep.txt").exists())


class TestSquashCommit(GitRepoTestCase):
    def setUp(self):
        super().setUp()
        self.worktree = self.tmp / "work" / "alpha"
        self.base = prepare_worktree(self.bare, self.worktree, remote_head(self.bare, "main"))

    def test_creates_one_commit(self):
        (self.worktree / "a.txt").write_text("a\n")
        (self.worktree / "b.txt").write_text("b\n")
        sha, files = squash_commit(self.worktree, self.base, "feat: add files\n\nbody\n",
                                   trailer="Hub-Sweep-Issue: alpha#1")
        message = git_in(self.worktree, "log", "-1", "--format=%B").rstrip()
        self.assertEqual(message, "feat: add files\n\nbody\n\nHub-Sweep-Issue: alpha#1")
        self.assertEqual(files, 2)
        self.assertEqual(git_in(self.worktree, "rev-parse", "HEAD"), sha)
        self.assertEqual(git_in(self.worktree, "log", "--format=%s", f"{self.base}..HEAD"), "feat: add files")
        self.assertEqual(git_in(self.worktree, "status", "--porcelain"), "")

    def test_squashes_agent_commits_into_one(self):
        (self.worktree / "a.txt").write_text("a\n")
        git_in(self.worktree, "add", "-A")
        git_in(self.worktree, "commit", "-qm", "test: add a")
        (self.worktree / "b.txt").write_text("b\n")
        git_in(self.worktree, "add", "-A")
        git_in(self.worktree, "commit", "-qm", "feat: add b")
        _, files = squash_commit(self.worktree, self.base, "feat: add a and b\n\nbody\n")
        self.assertEqual(files, 2)
        self.assertEqual(git_in(self.worktree, "rev-list", "--count", f"{self.base}..HEAD"), "1")

    def test_agent_body_is_kept_literally(self):
        # '#' lines and the scissors line of the agent's body must not be cut by git.
        (self.worktree / "a.txt").write_text("a\n")
        body = "fix: a\n\n# not a comment\n# ------------------------ >8 ------------------------\nkept"
        squash_commit(self.worktree, self.base, body, trailer="Hub-Sweep-Fix: alpha#12")
        message = git_in(self.worktree, "log", "-1", "--format=%B").rstrip()
        self.assertEqual(message, body + "\n\nHub-Sweep-Fix: alpha#12")

    def test_sensitive_path_blocks_commit(self):
        (self.worktree / "src.txt").write_text("ok\n")
        (self.worktree / ".env").write_text("TOKEN=x\n")
        with self.assertRaisesRegex(GitError, r"\.env"):
            squash_commit(self.worktree, self.base, "feat: leak\n")
        self.assertEqual(git_in(self.worktree, "rev-parse", "HEAD"), self.base)

    def test_no_change_raises(self):
        with self.assertRaises(GitError):
            squash_commit(self.worktree, self.base, "feat: nothing\n")


class TestPush(GitRepoTestCase):
    def test_push_new_branch(self):
        worktree = self.tmp / "work" / "alpha"
        base = prepare_worktree(self.bare, worktree, remote_head(self.bare, "main"))
        (worktree / "a.txt").write_text("a\n")
        sha, _ = squash_commit(worktree, base, "feat: a\n")
        push(worktree, "HEAD:refs/heads/auto/issue-1-a")
        # The push goes to the upstream repository, which "origin" stands in for.
        self.assertEqual(git_in(self.origin, "rev-parse", "auto/issue-1-a"), sha)

    def test_non_fast_forward_push_raises(self):
        worktree = self.tmp / "work" / "alpha"
        base = prepare_worktree(self.bare, worktree, remote_head(self.bare, "main"))
        (worktree / "a.txt").write_text("a\n")
        squash_commit(worktree, base, "feat: a\n")
        push(worktree, "HEAD:refs/heads/feat/x")
        (self.origin / "README.md").write_text("moved on\n")
        git_in(self.origin, "commit", "-qam", "feat: elsewhere")
        # Upstream moves feat/x to a commit that is not a descendant of ours.
        git_in(self.origin, "branch", "-f", "feat/x")
        (worktree / "b.txt").write_text("b\n")
        squash_commit(worktree, base, "feat: b\n")
        with self.assertRaises(GitError):
            push(worktree, "HEAD:refs/heads/feat/x")


if __name__ == "__main__":
    unittest.main()
