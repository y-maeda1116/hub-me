"""Make agent-written text safe to post in a public place.

Everything the agent writes (summaries, reasons, pull request bodies) goes
into hub-me, a public repository, so it is treated as untrusted text: token
looking strings are masked, @mentions are wrapped in code so GitHub does not
notify anyone, and the length is capped.
"""
import re

PUBLIC_CAP = 2000

SECRET_LIKE = (
    r"\b(?:gh[pousre]|github_pat)_[A-Za-z0-9_]{20,}",
    r"\bsk-[A-Za-z0-9_-]{20,}",
    r"\bAKIA[0-9A-Z]{16}\b",
    r"\bxox[abps]-[A-Za-z0-9-]{10,}",
    r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}",
    # The whole block, not the marker: with the marker gone the key itself
    # stayed. A block that never ends runs to the next blank line or the end.
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:\n[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----[^\n]*|(?=\n[ \t]*\n)|\Z))?",
)
SECRET_PATTERN = re.compile("|".join(SECRET_LIKE))
MENTION = re.compile(r"(?<![`\w])@([A-Za-z0-9][A-Za-z0-9-]*)")
BLANK_RUNS = re.compile(r"\n{3,}")


def for_public(text: str, *, cap: int = PUBLIC_CAP) -> str:
    """Mask secrets, neutralize mentions, tidy whitespace and cap the length."""
    text = SECRET_PATTERN.sub("***", text)
    text = MENTION.sub(r"`@\1`", text)
    text = "\n".join(line.rstrip() for line in text.splitlines()).strip()
    text = BLANK_RUNS.sub("\n\n", text)
    if len(text) > cap:
        text = text[:cap].rstrip() + "…"
    return text
