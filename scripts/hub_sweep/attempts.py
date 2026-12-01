"""Count the sweeps that failed on an issue, so that a few issues the agent
can never finish do not take every day's slots for good.

A failing pull request has FIX_ATTEMPT_LIMIT; an issue has nothing on GitHub
to count, so the sweep keeps the count itself, one file per issue under
state/attempts/. Delete the file to let the sweep try the issue again.
"""
from pathlib import Path

DIRNAME = "attempts"


def _path(state_dir: Path, repo: str, number: int) -> Path:
    return state_dir / DIRNAME / f"{repo}-{number}"


def _count(path: Path) -> int:
    try:
        value = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0
    return max(0, value)


def read_failures(state_dir: Path) -> dict[tuple[str, int], int]:
    """(repository in lower case, issue number) → sweeps that failed on it."""
    counts: dict[tuple[str, int], int] = {}
    directory = state_dir / DIRNAME
    if not directory.is_dir():
        return counts
    for path in sorted(directory.iterdir()):
        repo, _, number = path.name.rpartition("-")
        if repo and number.isdigit():
            count = _count(path)
            if count > 0:  # the sweep never writes 0; anything else here was not written by it
                counts[(repo.lower(), int(number))] = count
    return counts


def record_failure(state_dir: Path, repo: str, number: int) -> int:
    """Note that a sweep failed on the issue; return how many have so far."""
    path = _path(state_dir, repo, number)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = _count(path) + 1
    partial = path.with_name(path.name + ".tmp")
    partial.write_text(f"{count}\n", encoding="utf-8")
    partial.replace(path)
    return count
