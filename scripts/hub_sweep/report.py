"""Build the daily report and post it as a comment on one hub-me issue.

hub-me is public, so everything an agent wrote goes through safe_text first.
"""
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .collect import Sweep
from .config import HUB_REPO, OWNER, REPORT_ISSUE_TITLE
from .gh import GhError, gh, gh_json
from .safe_text import for_public

log = logging.getLogger("hub_sweep.report")

BASE_URL = f"https://github.com/{OWNER}"
REPORT_MARKER = "<!-- hub-sweep:run {date} -->"
REPORT_ISSUE_BODY = (
    "hub-sweep (毎日 9:00 の自動巡回) の実行結果を、実行ごとに 1 コメントで残します。\n\n"
    "- 作った PR、直した PR、対応しなかったもの (理由付き) が載ります\n"
    "- 対象がない日も「対象なし」の 1 行を書きます\n"
    "- マージは必ず人が行います\n"
)

CREATED = "PR 作成"
FIXED = "修正を push"
FLAKY = "再実行で成功"
SKIPPED = "対応せず"
FAILED = "失敗"
DEFERRED = "時間切れ"

# Outcome -> section heading and the columns of its table.
SECTIONS = (
    (CREATED, "### 作った PR", ("対象", "PR", "CI", "内容")),
    (FIXED, "### 直した PR", ("PR", "CI", "内容")),
    (FLAKY, "### 再実行して成功した PR (flaky)", ("PR", "元の失敗チェック")),
    (SKIPPED, "### 対応しなかったもの", ("対象", "理由")),
    (FAILED, "### 失敗したもの", ("対象", "理由")),
    (DEFERRED, "### 時間切れ (翌日へ)", ("対象", "理由")),
)
EXCLUDED_HEADING = "### 対象外"
CI_LABELS = {
    "SUCCESS": "成功",
    "FAILURE": "失敗",
    "ERROR": "エラー",
    "PENDING": "実行中",
    "CANCELLED": "中止",
    "ACTION_REQUIRED": "要対応",
}


@dataclass(frozen=True)
class Row:
    """One target's outcome. `link` is the pull request the sweep created."""

    kind: str
    repo: str
    number: int
    outcome: str
    link: str = ""
    ci: str = ""
    detail: str = ""


def ci_label(state: str) -> str:
    return CI_LABELS.get(state, "")


def _cell(text: str) -> str:
    """Text from the agent or from GitHub, as one table cell."""
    return for_public(text).strip().replace("\\", "\\\\").replace("|", "\\|").replace("\r", "").replace("\n", " ")


def _target_cell(row: Row) -> str:
    kind = "issues" if row.kind == "issue" else "pull"
    return f"[{row.repo}#{row.number}]({BASE_URL}/{row.repo}/{kind}/{row.number})"


def _pr_link(url: str) -> str:
    match = re.search(r"/pull/(\d+)", url or "")
    return f"[#{match.group(1)}]({url})" if match else _cell(url)


def _row_cells(row: Row) -> tuple[str, ...]:
    target = _target_cell(row)
    detail = _cell(row.detail)
    if row.outcome == CREATED:
        return target, _pr_link(row.link), _cell(row.ci), detail
    if row.outcome == FIXED:
        return target, _cell(row.ci), detail
    return target, detail


def _table(headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    return [
        "| " + " | ".join(headers) + " |",
        "|" + "---|" * len(headers),
        *("| " + " | ".join(cells) + " |" for cells in rows),
    ]


def _duration(started_at: datetime, finished_at: datetime) -> str:
    seconds = max(0, int((finished_at - started_at).total_seconds()))
    return "1 分未満" if seconds < 60 else f"{seconds // 60} 分"


def _shown(path: Path) -> str:
    """A local path for a public comment: relative to ~ when it is under home."""
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def _footer(sessions: dict[str, str], run_dir: Path, log_path: Path) -> list[str]:
    lines = []
    listed = [(key, re.sub(r"[^A-Za-z0-9-]", "", value)) for key, value in (sessions or {}).items() if value]
    if listed:
        lines.append("セッション: " + "、".join(f"{key} `{value}`" for key, value in listed))
    lines.append(f"記録: `{_shown(run_dir)}`、ログ: `{_shown(log_path)}`")
    return lines


def render_report(
    *,
    sweep: Sweep,
    rows: list[Row],
    started_at: datetime,
    finished_at: datetime,
    run_dir: Path,
    log_path: Path,
    sessions: dict[str, str],
    note: str = "",
) -> str:
    """The day's report: a header line, one section per outcome, and what was left out."""
    rows = list(rows)
    lines = [
        REPORT_MARKER.format(date=sweep.date),
        f"## {sweep.date} の巡回",
        "",
        f"{started_at:%H:%M} に開始し、所要は {_duration(started_at, finished_at)}。"
        f"対象リポジトリ {len(sweep.repos)} 件。",
    ]
    if note:
        lines += ["", note]
    if not sweep.targets and not sweep.excluded and not rows:
        lines += ["", "対象はありませんでした。"]
    else:
        for outcome, heading, columns in SECTIONS:
            matching = [row for row in rows if row.outcome == outcome]
            if matching:
                lines += ["", heading, "", *_table(columns, [_row_cells(row) for row in matching])]
        if sweep.excluded:
            lines += [
                "", EXCLUDED_HEADING, "",
                *_table(
                    ("対象", "理由"),
                    [(_target_cell(Row(item.kind, item.repo, item.number, "")), _cell(item.reason))
                     for item in sweep.excluded],
                ),
            ]
    footer = _footer(sessions, run_dir, log_path)
    if footer:
        lines += ["", "---", "", *footer]
    return "\n".join(lines).rstrip() + "\n"


def _fence(text: str) -> str:
    """A code fence that the text itself cannot close."""
    text = for_public(text).strip()
    longest = max((len(run) for run in re.findall(r"`{3,}", text)), default=2)
    fence = "`" * (longest + 1)
    return f"{fence}\n{text}\n{fence}" if text else "(エラーの内容はありません)"


def render_failure(date: str, error: str) -> str:
    """The report for a sweep that could not run to the end."""
    return "\n".join([
        REPORT_MARKER.format(date=date),
        f"## {date} の巡回",
        "",
        "巡回が失敗しました。",
        "",
        _fence(error),
        "",
    ])


def ensure_report_issue(*, dry_run: bool = False) -> tuple[str, int]:
    """(repository, number) of the open report issue, creating it when there is none.

    A dry run returns number 0 and talks to GitHub not at all.
    """
    if dry_run:
        return (HUB_REPO, 0)
    full = f"{OWNER}/{HUB_REPO}"
    found = gh_json([
        "issue", "list", "-R", full, "--state", "open",
        "--search", f"{REPORT_ISSUE_TITLE} in:title", "--json", "number,title",
    ])
    for item in found:
        if str(item.get("title") or "").strip() == REPORT_ISSUE_TITLE:
            return (HUB_REPO, int(item["number"]))
    out = gh(["issue", "create", "-R", full, "--title", REPORT_ISSUE_TITLE, "--body", REPORT_ISSUE_BODY])
    match = re.search(r"/issues/(\d+)", out)
    if not match:
        raise GhError(f"gh issue create が issue の URL を返しませんでした: {out[:200]}")
    return (HUB_REPO, int(match.group(1)))


def post_report(body: str, *, dry_run: bool = False) -> str | None:
    """Post `body` as one comment on the report issue; None on a dry run."""
    if dry_run:
        return None
    repository, number = ensure_report_issue()
    return gh(["issue", "comment", str(number), "-R", f"{OWNER}/{repository}", "--body", body]).strip()
