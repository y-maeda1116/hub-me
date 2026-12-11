"""Run one sweep: pick today's targets, work them one by one, post the report.

This is the only module that decides what goes out: it re-runs failed jobs,
has target.py publish the agent's work, and posts the report. It never merges,
closes or force-pushes, and it runs at most once a day.
"""
import datetime as dt
import fcntl
import logging
import re
import shutil
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from .attempts import read_failures, record_failure
from .collect import Sweep, Target, collect
from .config import (
    FAILING_ROLLUP_STATES,
    RERUN_WAIT_SECONDS,
    RUN_DEADLINE_SECONDS,
    REPO_ROOT,
    SCHEDULE_HOUR,
    SCHEDULE_MINUTE,
    SweepPaths,
    paths,
)
from .git import GitError, clear_worktree, git, repo_url
from .gh import GhError
from .report import (
    DEFERRED,
    FAILED,
    FLAKY,
    SKIPPED,
    Row,
    post_report,
    render_failure,
    render_report,
)
from .rerun import failed_check_names, fetch_checks, rerun_failed, wait_for_checks
from .safe_text import for_public
from .target import Outcome, process_target

log = logging.getLogger("hub_sweep.sweep")

STAMP_NAME = "last-run"
LOCK_NAME = "lock"
LOG_NAME = "hub-sweep.log"
ONLY = re.compile(r"^([A-Za-z0-9._-]+)#(\d{1,9})$")
DRY_RUN_NOTE = "dry-run: 対象の収集だけをしました。PR の作成・push・失敗ジョブの再実行・コメントはしていません。"


def due_now(
    now: dt.datetime, last_run_date: str | None, *, hour: int = SCHEDULE_HOUR, minute: int = SCHEDULE_MINUTE
) -> bool:
    """True when today's sweep has not run and the clock reached hour:minute.

    A stamp dated ahead of today is not a sweep that ran (see read_stamp):
    only today's date counts as done.
    """
    today = now.date().isoformat()
    if last_run_date == today:
        return False
    return (now.hour, now.minute) >= (hour, minute)


def read_stamp(path: Path) -> str | None:
    """The date of the last sweep, or None when there was none.

    The file is written by the sweep alone, but the sweep's agent runs as the
    same user and may have changed it; callers do not trust a date ahead of today.
    """
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def write_stamp(path: Path, date: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".tmp")
    partial.write_text(f"{date}\n", encoding="utf-8")
    partial.replace(path)


def parse_only(values: Sequence[str]) -> set[tuple[str, int]]:
    """`repo#number` selections as (lower-case repository, number)."""
    selected: set[tuple[str, int]] = set()
    for value in values:
        match = ONLY.match(value.strip())
        if not match:
            raise ValueError(f"--only は「リポジトリ名#番号」の形式で指定してください: {value!r}")
        selected.add((match.group(1).lower(), int(match.group(2))))
    return selected


def restrict(sweep: Sweep, selected: set[tuple[str, int]]) -> Sweep:
    """Keep only the selected targets. An empty selection keeps everything."""
    if not selected:
        return sweep
    kept = [t for t in sweep.targets if (t.repo.lower(), t.number) in selected]
    missing = sorted(selected - {(t.repo.lower(), t.number) for t in kept})
    if missing:
        raise ValueError(
            "指定された対象が今回の巡回にはありません: "
            + ", ".join(f"{repo}#{number}" for repo, number in missing)
        )
    return replace(sweep, targets=kept)


def read_readme() -> str:
    """hub-me's README, from the checkout this package is part of."""
    return (REPO_ROOT / "README.md").read_text(encoding="utf-8")


@contextmanager
def _lock(path: Path) -> Iterator[bool]:
    """Hold the sweep's lock while the block runs; False when another sweep has it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _clean_work(area: SweepPaths) -> None:
    """Remove worktrees an interrupted sweep left behind. Only ever touches area.work."""
    if not area.work.exists():
        return
    for path in sorted(area.work.iterdir()):
        if path.is_symlink() or not path.is_dir():
            continue
        bare = area.repos / path.name
        try:
            if (bare / "HEAD").exists():
                clear_worktree(bare, path, repo_url(path.name))
            else:
                shutil.rmtree(path)
        except GitError:
            log.warning("removing leftover %s without git", path, exc_info=True)
            git("worktree", "prune", cwd=bare, check=False)
            shutil.rmtree(path, ignore_errors=True)


def _public_error(exc: BaseException) -> str:
    """An exception for the public report: no home path, nothing token-like, no mention."""
    return for_public(f"{type(exc).__name__}: {exc}".replace(str(Path.home()), "~"))


def _report_failure(date: str, exc: BaseException, dry_run: bool) -> None:
    log.error("sweep failed", exc_info=True)
    body = render_failure(date, _public_error(exc))
    if dry_run:
        sys.stdout.write(body)
        return
    try:
        log.info("failure report: %s", post_report(body))
    except GhError as post_error:
        log.error("cannot post the failure report: %s", post_error)
        sys.stderr.write(body)


def draft_report(sweep: Sweep, *, area: SweepPaths, at: dt.datetime) -> str:
    """What the report would look like, with every target marked as untouched."""
    rows = [Row(t.kind, t.repo, t.number, SKIPPED, detail="(dry-run: 何もしていません)") for t in sweep.targets]
    return render_report(
        sweep=sweep, rows=rows, started_at=at, finished_at=at,
        run_dir=area.runs / sweep.date, log_path=area.logs / LOG_NAME, sessions={}, note=DRY_RUN_NOTE,
    )


def _author(sweep: Sweep, target: Target) -> str:
    """Who opened the target, for the dry-run listing: anyone can open an issue."""
    opened = sweep.issues if target.kind == "issue" else sweep.prs
    item = next((one for one in opened if one.repo == target.repo and one.number == target.number), None)
    return f" (by {item.author})" if item and item.author else ""


def _dry_run_text(sweep: Sweep, *, area: SweepPaths, at: dt.datetime) -> str:
    listed = [f"  - {t.kind} {t.repo}#{t.number}{_author(sweep, t)} {t.title}" for t in sweep.targets]
    lines = [
        f"=== hub-sweep dry-run ({sweep.date}) ===",
        f"対象リポジトリ {len(sweep.repos)} 件、対象 {len(sweep.targets)} 件、対象外 {len(sweep.excluded)} 件",
        "",
        "対象:",
        *(listed or ["  (なし)"]),
        "",
        "--- レポート案 (投稿していません) ---",
        draft_report(sweep, area=area, at=at),
    ]
    return "\n".join(lines)


def _rerun_phase(sweep: Sweep, *, area: SweepPaths, rows: list[Row]) -> list[Target]:
    """Re-run the failed jobs of each pull request target once, then wait for them.

    Returns the targets that still need a fix. A re-run that passes makes the
    pull request flaky: that is recorded, and nothing more is done to it.
    """
    remaining: list[Target] = []
    for target in sweep.pr_targets:
        repo, number = target.repo, target.number
        try:
            names = failed_check_names(fetch_checks(repo, number))
            rerun = rerun_failed(repo, number, sweep.pr(repo, number).head_sha, state_dir=area.state)
            # GitHub reports the old failure (or cancellation) for a moment after the re-run.
            state = (
                wait_for_checks(repo, number, timeout=RERUN_WAIT_SECONDS,
                                stale=FAILING_ROLLUP_STATES | {"CANCELLED"})
                if rerun else ""
            )
        except GhError as exc:
            log.warning("cannot re-run the failed jobs of %s#%s: %s", repo, number, exc)
            remaining.append(target)
            continue
        if not rerun:
            remaining.append(target)  # already re-run for this head, or nothing GitHub can re-run
        elif state == "SUCCESS":
            rows.append(Row("pr", repo, number, FLAKY, detail=", ".join(names) or "(チェック名を取得できませんでした)"))
        elif state in ("PENDING", ""):
            rows.append(Row(
                "pr", repo, number, SKIPPED,
                detail=f"失敗ジョブを再実行しましたが、{RERUN_WAIT_SECONDS // 60} 分以内に結果が揃わなかったため翌日確認します",
            ))
        else:
            remaining.append(target)
    return remaining


def _one(target: Target, *, sweep: Sweep, area: SweepPaths, date: str, wait_ci: bool) -> Outcome:
    try:
        return process_target(target=target, sweep=sweep, area=area, date=date, wait_ci=wait_ci)
    except (GitError, GhError) as exc:
        log.warning("target %s#%s failed: %s", target.repo, target.number, exc)
        return Outcome(Row(target.kind, target.repo, target.number, FAILED, detail=_public_error(exc)))
    except Exception as exc:  # a bug in the sweep must not cost the day's report
        log.exception("target %s#%s crashed", target.repo, target.number)
        return Outcome(Row(
            target.kind, target.repo, target.number, FAILED,
            detail=f"巡回スクリプトのエラー ({type(exc).__name__})。詳細は巡回のログを参照",
        ))


def _sweep(
    area: SweepPaths,
    *,
    date: str,
    started: dt.datetime,
    selected: set[tuple[str, int]],
    dry_run: bool,
    wait_ci: bool,
    clock: Callable[[], float] | None,
) -> int:
    tick = clock or time.monotonic
    stamp = area.state / STAMP_NAME
    try:
        sweep = collect(read_readme(), date=date, failures=read_failures(area.state))
    except Exception as exc:
        if not dry_run:
            write_stamp(stamp, date)
        _report_failure(date, exc, dry_run)
        return 1
    try:
        sweep = restrict(sweep, selected)
    except ValueError as exc:
        sys.stderr.write(f"エラー: {exc}\n")
        return 2
    if dry_run:
        sys.stdout.write(_dry_run_text(sweep, area=area, at=started))
        return 0

    # Written before anything goes out: one sweep a day, even one that fails halfway.
    write_stamp(stamp, date)
    log.info("sweep for %s: %d target(s)", date, len(sweep.targets))
    try:
        _clean_work(area)
    except Exception:  # a leftover worktree is removed again when its target is prepared
        log.exception("cannot remove leftover worktrees; the sweep goes on")
    rows: list[Row] = []
    sessions: dict[str, str] = {}
    first_tick = tick()
    fixable = _rerun_phase(sweep, area=area, rows=rows)
    note = ""
    if selected:
        note = "--only で対象を絞っています: " + ", ".join(f"{repo}#{number}" for repo, number in sorted(selected))
    for target in sweep.targets:
        if target.kind == "pr" and target not in fixable:
            continue
        if tick() - first_tick > RUN_DEADLINE_SECONDS:
            rows.append(Row(
                target.kind, target.repo, target.number, DEFERRED,
                detail=f"開始から {RUN_DEADLINE_SECONDS // 60} 時間を超えたため処理していません",
            ))
            continue
        outcome = _one(target, sweep=sweep, area=area, date=date, wait_ci=wait_ci)
        rows.append(outcome.row)
        if outcome.session_id:
            sessions[f"{target.repo}#{target.number}"] = outcome.session_id
        if target.kind == "issue" and outcome.row.outcome == FAILED:
            # A pull request has its fix limit counted on GitHub; an issue is
            # counted here, so it cannot take a slot every day for good.
            try:
                record_failure(area.state, target.repo, target.number)
            except OSError:  # bookkeeping: it must not cost the day's report
                log.exception("cannot record the failure of %s#%s", target.repo, target.number)
    finished = started + dt.timedelta(seconds=max(0.0, tick() - first_tick))
    report = render_report(
        sweep=sweep, rows=rows, started_at=started, finished_at=finished,
        run_dir=area.runs / date, log_path=area.logs / LOG_NAME, sessions=sessions, note=note,
    )
    sys.stdout.write(report + "\n")
    try:
        log.info("report: %s", post_report(report))
    except GhError as exc:
        log.error("cannot post the report: %s", exc)
        return 1
    return 1 if any(row.outcome == FAILED for row in rows) else 0


def cmd_run(
    *,
    force: bool = False,
    dry_run: bool = False,
    wait_ci: bool = True,
    only: Sequence[str] = (),
    now: dt.datetime | None = None,
    clock: Callable[[], float] | None = None,
) -> int:
    """Run today's sweep. 0 when it ran clean, 1 when something failed, 2 for a bad --only."""
    try:
        selected = parse_only(only)
    except ValueError as exc:
        sys.stderr.write(f"エラー: {exc}\n")
        return 2
    started = now or dt.datetime.now().astimezone()
    date = started.date().isoformat()
    area = paths()
    area.state.mkdir(parents=True, exist_ok=True)
    with _lock(area.state / LOCK_NAME) as acquired:
        if not acquired:
            log.warning("別の巡回が動いているため、今回は何もしません")
            return 0
        last = read_stamp(area.state / STAMP_NAME)
        if not force and not due_now(started, last):
            log.info("not due: %s is already swept or it is before %02d:%02d", date, SCHEDULE_HOUR, SCHEDULE_MINUTE)
            return 0
        if last and last > date:
            log.warning("last-run stamp was dated %s, ahead of today; it was changed, so today's sweep runs", last)
        return _sweep(
            area, date=date, started=started, selected=selected, dry_run=dry_run, wait_ci=wait_ci, clock=clock,
        )
