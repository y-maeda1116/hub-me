"""Tests for the hub-sweep PreToolUse guard, run as the hook would run it."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

GUARD = Path(__file__).resolve().parent.parent / "scripts" / "hub_sweep" / "guard.py"


def run_guard(command: str, tool: str = "Bash"):
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": command}}
    proc = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=30)
    return proc.returncode, proc.stderr


class TestGuardBlocks(unittest.TestCase):
    def assert_blocked(self, command):
        rc, err = run_guard(command)
        self.assertEqual(rc, 2, f"should block: {command}")
        self.assertIn("hub-sweep", err)

    def test_blocks_merge(self):
        self.assert_blocked("gh pr merge 12")

    def test_blocks_push_in_compound_command(self):
        self.assert_blocked("cd x && git push origin main")

    def test_blocks_push_after_pipe_or_semicolon(self):
        self.assert_blocked("npm test; git push -u origin feat/x")
        self.assert_blocked("echo ok | git push")

    def test_blocks_inline_shell_and_eval(self):
        self.assert_blocked('bash -c "git push"')
        self.assert_blocked("sh -c 'gh pr merge 12'")
        self.assert_blocked('eval "gh pr merge 12"')

    def test_blocks_push_with_env_prefix(self):
        self.assert_blocked("GH_TOKEN=x git push --force")

    def test_blocks_push_and_remote_behind_git_global_options(self):
        for command in (
            "git -C ../other push origin main", "git -c core.pager=cat push", "git --no-pager push",
            "git --git-dir=/tmp/x/.git push origin HEAD", "git -C . remote add up https://example.test",
            "git --work-tree=/tmp/x push", "git-push origin main",
        ):
            with self.subTest(command=command):
                self.assert_blocked(command)

    def test_blocks_git_config_and_inline_config(self):
        # An alias or a credential helper set here could hide a push behind a harmless name.
        for command in (
            "git config user.name x", "git config --add alias.p '!git push origin main'",
            "git -c alias.p='!git push origin main' p", "git -C . config credential.helper x",
            "git --config-env=core.sshCommand=VAR log",
        ):
            with self.subTest(command=command):
                self.assert_blocked(command)

    def test_blocks_remote_shells_and_copy_tools(self):
        for command in (
            "ssh git@github.com", "scp -r . user@example.test:/x", "sftp user@example.test",
            "nc example.test 443", "ncat example.test 443", "rsync -a ./ user@example.test:/srv/x",
        ):
            with self.subTest(command=command):
                self.assert_blocked(command)

    def test_blocks_write_commands(self):
        for command in (
            "gh pr create --title x", "gh pr close 3", "gh pr comment 3 --body x", "gh pr edit 3",
            "gh issue create --title x", "gh issue close 4", "gh issue comment 4 --body x",
            "gh api repos/x/y", "gh secret list", "gh auth token", "gh repo view x/y",
            "gh release create v1", "gh workflow run ci.yml", "gh run rerun 123 --failed",
            "gh run cancel 123", "gh label create manual", "npm publish", "docker push x/y:1",
            "git remote add up https://example.test",
            "gh config list", "gh issue reopen 4", "gh pr lock 3", "gh ssh-key list",
            "gh extension install x", "gh codespace list",
        ):
            with self.subTest(command=command):
                self.assert_blocked(command)


class TestGuardAllows(unittest.TestCase):
    def assert_allowed(self, command):
        rc, err = run_guard(command)
        self.assertEqual(rc, 0, f"should allow: {command} ({err})")

    def test_allows_read_commands(self):
        for command in (
            "gh pr view 12", "gh pr checks 12", "gh run view 123 --log-failed", "gh run list --limit 5",
            "gh issue view 40 --comments", "git status", "git commit -m 'fix: x'", "git log --oneline",
            "npm test", "npm install", "go test ./...", "uv run pytest", "gh label list",
            "grep -rn 'gh pr merge' docs", "echo 'do not git push here'",
            "git -C .. status", "git --no-pager log", "git -C /tmp/x log --oneline", "git var -l",
            "git commit -m 'fix: remote config'", "git checkout -b config", "curl -s localhost:3000/health",
        ):
            with self.subTest(command=command):
                self.assert_allowed(command)

    def test_ignores_non_bash_tools(self):
        rc, _ = run_guard("git push", tool="Read")
        self.assertEqual(rc, 0)

    def test_malformed_input_does_not_block(self):
        proc = subprocess.run([sys.executable, str(GUARD)], input="not json",
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
