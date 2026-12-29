# Language Versions per Repository

各リポジトリで利用している言語のバージョン一覧（2026-12-29 時点）。
バージョンは各リポジトリの `package.json` / `go.mod` / `pyproject.toml` 等の宣言値。
アーカイブ済みと非公開のリポジトリは載せない。

## TypeScript / Node

| Repository | TypeScript | Node (engines) | 備考 |
|---|---|---|---|
| [29cm-less-than-30](https://github.com/y-maeda1116/29cm-less-than-30) | typescript6@^6.0.2 | — | npmエイリアス構成 |
| [Weekly-Task-Board](https://github.com/y-maeda1116/Weekly-Task-Board) | ^7.1.2 | >=26.0.0 | |
| [cam-cheat-sheet](https://github.com/y-maeda1116/cam-cheat-sheet) | typescript6@6.0.3 | >=22.12.0 | npmエイリアス構成 |
| [divination-journal](https://github.com/y-maeda1116/divination-journal) | ~5.9.3 | — | |
| [go-shichi-go](https://github.com/y-maeda1116/go-shichi-go) | ^7.1.2 | — | |
| [habit-tracker-pwa](https://github.com/y-maeda1116/habit-tracker-pwa) | typescript6@^6.0.2 | >=24.0.0 | npmエイリアス構成 |
| [kuku19-master](https://github.com/y-maeda1116/kuku19-master) | ^7.1.2 | — | |
| [nihon-no-shiro](https://github.com/y-maeda1116/nihon-no-shiro) | typescript6@^6.0.2 | >=22.12.0 | npmエイリアス構成 |
| [pack-and-go](https://github.com/y-maeda1116/pack-and-go) | 7.1.2 | >=26 | |
| [sumida-stream-coffee](https://github.com/y-maeda1116/sumida-stream-coffee) | typescript6@^6.0.2 | ^22.12.0 \|\| ^24.0.0 \|\| >=26.0.0 | npmエイリアス構成 |
| [template-go-cross](https://github.com/y-maeda1116/template-go-cross) | ^5.0.0 | — | テンプレート (cmd/desktop/frontend) |
| [template-rust-cross](https://github.com/y-maeda1116/template-rust-cross) | ^7.1.2 | >=24 | テンプレート (apps/desktop) |
| [template-web-pwa](https://github.com/y-maeda1116/template-web-pwa) | ^6.0.2 | >=24 | テンプレート |
| [tokyo-hidden-transfers](https://github.com/y-maeda1116/tokyo-hidden-transfers) | ^7.1.2 | >=22.12 | |

### JavaScript (TypeScript なし)

| Repository | 備考 |
|---|---|
| [games](https://github.com/y-maeda1116/games) | Jest 30 / Playwright 1.65 |
| [Playful-Learning-Hub](https://github.com/y-maeda1116/Playful-Learning-Hub) | |
| [kaminarimon-lunch-map](https://github.com/y-maeda1116/kaminarimon-lunch-map) | |
| [math-training-kids](https://github.com/y-maeda1116/math-training-kids) | HTML/CSS/JS |

## Go

| Repository | go.mod |
|---|---|
| [bean-watcher](https://github.com/y-maeda1116/bean-watcher) | 1.26.4 |
| [discord-trans-helper](https://github.com/y-maeda1116/discord-trans-helper) | 1.26.0 |
| [divination-journal](https://github.com/y-maeda1116/divination-journal) | 1.26.1 (scripts/fetch-poe-data) |
| [jre-green-trip](https://github.com/y-maeda1116/jre-green-trip) | 1.26.1 (tools/sync) |
| [security-base](https://github.com/y-maeda1116/security-base) | 1.26.1 (tools/sync) |
| [template-go-cross](https://github.com/y-maeda1116/template-go-cross) | 1.27.4 |
| [template-scheduled-bot](https://github.com/y-maeda1116/template-scheduled-bot) | 1.27.4 |
| [tenki-fuku-bot](https://github.com/y-maeda1116/tenki-fuku-bot) | 1.26.0 |
| [toil-buster-cli](https://github.com/y-maeda1116/toil-buster-cli) | 1.27.5 |

## Python

| Repository | requires-python |
|---|---|
| [ops-ai-agent](https://github.com/y-maeda1116/ops-ai-agent) | >=3.13 |
| [python-template-base](https://github.com/y-maeda1116/python-template-base) | >=3.13 |
| [security-base](https://github.com/y-maeda1116/security-base) | >=3.13 |

## Rust

| Repository | rust-version | 備考 |
|---|---|---|
| [template-rust-cross](https://github.com/y-maeda1116/template-rust-cross) | 1.100 | edition 2024、toolchain は 1.100.1 |

## その他

| Repository | 言語 | 備考 |
|---|---|---|
| [terraform-aws-golden-path](https://github.com/y-maeda1116/terraform-aws-golden-path) | Terraform (HCL) | required_version >= 1.13 |
| [til](https://github.com/y-maeda1116/til) / [daily-growth-extractor](https://github.com/y-maeda1116/daily-growth-extractor) / [databricks-test](https://github.com/y-maeda1116/databricks-test) | (言語ファイルなし) | ドキュメント中心 |

## 集計

- **TypeScript**: 14 リポジトリ（TS 7.x: 6 / TS 6.x: 6 / TS 5.x: 2）
- **Go**: 9 リポジトリ（1.27 系: 3 / 1.26 系: 6）
- **Python**: 3 リポジトリ（すべて >=3.13 で統一）
- **Rust**: 1 リポジトリ
