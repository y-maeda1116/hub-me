"""Start the sweep from the command line: `run.py run`, `doctor`, `install`, `uninstall`.

launchd starts this file by path once a day at 9:00 (see launchd/install.sh).
What a run does is in sweep.py and target.py; what leaves the machine is in
publish.py and report.py.
"""
import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

# Started as a file (python3 scripts/hub_sweep/run.py), the package is not
# importable until its own directory is on the path.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hub_sweep.config import paths
from hub_sweep.doctor import cmd_doctor
from hub_sweep.schedule import cmd_install, cmd_uninstall
from hub_sweep.sweep import LOG_NAME, cmd_run


def setup_logging(log_dir: Path) -> None:
    """Log to the sweep's own file and to stderr, which launchd's output goes to as well.

    A run by hand sees "not due" and every error on the terminal; before,
    those went to the file only.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(log_dir / LOG_NAME, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(formatter)
    package = logging.getLogger("hub_sweep")
    package.addHandler(file_handler)
    package.addHandler(logging.StreamHandler(sys.stderr))
    package.setLevel(logging.INFO)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")  # launchd has no locale
    parser = argparse.ArgumentParser(prog="hub-sweep", description="hub-me 一覧の巡回")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="巡回を 1 回実行する")
    run.add_argument("--force", action="store_true", help="今日分を実行済みでも 9:00 前でも実行する")
    run.add_argument("--dry-run", action="store_true", help="対象の収集とレポート案の表示だけを行い、何も書き込まない")
    run.add_argument("--no-wait-ci", action="store_true", help="push 後の CI の完了を待たない")
    run.add_argument("--only", action="append", default=[], metavar="REPO#N",
                     help="対象をこの issue / PR だけに絞る (繰り返し指定可)")
    commands.add_parser("doctor", help="この Mac で巡回に必要なものを確認する")
    install = commands.add_parser("install", help="launchd に毎日 9:00 の巡回を登録する")
    install.add_argument("--print", action="store_true", help="登録せずに、ジョブ定義を表示する")
    commands.add_parser("uninstall", help="launchd から登録を解除する")
    args = parser.parse_args(argv)
    if args.command == "doctor":
        return cmd_doctor()
    if args.command == "install":
        return cmd_install(print_only=args.print)
    if args.command == "uninstall":
        return cmd_uninstall()
    setup_logging(paths().logs)
    return cmd_run(force=args.force, dry_run=args.dry_run, wait_ci=not args.no_wait_ci, only=args.only)


if __name__ == "__main__":
    sys.exit(main())
