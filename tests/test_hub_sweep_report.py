"""Tests for hub_sweep report module."""
import datetime as dt
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep.collect import Excluded, Sweep
from hub_sweep.report import (
    REPORT_ISSUE_TITLE,
    Row,
    ci_label,
    ensure_report_issue,
    post_report,
    render_failure,
    render_report,
)

BASE = "https://github.com/y-maeda1116"
ISSUE_URL = f"{BASE}/hub-me/issues/9"
COMMENT_URL = f"{BASE}/hub-me/issues/9#issuecomment-1"


def sweep(**overrides) -> Sweep:
    values = dict(date="2026-11-29", repos=["alpha", "beta"], issues=[], prs=[], targets=[], excluded=[])
    return Sweep(**{**values, **overrides})


def render(swp=sweep(), rows=()):
    started = dt.datetime(2026, 11, 29, 9, 0)
    return render_report(
        sweep=swp, rows=list(rows), started_at=started,
        finished_at=started + dt.timedelta(minutes=42), run_dir=Path("/tmp/run/2026-11-29"),
        log_path=Path("/tmp/logs/hub-sweep.log"), sessions={"alpha#40": "sess-1"},
    )


class TestCiLabel(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(ci_label("SUCCESS"), "成功")
        self.assertEqual(ci_label("FAILURE"), "失敗")
        self.assertEqual(ci_label("PENDING"), "実行中")
        self.assertEqual(ci_label("CANCELLED"), "中止")
        self.assertEqual(ci_label(""), "")


class TestRenderReport(unittest.TestCase):
    def test_empty_sweep_says_no_targets(self):
        text = render()
        self.assertIn("対象はありませんでした", text)
        self.assertNotIn("### ", text)

    def test_contains_marker_duration_and_repositories(self):
        text = render()
        self.assertTrue(text.startswith("<!-- hub-sweep:run 2026-11-29 -->"))
        self.assertIn("09:00 に開始し、所要は 42 分", text)
        self.assertIn("対象リポジトリ 2 件", text)

    def test_rows_are_grouped_by_outcome(self):
        rows = [
            Row("issue", "alpha", 40, "PR 作成", link=f"{BASE}/alpha/pull/7", ci="成功", detail="require をガード"),
            Row("pr", "alpha", 12, "修正を push", ci="実行中", detail="golangci-lint のバージョンを上げた"),
            Row("pr", "beta", 3, "再実行で成功", detail="Secret Scan"),
            Row("issue", "beta", 5, "対応せず", detail="実装内容を確定できない"),
            Row("issue", "beta", 6, "失敗", detail="エージェントが 45 分以内に終了しませんでした"),
            Row("pr", "beta", 8, "時間切れ", detail="翌日へ"),
        ]
        text = render(rows=rows)
        created = text.index("### 作った PR")
        self.assertIn(f"[alpha#40]({BASE}/alpha/issues/40)", text[created:text.index("###", created + 1)])
        self.assertIn("[#7](https://github.com/y-maeda1116/alpha/pull/7)", text)
        self.assertIn("成功", text)
        for heading in ("### 直した PR", "### 再実行して成功した PR (flaky)", "### 対応しなかったもの", "### 時間切れ"):
            self.assertIn(heading, text)
        self.assertIn("sess-1", text)

    def test_excluded_rows_listed_with_reason(self):
        excluded = [Excluded("issue", "alpha", 3, "古い issue", "1 回の上限 (3 件) を超えたため翌日へ")]
        text = render(swp=sweep(excluded=excluded))
        self.assertIn("### 対象外", text)
        self.assertIn("1 回の上限 (3 件) を超えたため翌日へ", text)
        self.assertIn(f"[alpha#3]({BASE}/alpha/issues/3)", text)

    def test_agent_text_is_sanitized(self):
        row = Row("issue", "alpha", 40, "対応せず", detail="token ghp_" + "z" * 36 + " cc @someone")
        text = render(rows=[row])
        self.assertNotIn("ghp_", text)
        self.assertIn("`@someone`", text)


class TestRenderFailure(unittest.TestCase):
    def test_contains_marker_and_error(self):
        text = render_failure("2026-11-29", "README の解析に失敗")
        self.assertTrue(text.startswith("<!-- hub-sweep:run 2026-11-29 -->"))
        self.assertIn("巡回が失敗しました", text)
        self.assertIn("README の解析に失敗", text)


class TestEnsureReportIssue(unittest.TestCase):
    @patch("hub_sweep.report.gh_json")
    def test_returns_existing_issue(self, gj):
        gj.return_value = [{"number": 9, "title": REPORT_ISSUE_TITLE},
                           {"number": 4, "title": f"fix: {REPORT_ISSUE_TITLE} の typo"}]
        with patch("hub_sweep.report.gh") as gh_mock:
            self.assertEqual(ensure_report_issue(), ("hub-me", 9))
        gh_mock.assert_not_called()

    @patch("hub_sweep.report.gh", return_value=f"{ISSUE_URL}\n")
    @patch("hub_sweep.report.gh_json", return_value=[])
    def test_creates_when_missing(self, gj, gh_mock):
        self.assertEqual(ensure_report_issue(), ("hub-me", 9))
        args = gh_mock.call_args.args[0]
        self.assertIn(REPORT_ISSUE_TITLE, args)
        self.assertEqual(args[:2], ["issue", "create"])

    def test_dry_run_never_calls_gh(self):
        with patch("hub_sweep.report.gh") as gh_mock, patch("hub_sweep.report.gh_json") as gj_mock:
            self.assertEqual(ensure_report_issue(dry_run=True), ("hub-me", 0))
        gh_mock.assert_not_called()
        gj_mock.assert_not_called()


class TestPostReport(unittest.TestCase):
    def test_dry_run_does_not_post(self):
        with patch("hub_sweep.report.ensure_report_issue") as ensure:
            self.assertIsNone(post_report("本文", dry_run=True))
        ensure.assert_not_called()

    @patch("hub_sweep.report.gh", return_value=COMMENT_URL)
    @patch("hub_sweep.report.ensure_report_issue", return_value=("hub-me", 9))
    def test_posts_comment_to_report_issue(self, ensure, gh_mock):
        self.assertEqual(post_report("本文"), COMMENT_URL)
        gh_mock.assert_called_once_with(
            ["issue", "comment", "9", "-R", "y-maeda1116/hub-me", "--body", "本文"]
        )


if __name__ == "__main__":
    unittest.main()
