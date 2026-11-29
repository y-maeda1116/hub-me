"""Read the repository list from the hub-me README."""
import re

from .config import OWNER

TABLE_START = "<!-- REPO_STATUS_TABLE -->"
TABLE_END = "<!-- /REPO_STATUS_TABLE -->"


def parse_repo_table(readme: str, owner: str = OWNER) -> list[str]:
    """Return repository names from the README's status table, in order.

    The table is regenerated daily by Update Profile Cards, so its shape is
    the contract: one row per repository, starting with a link to
    https://github.com/<owner>/<name>. Raises ValueError when the block is
    missing or holds no repository, which is how a failed regeneration
    (the "Error loading data" row) shows up.
    """
    start = readme.find(TABLE_START)
    end = readme.find(TABLE_END, start + len(TABLE_START)) if start >= 0 else -1
    if start < 0 or end < 0:
        raise ValueError("README に REPO_STATUS_TABLE ブロックが見つかりません")
    block = readme[start + len(TABLE_START):end]
    row = re.compile(
        rf"^\|\s*\[[^\]]+\]\(https://github\.com/{re.escape(owner)}/([^)/\s]+)\)",
        re.MULTILINE,
    )
    names: list[str] = []
    seen: set[str] = set()
    for name in row.findall(block):
        if name.lower() not in seen:
            seen.add(name.lower())
            names.append(name)
    if not names:
        raise ValueError("README の REPO_STATUS_TABLE にリポジトリがありません")
    return names
