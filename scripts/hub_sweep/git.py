"""Git helpers: bare clones, throwaway worktrees, one commit, push.

Everything here runs against the sweep's own area under state_root(): bare
clones in repos/, worktrees in work/. The user's checkouts are never touched.
"""
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path

from .config import OWNER

log = logging.getLogger("hub_sweep.git")

GIT_TIMEOUT_SECONDS = 600


class GitError(RuntimeError):
    """Raised when a git command fails or a change is refused."""


# The sweep's own git commands run no hook, whatever the clone says. The agent
# runs as this user and may have left a hook in a clone or pointed git at one
# (`npm install` with husky sets core.hooksPath); none of them may run with the
# user's credentials when the sweep commits and pushes.
NO_HOOKS = ("-c", f"core.hooksPath={os.devnull}")


def git(*args: str, cwd: Path | None = None, check: bool = True, input_text: str | None = None) -> str:
    """Run `git <args>` and return stdout without trailing whitespace."""
    try:
        result = subprocess.run(
            ["git", *NO_HOOKS, *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            input=input_text,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {' '.join(args[:3])} timed out after {exc.timeout} s") from exc
    except OSError as exc:
        raise GitError(f"git {' '.join(args[:3])} could not run: {exc.strerror}") from exc
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:500]
        raise GitError(f"git {' '.join(args[:3])} failed (rc={result.returncode}): {detail}")
    return result.stdout.strip()


def repo_url(repo: str) -> str:
    return f"https://github.com/{OWNER}/{repo}.git"


# What `git clone --bare` writes into config, plus core.hooksPath, which
# `npm install` with husky sets. Any other setting could change where a push
# goes or make git run something.
EXPECTED_KEYS = frozenset({
    "core.repositoryformatversion", "core.filemode", "core.bare", "core.ignorecase",
    "core.precomposeunicode", "core.logallrefupdates", "core.hookspath",
    "remote.origin.url", "remote.origin.fetch",
})


def check_bare(bare: Path, url: str) -> None:
    """Raise GitError unless the bare clone is still as `git clone --bare` left it.

    The agent works as this user and so can write into the clone. Before the
    sweep uses it, there must be no hook but git's samples and no setting but
    the ones a clone comes with, and the clone must still be of `url`.
    """
    hooks = bare / "hooks"
    planted = sorted(p.name for p in hooks.iterdir() if p.suffix != ".sample") if hooks.is_dir() else []
    if planted:
        raise GitError(f"クローンの hooks に巡回が置いていないファイルがあるため使いません: {', '.join(planted)}")
    keys = [line.split("=", 1)[0].lower() for line in git("config", "--local", "--list", cwd=bare).splitlines()]
    unexpected = sorted(set(keys) - EXPECTED_KEYS)
    if unexpected:
        raise GitError(f"クローンの git の設定に巡回が書いていない項目があるため使いません: {', '.join(unexpected)}")
    if git("config", "--local", "--get", "remote.origin.url", cwd=bare) != url:
        raise GitError("クローンの remote.origin.url が巡回が clone したものと違うため使いません")


def discard(path: Path) -> None:
    """Delete a clone or worktree the agent may have changed. A symlink goes, its target stays."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def ensure_bare_clone(url: str, path: Path) -> None:
    """Clone `url` as a bare repository once, then bring it up to date.

    A clone that is no longer as cloned (see check_bare) is replaced by a
    fresh one: nothing the agent may have left in it is used a second day.
    """
    if (path / "HEAD").exists():
        try:
            check_bare(path, url)
        except GitError as exc:
            log.warning("cloning %s again: %s", path, exc)
            discard(path)
    if not (path / "HEAD").exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "--bare", "--quiet", url, str(path))
    # `git clone --bare` writes no fetch refspec, so name it: every upstream
    # branch lands in refs/heads/, and deleted ones are pruned.
    git("fetch", "--quiet", "--prune", "origin", "+refs/heads/*:refs/heads/*", cwd=path)


def default_branch(bare: Path) -> str:
    """Branch the bare clone's HEAD points at, or "main" when unknown."""
    try:
        return git("symbolic-ref", "--short", "HEAD", cwd=bare)
    except GitError:
        return "main"


def remote_head(bare: Path, ref: str) -> str:
    """Commit that refs/heads/<ref> of the bare clone points at."""
    sha = git("rev-parse", "--verify", "--quiet", f"refs/heads/{ref}", cwd=bare, check=False)
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise GitError(f"ブランチ {ref} が見つかりません")
    return sha


def remove_worktree(bare: Path, worktree: Path) -> None:
    """Delete a worktree that belongs to `bare`. Anything else is left alone."""
    if not worktree.exists():
        return
    listing = git("worktree", "list", "--porcelain", cwd=bare, check=False)
    registered = any(
        Path(line.split(" ", 1)[1]).resolve() == worktree.resolve()
        for line in listing.splitlines()
        if line.startswith("worktree ")
    )
    git_file = worktree / ".git"
    points_to_bare = False
    if git_file.is_file():
        pointer = git_file.read_text().strip().removeprefix("gitdir:").strip()
        target = Path(pointer) if pointer.startswith("/") else worktree / pointer
        points_to_bare = bool(pointer) and target.resolve().is_relative_to(bare.resolve())
    if not registered and not points_to_bare:
        raise GitError(f"{worktree} はこの巡回の作業ツリーではないため削除しません")
    git("worktree", "remove", "--force", str(worktree), cwd=bare, check=False)
    if worktree.exists():
        shutil.rmtree(worktree)
    git("worktree", "prune", cwd=bare, check=False)


def clear_worktree(bare: Path, worktree: Path, url: str) -> None:
    """Remove a worktree the agent worked in. A clone that was changed goes with it."""
    try:
        check_bare(bare, url)
    except GitError as exc:
        log.warning("discarding %s and its worktree: %s", bare, exc)
        discard(bare)
        discard(worktree)
        return
    remove_worktree(bare, worktree)


def prepare_worktree(bare: Path, worktree: Path, start: str) -> str:
    """Recreate `worktree` at commit `start` and return the checked-out sha."""
    remove_worktree(bare, worktree)
    worktree.parent.mkdir(parents=True, exist_ok=True)
    git("worktree", "add", "--detach", "--quiet", str(worktree), start, cwd=bare)
    return git("rev-parse", "HEAD", cwd=worktree)


def slugify(text: str, max_len: int = 40) -> str:
    """Turn a title into a short branch-name fragment; "issue" when nothing is left."""
    slug = re.sub(r"[^a-z0-9.-]+", "-", text.lower()).strip("-.")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-.")
    return slug or "issue"


# .env, .env.local, ... but not the .env.example-style templates.
_ENV = re.compile(r"(^|/)\.env(\.[^/]+)?$")
_ENV_TEMPLATES = (".example", ".sample", ".template", ".dist")

SENSITIVE_PATTERNS = (
    re.compile(r"\.(pem|key|p12|pfx|jks|keystore)$", re.IGNORECASE),
    re.compile(r"(^|/)(id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|\.npmrc|\.netrc|\.htpasswd|\.pgpass)$"),
    re.compile(
        r"(^|/)(credentials|creds|service[-_]?account|secrets?)"
        r"([-_.][^/]*)?\.(json|ya?ml|ini|toml|txt|env|cfg|properties)$",
        re.IGNORECASE,
    ),
    re.compile(r"(^|/)\.aws/|(^|/)\.config/(gh|gcloud)/"),
)


def sensitive_paths(paths: list[str]) -> list[str]:
    """Paths that may hold secrets, and so must never be committed by the sweep."""
    flagged: list[str] = []
    for path in paths:
        name = path.rsplit("/", 1)[-1]
        env_hit = _ENV.search(path) and not name.endswith(_ENV_TEMPLATES)
        if env_hit or any(pattern.search(path) for pattern in SENSITIVE_PATTERNS):
            flagged.append(path)
    return flagged


def squash_commit(worktree: Path, base: str, message: str, *, trailer: str = "") -> tuple[str, int]:
    """Fold everything since `base` into one commit with `message`.

    `message` is the agent's subject and body, taken literally: with
    --cleanup=whitespace git keeps '#' lines and never cuts at the scissors
    line. The sweep's own `trailer` line is appended after it here, not with
    git's --trailer, which would file it before a paragraph of '#' lines.
    Returns (sha of the new commit, number of paths in it). Raises GitError
    when there is nothing to commit or a path looks like it holds secrets.
    """
    git("reset", "--soft", base, cwd=worktree)
    git("add", "-A", cwd=worktree)
    # "XY path" per line; a rename reads "R  old -> new", so take the last path.
    staged = [line[3:].split(" -> ")[-1]
              for line in git("status", "--porcelain", cwd=worktree).splitlines() if line.strip()]
    if not staged:
        raise GitError("コミットする変更がありません")
    flagged = sensitive_paths(staged)
    if flagged:
        raise GitError("秘密情報の可能性があるファイルが含まれるため commit を中止しました: " + ", ".join(flagged))
    text = message.strip()
    if trailer:
        text = f"{text}\n\n{trailer}"
    git("commit", "--no-verify", "--quiet", "--cleanup=whitespace", "-F", "-", cwd=worktree, input_text=f"{text}\n")
    return git("rev-parse", "HEAD", cwd=worktree), len(staged)


def push(worktree: Path, url: str, refspec: str) -> None:
    """`git push <url> <refspec>` from the worktree. A rejected push raises GitError.

    By URL and not by remote name, and with no hook: no setting of the clone
    the agent worked in can send the push anywhere else.
    """
    git("push", "--no-verify", "--quiet", url, refspec, cwd=worktree)
