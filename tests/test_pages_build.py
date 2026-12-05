"""GitHub Pages はこのリポジトリを Jekyll でビルドする。

Jekyll は Markdown と HTML の `{{ ... }}` を Liquid として読む。閉じられていない `{{`
があると、そのファイルを公開するかどうかにかかわらずビルドごと失敗する
(2026-12-01 から 12-05 まで、docs/ の計画書の 1 行でサイトが更新されなかった)。
"""
import os
import re
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Liquid がそのまま出力するブロック。中は変数として読まない。
RAW_BLOCK = re.compile(r"{%-?\s*raw\s*-?%}.*?{%-?\s*endraw\s*-?%}", re.S)


def unclosed_liquid(text):
    """`text` の行番号と、閉じられていない `{{` を含む行。

    Liquid が読むように読む: 変数は `{{` から次の `}}` までで、改行をまたぐ。
    `{% raw %}` ... `{% endraw %}` の中は変数ではない。
    """
    lines = text.splitlines()
    # raw ブロックを空にする。行は残すので、行番号は元のまま。
    read = RAW_BLOCK.sub(lambda block: "\n" * block.group().count("\n"), text)
    position = 0
    while (start := read.find("{{", position)) != -1:
        end = read.find("}}", start + 2)
        if end == -1:
            number = read.count("\n", 0, start) + 1
            return [(number, lines[number - 1].strip())]
        position = end + 2
    return []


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

    def test_what_liquid_accepts_is_not_reported(self):
        # 変数は改行をまたげる。`{% raw %}` の中は Liquid が読まず、`{{` を書ける。
        self.assertEqual(unclosed_liquid("title: {{\nsite.title\n}}\n"), [])
        self.assertEqual(unclosed_liquid("{% raw %}\n{{ そのまま }}\n{% endraw %}\n"), [])

    def test_an_unclosed_variable_is_reported_at_the_line_it_opens(self):
        self.assertEqual([number for number, _ in unclosed_liquid("a\n{{\nsite.title\n")], [2])
        # 行番号は raw ブロックの中の行も数えたまま
        self.assertEqual([number for number, _ in unclosed_liquid("{% raw %}\n{{ x }}\n{% endraw %}\n{{\n")], [4])
