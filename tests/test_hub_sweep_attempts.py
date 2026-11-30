"""Tests for hub_sweep attempts module."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep.attempts import read_failures, record_failure


class TestAttempts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.state = self.tmp / "state"

    def test_nothing_recorded(self):
        self.assertEqual(read_failures(self.state), {})

    def test_each_failed_sweep_on_an_issue_is_counted(self):
        self.assertEqual(record_failure(self.state, "alpha", 40), 1)
        self.assertEqual(record_failure(self.state, "alpha", 40), 2)
        record_failure(self.state, "beta", 7)
        self.assertEqual(read_failures(self.state), {("alpha", 40): 2, ("beta", 7): 1})

    def test_repository_name_may_have_dashes_and_case_does_not_matter(self):
        record_failure(self.state, "Playful-Learning-Hub", 40)
        self.assertEqual(read_failures(self.state), {("playful-learning-hub", 40): 1})

    def test_a_changed_file_is_ignored(self):
        # The sweep's agent runs as this user and could have written here.
        record_failure(self.state, "alpha", 40)
        changed = self.state / "attempts"
        (changed / "alpha-40").write_text("not a number\n")
        (changed / "garbage").write_text("1\n")
        self.assertEqual(read_failures(self.state), {})


if __name__ == "__main__":
    unittest.main()
