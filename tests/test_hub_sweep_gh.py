"""Tests for hub_sweep config and gh wrapper."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep.config import (
    FIX_ATTEMPT_LIMIT,
    ISSUE_CAP,
    PR_CAP,
    paths,
    state_root,
)
from hub_sweep.gh import GhError, gh, gh_json, graphql


class TestGh(unittest.TestCase):
    @patch("hub_sweep.gh.subprocess.run")
    def test_gh_json_parses_stdout(self, run):
        run.return_value = MagicMock(returncode=0, stdout='{"login": "octocat"}\n', stderr="")
        self.assertEqual(gh_json(["user"]), {"login": "octocat"})

    @patch("hub_sweep.gh.subprocess.run")
    def test_gh_json_raises_with_stderr_on_failure(self, run):
        run.return_value = MagicMock(returncode=1, stdout="", stderr="gh: HTTP 404")
        with self.assertRaisesRegex(GhError, "HTTP 404"):
            gh_json(["repos/x/y"])

    @patch("hub_sweep.gh.subprocess.run")
    def test_gh_returns_stripped_stdout(self, run):
        run.return_value = MagicMock(returncode=0, stdout="ok\n", stderr="")
        self.assertEqual(gh(["api", "user", "--jq", ".login"]), "ok")

    @patch("hub_sweep.gh.subprocess.run")
    def test_gh_runs_without_retries(self, run):
        run.return_value = MagicMock(returncode=1, stdout="", stderr="no checks reported")
        with self.assertRaises(GhError):
            gh(["pr", "checks", "12"])
        self.assertEqual(run.call_count, 1)

    @patch("hub_sweep.gh.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="gh", timeout=120))
    def test_a_call_that_hangs_is_a_gh_error(self, run):
        # Otherwise the sweep crashes before it can post the day's report.
        with self.assertRaisesRegex(GhError, "timed out"):
            gh(["api", "user"])

    @patch("hub_sweep.gh.subprocess.run", side_effect=OSError("No such file"))
    def test_a_call_that_cannot_start_is_a_gh_error(self, run):
        with self.assertRaisesRegex(GhError, "could not run"):
            gh(["api", "user"])

    @patch("hub_sweep.gh.subprocess.run")
    def test_graphql_raises_on_errors(self, run):
        run.return_value = MagicMock(returncode=0, stdout='{"errors": [{"message": "bad"}]}', stderr="")
        with self.assertRaisesRegex(GhError, "bad"):
            graphql("query { viewer { login } }", {})

    @patch("hub_sweep.gh.subprocess.run")
    def test_graphql_returns_data_and_passes_variables(self, run):
        run.return_value = MagicMock(
            returncode=0, stdout='{"data": {"user": {"name": "Octocat"}}}', stderr=""
        )
        query = "query($login: String!) { user(login: $login) { name } }"
        self.assertEqual(graphql(query, {"login": "octocat"}), {"user": {"name": "Octocat"}})
        run.assert_called_once_with(
            ["gh", "api", "graphql", "-f", f"query={query}", "-F", "login=octocat"],
            capture_output=True,
            text=True,
            timeout=120,
        )


class TestConfig(unittest.TestCase):
    def test_caps_match_design(self):
        self.assertEqual((ISSUE_CAP, PR_CAP, FIX_ATTEMPT_LIMIT), (3, 3, 2))

    def test_state_root_defaults_to_home(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HUB_SWEEP_HOME", None)
            self.assertEqual(state_root(), Path.home() / ".local" / "share" / "hub-sweep")

    def test_state_root_honors_env(self):
        with patch.dict(os.environ, {"HUB_SWEEP_HOME": "/tmp/x"}):
            self.assertEqual(state_root(), Path("/tmp/x"))

    def test_paths_are_under_state_root(self):
        with patch.dict(os.environ, {"HUB_SWEEP_HOME": "/tmp/x"}):
            got = paths()
        self.assertEqual(got.repo, Path("/tmp/x/repo"))
        self.assertEqual(got.repos, Path("/tmp/x/repos"))
        self.assertEqual(got.work, Path("/tmp/x/work"))
        self.assertEqual(got.runs, Path("/tmp/x/runs"))
        self.assertEqual(got.state, Path("/tmp/x/state"))
        self.assertEqual(got.logs, Path("/tmp/x/logs"))


if __name__ == "__main__":
    unittest.main()
