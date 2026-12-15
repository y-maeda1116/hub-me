"""Property-based tests for build_pr_body (publish.py).

The pull request body is written by an agent and published under the owner's
name. A closing keyword in it makes GitHub close an issue when the owner
merges, so the body must close the pull request's own issue and nothing else.
The properties were checked separately on a model of the rule; here they run
against the implementation, with a plain model of what GitHub closes.
"""
import os
import sys
import unittest

from hypothesis import given, settings
from hypothesis import strategies as st

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep.publish import build_pr_body, commit_message, drop_closing_lines  # noqa: E402

SETTINGS = settings(max_examples=150, deadline=None, database=None)
FOOTER = "\n\n---\n\n自動巡回 (hub-sweep) による PR です。merge は管理者が行います。\n\n"
TRAILER = "Hub-Sweep-Issue: 5"
KEYWORDS = [w for base in ("close", "closes", "closed", "fix", "fixes", "fixed", "resolve", "resolves", "resolved")
            for w in (base, base.capitalize(), base.upper())]

# Tokens: ("kw", colon), ("hash", n), ("cross", n), ("url", n), ("gh", n), ("other", text), ("cjk",)
# "cjk" is Japanese text that is glued to the keyword after it (no space).
# Whitespace between tokens (the commit-message test uses all of these). U+2028 and U+0085 are line breaks for str.splitlines but not
# for "\n" (and so, on the assumed reading, not for GitHub's one line).
SEPARATORS = (" ", "\u2028", "\t", "\u0085")
OTHER_WORDS = ["This", "also", "the", "bug", "see", "-", "*", "and", "(related)", "text.", "完了"]


def render_line(tokens, words, separators=(" ", " ", "\t")):
    out = []
    for i, tok in enumerate(tokens):
        kind = tok[0]
        if kind == "kw":
            text = words[i] + (":" if tok[1] else "")
        elif kind == "hash":
            text = f"#{tok[1]}"
        elif kind == "cross":
            text = f"octo/other#{tok[1]}"
        elif kind == "url":
            text = f"https://github.com/octo/other/issues/{tok[1]}"
        elif kind == "gh":
            text = f"GH-{tok[1]}"
        elif kind == "cjk":
            text = "修正しました"
        else:
            text = tok[1]
        glue = i > 0 and tokens[i - 1][0] == "cjk" and kind == "kw"
        out.append(("" if glue or i == 0 else separators[(i * 7 + len(text)) % len(separators)]) + text)
    return "".join(out)


def closes_line(tokens):
    """What GitHub closes from one line (the assumed behaviour): the reference
    right after a keyword; one keyword closes one reference."""
    out = []
    i = 0
    while i < len(tokens):
        if tokens[i][0] == "kw" and i + 1 < len(tokens):
            nxt = tokens[i + 1]
            if nxt[0] == "hash":
                out.append(("here", nxt[1]))
                i += 2
                continue
            if nxt[0] in ("cross", "url", "gh"):
                out.append(("elsewhere",))
                i += 2
                continue
        i += 1
    return out


def has_own_close(own, lines):
    return any(len(t) >= 2 and t[0][0] == "kw" and not t[0][1] and t[1] == ("hash", own) for t in lines)


def line_strategy(own):
    number = st.one_of(st.just(own), st.just(own + 1), st.integers(1, 40))
    kw = st.tuples(st.just("kw"), st.booleans())
    hash_ = st.tuples(st.just("hash"), number)
    cross = st.tuples(st.just("cross"), number)
    url = st.tuples(st.just("url"), number)
    token = st.one_of(
        kw,
        hash_,
        cross,
        url,
        st.tuples(st.just("gh"), number),
        st.tuples(st.just("other"), st.sampled_from(OTHER_WORDS)),
        st.tuples(st.just("cjk")),
    )
    # Shapes that matter: "kw #n", two keywords on one line, a keyword in the
    # middle of a sentence, a keyword with a reference of another repository,
    # Japanese text glued to the keyword.
    tokens = st.one_of(
        st.lists(token, max_size=6),
        st.tuples(kw, hash_).map(list),
        st.tuples(kw, st.just(("hash", own)), kw, hash_).map(list),
        st.tuples(st.just(("other", "This")), st.just(("other", "also")), kw,
                  st.one_of(hash_, cross, url)).map(list),
        st.tuples(kw, st.one_of(st.just(("cross", own)), url)).map(list),
        st.tuples(st.just(("cjk",)), kw, hash_).map(list),
    )
    # A spelling for each token; only those of keywords are used.
    return st.tuples(tokens, st.lists(st.sampled_from(KEYWORDS), min_size=8, max_size=8))


# The own issue is 5 most of the time; 1 and 40 are the ends of the numbers used.
BODIES = st.one_of(
    *[st.tuples(st.just(own), st.lists(line_strategy(own), max_size=6)) for own in (5, 5, 5, 1, 40)]
)


class TestClosingRefs(unittest.TestCase):
    def _body(self, own, lines, separators=(" ", " ", "\t")):
        rendered = {}
        for tokens, words in lines:
            rendered[render_line(tokens, words, separators)] = tokens
        text = "\n".join(render_line(t, w, separators) for t, w in lines)
        return text, rendered

    def _output_lines(self, out):
        self.assertIn(FOOTER, out)
        main = out.rsplit(FOOTER, 1)[0]
        return [line.strip() for line in main.split("\n") if line.strip()]

    @SETTINGS
    @given(BODIES)
    def test_closes_only_own_issue_and_always_own(self, case):
        own, lines = case
        text, rendered = self._body(own, lines)
        out = build_pr_body(text, own, TRAILER)
        closed = []
        for line in self._output_lines(out):
            if line == f"Closes #{own}":
                closed.append(("here", own))
            else:
                self.assertIn(line, rendered, "an output line that was not in the input")
                closed.extend(closes_line(rendered[line]))
        self.assertTrue(closed, "the own issue must be closed")
        self.assertEqual(set(closed), {("here", own)}, f"closes more than the own issue: {out!r}")

    @SETTINGS
    @given(BODIES)
    def test_lines_kept_match_model(self, case):
        """Differential: a line stays when everything it closes is the own issue."""
        own, lines = case
        text, rendered = self._body(own, lines)
        out = build_pr_body(text, own, TRAILER)
        kept = [t for t, _ in lines if all(c == ("here", own) for c in closes_line(t))]
        expected = [render_line(t, w) for t, w in lines
                    if all(c == ("here", own) for c in closes_line(t))]
        expected = [line.strip() for line in expected if line.strip()]
        got = self._output_lines(out)
        # "Closes #own" is added only when no kept line starts with "kw #own".
        prefix = [] if has_own_close(own, kept) else [f"Closes #{own}"]
        self.assertEqual(got, prefix + expected)

    @SETTINGS
    @given(BODIES)
    def test_commit_message_closes_nothing(self, case):
        own, lines = case
        text, rendered = self._body(own, lines, SEPARATORS)
        out = drop_closing_lines(text, None)
        for line in out.split("\n"):
            if line.strip():
                self.assertEqual(closes_line(rendered[line.strip()]), [], line)

    @SETTINGS
    @given(st.text(alphabet=st.sampled_from(list("fixesclos #0123456789\n /:.,-")), max_size=60))
    def test_random_text_never_closes_another_issue(self, text):
        """Noise: whatever is left must not hold a keyword followed by another issue's number."""
        import re
        out = drop_closing_lines(text, 5)
        for line in out.split("\n"):
            for m in re.finditer(r"(?i)(?<![a-z0-9_])(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)(?![a-z0-9_])\s*:?\s*(#\s*(\d+))",
                                 line):
                self.assertEqual(int(m.group(2)), 5, line)

    # Past failures, kept as plain examples next to the generators.
    def test_known_counterexamples(self):
        for body in (
            "Fixes #5, fixes #6",
            "This also fixes #6",
            "Fixes octo/other#5",
            "Fixes https://github.com/octo/other/issues/6",
            "修正しましたfixes #6",
            "fixes #6",
        ):
            out = build_pr_body(body, 5, TRAILER)
            self.assertNotIn("6", out.split(FOOTER)[0], body)
            self.assertNotIn("other", out.split(FOOTER)[0], body)
            self.assertTrue(out.startswith("Closes #5"), body)


if __name__ == "__main__":
    unittest.main()
