"""GitHub Pages はこのリポジトリを Jekyll でビルドする。

Jekyll は Markdown と HTML の `{{ ... }}` を Liquid として読む。閉じられていない `{{`
があると、そのファイルを公開するかどうかにかかわらずビルドごと失敗する
(2026-12-01 から 12-05 まで、docs/ の計画書の 1 行でサイトが更新されなかった)。
"""
import os
import re
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 1 行の中で閉じられている変数。`${{ secrets.X }}` のように前後に文字があってもよい。
CLOSED_VARIABLE = re.compile(r"\{\{.*?\}\}")


def unclosed_liquid(text):
    """`text` の行番号と、閉じられていない `{{` を含む行。"""
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        rest = CLOSED_VARIABLE.sub("", line)
        if "{{" in rest:
            found.append((number, line.strip()))
    return found


class TestJekyllFindsNoUnclosedLiquid(unittest.TestCase):
    def test_markdown_and_html_files(self):
        # Jekyll はドットで始まるディレクトリ (.github など) を読まない。
        problems = []
        for dirpath, dirnames, filenames in os.walk(BASE_DIR):
            dirnames[:] = [name for name in dirnames if not name.startswith(".")]
            for name in filenames:
                if not name.endswith((".md", ".html")):
                    continue
                path = os.path.join(dirpath, name)
                with open(path, encoding="utf-8") as handle:
                    for number, line in unclosed_liquid(handle.read()):
                        problems.append(f"{os.path.relpath(path, BASE_DIR)}:{number}: {line[:90]}")
        self.assertEqual(problems, [], "閉じられていない `{{` があります (GitHub Pages のビルドが失敗します)")

    def test_what_counts_as_unclosed(self):
        self.assertEqual(unclosed_liquid("GH_TOKEN: ${{ secrets.X }}\n"), [])
        self.assertEqual(unclosed_liquid("`{{key}}` を埋める\n"), [])
        self.assertEqual([number for number, _ in unclosed_liquid("`{{key}}` を埋める。残った `{{` があれば\n")], [1])
