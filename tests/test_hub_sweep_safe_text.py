"""Tests for hub_sweep safe_text module."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from hub_sweep.safe_text import PUBLIC_CAP, for_public


class TestForPublic(unittest.TestCase):
    def test_leaves_normal_text(self):
        text = "kanji-puzzle.js の未ガード require を直しました。#40 を閉じます。"
        self.assertEqual(for_public(text), text)

    def test_neutralizes_mentions(self):
        self.assertEqual(for_public("cc @y-maeda1116 please"), "cc `@y-maeda1116` please")
        self.assertEqual(for_public("already `@quoted` stays"), "already `@quoted` stays")

    def test_redacts_token_like_strings(self):
        for secret in (
            "ghp_" + "a" * 36,
            "github_pat_" + "b" * 30,
            "sk-" + "c" * 32,
            "AKIA" + "D" * 16,
            "xoxb-" + "e" * 24,
            "gho_" + "f" * 36,
            "ghe_" + "g" * 36,  # GitHub Enterprise
            "-----BEGIN RSA PRIVATE KEY-----",
        ):
            with self.subTest(secret=secret[:12]):
                self.assertEqual(for_public(f"token {secret} here"), "token *** here")

    def test_redacts_the_whole_private_key_block(self):
        # The marker alone left the key itself in the text.
        key = "-----BEGIN PRIVATE KEY-----\n" + "MIIEvQIBADANBgkqhkiG9w0BAQEFAA" * 4 + "\n-----END PRIVATE KEY-----\n"
        self.assertEqual(for_public(f"before\n{key}after"), "before\n***\nafter")

    def test_a_block_that_never_ends_goes_to_the_next_blank_line(self):
        key = "-----BEGIN RSA PRIVATE KEY-----\n" + "MIIEvQIBADANBgkqhkiG9w0BAQEFAA" * 4 + "\n"
        self.assertEqual(for_public(f"before\n{key}\nafter"), "before\n***\n\nafter")
        self.assertEqual(for_public(f"before\n{key}"), "before\n***")

    def test_collapses_whitespace(self):
        # Leading spaces survive: they carry markdown code blocks.
        self.assertEqual(for_public("a\n\n\n\nb  \n c"), "a\n\nb\n c")

    def test_caps_length(self):
        text = for_public("あ" * (PUBLIC_CAP + 100))
        self.assertEqual(len(text), len("…") + PUBLIC_CAP)
        self.assertTrue(text.endswith("…"))


if __name__ == "__main__":
    unittest.main()
