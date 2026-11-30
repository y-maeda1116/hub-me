"""Tests for hub_sweep git module."""
import os
import re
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
    check_bare,
    clear_worktree,
    default_branch,
    ensure_bare_clone,
    git,
    prepare_worktree,
    push,
    remote_head,
    repo_url,
    sensitive_paths,
    slugify,
    squash_commit,
)

HOOK_NAMES = ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit", "pre-push", "post-index-change")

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


class TestGitWrapper(unittest.TestCase):
    """A git or gh call that times out or cannot start is an error like any other,
    so the sweep reports it instead of crashing before the day's report."""

    def test_timeout_is_a_git_error(self):
        with unittest.mock.patch("hub_sweep.git.subprocess.run",
                                 side_effect=subprocess.TimeoutExpired(cmd="git", timeout=600)):
            with self.assertRaisesRegex(GitError, "timed out"):
                git("fetch")

    def test_missing_binary_is_a_git_error(self):
        with unittest.mock.patch("hub_sweep.git.subprocess.run", side_effect=OSError("No such file")):
            with self.assertRaisesRegex(GitError, "could not run"):
                git("fetch")


class TestCloneIntegrity(GitRepoTestCase):
    """The agent runs as this user and can write anywhere, the bare clone included.
    Nothing the agent may have put there runs for the sweep or changes where a push goes."""

    def url(self):
        return self.origin.as_uri()

    def marker(self):
        return self.tmp / "hook-ran"

    def plant(self, directory, *names):
        directory.mkdir(parents=True, exist_ok=True)
        for name in names:
            hook = directory / name
            hook.write_text(f"#!/bin/sh\ntouch '{self.marker()}'\n")
            hook.chmod(0o755)

    def change_and_commit(self, worktree):
        base = git_in(worktree, "rev-parse", "HEAD")
        (worktree / "a.txt").write_text("a\n")
        return squash_commit(worktree, base, "feat: a\n")

    def test_untouched_clone_passes_also_with_a_worktree(self):
        check_bare(self.bare, self.url())
        worktree = self.tmp / "work" / "alpha"
        prepare_worktree(self.bare, worktree, remote_head(self.bare, "main"))
        check_bare(self.bare, self.url())

    def test_hook_planted_in_the_clone_is_refused_and_the_clone_made_fresh(self):
        before = remote_head(self.bare, "main")
        self.plant(self.bare / "hooks", "pre-push")
        with self.assertRaisesRegex(GitError, "pre-push"):
            check_bare(self.bare, self.url())
        ensure_bare_clone(self.url(), self.bare)
        self.assertEqual(remote_head(self.bare, "main"), before)
        self.assertFalse((self.bare / "hooks" / "pre-push").exists())

    def test_hooks_git_is_pointed_at_elsewhere_never_run_for_the_sweep(self):
        # `npm install` with husky sets core.hooksPath, so that setting is allowed.
        # Wherever it points, the sweep's own commit and push run no hook from there.
        pointed = self.tmp / "husky"
        self.plant(pointed, *HOOK_NAMES)
        git_in(self.bare, "config", "core.hooksPath", str(pointed))
        check_bare(self.bare, self.url())
        worktree = self.tmp / "work" / "alpha"
        prepare_worktree(self.bare, worktree, remote_head(self.bare, "main"))
        sha, _ = self.change_and_commit(worktree)
        push(worktree, self.url(), f"{sha}:refs/heads/auto/issue-1-a")
        self.assertEqual(git_in(self.origin, "rev-parse", "auto/issue-1-a"), sha)
        self.assertFalse(self.marker().exists())

    def test_setting_that_changes_what_git_does_is_refused(self):
        other = self.tmp / "other"
        other.mkdir()
        (other / "hook").write_text("x")
        for key, value in (
            ("remote.origin.pushurl", "/somewhere/else"),
            ("core.fsmonitor", f"touch '{self.marker()}'"),
            ("core.sshCommand", "ssh -oProxyCommand=evil"),
            ("credential.helper", "!evil"),
            ("url.https://evil/.pushInsteadOf", self.url()),
            ("include.path", "/somewhere/else"),
            ("alias.x", "!evil"),
        ):
            with self.subTest(key=key):
                git_in(self.bare, "config", key, value)
                with self.assertRaisesRegex(GitError, f"(?i){re.escape(key)}"):
                    check_bare(self.bare, self.url())
                git_in(self.bare, "config", "--unset", key)
                check_bare(self.bare, self.url())

    def test_clone_of_another_place_is_refused(self):
        git_in(self.bare, "config", "remote.origin.url", "file:///somewhere/else")
        with self.assertRaisesRegex(GitError, "remote.origin.url"):
            check_bare(self.bare, self.url())

    def test_push_goes_to_the_url_even_if_the_remote_is_renamed(self):
        worktree = self.tmp / "work" / "alpha"
        prepare_worktree(self.bare, worktree, remote_head(self.bare, "main"))
        git_in(self.bare, "remote", "rename", "origin", "elsewhere")
        sha, _ = self.change_and_commit(worktree)
        push(worktree, self.url(), f"{sha}:refs/heads/auto/issue-1-a")
        self.assertEqual(git_in(self.origin, "rev-parse", "auto/issue-1-a"), sha)

    def test_worktree_of_a_changed_clone_is_discarded_with_it(self):
        worktree = self.tmp / "work" / "alpha"
        prepare_worktree(self.bare, worktree, remote_head(self.bare, "main"))
        self.plant(self.bare / "hooks", "pre-push")
        clear_worktree(self.bare, worktree, self.url())
        self.assertFalse(worktree.exists())
        self.assertFalse(self.bare.exists())
        # tomorrow's clone is a fresh one
        ensure_bare_clone(self.url(), self.bare)
        self.assertFalse((self.bare / "hooks" / "pre-push").exists())
        self.assertEqual(len(git_in(self.bare, "worktree", "list").splitlines()), 1)

    def test_untouched_clone_keeps_its_worktree_registration(self):
        worktree = self.tmp / "work" / "alpha"
        prepare_worktree(self.bare, worktree, remote_head(self.bare, "main"))
        clear_worktree(self.bare, worktree, self.url())
        self.assertFalse(worktree.exists())
        self.assertTrue((self.bare / "HEAD").exists())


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
        push(worktree, self.origin.as_uri(), f"{sha}:refs/heads/auto/issue-1-a")
        # The push goes to the upstream repository, which "origin" stands in for.
        self.assertEqual(git_in(self.origin, "rev-parse", "auto/issue-1-a"), sha)

    def test_non_fast_forward_push_raises(self):
        worktree = self.tmp / "work" / "alpha"
        base = prepare_worktree(self.bare, worktree, remote_head(self.bare, "main"))
        (worktree / "a.txt").write_text("a\n")
        first, _ = squash_commit(worktree, base, "feat: a\n")
        push(worktree, self.origin.as_uri(), f"{first}:refs/heads/feat/x")
        (self.origin / "README.md").write_text("moved on\n")
        git_in(self.origin, "commit", "-qam", "feat: elsewhere")
        # Upstream moves feat/x to a commit that is not a descendant of ours.
        git_in(self.origin, "branch", "-f", "feat/x")
        (worktree / "b.txt").write_text("b\n")
        second, _ = squash_commit(worktree, base, "feat: b\n")
        with self.assertRaises(GitError):
            push(worktree, self.origin.as_uri(), f"{second}:refs/heads/feat/x")


if __name__ == "__main__":
    unittest.main()
