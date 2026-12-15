"""Property-based tests for the comment filter (context.py, _trusted).

The repositories are public, so anyone can comment. Only comments by the
owner and dependabot reach the agent. gh spells bots as "app/name" or
"name[bot]", so those spellings are accepted too, and nothing else is. The
property was checked separately on a model; here it runs on the implementation.
"""
import os
import sys
import unittest

from hypothesis import example, given, settings
from hypothesis import strategies as st

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep.config import TRUSTED_COMMENT_AUTHORS  # noqa: E402
from hub_sweep.context import _normalized, _trusted  # noqa: E402

SETTINGS = settings(max_examples=300, deadline=None, database=None)

NAMES = sorted(TRUSTED_COMMENT_AUTHORS)
PREFIXES = ["", "app/"]
SUFFIXES = ["", "[bot]"]


def spellings(name):
    """The accepted spellings of a trusted name, in lower case."""
    return {p + name + s for p in PREFIXES for s in SUFFIXES}


ACCEPTED = set().union(*(spellings(n.lower()) for n in NAMES))


def mixed_case(text, flips):
    return "".join(c.upper() if f else c for c, f in zip(text, flips + [False] * len(text)))


def node(login):
    return {"author": {"login": login}}


# Near misses around the trusted names, mixed with their accepted spellings.
NEAR = ["y-maeda1117", "y-maeda111", "y-maeda11166", "app/y-maeda1116-bot", "dependabot-preview[bot]",
        "dependabot-preview", "app/app/dependabot", "dependabot[bot][bot]", "dependabot[bot]x",
        "xdependabot", "app/", "[bot]", "app/[bot]", "", "Dependabot ", " dependabot", "dependabot\n",
        "y_maeda1116", "ydependabot", "app/y-maeda1116[bot]x", "APP/DEPENDABOT[BOT]"]
LOGINS = st.one_of(
    st.sampled_from(sorted(ACCEPTED) + NEAR),
    st.tuples(st.sampled_from(sorted(ACCEPTED)), st.lists(st.booleans(), max_size=30)).map(
        lambda t: mixed_case(t[0], t[1])),
    st.tuples(st.sampled_from(PREFIXES + ["app/", "App/"]), st.sampled_from(NAMES + ["x", "dependabot-x"]),
              st.sampled_from(SUFFIXES + ["[BOT]", "[bot]"])).map("".join),
    st.text(alphabet=st.sampled_from(list("abdeoptmy-1/[]ACDT")), max_size=24),
    st.text(max_size=12),
)


class TestTrustedComments(unittest.TestCase):
    @SETTINGS
    @given(LOGINS)
    def test_trusted_only_for_spellings_of_trusted_names(self, login):
        """Sound and complete: trusted exactly when the lower-case login is one of the spellings."""
        self.assertEqual(_trusted(node(login)), login.lower() in ACCEPTED, repr(login))

    @SETTINGS
    @given(LOGINS)
    def test_trusted_implies_a_trusted_name_underneath(self, login):
        if _trusted(node(login)):
            self.assertIn(_normalized(login), {n.lower() for n in NAMES})
            self.assertTrue(any(login.lower() in spellings(n.lower()) for n in NAMES))

    @SETTINGS
    @given(st.sampled_from(NAMES), st.sampled_from(PREFIXES), st.sampled_from(SUFFIXES),
           st.lists(st.booleans(), max_size=30))
    def test_every_spelling_is_trusted(self, name, prefix, suffix, flips):
        self.assertTrue(_trusted(node(prefix + mixed_case(name, flips) + suffix)))

    def test_missing_author_is_not_trusted(self):
        self.assertFalse(_trusted({}))
        self.assertFalse(_trusted({"author": None}))
        self.assertFalse(_trusted({"author": {"login": None}}))
        self.assertFalse(_trusted({"author": {}}))

    @SETTINGS
    @given(st.text(max_size=20))
    def test_normalized_is_lowercase_and_not_longer(self, login):
        """Normalizing lowercases and only strips."""
        once = _normalized(login)
        self.assertLessEqual(len(once), len(login))
        self.assertEqual(once, once.lower())


if __name__ == "__main__":
    unittest.main()
