"""Thin wrapper around the gh CLI.

Each call runs once and raises GhError on a non-zero exit. No retry: some
commands here are expected to fail (for example `gh pr checks` when a pull
request has no checks yet) and a retry with sleeps would only delay that.
"""
import json
import subprocess
from typing import Any


class GhError(RuntimeError):
    """Raised when the gh CLI exits with a non-zero status or bad output."""


def gh(args: list[str]) -> str:
    """Run `gh <args>` once and return stdout without trailing whitespace."""
    try:
        result = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise GhError(f"gh {' '.join(args[:3])} timed out after {exc.timeout} s") from exc
    except OSError as exc:
        raise GhError(f"gh {' '.join(args[:3])} could not run: {exc.strerror}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:500]
        raise GhError(f"gh {' '.join(args[:3])} failed (rc={result.returncode}): {detail}")
    return result.stdout.strip()


def gh_json(args: list[str]) -> Any:
    """Run `gh <args>` and parse its stdout as JSON."""
    stdout = gh(args)
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise GhError(f"gh {' '.join(args[:3])} returned invalid JSON: {stdout[:200]}") from exc


def graphql(query: str, variables: dict[str, Any]) -> dict[str, Any]:
    """Run a GraphQL query and return its `data` object."""
    args = ["api", "graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        if value is None:
            args += ["-F", f"{key}=null"]
        else:
            args += ["-F", f"{key}={value}"]
    response = gh_json(args)
    errors = response.get("errors") if isinstance(response, dict) else None
    if errors:
        messages = "; ".join(str(error.get("message", error)) for error in errors)
        raise GhError(f"graphql failed: {messages}")
    if not isinstance(response, dict) or "data" not in response:
        raise GhError("graphql returned no data")
    return response["data"]
