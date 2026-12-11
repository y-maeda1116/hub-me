#!/usr/bin/env python3
"""Update README.md by replacing tagged sections with dynamic content."""
import argparse
import json
import re
import sys
from urllib.parse import quote

from gh_api import OWNER, run_gh_api


def _grey_badge(status: str) -> str:
    """Return a grey shields.io badge for statuses other than passing/failing.

    shields.io splits the path on "-", so "-" and "_" must be doubled and
    other characters (such as "/" in "N/A") percent-encoded.
    """
    message = quote(str(status).replace("-", "--").replace("_", "__"), safe="")
    return f"![{status}](https://img.shields.io/badge/build-{message}-lightgrey)"


def replace_section(content: str, tag: str, new_content: str) -> str:
    """Replace content between <!-- TAG --> and <!-- /TAG --> markers.

    Tags and surrounding structure are preserved; only inner content changes.
    Returns original content if tag not found.
    """
    pattern = rf"(<!--\s*{tag}\s*-->)(.*?)(<!--\s*/{tag}\s*-->)"
    match = re.search(pattern, content, re.DOTALL)
    if not match:
        return content
    return content[:match.start()] + f"<!-- {tag} -->\n{new_content}\n<!-- /{tag} -->" + content[match.end():]


def format_repo_status_table(status_json: str, owner: str) -> str:
    """Convert repo status JSON into a markdown table."""
    try:
        repos = json.loads(status_json)
    except (json.JSONDecodeError, TypeError):
        return "| Repository | Latest Release | Build Status | Open Issues | Open PRs |\n|---|---|---|---|---|\n| Error loading data | - | - | - | - |"

    status_icons = {
        "success": "![passing](https://img.shields.io/badge/build-passing-brightgreen)",
        "failure": "![failing](https://img.shields.io/badge/build-failing-red)",
    }

    lines = [
        "| Repository | Latest Release | Build Status | Open Issues | Open PRs |",
        "|---|---|---|---|---|",
    ]
    for repo in repos:
        name = repo.get("name", "unknown")
        release = repo.get("latest_release", "N/A")
        build = repo.get("build_status", "N/A")
        icon = status_icons.get(build) or _grey_badge(build)
        issues = repo.get("open_issues", 0)
        prs = repo.get("open_prs", 0)
        issues_link = f'[{issues}](https://github.com/{owner}/{name}/issues)'
        prs_link = f'[{prs}](https://github.com/{owner}/{name}/pulls)'
        lines.append(
            f"| [{name}](https://github.com/{owner}/{name}) | `{release}` | {icon} | {issues_link} | {prs_link} |"
        )
    return "\n".join(lines)


def format_recent_commits(commits: list[dict[str, str]]) -> str:
    """Format a list of commit dicts into markdown list items."""
    if not commits:
        return "No recent activity"
    lines = []
    for c in commits:
        repo = c.get("repo", "").split("/")[-1]
        message = c.get("message", "").split("\n")[0]
        date = c.get("date", "")[:10]
        lines.append(f"- `{repo}` — {message} (_{date}_)")
    return "\n".join(lines)


def fetch_recent_commits(owner: str, limit: int = 3) -> list[dict[str, str]] | None:
    """Fetch recent commits via GitHub Search API.

    Only public repositories owned by `owner` are searched (`user:` and
    `is:public` qualifiers), so commits to organization or private
    repositories are not shown.

    Returns None on API failure so the caller can keep the previous
    section instead of writing "No recent activity".
    """
    result = run_gh_api(
        [f"search/commits?q=author:{owner}+user:{owner}+is:public&sort=committer-date&per_page={limit}",
         "--jq",
         f'[.items[] | {{repo: .repository.full_name, message: .commit.message, date: .commit.author.date}}]'],
    )
    if result.returncode != 0 or not result.stdout.strip():
        print(f"error: gh api search/commits failed (rc={result.returncode}): {(result.stderr or '').strip()}",
              file=sys.stderr)
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        print(f"error: gh api search/commits returned invalid JSON: {result.stdout[:200]}",
              file=sys.stderr)
        return None


def main():
    parser = argparse.ArgumentParser(
        description="Update README.md dynamic sections"
    )
    parser.add_argument(
        "--readme", default="README.md", help="Path to README.md"
    )
    parser.add_argument(
        "--repo-status-file",
        help="Path to JSON file from fetch_repo_status.py",
    )
    parser.add_argument(
        "--focus-file",
        help="Path to text file from analyze_commits.py",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print result without writing file",
    )
    args = parser.parse_args()

    try:
        with open(args.readme, "r") as f:
            content = f.read()
    except FileNotFoundError:
        print(f"Error: {args.readme} not found", file=sys.stderr)
        sys.exit(1)

    new_content = content

    if args.repo_status_file:
        try:
            with open(args.repo_status_file, "r") as f:
                status_json = f.read()
            table = format_repo_status_table(status_json, OWNER)
            new_content = replace_section(
                new_content, "REPO_STATUS_TABLE", table
            )
        except FileNotFoundError:
            print(
                f"Warning: {args.repo_status_file} not found, skipping repo status",
                file=sys.stderr,
            )

    try:
        commits = fetch_recent_commits(OWNER)
    except Exception as e:
        print(
            f"error: failed to fetch recent commits: {e}", file=sys.stderr
        )
        sys.exit(1)
    if commits is None:
        print(
            "error: recent commits unavailable; keeping previous README data",
            file=sys.stderr,
        )
        sys.exit(1)
    commits_text = format_recent_commits(commits)
    new_content = replace_section(
        new_content, "RECENT_COMMITS", commits_text
    )

    if args.focus_file:
        try:
            with open(args.focus_file, "r") as f:
                focus_text = f.read().strip()
            if focus_text:
                new_content = replace_section(
                    new_content, "CURRENT_FOCUS", focus_text
                )
        except FileNotFoundError:
            print(
                f"Warning: {args.focus_file} not found, skipping focus",
                file=sys.stderr,
            )

    if args.dry_run:
        print(new_content)
    else:
        with open(args.readme, "w") as f:
            f.write(new_content)
        print(f"Updated {args.readme}")


if __name__ == "__main__":
    main()
