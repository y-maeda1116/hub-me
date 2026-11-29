# hub-sweep（毎日 9:00 の自動巡回）設計

## Overview

毎日 9:00 (JST) に `y-maeda1116/hub-me` の README 一覧に載っているリポジトリを巡回する。
open な issue があれば対応する PR を作り、CI が失敗している PR があれば原因を調べて修正する。
この Mac の launchd から起動し、merge は人が行う。

## Goals / Non-goals / Anti-goals

- **Goals**
  - タブやセッションを閉じても動き続けること
  - 毎回の実行結果（作った PR・直した PR・対応しなかったもの）が残ること
  - 対象がない日に費用が発生しないこと
- **Non-goals**
  - PR の merge、issue や PR の close
  - GitHub Actions での実行（後で乗り換えられる作りにするだけ）
  - 一覧外のリポジトリ（非公開リポジトリ、CI のないリポジトリ）
- **Anti-goals**
  - main への直接 push、force push
  - テストが通っていない変更や、中途半端な実装の PR を出すこと
  - `~/project` 配下の作業ツリーやローカルの clone に触ること

## Constraints

- hub-me への変更は PR を通す（main への直接 commit をしない）
- GitHub Actions を書く場合は security-base のルール（`uses:` の SHA ピン留め）に従う。今回は workflow を追加しない
- Python は 3.13 以上（hub-me の CI は 3.13、この Mac は 3.15）。標準ライブラリと `gh` CLI のみ使う

## Approaches

| 方式 | 結論 | 理由 |
|---|---|---|
| A. Claude Code の `CronCreate` | 採用しない | v2.1.326 に persistent 型がなく、セッションが終わると消える。再帰ジョブは 7 日で失効する |
| B. hub-me の GitHub Actions `schedule:` | 今回は見送り | Mac が不要な点は優れるが、このアカウントでは schedule が毎回 3〜12 時間遅れる。Z.ai の API key と全リポジトリに書ける PAT を secrets に置く必要がある |
| C. この Mac の launchd | **採用** | 9:00 JST にほぼ正確に動き、認証情報を新設しない。Mac はシステムスリープが無効な Mac mini |

## 決定事項（承認済み）

- **頻度**: 毎日 9:00 JST、1 回（土日含む）
- **リポジトリ**: README の `<!-- REPO_STATUS_TABLE -->` に載る全リポジトリ（2026-11-29 時点で 28 件）
- **issue**: 一覧内の open issue のうち、次を除くもの。1 回の上限は 3 件（古い順）
  - 参照する open PR があるもの
  - ラベルが `question` / `wontfix` / `invalid` / `duplicate` / `manual` のもの
- **失敗 PR**: 著者が `y-maeda1116` か `dependabot[bot]` で、checks が FAILURE の open PR。1 回の上限は 3 件
  - まず失敗したジョブを 1 回再実行し、通れば flaky として記録だけする
  - 再び失敗したら同じブランチに修正を push する。同じ PR の修正は 2 回まで
- **PR**: merge しない。通常 PR（draft ではない）で、タイトルの先頭に `[auto]`、本文に `Closes #番号` と実行したテスト結果を書く
- **報告**: hub-me にレポート用 issue を 1 つ作り、実行ごとに 1 コメント書く
- **マージは必ず人が行う**

## 設計

### 全体の流れ

```
launchd (毎日 9:00)
  └─ run.py run
       1. 収集        モデルを使わない。README の一覧と GitHub API から対象を決める
       2. 再実行      失敗 PR の失敗ジョブを 1 回 re-run して待つ（flaky の切り分け）
       3. エージェント 対象 1 件ごとに `cc-cloud -p` を別セッションで実行（ローカルでのみ作業）
       4. 公開        スクリプトが commit をまとめ、push して PR を作る。CI の結果を待つ
       5. 報告        レポート用 issue にコメントする
```

### エージェントはローカルでのみ作業する

無人実行するエージェントには外部への書き込みをさせない。push、PR 作成、コメント投稿、
再実行はすべてスクリプトが行う。エージェントは対象リポジトリの作業ツリーでファイルを
編集し、テストを実行し、結果を JSON ファイルに書くだけにする。

- 権限モードは作業タブと同じ `auto`
- MCP サーバーは読み込まない（`--strict-mcp-config`）
- 外部への書き込みコマンドは `settings.json` の `permissions.deny` と PreToolUse フック
  （`guard.py`）の両方で拒む
- ユーザーへの質問や承認待ちで止まらないよう、指示書（`prompt.md`）に明記する

### スクリプトが行う外部への操作

| 操作 | 条件 |
|---|---|
| `git push`（新ブランチ `auto/issue-<番号>-<slug>`） | エージェントが「完了」と報告し、テスト結果があるとき |
| `gh pr create` | 同上。タイトルは `[auto] ` で始める |
| `git push`（失敗 PR の既存ブランチ） | fast-forward のみ。修正回数が 2 回未満のとき |
| `gh run rerun --failed` | 同じ head commit に対して 1 回まで |
| `gh issue comment`（レポート用 issue） | 毎回。失敗したときも失敗と書く |

commit は対象ごとに 1 つにまとめ、trailer（`Hub-Sweep-Issue: <repo>#<n>`、
`Hub-Sweep-Fix: <repo>#<n>`）を付ける。修正回数は PR の commit に付いた trailer で数える。
commit 対象に `.env` や鍵ファイルなどが含まれる場合は中止して報告する。

### 配置

```
hub-me/
├── scripts/hub_sweep/        # 本体（この PR で追加）
│   ├── run.py                # CLI。run / doctor
│   ├── config.py             # 上限・ラベル・時刻などの設定
│   ├── gh.py                 # gh CLI の呼び出し
│   ├── repos.py              # README の一覧を解析する
│   ├── collect.py            # 対象を決める
│   ├── rerun.py              # flaky の切り分け
│   ├── git.py                # clone・作業ツリー・commit・push
│   ├── agent.py              # cc-cloud -p の実行と結果の読み取り
│   ├── prompt.md             # エージェントへの指示書
│   ├── settings.json         # エージェントに渡す権限設定とフック
│   ├── guard.py              # PreToolUse フック。外部への書き込みを拒む
│   ├── publish.py            # push と PR 作成、CI の結果待ち
│   ├── report.py             # レポートの組み立てと投稿
│   └── launchd/install.sh    # LaunchAgent の登録と削除
├── tests/test_hub_sweep_*.py
└── docs/HUB-SWEEP.md         # 運用手順

~/.local/share/hub-sweep/     # Mac 上の作業領域（HUB_SWEEP_HOME で変更可）
├── repo/                     # hub-me の clone。毎回 origin/main に合わせる
├── repos/<repo>.git          # 対象リポジトリの bare clone
├── work/<repo>/              # 対象ごとの作業ツリー
├── runs/YYYY-MM-DD/          # 収集結果・エージェントの入出力
├── state/                    # 当日の実行済み印、再実行の記録
└── logs/                     # launchd の出力
```

### launchd

- `~/Library/LaunchAgents/com.y-maeda1116.hub-sweep.plist`
- `StartCalendarInterval` は 9:00（Mac のローカル時刻）。`RunAtLoad` も有効にし、
  当日分がまだ実行されていなければ起動後に 1 回実行する（電源が切れていた日の補い）
- 毎回 `origin/main` の版を実行する。ローカルの `~/project/hub-me` は使わない
- 同時に 2 つ走らないようにファイルロックを取る

### 留意点

- hub-me の PR には CI が走らない（`profile-cards.yml` は push to main と schedule のみ）。
  テストはローカルで 3.13 と 3.15 の両方で実行してから PR を出す
- `manual` ラベルは各リポジトリにまだ存在しない。除外ラベルとして使うには
  security-base の `gh-infra/y-maeda1116/repos.yaml` への追加が必要（別作業）
- 9:00 の実行は PR が main に merge された後から有効になる
