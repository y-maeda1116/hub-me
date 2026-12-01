"""Tests for hub_sweep repos module."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep.repos import parse_repo_table


def table_row(name: str, owner: str = "y-maeda1116") -> str:
    base = f"https://github.com/{owner}/{name}"
    return (
        f"| [{name}]({base}) | `N/A` | "
        "![passing](https://img.shields.io/badge/build-passing-brightgreen) | "
        f"[0]({base}/issues) | [0]({base}/pulls) |\n"
    )


README_SAMPLE = (
    "# y-maeda1116\n\n"
    "## Repository Status\n\n"
    "<!-- REPO_STATUS_TABLE -->\n"
    "| Repository | Latest Release | Build Status | Open Issues | Open PRs |\n"
    "|---|---|---|---|---|\n"
    + table_row("cam-cheat-sheet")
    + table_row("til")
    + "<!-- /REPO_STATUS_TABLE -->\n\n"
    "## Recent Activity\n\n"
    "- `til` — docs: add note (_2026-11-28_)\n"
)


class TestParseRepoTable(unittest.TestCase):
    def test_extracts_names_in_order(self):
        self.assertEqual(parse_repo_table(README_SAMPLE), ["cam-cheat-sheet", "til"])

    def test_deduplicates_case_insensitively(self):
        readme = README_SAMPLE.replace("til", "CAM-cheat-sheet")
        self.assertEqual(parse_repo_table(readme), ["cam-cheat-sheet"])

    def test_rows_of_other_owner_are_ignored(self):
        readme = README_SAMPLE.replace("<!-- /REPO_STATUS_TABLE -->",
                                       table_row("someone-elses", "octocat") + "<!-- /REPO_STATUS_TABLE -->")
        self.assertEqual(parse_repo_table(readme), ["cam-cheat-sheet", "til"])

    def test_missing_markers_raise(self):
        with self.assertRaises(ValueError):
            parse_repo_table("# no table here")

    def test_only_closing_marker_raises(self):
        with self.assertRaises(ValueError):
            parse_repo_table(f"intro\n{README_SAMPLE.splitlines()[-1]}\n<!-- /REPO_STATUS_TABLE -->")

    def test_empty_table_raises(self):
        with self.assertRaises(ValueError):
            parse_repo_table("<!-- REPO_STATUS_TABLE -->\n<!-- /REPO_STATUS_TABLE -->")

    def test_error_fallback_row_raises(self):
        fallback = (
            "<!-- REPO_STATUS_TABLE -->\n"
            "| Repository | Latest Release | Build Status | Open Issues | Open PRs |\n"
            "| Error loading data | - | - | - | - |\n"
            "<!-- /REPO_STATUS_TABLE -->"
        )
        with self.assertRaises(ValueError):
            parse_repo_table(fallback)


if __name__ == "__main__":
    unittest.main()
