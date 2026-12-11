# hub-sweep 運用手順

毎日 9:00 に [hub-me](../README.md) の一覧のリポジトリを巡回し、open な issue に PR を作り、
CI が失敗している PR を直します。この Mac の launchd が起動します。**merge は必ず人が行います。**

設計は `docs/superpowers/specs/2026-11-29-hub-sweep-design.md` にあります。

## 1 回の巡回で起きること

1. **収集** — README の一覧と GitHub API から対象を決めます (モデルは使いません)
   - README の一覧に載せない (= 巡回しない) リポジトリは、`scripts/fetch_repo_status.py` の
     `EXCLUDED_REPOS` に書きます。翌日の一覧の更新 (Update Profile Cards) で外れます
   - issue: open のもののうち、本人 (`y-maeda1116`) が作成し、除外ラベル (`question` / `wontfix` / `invalid` / `duplicate` / `manual`)
     がなく、参照する open PR がなく、前回の自動 PR が merge されずに close されておらず、巡回が 2 回失敗していないもの。
     古い順に 3 件まで
   - 失敗 PR: 著人が `y-maeda1116` か `dependabot[bot]` で checks が失敗している open PR。
     古い順に 3 件まで (draft、fork からの PR、head ブランチが base や default ブランチと同じ PR は除く)
2. **再実行** — 失敗 PR の失敗ジョブを 1 回 re-run して待ちます。通れば flaky として記録するだけです。
   取り消されたジョブ (macOS の実行環境が割り当てられなかった、など) も先に re-run します
3. **エージェント** — 対象 1 件ごとに `cc-cloud -p` (モデル `glm-5.3-flash`) を別セッションで走らせます。
   作業ツリーでファイルを直し、テストを実行し、結果を JSON ファイルに書きます
   - エージェントに渡す issue / PR のコメントとレビューは、本人と Dependabot が書いたものだけです
     (公開リポジトリなので誰でも書き込めるため。省いた件数だけを伝えます)
4. **公開** — 「完了し、テストを実行した」という結果だけを、スクリプトが 1 commit にまとめて
   push し、PR を作ります (タイトルは `[auto] ` 始まり、本文に `Closes #番号`)
5. **報告** — hub-me の issue「自動巡回レポート (hub-sweep)」に 1 コメント書きます。
   対象がなかった日も 1 行書きます。巡回自体が失敗したときも失敗と書きます

1 日に 1 回までです。開始から 4 時間を超えたら、残りの対象は翌日へ回します。

## 前提を確認する

```sh
python3 scripts/hub_sweep/run.py doctor
```

Python、`gh` の認証、`cc-cloud`、git の user.name、作業領域、README の一覧、
エージェントの起動 (実際に 1 回応答させます)、LaunchAgent の登録を表示します。
全部が `[OK]` なら終了コード 0 です。

## 手動で実行する

hub-me の clone のルートから実行します (main と同じ版を使ってください)。

```sh
python3 scripts/hub_sweep/run.py run --dry-run              # 対象とレポート案を表示。何も書き込まない
python3 scripts/hub_sweep/run.py run --force                # 今日分を今すぐ実行する
python3 scripts/hub_sweep/run.py run --force --only リポジトリ名#番号   # その issue / PR だけ (--only は繰り返せる)
python3 scripts/hub_sweep/run.py run --force --no-wait-ci   # push 後の CI 待ち (最大 20 分) を省く
```

- `--force` がないときは、今日まだ実行していなければ 9:00 以降に実行します
- `--dry-run` と `--only` の指定ミスのときは、その日の「実行済み」の印を書きません。
  それ以外は巡回の開始時に印を書くので、同じ日に 2 回は走りません
- ログはファイルと stderr の両方に出ます (「今日は実行済み」のときも 1 行出ます)
- 終了コードは、0 (失敗した対象なし) / 1 (失敗した対象があるか、巡回自体が失敗) / 2 (`--only` の指定ミス)

## launchd に登録する

```sh
scripts/hub_sweep/launchd/install.sh --print       # 登録せずにジョブ定義を表示する
scripts/hub_sweep/launchd/install.sh               # 登録する
scripts/hub_sweep/launchd/install.sh --uninstall   # 登録を解除してジョブ定義を削除する
```

- ジョブ定義は `~/Library/LaunchAgents/com.y-maeda1116.hub-sweep.plist` です
- 登録先は launchd の `user` 領域 (`user/<uid>`) です。ssh でログインした shell から登録できます。
  画面セッションの `gui` 領域ではありません。そちらは ssh から操作できず (`125: Domain does not
  support specified action`)、画面のない Mac では誰もログインしないため存在しません
- ジョブ定義には `LimitLoadToSessionType` に `Background` を書きます。これがないと
  `~/Library/LaunchAgents` のファイルは画面セッション用とみなされ、`user` 領域への登録が
  `5: Input/output error` で失敗します (理由は launchd の記録にだけ出ます。`install.sh` が
  見方を表示します)
- **再起動したら `install.sh` をもう一度実行してください** (画面のある Mac も同じです)。ジョブは画面
  セッション用と指定してある (`LimitLoadToSessionType` = `Background`) ので、login で自動では
  読み込まれません。画面に誰もログインしていない Mac ではなおさらです。再起動後 (FileVault が有効なら
  ロック解除後) に ssh でログインし、`install.sh` を実行してください
  (`launchctl print user/$(id -u)/com.y-maeda1116.hub-sweep` で登録を確認できます)
- ジョブは毎回 hub-me を `~/.local/share/hub-sweep/repo` に clone し直してから `run.py run` を
  起動します (`origin/main` の最新版です。`~/project/hub-me` は使いません)。
  前日の clone は使い回しません。エージェントは利用者と同じ権限で動くので、
  `.git/` に hook や設定を置かれる可能性があり、翌朝の git コマンドがそれを実行しないようにするためです
  そのため **9:00 の巡回は、この変更が main に merge された後から始まります**
  (merge 前は「何もすることがない」と書いて終わります)
- **ジョブは 60 秒ごとに起動され、スクリプトが時刻と `state/last-run` を見て、9:00 以降でその日の
  巡回がまだのときだけ clone して巡回します** (9:00 から 1 分以内に始まります)。毎分の起動は
  何もせずに終わります。決まった時刻に起こす `StartCalendarInterval` は、このジョブを登録する
  `user` 領域では発火しませんでした (画面のない Mac で 2 日連続。同じ領域の `StartInterval`
  は発火しました)。そのため間隔起動にしています
- clone に失敗したとき (GitHub の障害、ディスクの空き領域など) は 5 分おきに 5 回まで試し、
  すべて失敗したらその日の巡回は走りません。`launchd.log` に「hub-sweep did not run today」と
  書かれ、レポート用 issue が既にあれば「巡回が失敗しました」を 1 コメント投稿します
  (issue がまだないときは投稿しません)。その日は `state/day-lost` に日付が書かれて終わりに
  なり、翌日の 9:00 から再開します。手動でやり直すときは `run.py run --force` です
- 登録した直後に launchd はジョブを 1 回起動します。今日まだ巡回していなかった場合は
  そこで巡回が走るので、**初回の登録時だけ今日を実行済みにして、最初の巡回は翌朝になります**。
  今すぐ試すときは手動実行を使ってください
- PATH は `install.sh` を実行した時点のものがジョブ定義に書き込まれます
  (`cc-cloud` のある `~/bin` を含む)。ツールの置き場所を変えたら登録し直してください

今すぐ 1 回起動するには:

```sh
launchctl kickstart -k user/$(id -u)/com.y-maeda1116.hub-sweep
```

9:00 の起動と同じ判定をします。今日分がまだのときだけ巡回し、9:00 前や今日もう巡回した
ときは何もせず終わります。時刻に関係なく今すぐ実行するには `run.py run --force` です。

## ログを見る

| 場所 | 中身 |
|---|---|
| `~/.local/share/hub-sweep/logs/launchd.log` | launchd が起動したときの出力 (レポート本文もここに出ます) |
| `~/.local/share/hub-sweep/logs/hub-sweep.log` | 巡回スクリプトのログ。エージェントがエラーで終わしたときの詳しい出力 |
| `~/.local/share/hub-sweep/runs/YYYY-MM-DD/<種別>-<リポジトリ>-<番号>/` | その対象の `prompt.md`、`context/` (issue や PR の本文、失敗ジョブのログ)、エージェントの `result.json` |
| `~/.local/share/hub-sweep/state/attempts/<リポジトリ>-<番号>` | その issue で巡回が失敗した回数 |
| `~/.local/share/hub-sweep/state/day-lost` | clone に失敗して巡回できなかった日の日付。その日はもう起動しません |

レポートの末尾にエージェントのセッション ID が載ります。`cc-cloud --resume <セッション ID>` で
その作業を引き継いで調べられます。

## 停止する・再開する

```sh
launchctl bootout user/$(id -u)/com.y-maeda1116.hub-sweep                                   # 一時停止
launchctl bootstrap user/$(id -u) ~/Library/LaunchAgents/com.y-maeda1116.hub-sweep.plist   # 再開
```

再開した瞬間にジョブが 1 回起動します (今日まだ巡回していなければ巡回します)。
完全にやめるときは `install.sh --uninstall` です。作業領域 `~/.local/share/hub-sweep/` は残ります。
launchd がジョブを解除したことを確認できたときだけジョブ定義を消します。確認できないとき
(解除に失敗した、このセッションから `user` 領域が見えない)、画面セッションの領域 (`gui`) に
古い版の登録が残っているときは、ジョブ定義を残して終了コード 1 で
終わるので、ssh でログインした shell からもう一度実行してください。

## 設定を変える

設定は `scripts/hub_sweep/config.py` の定数です。変更は hub-me への PR で行います
(9:00 の巡回は `origin/main` を使うため、merge するまで反映されません)。

| 定数 | 既定 | 意味 |
|---|---|---|
| `AGENT_MODEL` | `glm-5.3-flash` | エージェントのモデル |
| `ISSUE_CAP` / `PR_CAP` | 3 / 3 | 1 回に扱う issue と失敗 PR の上限 |
| `FIX_ATTEMPT_LIMIT` | 2 | 同じ PR に修正を push する回数の上限 |
| `ISSUE_ATTEMPT_LIMIT` | 2 | 同じ issue で巡回が失敗してよい回数の上限 |
| `EXCLUDE_LABELS` | `question` `wontfix` `invalid` `duplicate` `manual` | これらのラベルが付いた issue は対処外 |
| `AGENT_TIMEOUT_SECONDS` | issue 45 分 / PR 30 分 | エージェントの上限 |
| `SCHEDULE_HOUR` / `SCHEDULE_MINUTE` | 9:00 | 巡回を始める時刻。変えたら `install.sh` を実行し直す |
| `CHECK_INTERVAL_SECONDS` | 60 | launchd がジョブを起動する間隔。変えたら `install.sh` を実行し直す |

特定の issue を対処外にしたいときは、いずれかの除外ラベルを付けるか issue を close してください。
自動 PR を merge せずに close した issue は、翌日以降も対象外になります。

巡回がある issue で 2 回失敗したとき (エージェントが時間切れ・エラーで終了、PR にならなかった) は、
その issue は対象外になります。レポートの「対象外」に理由が出ます。
古い順に 3 件ずつ扱うため、この上限がないと、いつも失敗する issue 3 件で毎日の枠が埋まります。
もう一度試すときは、理由に書かれたファイル (`state/attempts/<リポジトリ>-<番号>`) を
`~/.local/share/hub-sweep/` から消してください。

## 守っていること

- merge、PR や issue の close、force push、main への直接 push はしません
- エージェントは GitHub に書き込めません。gh の認証情報、SSH の agent、git の設定、
  名前に token / secret / key を含む環境変数を渡さず、push や `gh pr` などのコマンドも拒みます。
  GitHub に書き込むのはスクリプトだけです
- エージェントが「完了した」と報告し、実行したテストが 1 つ以上あり、commit 題名が
  Conventional Commits の形式で、エージェントの実行が正常に終わったときだけ push します
  (「完了」と書いた後もターン数の上限まで作業を続けた結果は使いません)。
  `.env` や鍵ファイルなどが変更に含まれるときは中止します
- エージェントの書いた PR タイトル・PR 本文・レポートは、トークンらしき文字列をマスクし、
  `@mention` を無効化してから出します。commit メッセージや PR タイトルにトークンらしき文字列が
  あれば公開しません。`Co-authored-by` などの trailer と、issue を close する旨の行は落とします。
  PR が対象の issue 以外を close しないようにするためです。行の途中や 2 つ目のキーワード、
  別リポジトリの参照 (`owner/repo#番号`)、`GH-番号`、issue の URL も対象です
  (PR 本文では対象の issue だけを閉じる行は残し、commit メッセージではすべて落とします)。
  この規則は Lean で検証しています (private リポジトリ lean-proofs の HubMe/ClosingRefs.lean)
- 失敗 PR の修正は、その PR の head ブランチにだけ push します。ブランチ名が PR の base や
  リポジトリの default ブランチと同じときは push しません
- 巡回自身の git コマンドは hook を実行しません。push や commit の前に、bare クローンに
  hook や clone 時と違う設定 (`pushurl`、`core.fsmonitor` など) が無いかを確かめ、
  変わっていれば何も push せずクローンを作り直します。push 先はリポジトリの URL 直指定です。
  commit は bare クローンから作業ツリーのファイルだけを読んで作るので、エージェントが
  作業ツリーの `.git` を書き換えても影響を受けません
- `~/project` 配下の clone や作業ツリーには触りません。使うのは `~/.local/share/hub-sweep/` だけです

## できていないこと

- **エージェントは利用者の権限で動きます (sandbox なし)。** 普通の作業タブと同じで、
  ネットワークとファイルシステムに出られます。issue やコメントは誰でも書けるので、
  第三者が書いた内容にコマンドが書いてあれば、それを実行してしまう可能性はあります。
  指示書とコマンドの拒否で抑えていますが、外部へのデータ送信は防げません。
  第三者の issue を対象にしたくないときは、ラベルか `EXCLUDE_LABELS` で対処外にしてください
- **コマンドの拒否 (`guard.py`) は正規表現で、抜け道があります。** 引用で囲んだコマンドや
  `xargs` の後ろなど、命令の位置が読みにくい形は通り得ます。GitHub への書き込みは
  「認証情報を渡さない」ことで防いでおり、`guard.py` は道筋を外れたエージェントの抑止です。
  エージェントは利用者の home 以下も読めるので、`gh` の token ファイルを読むことまでは
  防げません (sandbox が必要)
- hook と設定の確認は、エージェントの終了後に 1 回行います。エージェントが残した別プロセスが
  その後で書き換える競合は防げません
- hub-me の PR には CI が走らないため、テストはローカルで実行します
  (`python3 -m unittest discover -s tests`)
- 除外ラベル `manual` は各リポジトリにまだありません。security-base の
  `gh-infra/y-maeda1116/repos.yaml` で作る必要があります (別作業)
