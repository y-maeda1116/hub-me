"""Tests for hub_sweep rerun module."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep.gh import GhError
from hub_sweep.rerun import (
    Check,
    failed_run_ids,
    fetch_checks,
    rerun_checks,
    rerun_failed,
    rollup_state,
    summarize_rollup,
    wait_for_checks,
)

RUN_LINK = "https://github.com/y-maeda1116/alpha/actions/runs/111/job/222"
CHECK_RUN_LINK = "https://github.com/y-maeda1116/alpha/runs/333"
OTHER_REPO_LINK = "https://github.com/y-maeda1116/other/actions/runs/444/job/1"


def check(bucket, link=RUN_LINK, name="build"):
    return Check(name=name, bucket=bucket, link=link, workflow="CI")


def check_run(conclusion, status="COMPLETED"):
    return {"__typename": "CheckRun", "conclusion": conclusion, "status": status}


def rollup_check(name, job, conclusion, *, status="COMPLETED", workflow="CI"):
    """A check as `statusCheckRollup` lists it. `job` is the job id in its link."""
    return check_run(conclusion, status) | {
        "name": name,
        "workflowName": workflow,
        "detailsUrl": f"https://github.com/y-maeda1116/alpha/actions/runs/111/job/{job}",
    }


class TestFetchChecks(unittest.TestCase):
    @patch("hub_sweep.rerun.gh_json")
    def test_returns_checks(self, gj):
        gj.return_value = [{"name": "build", "bucket": "fail", "link": RUN_LINK, "workflow": "CI"}]
        self.assertEqual(fetch_checks("alpha", 12), [check("fail")])
        gj.assert_called_once_with(
            ["pr", "checks", "12", "-R", "y-maeda1116/alpha", "--json", "name,bucket,link,workflow"]
        )

    @patch("hub_sweep.rerun.gh_json")
    def test_missing_checks_return_empty(self, gj):
        gj.side_effect = GhError("no checks reported")
        self.assertEqual(fetch_checks("alpha", 12), [])


class TestFailedRunIds(unittest.TestCase):
    def test_only_failed_workflow_runs_of_the_repo(self):
        checks = [
            check("fail"),
            check("pass"),
            check("fail", link=CHECK_RUN_LINK),
            check("fail", link=OTHER_REPO_LINK),
            check("fail", link="https://aws.amazon.com/q/developer/"),
        ]
        self.assertEqual(failed_run_ids("alpha", checks), ["111"])

    def test_cancelled_runs_are_rerun_before_failed_ones(self):
        # nihon-no-shiro#45: the macOS job of CI got no runner and was
        # cancelled, so the auto-merge check failed. Both runs must be re-run,
        # CI first, or auto-merge fails again on the same cancelled job.
        automerge = "https://github.com/y-maeda1116/alpha/actions/runs/555/job/1"
        ci_macos = "https://github.com/y-maeda1116/alpha/actions/runs/111/job/2"
        checks = [
            check("fail", link=automerge, name="automerge"),
            check("pass", link="https://github.com/y-maeda1116/alpha/actions/runs/111/job/3"),
            check("cancel", link=ci_macos, name="build (macos-latest)"),
        ]
        self.assertEqual(failed_run_ids("alpha", checks), ["111", "555"])

    def test_skipped_and_pending_runs_are_not_rerun(self):
        self.assertEqual(failed_run_ids("alpha", [check("skipping"), check("pending")]), [])

    def test_deduplicates_run_ids(self):
        other_job = "https://github.com/y-maeda1116/alpha/actions/runs/111/job/999"
        self.assertEqual(failed_run_ids("alpha", [check("fail"), check("fail", link=other_job)]), ["111"])


class TestRerunFailed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)

    @patch("hub_sweep.rerun.fetch_checks", return_value=[check("fail")])
    @patch("hub_sweep.rerun.gh")
    def test_reruns_once_per_head_sha(self, gh_mock, _fetch):
        self.assertEqual(rerun_failed("alpha", 12, "abc", state_dir=self.state), ["111"])
        self.assertEqual(rerun_failed("alpha", 12, "abc", state_dir=self.state), [])
        gh_mock.assert_called_once_with(["run", "rerun", "111", "--failed", "-R", "y-maeda1116/alpha"])

    @patch("hub_sweep.rerun.fetch_checks", return_value=[check("fail")])
    @patch("hub_sweep.rerun.gh")
    def test_new_head_sha_is_rerun_again(self, gh_mock, _fetch):
        rerun_failed("alpha", 12, "abc", state_dir=self.state)
        self.assertEqual(rerun_failed("alpha", 12, "def", state_dir=self.state), ["111"])
        self.assertEqual(gh_mock.call_count, 2)

    @patch("hub_sweep.rerun.fetch_checks", return_value=[check("fail", link=CHECK_RUN_LINK)])
    @patch("hub_sweep.rerun.gh")
    def test_nothing_to_rerun_leaves_no_marker(self, gh_mock, _fetch):
        self.assertEqual(rerun_failed("alpha", 12, "abc", state_dir=self.state), [])
        gh_mock.assert_not_called()
        self.assertFalse((self.state / "rerun").exists())

    @patch("hub_sweep.rerun.fetch_checks", return_value=[check("fail")])
    @patch("hub_sweep.rerun.gh", side_effect=GhError("cannot be rerun"))
    def test_rerun_error_is_reported_as_nothing_rerun(self, _gh_mock, _fetch):
        self.assertEqual(rerun_failed("alpha", 12, "abc", state_dir=self.state), [])
        self.assertFalse((self.state / "rerun").exists())


class TestRerunChecks(unittest.TestCase):
    def test_failed_and_cancelled_checks_of_the_rerun_runs(self):
        other_run = RUN_LINK.replace("111", "555")
        failed, cancelled = check("fail"), check("cancel", name="mac")
        checks = [failed, cancelled, check("pass"), check("fail", link=other_run), check("fail", link=CHECK_RUN_LINK)]
        self.assertEqual(rerun_checks("alpha", checks, ["111"]), [failed, cancelled])


class TestSummarizeRollup(unittest.TestCase):
    def test_pending_wins_over_failure(self):
        checks = [check_run("FAILURE"), check_run("", status="IN_PROGRESS")]
        self.assertEqual(summarize_rollup(checks), "PENDING")

    def test_all_success_or_skipped(self):
        self.assertEqual(summarize_rollup([check_run("SUCCESS"), check_run("SKIPPED")]), "SUCCESS")

    def test_failure_and_timeout(self):
        self.assertEqual(summarize_rollup([check_run("TIMED_OUT")]), "FAILURE")
        self.assertEqual(summarize_rollup([check_run("SUCCESS"), check_run("FAILURE")]), "FAILURE")

    def test_status_context_uses_state(self):
        status = {"__typename": "StatusContext", "conclusion": None, "status": None, "state": "PENDING"}
        self.assertEqual(summarize_rollup([check_run("SUCCESS"), status]), "PENDING")

    def test_no_checks(self):
        self.assertEqual(summarize_rollup([]), "")

    @patch("hub_sweep.rerun.gh_json")
    def test_rollup_state_reads_pr(self, gj):
        gj.return_value = {"statusCheckRollup": [check_run("SUCCESS")]}
        self.assertEqual(rollup_state("alpha", 12), "SUCCESS")
        gj.assert_called_once_with(
            ["pr", "view", "12", "-R", "y-maeda1116/alpha", "--json", "statusCheckRollup"]
        )


class TestWaitForChecks(unittest.TestCase):
    def test_returns_when_not_pending(self):
        sleeps = []
        with (
            patch("hub_sweep.rerun.rollup_state", side_effect=["PENDING", "FAILURE"]) as state,
            patch("hub_sweep.rerun.time.sleep", side_effect=sleeps.append) as sleep_mock,
        ):
            self.assertEqual(wait_for_checks("alpha", 12, timeout=600, interval=60), "FAILURE")
        self.assertEqual(state.call_count, 2)
        sleep_mock.assert_called_once_with(60)

    def test_timeout_returns_last_state(self):
        with (
            patch("hub_sweep.rerun.rollup_state", return_value="PENDING") as state,
            patch("hub_sweep.rerun.time.sleep") as sleep_mock,
            patch("hub_sweep.rerun.time.monotonic", side_effect=[0, 0, 700]),
        ):
            self.assertEqual(wait_for_checks("alpha", 12, timeout=600, interval=60), "PENDING")
        self.assertEqual(state.call_count, 2)
        self.assertEqual(sleep_mock.call_count, 1)

    def wait_through(self, *rollups, replaced, clock=None):
        """Feed one rollup per poll and return the state that ends the wait."""
        with (
            patch("hub_sweep.rerun.gh_json", side_effect=[{"statusCheckRollup": r} for r in rollups]) as gj,
            patch("hub_sweep.rerun.time.sleep"),
            patch("hub_sweep.rerun.time.monotonic", side_effect=clock or range(len(rollups) + 1)),
        ):
            state = wait_for_checks("alpha", 12, timeout=600, interval=60, replaced=replaced)
        self.assertEqual(gj.call_count, len(rollups))
        return state

    def test_a_rerun_check_that_is_missing_for_a_moment_is_not_a_pass(self):
        # Seen on go-shichi-go#172: right after the re-run GitHub drops the
        # failed checks, and only the ones that passed are left.
        passed = rollup_check("lint", 1, "SUCCESS")
        state = self.wait_through(
            [passed, rollup_check("build", 222, "FAILURE")],
            [passed],
            [passed, rollup_check("build", 900, "", status="QUEUED")],
            [passed, rollup_check("build", 900, "FAILURE")],
            replaced=[check("fail")],
        )
        self.assertEqual(state, "FAILURE")

    def test_the_old_result_is_waited_past(self):
        for old in ("FAILURE", "CANCELLED"):
            with self.subTest(old=old):
                state = self.wait_through(
                    [rollup_check("build", 222, old)],
                    [rollup_check("build", 900, "SUCCESS")],
                    replaced=[check("fail")],
                )
                self.assertEqual(state, "SUCCESS")

    def test_every_rerun_check_has_to_be_back(self):
        automerge = check("fail", link=RUN_LINK.replace("222", "223"), name="automerge")
        state = self.wait_through(
            [rollup_check("build", 900, "SUCCESS")],
            [rollup_check("build", 900, "SUCCESS"), rollup_check("automerge", 901, "SUCCESS")],
            replaced=[check("fail"), automerge],
        )
        self.assertEqual(state, "SUCCESS")

    def test_a_same_named_check_of_another_workflow_does_not_count(self):
        other = rollup_check("build", 901, "SUCCESS", workflow="Deploy")
        state = self.wait_through(
            [other], [other, rollup_check("build", 900, "FAILURE")], replaced=[check("fail")],
        )
        self.assertEqual(state, "FAILURE")

    def test_a_rerun_check_that_never_comes_back_is_pending_at_the_timeout(self):
        passed = rollup_check("lint", 1, "SUCCESS")
        state = self.wait_through([passed], [passed], replaced=[check("fail")], clock=[0, 0, 700])
        self.assertEqual(state, "PENDING")


if __name__ == "__main__":
    unittest.main()
