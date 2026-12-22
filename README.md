# agent-relay

Claude Code の会話を区切りごとに新しく起こし、queue の項目を順に人の操作なしに進める放置ループと、その周りの道具。

## 入れる

    ./install.sh     # ~/.local/bin/agent-relay と ~/.agent-relay/{common.md,desk.*} をこの repo への symlink にする

要るもの：Claude Code（`claude`）・jq・zsh（レビューだけ Codex で回す場合は Codex CLI `codex` も）。新しい Mac では mac-setup の setup.sh が clone して流す。

## 置き場所

| 場所 | 中身 | git |
|---|---|---|
| `bin/agent-relay` | ループ本体・CLI（`start` / `stop` / `status` / `watch` / `unregister` / 従来フォアグラウンド起動） | 入れる |
| `bin/relay-service` | macOS `launchd`（`gui/<uid>`）バックグラウンド起動・監視・自動復旧・状態管理ヘルパー | 入れる |
| `bin/relay-notify`・`notifier/` | クリックで関連案件のダッシュボードへ戻る macOS 通知アプリ（`AgentRelayNotifier.app`）のビルド・送信ヘルパー | 入れる |
| `bin/relay-full-test` | バッテリー駆動のときだけ、全件テストなどをレーン間で1つずつ実行するラッパー（macOS） | 入れる |
| `bin/relay-review` | 独立 Codex レビューの実行・JSON 判定・別件バグ起票ヘルパー（`REVIEW_BACKEND=codex` 時） | 入れる |
| `bin/relay-advice` | 必要なときだけ Claude を1回呼び、queue の直し方の提案を検査して残すヘルパー（`QUEUE_ADVICE=1` 時） | 入れる |
| `bin/relay-queue-events` | キュー（`queue.md`）の変化を記録し、Mac の通知で知らせるヘルパー（下の「キューの変化の記録と通知」） | 入れる |
| `bin/trim-memory-index` | 引き継ぎの索引（毎回読み込まれる memory の MEMORY.md など）から、引き継ぎの行を新しい数件だけ残して外す | 入れる |
| `bin/memory-upkeep` | 区切りが終わるたびに本体が呼ぶ memory の手入れ（上の絞り込みと、決まった区切りの数ごとの棚卸しの項目） | 入れる |
| `common.md`・`desk.md`・`desk.py` | どの案件にも渡す共通の指示・窓口 | 入れる |
| `dashboard/` | 進み具合と時間・費用のダッシュボード（全案件で共通。`build.py <案件>`） | 入れる |
| `templates/` | 新しい案件の config・prompt.md・queue.md の見本 | 入れる |
| `~/.agent-relay/<案件>/` | 案件の設定・動いている状態・記録：config・prompt.md・queue.md・state・log・usage.tsv・回答・`dashboard.json`（画面の状態など）・`devlog.md`（節目の時間と費用）・案件だけの道具 | 入れない |

この repo には道具だけを入れ、案件の中身（会社の情報）と進みは入れない。案件が進んでもコミットは増えない。

## 使い方

### 回す・見る・止める

| コマンド | すること |
|---|---|
| `agent-relay` | 案件の一覧と状態 |
| `agent-relay <案件> start` | **推奨（macOS バックグラウンド起動）**。時刻・件数の上限なしで実行可能なキューを最後まで進め、起動確認（上限 30 秒）後に戻る。起動元の端末・IDE・Claude Code・Codex を閉じても同じログイン中は継続し、実行中は `caffeinate -i` でアイドルスリープのみ抑止（画面ロックは妨げない）。案件個別の起動スクリプト不要 |
| `agent-relay <案件> start --count 5` | バックグラウンド起動（最大 5 区切り）。消化数と条件を表示 |
| `agent-relay <案件> start --until 23:30` | バックグラウンド起動（ローカル 24 時間制の指定時刻以降は新規配布せず、実行中の区切りを終えて停止。`--count` と併用時は先に達した条件で停止） |
| `agent-relay <案件> status` | 状態（`RUNNING` / `WAITING` / `RECOVERING` / `STOPPED` / `DONE` / `UNKNOWN`）、取りまとめ・監視の生存、実行 ID、条件、開始・最終更新、復旧回数、次回試行時刻、停止理由、レーン別状況、保留件数、受信箱（`inbox/*.md`）の受付状況、次の作業を確認（`--json` で機械可読出力） |
| `agent-relay <案件> watch [N]` | レーンごとの今の区切りのログを、頭に `[N]` を付けて読みやすく追う（別の端末で。N でそのレーンだけ） |
| `agent-relay <案件> stop` | 停止要求を記録してすぐ戻る。新規配布と自動復旧を止め、実行中の区切りの後始末を終えて停止（待機中・復旧待ち中でも即時受理） |
| `agent-relay <案件> unregister` | 停止中の案件の `launchd` ジョブ登録（`gui/<uid>`）と `<案件>/service/launchd.plist` を解除 |
| `agent-relay dashboard-server install\|status\|uninstall\|run [--port 18790] [--name "Agent Relay"]` | LocalOps のメニューバー（「Web UI」）にリンクを出すための**読み取り専用**ローカルダッシュボード閲覧サーバー（`http://127.0.0.1:<ポート>`）。`~/Library/LaunchAgents/jp.agent-relay.dashboard.plist` に閲覧サーバー専用 plist のみ配置し、リレー本体の自動起動契約には干渉しない |
| `agent-relay notifier install\|status\|test\|uninstall` | クリック時に Script Editor ではなく関連案件のダッシュボードへ戻る macOS 通知アプリ（`~/.agent-relay/.notifier/AgentRelayNotifier.app`）を導入・確認・試験送信する（未導入時は従来の `osascript` にフォールバック） |
| `agent-relay <案件> [数]` | 従来のフォアグラウンド実行。数は区切りの上限（既定 6、`SKIP_ON_STOP` の既定は 0） |
| `agent-relay <案件> usage` | 区切りごとの時間・費用・トークン（queue の提案で Claude を呼んでいれば、その分も入れた費用の合計） |
| `agent-relay <案件> queue-edit begin\|end` | ロックと差分で安全に `queue.md` を直す（`begin` で `queue.md.edit` を作り、`end` で反映・マージ） |
| `agent-relay <案件> queue-edit insert --top "<行>"` / `--after Qnn "<行>"` | 「## 次にやる」の見出し直下または指定項目 `Qnn` の直下に1行を挿入（`begin → 挿入 → end` を一括実行。`--exclusive <名前\|Qnn\|All>`（複数可）・`--barrier`（`--exclusive All` と同じ）で印を付けられる。`Qnn` が「次にやる」になければ何も書かずに止める。`- Q? ...` で自動採番） |
| `agent-relay <案件> queue-check [--json]` | `queue.md` を最後まで配れるかを読むだけで調べる（下の「queue の整合性検査」） |
| `agent-relay <案件> lane-waits [--run <実行ID>\|--all] [--json]` | レーンの空き時間を理由別に、`[排他:All]` の項目ごとの待ちと合わせて出す（読むだけ。下の「レーンの空きと待ちの記録」） |
| `agent-relay <案件> queue-advice [--json]` / `show P1` / `accept\|reject P1 [メモ]` | Claude が出した queue の直し方の提案を見る・採否を記録する（`queue.md` は変えない。下の「queue の直し方の提案」） |
| `agent-relay <案件> desk` | Teams の自分あてメモを窓口にする（知らせる・`r ` で始まる指示を受ける。再開指示は共通の `start` 経路を使い、件数省略時は後方互換のため既定 6 区切り） |

#### バックグラウンド起動の運用手順（初回導入から登録解除まで）

```bash
# 1. 初回導入（何度実行しても安全。任意のホームを使う場合は AGENT_RELAY_HOME を指定）
./install.sh

# 2. 全件起動（件数・時刻の上限なし、個別項目の保留後は独立作業を継続）
agent-relay demo start

# 3. 条件付き起動（件数・時刻は単独または併用可。23時に翌1時を指定することも可）
agent-relay demo start --count 5
agent-relay demo start --until 23:30
agent-relay demo start --count 10 --until 01:00

# 4. 状態確認・ログ追跡
agent-relay demo status
agent-relay demo watch

# 5. 手動停止（新規配布と自動復旧を止め、実行中の区切りの後始末を待つ）
agent-relay demo stop

# 6. 異常時の確認と復旧（HOLD や復旧上限で止まった場合）
#    - 状態と停止理由・ログ場所を確認
agent-relay demo status
tail -n 50 ~/.agent-relay/demo/service/service.log
tail -n 50 ~/.agent-relay/demo/service/coordinator.log
#    - HOLD がある場合は ~/.agent-relay/demo/lanes/<N>/HOLD の手順で片付けたあと手動起動
agent-relay demo start

# 7. Mac の再起動・ログアウト後（自動では再開しない）
agent-relay demo status   # 「前回中断（別ログイン）・手動起動待ち」と途中状態を確認
agent-relay demo start    # 明示起動で途中レーンの引き継ぎ・後始末を含めて再開

# 8. launchd ジョブ登録の解除（停止中に実行）
agent-relay demo unregister
```

#### バックグラウンド起動（`start`）の採用値と動作契約

- **起動方式**：macOS `launchd` の現在ログイン中のユーザー領域（`gui/<uid>`）に、`launchctl bootstrap` と `kickstart` で案件別ジョブを動的登録して起動する。`~/Library/LaunchAgents/` などのログイン時自動読込領域には plist を置かず、無条件の `KeepAlive` も使わない。ログアウト・再起動後は利用者が明示的に `start` するまで再開しない。
- **既定の実行条件**：件数・時刻の上限なし、`SKIP_ON_STOP=1`（個別項目を保留後に独立作業を継続。3 回連続 STOP または HOLD で全体停止）。親シェルの古い `UNTIL` 環境変数は暗黙に引き継がない。
- **起動確認と重複防止**：案件別の `run.lock` で `start` と従来の直接起動を相互排他し、起動確認は最大 30 秒待つ。既に実行中なら条件変更や追加起動をせず現在の実行情報を返す。
- **異常終了時の自動復旧**：同一ログイン中に取りまとめが予期せず消失した場合のみ、残存レーン・作業ツリー・処理段階の安全確認を行ったうえで、**10 分間に最大 3 回（10 秒・30 秒・60 秒後）**まで元の件数上限・消化数・絶対期限を引き継いで自動復旧する。4 回目の異常終了または安全確認不能時は自動復旧を打ち切って通知・停止する。作業自体の失敗（`MAX_FAILS` / `BACKOFF_SEC`）とは別に数える。
- **終了理由の優先順位**：安全上の停止 → 手動停止 → 完了（`DONE`）→ 時刻到達 → 件数上限（例：5 件中 5 件目でキューが空なら `DONE` とし、同時達成条件も `run.json` に記録）。
- **更新途絶の検知**：ダッシュボード（`dashboard/now.py`・`dashboard/build.py`）はアクティブ状態の更新が **180 秒** を超えて途絶えると自動で `UNKNOWN（確認不能）` に切り替え、確定済みの `DONE` / `STOPPED` は経過時間だけで `UNKNOWN` にしない。

従来のフォアグラウンド実行で環境変数を渡す形も維持している：

    caffeinate -is env SKIP_ON_STOP=1 UNTIL=23:30 agent-relay <案件> 30

- `UNTIL=HH:MM`：その時刻を過ぎたら新しい区切りを始めない（従来起動のみ）
- `SKIP_ON_STOP=1`：止まった項目を「## 止めたもの（人が見る）」に移して次へ（3回続けば全体が止まる。`start` では既定 1、従来起動では既定 0）
- `IDLE_KILL=秒`：最後の結果のあと、会話のログも裏の作業も動かないまま抜けないとき、止めるまでの秒（既定 600）
- `IDLE_KILL_MAX=秒`：裏の作業が動いていても、会話のログがこの秒数進まなければ止める上限（既定 3600）

#### 裏に作業を残したまま抜けない会話の見張り（`bin/relay-watch`）

`claude -p` は、裏で動かしたコマンドが残っている間は終わらない。長いテストを待つ会話は待ち、終わらない待ちだけが残った会話は止める。`IDLE_KILL`・`IDLE_KILL_MAX` は環境変数でも案件の `config` でも変えられる（両方にあれば `config` が効く）。

- **動いているとみなすもの**：裏の作業のまとまりごとの CPU 時間（終わった子の分も含む）が1コアの 3% 以上か、`sh`・`sleep` など以外のプロセスの標準出力・標準エラーのファイルが伸びたとき。実測では `until`＋`sleep` のループが 1% 前後まで、テストが 8〜60%。ログか裏の作業が動くたびに `IDLE_KILL` を数え直す。Mac が眠っていた間は数えない。
- **止める範囲**：会話が起こした子孫。別のプロセスグループに移ったもの・親が先に消えたものも含む（会話が起こした常駐のビルドデーモンなども含む。ほかのレーンが共用していれば、そちらにも響く）。まず SIGTERM、10秒で残れば SIGKILL。PID は開始時刻と組で照らし、会話の子孫でないもの・ほかのレーンや案件のものは止めない。`agent-relay` 自体を Ctrl-C や SIGTERM で止めたときも同じ範囲を止める（効き始めるまで最大 `POLL_INTERVAL` 秒）。会話が自分で終わったときは何も止めない。
- **止めたあと**：`state` を書き終えていれば完了として扱う。書いていなければ、使用量の上限とは区別し、`BACKOFF_SEC` を待たずに続きから起こし直して、理由を通知と次の会話の指示に入れる。同じ項目で `MAX_FAILS` 回（既定 2）続けば止まり、`status` に理由が出る。
- **前の `IDLE_KILL` との違い**：前はログだけを見たので、`IDLE_KILL` を超えるテストを待つ会話も切っていた。そのために大きくしていた値は、既定へ戻してよい。大きいまま使っても、上限は `IDLE_KILL` より短くならない。
- **限界**：CPU をほとんど使わず出力もない作業（外部の応答待ち、`relay-full-test` のロック待ちなど）は動いていないとみなすので、長くかかるなら `IDLE_KILL` を延ばす。文字を出しながら待つ `python` などのループは `IDLE_KILL_MAX` まで残る。`/bin`・`/usr/bin` の実行ファイルは環境変数の印が読めず、見張りが見る前に親が消え、グループも分かれた孤児は見落とすことがある。

### テスト・ビルドの出力を再実行なしで読む（`bin/relay-check`）

出力の見直しのたびにテストやビルドを流し直さないための、言語非依存の軽量CLI（Python 3 標準ライブラリのみ）。

```
bin/relay-check run COMMAND [ARGS...]                       # シェルを通さず1回だけ実行。既定は毎回実行（再利用は下の lint の opt-in だけ）
bin/relay-check show [ID] [--tail N] [--grep PATTERN]       # 保存ログを読むだけ（何も実行しない）
```

- `run` は全文ログ（標準出力・エラー）と完了メタデータ（終了値・実時間・子CPU時間・案件/レーン・worktree・コミット・未コミット変更の有無）を `$RELAY_TMP/relay-check/<ID>/` に非公開（0700/0600）で残す。表示は最小：成功は `OK id=… exit=0 秒数` の1行だけ（約41文字）。成功でも警告があれば `warn=件数` と該当箇所（eslint 形式はファイル見出し＋行:列＋内容＋ルール。ANSI色は除去、`0 warnings`・`✖ N problems (… warnings)` 等の集計行は数えない、同じファイル・行・内容は `(×N)` にまとめ、別ファイルの同文は別扱い、最大5種類）を足す。失敗時は失敗らしい行を重複除去して最大6種類（各120字まで、超過は「ほかN種類を省略」）とIDを表示し、元の終了値を返す。ログは1行ずつ読み、巨大な行・大量行でもメモリを抑える。全文は `show` で読める（シグナルは 128+番号、起動できなければ 127/126）。コマンド・引数・パスは平文で保存せず、引数は識別用ダイジェストだけ。`RELAY_TMP` が無いと動かない（`/tmp` には書かない）。保存ルート `relay-check` がシンボリックリンクなら chmod・書き込み・子起動の前に拒否し、`meta.json.tmp` もリンクを辿らない。
- `show` は同じ案件・レーン・worktree の完了済みの実行だけを読む。ID省略は最新の完了済み（最新が未完了なら読まずに明示して止まる）。IDは先頭の一部でもよく、複数に当たれば候補を出して止まる。別 worktree・別項目（`RELAY_TMP` は項目ごとに空になる）・未完了・形式外のID・シンボリックリンクのログは拒否（終了値2）。`--grep` が0件なら終了値1。
- 表示文字数の実測（偽コマンド・`tests/test_relay_check.py` の Q53）：成功 135→42文字、警告つき成功（eslint 3件）135→195文字（変更前は警告を出さず見落とし）、重複30行＋別ファイル同文エラー＋長行の失敗 474→452文字（変更前は先頭8行が全部同じ行で別ファイルのエラーが落ちた）。電力は測っていない（不明）。
- 限界：警告判定は `warning` 語・eslint 形式・`〜Warning:` のヒューリスティック。標準出力と標準エラーは同じファイルに混ぜるため、行の順序は子プロセスのバッファ次第。ログは `RELAY_TMP` と一緒に消える。
- 計測メタ（Q71・Q72 以降の集計用）：`run` のメタに固定語の `kind`（test|build|lint|other。引数の文字列は残さない）、`cwd_id`（絶対位置）・`cwd_rel_id`（worktree からの相対位置）のダイジェスト、`input_state`（unset|match|failed|invalid|changed）、`input_id`（match のときだけ）、`judge_seconds`（入力判定にかかった秒）を足す。**既定は何も走査しない**（`input_state=unset`・0秒）。案件が `RELAY_CHECK_INPUT_ID_CMD`（agent-relay の config か環境。worktree で実行・英数字と `._:-` の128字まで・非秘密・30秒以内・コマンド本体は記録しない）を明示したときだけ、検証の前後に1回ずつ実行し、**両方成功して同じ値のときだけ `match`**。契約：その値は検証が読む入力（ソース・依存・設定・環境のうち結果に効くもの。例：それらを含むツリーのハッシュ）を完全に表すこと。失敗・形式違反・前後で変化・未設定は「不明」で、同じコミットだけで同一扱いにしない。`run` は常に検証を1回起動し、出口・要約（`OK id=… exit=0 秒数`）は変えない。限界：識別子が完全かどうかは案件側の責任。
- 履歴（Q71）：agent-relay は項目の開始時、work を空にする前に `relay-check archive <項目> <案件>/log/relay-check-history` を1回呼び、前の項目の完了済みの実行メタ（ホワイトリストの項目のみ・生の引数・パス・コマンドなし）を `<項目>.jsonl`（0600・フォルダ0700）へ追記する。ID単位で重複を除き、未完了は含めず、旧版の記録（計測項目なし）は `schema=1`、新しい記録は `schema=2` で区別する。失敗しても項目は止めない。限界：保存は「同じレーンで次の項目が始まるとき」なので、各レーンの最新項目は次の開始まで work に残る（集計は work も読む。Q76）。項目名の印は `<レーン>/relay_item`（work の外）。メタの値は固定形式だけ写す。`seconds` に判定時間は含まれず、`judge_seconds` は別。`kind` は先頭語と代表的なサブコマンドによるヒューリスティック（`./gradlew test`・`uv run pytest` 等は other）。入力判定コマンドは別セッションで新規に起動し30秒で孫ごと停止する。
- 計測の採否基準：合成入力で 一致・不明（未設定/失敗/形式違反/変更）・別worktree/cwd・旧版互換 を区別でき、検証の起動数が増えないこと。`bin/relay-check run python3 -I tests/test_relay_check_meta.py`（スタブ・一時領域のみ）。電力は測っていない（不明）。
- 処理効率の集計（Q72・`bin/relay-efficiency update <案件>/log`）：ローカルだけ・常駐も AI 起動も自動介入もしない。`refresh_dashboard`（区切り終了時など）の中で build.py の前に1回走り、`<案件>/log/efficiency/summary.json`（数と秒と差分判定用の印だけ・0600）を更新する。入力は上の `relay-check-history/<Q>.jsonl` と、検証の `verify-L*/*.meta`（`item=` があれば項目に結ぶ。無い旧記録は項目「?」）。各レーンの最新項目はまだ履歴にないので、`<案件>/lanes/<N>/work/relay-check` の完了済み実行も読む（Q76。項目名は `lanes/<N>/relay_item`。写す項目と値の検査は archive と共通。読むだけで履歴には書かず、保存済みと同じIDは1回）。新規分だけ：項目ファイルの（サイズ, 更新時刻）と work の未保存分（毎回読む）が同じなら履歴は読まず、変わった項目だけ全体から数え直して置き換える（足し込まない＝二重集計なし）。検証の記録は数えた印にあるものを読まない。flock と一時ファイル→置き換えで並列でも安全。dashboard は `dashboard/efficiency_view.py` が summary.json を読むだけ（項目・件数・秒数）。区別する3種：**全体再試行**（検証コマンド全体の2回目以降の試行）、**同一条件の反復**（同じ項目・worktree・cwd・コマンド・revision・前後で一致した入力IDの relay-check 実行の2回目以降。入力IDなし・旧履歴は「判定不能」で、同じ revision だけでは数えない）、**ビルド失敗後のテスト候補**（同じ worktree・cwd で直前のビルドが失敗し、revision が同じで双方未コミット変更なし、または入力IDが一致のテスト。それ以外は判定不能。目的や依存は不明なので候補どまり）。秒は実際に使った時間で、**節約した秒は別で常に未測定**（起動を省くのは lint の再利用だけで、件数を示す）。記録なし（集計がない／対象がない）・判定不能・0件は別の表示。限界：最新項目は集計が走った時点で終わっている実行まで（実行中は数えない）。`relay_item` がないレーン（古い agent-relay のループ）の work は読まない／履歴への保存に失敗した項目は、work が空になると集計から消える／検証の項目別は `item=` のある新しい記録だけ／電力は測っていない（不明）。テスト：`bin/relay-check run python3 -I tests/test_relay_efficiency.py`（合成データ・一時領域のみ。既知値・旧履歴・欠損・二重集計・並列・新規分だけ読む・生の値を出さない）。実測（150項目×60行、スタブ）：初回0.07秒、2回目は履歴を読まず0.00秒。
- 実測（`tests/test_relay_check.py`・模擬の Q03 相当の失敗）：出力確認のたびに直接再実行すると起動2回、`run`＋`show`2回だと起動1回。終了値は保持。修正後の `run` は必ず起動する。電力は測っていない（不明）。

#### lint の成功結果の再利用（Q74・案件ごとの opt-in・既定は無効）

案件の config に次の2つを書いたときの、**引数なしの `npm run lint` だけ**が対象（`npm run lint -- …`・`pnpm lint`・テスト・ビルドは毎回実行）。

```sh
RELAY_CHECK_INPUT_ID_CMD='./scripts/lint-input-id.sh'   # ソース・lint 設定・依存まで含む完全な入力を表す短いIDを出す
RELAY_CHECK_LINT_REUSE=1                                # lint（pre/post スクリプト含む）に副作用がないと保証する
```

```console
$ relay-check run npm run lint     # 1回目：実行
OK id=20261222T010000Z-1a2b3c exit=0 8.2s warn=1
$ relay-check run npm run lint     # 条件が同じ2回目：起動しない（警告の表示・show・終了値は同じ）
OK id=20261222T010100Z-4d5e6f exit=0 0.0s reused=20261222T010000Z-1a2b3c warn=1
$ RELAY_CHECK_LINT_REUSE=0 relay-check run npm run lint   # 必ず実行したいとき
```

- 再利用する条件（すべて）：直近の同じ lint（同じ cwd）が正常終了／同じ項目（`<レーン>/relay_item`）・案件・レーン・worktree・cwd・HEAD・`git diff HEAD` と未追跡ファイルの内容・入力ID（直近の実行は前後で一致）と生成コマンド・`package.json`・ロックファイルと `node_modules/.package-lock.json`・`.npmrc`・npm と node の実体と `node --version`・環境変数（`_`・`SHLVL`・`OLDPWD`・`PWD` 以外）・コマンド／記録と保存ログが非公開の通常ファイルで、ダイジェストが一致し、失敗らしい行がない。
- 実行する（不明に倒す）：直近が失敗・中断・実行中（並行実行で後から失敗したものも含む）、submodule がある、読めない記録がある、項目や依存が分からない、lint・prelint・postlint に `--fix`、実行で作業ツリーが変わった、など。
- 記録：再利用した回もログと記録を1つ作り（`reused_from` が元の実行ID）、履歴と処理効率の集計では実行に数えず「起動せず再利用 N件（判定秒）」で示す。
- 限界：`node_modules` 内を手で書き換えた変化と、git が無視するファイル・worktree の外の入力は、入力IDが含めないと分からない。`relay-check` を通さない lint の失敗は記録に残らない。`.npmrc` 以外の npm 設定ファイル（グローバルの `etc/npmrc`・`NPM_CONFIG_USERCONFIG` の指す先）の中身は比べない。成功ログでもファイル名などに `Error` 等を含む行があると再利用しない（実行する）。ダイジェストは破損・書き換えの検出用で、同じユーザーが意図して作り直した記録は見抜けない。呼び出しごとに変わる環境変数がある環境では再利用されない（実行する）。

#### 効果検証（Q75・合成fixture）

再現：`bin/relay-check run python3 -I tests/test_efficiency_effect.py` のあと `bin/relay-check show --tail 8`。偽 npm と小さな Python 工程だけで、1起動に 0.3 秒の合成の待ちを入れている。2026-12-22 に同じ機械で2回測った値（時間は幅）：

| 条件 | 起動数 | 所要時間 | 判定時間 | 入力IDコマンド |
|---|---|---|---|---|
| lint 10回・従来（opt-in なし） | 10 | 4.62〜4.64秒 | 0 | 0回 |
| lint 10回・計測のみ（入力IDだけ） | 10 | 5.08〜5.10秒 | 0.43〜0.45秒 | 18回 |
| lint 10回・再利用 | 7 | 4.40〜4.42秒 | 0.86秒 | 15回 |
| 検証（DB 相当・backend・front、front が1回失敗）・従来 | 6 | 2.20〜2.21秒 | 0 | — |
| 同・再利用 | 5 | 2.01〜2.05秒 | 0.16〜0.17秒 | — |

- 結果は一致：lint 10回の終了値・要約・`show` の本文、検証の終了値・試行ごとの終了値・取り込みは従来と同じ。lint は同じ入力の反復だけを省き、入力の変更・直近の失敗・入力不明（同じ内容の成功の直後でも）では起動した。DB 相当は毎回起動した。集計は、反復を計測のみで5件、再利用で2件（失敗の流し直しと、失敗をはさんだ後の実行）と数え、入力IDなしは10件とも判定不能にした。
- 採否：採用（どちらも既定は無効の opt-in のまま）。起動数は減る。時間の得は小さい：lint は10回分の判定合計を省いた3回で割ると約0.29秒で、省く工程がこれより短いと得にならない。入力IDだけを設定すると起動は減らず時間が増える（集計で反復を見たい間だけ使う）。
- 判定時間の範囲：lint は実行後の確認も含む。検証の工程（`run_steps`）の値は実行前の判定だけで、実行後の再確認は入らない（所要時間には入る）。
- 適用条件：入力を完全に表す入力ID（lint）・`inputs`（工程）を案件が保証できる／副作用がない（DB などには `reuse` を付けない）／省く工程が判定より十分長い／lint の再利用と履歴の保存には `<レーン>/relay_item` が要る（Q71 より前に起動した agent-relay のループは起動し直す）。
- 測っていないもの：実案件の所要時間と削減量、電力（いずれも不明）。

#### 出力の直接パイプを起動前に止める hook（`bin/relay-check-hook`・案件ごとの opt-in）

Claude Code の PreToolUse(Bash) hook。テスト・ビルドの出力を `tail`/`head`/`grep`/`sed`/`awk` 等へ直接パイプする呼び出し（例：`python3 -I tests/test_x.py 2>&1 | tail`）と、`relay-check run` の出力の切り捨てを、実行前に拒否して `run` と `show` を案内する。

- 有効化：案件の `config` に `RELAY_CHECK_HOOK=1`（または環境変数）。**既定は無効**で、無効なら起動引数も PATH も変わらない。有効にするのは監督・人が行う。
- 有効時、agent-relay は**実装・修正の claude 起動だけ**（初回・VERIFY 失敗の起こし直し・Codex 指摘の修正）に `--settings $RELAY_TMP/relay-check-hook.json`（この hook だけを足す。既存の settings・hook とは共存）を付け、PATH 先頭に `bin` を足し、区切りの指示に `relay-check` の使い方を1行足す。レビュー等の起動と CLI の設定ファイルは変えない。
- 拒否：パイプの前段が、`python/python3` の `tests/test_*.py`・`-m unittest|pytest`、`pytest`、`dotnet build|test`、`npm|pnpm|yarn test|run build` 等、**`npm run lint`（`run-script`・`pnpm lint`・`yarn lint`・`run lint` を含む）、`npx|pnpx|bunx|pnpm|yarn [exec|dlx] vitest run`、`vitest run`**、または `relay-check run`、かつ後段が `tail head grep egrep fgrep rg ag ack sed awk cut wc less more`。`2>&1`・`|&`・`&&`/`;` の複合・`( )`・`timeout`/`env`/環境変数付き・`bash -c "…"` の中も見る。
- 許可：`relay-check show`（`| grep` 等も可）、既存ログ（`tail out.log`）の検索、パイプ無しの実行、リダイレクトだけの実行、無関係なコマンド、引用符の中・ヒアドキュメント・コメントの文字列、修正後の `relay-check run` の再実行。
- 限界：シェルの完全な解釈はしない（`$(…)`・変数展開・`eval`・括弧内の `;` をまたぐパイプは見ない。`{ …; } | tail`・`for/while … do … | tail`・`timeout -k 5 60`・`nice -n 10`・`npm --prefix d test`・`npm exec vitest run`・`yarn run vitest run`・`vitest --run`・`pnpm --filter web lint`・`yarn workspace web lint`・`npm run test:unit`・`python3 -W error tests/…` は取りこぼす。逆に、ファイルへ出した後の `| tail` や `tee x | tail` は拒否する）。解釈できない入力は拒否せず許す。上記以外のコマンド（`make test` 等）は対象外。hook は出力を絞るパイプを止めるだけで、`run` を使わない直接実行そのものは止めない。
- lint・vitest（Q37）：実運用の履歴で `npm run lint 2>&1 | tail -4` のあと警告確認に `… | grep -B3 warning` で同じ lint を2回起動していたため、同じ拒否の対象に足した。eslint の警告は成功時（終了値0）も保存ログに残るので、`relay-check run npm run lint` を1回だけ実行し、`relay-check show ID --grep warning` / `--tail N` で読む（拒否の文言もこれを案内する）。`npm run lint:fix`・`npx vitest`（watch）・`npx prettier` 等は対象外。ログは同じ worktree・同じ項目の完了済みの実行だけを読み、別 worktree のキャッシュは流用しない。実測（`tests/test_relay_check_hook.py` の偽 npm・警告1行を出して成功）：直接2回で起動2、`run`＋`show --grep warning` で起動1（警告行を回収、終了値0）。失敗時は終了値2を保ち、修正後の `run` は必ず起動する。電力は測っていない（不明）。
- テスト：`bin/relay-check run python3 -I tests/test_relay_check_hook.py`（模擬入力・関数の取り出しのみ。claude は起動しない）。Q03 の実例（`… | tail`）の拒否と、許可例の誤拒否なしを含む。

### バッテリー駆動時だけ全件テストをレーン間で1つずつ流す（`bin/relay-full-test`）

```
bin/relay-full-test --lock PATH -- COMMAND [ARGS...]    # シェルを通さず COMMAND を実行する
```

- 給電の判定は `ioreg -rn AppleSmartBattery` の `ExternalConnected` を開始時に1回読む。`No` のときだけ PATH を排他ロック（flock）し、同じ PATH の実行が終わるまで待つ。**給電中・不明（ioreg の失敗、項目がない、バッテリーのない Mac など）は何もせず従来どおり実行する**（COMMAND に置き換わる）。
- 結果の共有やテストの省略はしない。待った実行も COMMAND を最初から実行する。標準入出力と終了値はそのまま（起動できなければ 127/126、引数やロックの誤りは実行せず 2）。待つときだけ標準エラーに「待ちます」「N秒待って開始します」を出す。
- PATH はレーン間で共通の、worktree の外の場所にする。親フォルダは先に作る。ファイルは中身を使わず、消さない。
- 中断：待っている間の Ctrl-C・TERM・HUP は COMMAND を起動せずに終わる。実行中の停止は子と子孫に渡し、10秒（`RELAY_FULL_TEST_GRACE` 秒）で終わらないか、1秒以上あけて2回目が来たら SIGKILL する。子孫が終わったのを確かめてロックを放す（SIGKILL でも終わらなければ5秒で知らせて放す）。COMMAND が自分で終わった・落ちた場合はすぐ放し、裏に残したプロセスは止めない（常駐のビルドサーバーがロックを握り続けないように、ロックは子に継がせない）。
- 限界：このラッパー自体を SIGKILL するとロックは外れ、子が残れば次の実行と重なる。停止を扱う前に親が終わって切り離された子孫は追えず、ロックが先に外れうる（Ctrl-C や `kill -- -PGID` などグループ全体への停止で、直接の子が先に終わる場合を含む）。グループ全体への停止では、子は同じ信号を2回受けることがある（2回目を強制終了と扱うランナーは後片付けを省きうる）。給電状態は開始時にだけ見る（待っている間につないでも順番を待つ。給電中に始めた実行はロックを持たないので、電源を抜いた直後は重なりうる）。同じ PATH で入れ子にすると自分を待ち続ける。電力は測っていない（不明）。

運用例（案件への組み込みは案件ごとに行う）：**実装中は対象のテストだけ → 独立レビューの指摘を反映 → コミット前に全件を1回**。全件だけをこのラッパーに通す。

```sh
relay-check run python3 -I tests/test_target.py      # 変更中：対象のテストだけ（待たない）
# …独立レビュー → 指摘を反映…
relay-check run /path/to/agent-relay/bin/relay-full-test \
  --lock "${AGENT_RELAY_HOME:-$HOME/.agent-relay}/${RELAY_NAME:?}/full-test.lock" -- npm test    # コミット前：全件
```

- `relay-check run` と併用するときはこの順（`relay-check` が外）。記録の秒数には待ち時間が含まれ、`kind` は `other` になる。`relay-check-hook` はラッパーの中のコマンドを見ないので、`relay-check run` を付けない直接パイプは拒否されない。
- バッテリー駆動では待ち時間が長くなりうる。呼び出し側のタイムアウトに余裕を持たせるか、裏で実行する。
- テスト：`bin/relay-check run python3 -I tests/test_relay_full_test.py`（偽の ioreg・スタブ・一時領域のみ）。

### queue.md の積み方

1行＝1項目＝1会話。一番上が次の区切り。くわしい決まりは各案件の `queue.md` 冒頭の「## 書き方」（見本は `templates/queue.md`）。

    - Q12 S11 の残り（稼働上限・主な所属）を作る            … 既定のモデル（config の MODEL）
    - Q37 [Opus] 機能の権限の作り。大きければ分ける          … Opus で回る
    - Q45 [Opus] [要承認] [排他:All] 権限設計の計画を plans/Q45.md に  … 書いたら STOP して人を待つ
    - Q52 [排他:マイグレーション] 受注テーブルに列を足す     … 同じ名前どうしは並べず順を守る（config の EXCLUSIVE_GROUPS に一覧）
    - Q53 [排他:Q50] 共通画面の枠を大きく直す                … Q50 と同時に回さない（順不同・片側に書けば両方に効く）
    - Q54 [排他:All] ヒアリング回答の反映                    … ほかと一切並べず順番も越えさせない
    - Q55 [レビュー:codex] 認可チェックと権限境界の実装      … この項目だけレビューを Codex で回す（[レビュー:claude] で逆も可能）

- 番号は「次の番号」から振り、振り直さない。並べ替えは行を動かすだけ
- 終わった項目は区切りの会話が「## 済んだもの」に移し、コミット・仮で決めたこと・人に聞くことの番号を書く（問いそのものは案件の置き場所と decisions.md）
- 「## 触らないもの」：人の答えが要るので手を付けないもの。区切りの会話は暫定案で避けて進める
- モデルを後から変える：`<案件>/models` に `Q12 opus` と1行（[Opus] より優先。Teams から `r Q12 opus` でも書ける）
- レビューだけ Codex（`codex exec`）にする：項目に `[レビュー:codex]` / `[レビュー:claude]`、起動時の環境変数 `REVIEW_BACKEND=codex`、または `config` で切り替える（くわしくは下の「レビューだけ Codex（`codex exec`）で回す」）
- 並べてよいかの印：同じ種類どうしだけ避けるなら `[排他:名前]`（名前は config の `EXCLUSIVE_GROUPS`）、特定の項目とだけ避けるなら `[排他:Qnn]`（1行に複数可）、全部と避け順番も越えさせないなら `[排他:All]`（`All` は予約名で `EXCLUSIVE_GROUPS` 不要。旧 `[仕切り]` も移行互換として同じ意味で読む）。一覧にない名前・ない Q 番号を書いた行は配らずに通知する
- 回っている間に `queue.md` へ項目を1行足すときは `agent-relay <案件> queue-edit insert --top "<行>"` または `--after Qnn "<行>"` を使う（`--exclusive <名前|Qnn|All>`・`--barrier` を付けられる。`- Q? ...` で「次の番号」から自動採番。`--after Qnn` は「## 次にやる」の中だけを探し、既に済んだ項目への誤挿入を防ぐ）。複数箇所をまとめて直すときは `queue-edit begin` → `queue.md.edit` を編集 → `queue-edit end` を使う

### queue の整合性検査（`queue-check`）

配分と同じ選定規則（`bin/relay-ops` の `select_next`）で、順に配った場合を試算する。何も書かず、直しもしない（ロックも取らないので、書き換えの最中に流した結果は流し直す）。

- 異常（`issues`）：依存の循環、番号の重複、存在しない依存先、不正な排他の印、仕切り（`[排他:All]` 等）や同名排他の順をまたぐ逆依存（間接を含む）、`[最後]` との待ち合い。Q番号・原因・直し方を出す。直し方の並べ替え案は、試算で解消するものだけ
- 保留（`held`）：「止めたもの」やレーンの HOLD を待っているだけのもの。異常とは数えない
- 実行中の項目は成功する前提。存在しない依存先は、次の番号より前なら「注意」（整理して消した済みの項目かもしれない）
- 終了コード：0＝異常なし（保留・注意はあってもよい）、1＝異常あり、2＝判定できない
- 規則を変えるときは `select_next` と、原因の説明に使う `_wait_edges` を一緒に直す

### 配れないときの診断

配分（`select-item`）のたびに同じ検査を通すので、`queue.md` を直接編集して生じた矛盾もそこで見つかる（自動復旧はしない）。

- 番号の重複と、未発行の番号（次の番号以降）への依存がある項目は配らない。仕切りがそうなら下も配らない。実行中の区切りは中断しない
- 異常があると、止まる項目・依存先・間の排他All の番号・直し方を、通知（同じ内容は1回）・停止理由・`status`（`--json` は `queue_diagnosis`）・dashboard に出す。空きレーンの注意（`[排他:All] の下に配れる区切り…`）とは別の表示
- 出すのは番号と固定の文だけ。項目の本文や排他の印に書いた文字は出さない
- 保留（止めたもの・HOLD）を待つだけで配れないときは、停止理由に何を待つかを出す（異常の表示はしない）

### 更新時の整合性の保護

`queue.md` の項目を増やす・直す経路（区切りの後始末 `finish-lane`（inbox の回を含む）・`queue-edit insert` / `end`（マージ後）・memory の棚卸しの追加）は、書き込む直前にロックの中で更新前後を `queue-check` の規則で比べ、新しく増える異常（重複・循環・仕切りや同名排他をまたぐ逆依存・未発行の番号への依存・`[最後]` との待ち合い）だけを止める。元からある異常や保留は、無関係な更新を妨げない。不正な排他の印はその項目が配られないだけなので止めない。

- `finish-lane`：`new.md` と `notes.md` を両方反映したあと、今回足した項目だけを動かせば解消する逆依存は、依存順で必要な項目の直前に入れる（既存の行の順・印は変えない）
- それでも異常なら、完了の記録は残し、追加と追記の案を `<案件>/rejected/` に退避して通知する。追加の項目は「止めたもの」に置き、前提や印を足すはずだった項目と、置き換え先が保留になった取り消しの対象も、反映していない追記を添えて「止めたもの」へ移す（実行中の項目は触らない）。同じ回の追加は、無関係に見えるものもまとめて保留する。直して「次にやる」へ戻すのは人
- `queue-edit end` は `queue.md` を変えず `queue.md.edit` を残す。`insert` は行を `rejected/` に残し、番号は進めない
- `queue.md` を直接編集した場合はここを通らない。更新経路を足すときは `bin/relay-ops` の `new_errors` を通す

### キューの並べ替え最適化（`queue-optimize`）

```sh
agent-relay <案件> queue-optimize            # 見るだけ（--dry-run と同じ。何も書かない）
agent-relay <案件> queue-optimize --apply    # ロックを取り、最新の queue.md とレーンで計算し直して反映
```

「次にやる」の行を並べ替えて、配分の段数（全部の区切りが同じ時間で終わると仮定した時間の段数）を減らせるかを `select_next` で試算する。出すのは、前後の段数・平均と最大の並列度・段ごとに配る番号・変更後の順・位置が変わる項目（項目の本文は出さない）。同じ時間・全部成功という仮定の見込みで、実際の短縮は保証しない。レーン数は config の `LANES`。自動では実行されない（止まった queue の自動復旧・自動並べ替えもしない）。

- 変えるのは行の順だけ。本文・番号・印・依存・「次にやる」の外は変えない
- 越えさせない境界：`[排他:All]`・`[仕切り]`・`[要承認]`・`[最後]`・inbox・実行中や HOLD の行・番号のない行・コメントなど項目でない行と空行（コメントや続きの行の前の項目と、字下げのないコメント等の後ろの項目も動かさない）
- 同じ `[排他:名前]` どうしと、「Qnn のあと」の組は前後を保つ。`[排他:Qnn]` は順不同なので、前後が入れ替わることがある（同時には配られない）
- 反映するのは、到達できる項目が同じ（保留が残る場合・片付いた場合の両方）で、段数がどちらも増えず、少なくとも一方が減るときだけ
- 終了コード：0＝反映・プレビュー・改善なし、1＝queue に異常がある、2＝判定できない（読めない・CRLF・シンボリックリンク・コメント内の項目やコードの囲み）、3＝競合（`queue.md.edit` がある・計算の間に queue かレーンが変わった）。0 以外では `queue.md` を変えない
- 限界：探し方は打ち切りあり（試す並びは最大 400、項目が多いと減らす）で、最短とは限らない。`--apply` は計算の間ロックを持ち、配分と後始末が待つ（合成データの実測：30件で約3秒、120件で約9秒、300件で約27秒。3レーン）。HOLD 中の見込みは、ほかのレーンが回り続けるとした場合のもの。順番の意図を「Qnn のあと」や排他の印で書いていない項目は入れ替わることがあるので、`--apply` の前にプレビューの順を見る。ロックを取らない直接の編集は、書く直前の読み直しで検出するが、その直後の一瞬は防げない

### レーンの空きと待ちの記録（`lane-waits`）

```sh
agent-relay <案件> lane-waits                 # いちばん新しい実行
agent-relay <案件> lane-waits --run <実行ID>  # --all で全部、--json で機械可読
```

取りまとめが、レーンの様子（稼働・空き）か空きの理由が変わったときだけ `<案件>/log/lane-wait/<実行ID>.jsonl` に1行足す。書くのは時刻・レーン・種類・Q番号だけ（本文や印の文字は書かない）。記録に失敗しても配分は続く。並べ替え・配分の規則には使わない。

- 理由：排他All（`[仕切り]`・`[要承認]`・inbox を含む）・同名排他・依存・保留/HOLD・項目なし。ほかに、番号指定の排他・`[最後]`・queue の異常・停止待ち（件数や時刻の上限を含む）・一時失敗の待機・判定不能を、あったときだけ出す
- 理由が重なるときは1つに決める：下に配れる項目がある仕切り → 排他 → 仕切り自身 → 依存 → 保留（止めたもの・HOLD を待つだけ） → そのほか
- `[排他:All]` の項目ごと：着手前に待った時間と、実行中に空きがあった時間。それぞれに、仕切りがなければ今すぐ同時に配れた項目の件数と、その間の時間を付ける。空きレーンがあった時間だけを数え、複数のレーンの重なりは1回にする
- 完了件数は、`CONTINUE`・`DONE` で終わり `done.md` に記録がある区切り。続きを残した区切り・inbox の回・止まった区切りは別に出す
- 見込み（今の `queue.md` の並びの段数。`queue-optimize` の「今の並び」と同じ計算）は実測と分けて出す。過去の実行の見込みではない
- 仕切りが続くときの待ちは先頭の仕切りにだけ付き、待たせた件数は後ろの仕切りも外したとした数（空きレーンの注意と同じ数え方）
- 限界：起動の準備の間は稼働にも空きにも入らない。後始末の途中で落ちて起こし直した区切りは、2件に数えることがある。時刻の細かさは `POLL_INTERVAL`（既定20秒）と後始末の時間。取り込みやレビューの順番待ちは、レーンが動いているので稼働に数える。Mac のスリープ中も時間に入る。取りまとめが途中で落ちたときは最後の記録までしか数えず、途切れた回数を出す。待たせた項目を先に回せたとしても、縮む時間は分からない。対応前に動いた実行は「記録なし」で、0分とは区別する
- `select_next` の理由や印を増やしたら、`idle_reason`・`_held_by_barrier`・`WAIT_LABELS`（`bin/relay-ops`）も直す

### queue の直し方の提案（`queue-advice`・案件ごとの opt-in・既定は無効）

config に `QUEUE_ADVICE=1` と書いた案件だけ、取りまとめが動いている間、必要なときに Claude を1回呼び、統合・分割・排他の印の見直し・順番の変更を提案させる。**提案だけで、`queue.md` は変えない**（反映は人が `queue-edit` で行う）。

```sh
agent-relay <案件> queue-advice                    # 提案の一覧・呼んだ理由・費用・落とした案
agent-relay <案件> queue-advice show P1            # 直し方・根拠・推測・検査の結果
agent-relay <案件> queue-advice accept P1 [メモ]   # 採否の記録だけ（reject も同じ。次の呼び出しに渡る）
```

呼ぶ条件（どれか1つ。設定を変えたら取りまとめを起動し直す）：

| 条件 | 設定 |
|---|---|
| `[排他:All]` 等の仕切りのために配れる項目があるのに、レーンが続けて空いている（`lane-waits` の「うち配れる項目を待たせた」と同じ条件。仕切りの実行中も含む。inbox と番号のない仕切りは除く） | `QUEUE_ADVICE_IDLE_MIN`（既定 10 分） |
| `queue-check` に異常がある | なし |
| 10 分の間に項目がまとめて足され、最後の追加から1分たった。初めての回は今の項目を基準として覚えるだけ | `QUEUE_ADVICE_ADD_COUNT`（既定 5 件。1区切りに払い出す Q 番号が3つなので、1区切りの後始末だけでは達しない数にした） |

- 呼びすぎの防止：同時に1つだけ。同じ問題（条件の種類・仕切りの番号・待たせている項目の中身）では呼び直さない。項目が終わって減っただけなら同じ問題とみなし、中身の変更・新しく待たされた項目・新しい異常があれば別の問題とみなす。失敗したら 10 分空け、同じ問題で続けて2回失敗したら問題が変わるまで止める（`status` に出る）。間隔の下限・1日の回数の上限はなく、バッテリー駆動でも呼ぶ
- 呼び方：裏の1プロセスで、レーンは使わず、配分も後始末も待たせない。`QUEUE_ADVICE_TIMEOUT`（既定 900 秒）で打ち切る。モデルは `QUEUE_ADVICE_MODEL`（既定 opus）。停止要求・取りまとめの終了・取りまとめの異常終了では、呼んだ Claude も子ごと止める（失敗には数えない。取りまとめの終わりは最長で約7秒延びる）。裏のプロセス自体が強制終了されて Claude だけ残ったときは、次の回が止める
- 権限：Claude Code の `--restricted` で、使える道具は Read・Grep・Glob だけ、読めるのは REPO の中だけ。コマンド・書き込み・ネット・MCP は使えない。queue の本文・使える排他の名前（config の `EXCLUSIVE_GROUPS`）・空きの集計・前回までの提案と採否は、指示でなく資料として標準入力で渡す
- 検査（通った案だけ残す）：決めた形か、実行中（HOLD を含む）の項目に触れないか、`queue-check` に新しい異常・注意が出ないか、配れなくなる項目がないか、`[要承認]`・`[最後]` が落ちないか、統合で元の項目の依存・排他が落ちないか（分割で引き継がない行があるときは注意を出す）、根拠のファイルを Read で開けていて行番号がその中にあるか（その行まで読んだかは見ない）（統合はコードの根拠が必須）、見込みの段数（`queue-optimize` と同じ計算）が減るか。統合と異常の修正は段数が同じでもよい。異常の修正は、前から配れた項目が終わる段で比べる。呼んだあとに対象の項目が変わっていたら古い案として捨てる
- 要確認の印：同時に進むことになる項目（実行中を含む）が同じファイルを触らないかを、Claude に必ず答えさせる。重なる・確かめていない・開いていないファイルを挙げた案と、呼んでいる間にほかの項目が足された・直された案は落とさず、一覧に［要確認］と出す。「なし」も Claude の判断で、機械が確かめるのは挙げたファイルを開いたことだけ
- 追い越し：順番の変更で仕切りが下がるとき、仕切りを追い越す項目の件数を見込みの段数と並べて出す（上限はまだ設けていない。これまでの提案で追い越された累計は数えない）
- 表示：未判断の件数を `status` とダッシュボードに出す。残したあとに対象の項目が変わった・始まった・反映済みの提案は「古い」とし、件数に入れない。通知は新しい提案があるときだけ
- 履歴の表示：案件ページの「キューの調整」に、いま動いているか・最後に動いた時刻と理由・今日の回数と費用（全部の記録から数える）・未判断の提案・呼び出しの一覧（新しい順に20回。未判断の案がある回は古くても出す）を出す。1回を開くと、起動した理由・時間・モデル・費用・Claude の補足・案ごとの前と後・検査の結果（落ちた案と理由も）・根拠・採否の移り変わりが見える。見るだけで、採否のボタンはない。記録なし・0回・読めないを分ける。渡した文と生の出力は出さず、会話のログの場所だけを書く。コマンドでは `queue-advice`（最近の5回）・`queue-advice show P1`・`queue-advice --json`（提案・呼び出し・採否の履歴の全部）で見る
- 履歴の限界：出すのは提案と採否まで。実際のキューの変化は「queue の最近の変化」に別に出し、どの提案が反映されたかの推測・反映後の効果・呼ばなかった理由は出さない。この表示ができる前の呼び出しは、モデル・終了・所要時間が「不明」になる。開いた回は、ページ全体の読み直し（5分ごと。`dashboard.json` がない案件の簡易表示は30秒ごと）で閉じる
- 履歴の作り：呼び出しの記録は `calls.jsonl` だけ（ほかに写しを作らず、表示のときに `proposals.json` と合わせる）。採否は今の値を `proposals.json`、移り変わりを追記だけの `decisions.jsonl` に残す（端末からか、スクリプトなど端末の外からかも残す）。自動で反映する機能を足すときも `decisions.jsonl` に書き、`relay-advice` の `BY` に印を足す。画面の欄を変えるときは、文は `relay-advice` の `panel`、並べ方は `dashboard/queue_advice.py` の `html_of` と `dashboard/build.py` の `renderAdvicePanel` の両方を直す
- 記録：`<案件>/log/queue-advice/`。渡した文と Claude の出力に queue の本文が入る（自動では消さない）。費用は `usage` の最後の行とダッシュボードの費用の合計に入り、内訳も出る（区切りではないので `usage.tsv` には足さず、区切りの回数・時間・項目ごとの費用には入らない）。途中で止めた回の費用は「不明」とし、合計に入らない
- 限界：機械が確かめるのは形・順番・見込みで、根拠の文が正しいか、印を外してよいかは確かめない（反映の前に人が読む）。提案は1つずつ別々に検査するので、続けて反映するときは後のものを `queue-check` で確かめる。「Qnn のあと」の誤記や番号の重複の修正は4種類に入らず、補足の文で出るだけ。配れる項目が1つもなく取りまとめがすぐ終わるとき、待機中・停止待ち・取りまとめが止まっている間は呼ばない。続きの行・コメントが付いた項目は対象外で、`queue.md` が CRLF・コードの囲みや複数行コメントの中に項目がある案件では動かない（`status` に出る）。REPO の `CLAUDE.md` は読まれることがある。項目が足された時刻は取りまとめが気づいた時刻なので、停止中や呼び出し中に少しずつ足した分もまとめて数える。続けて失敗して止まった問題を中身を変えずに呼び直すには、取りまとめを止めて `<案件>/log/queue-advice/state.json` をゴミ箱へ移す（呼んだ問題の記憶も消える）

### キューの変化の記録と通知

`queue.md` が変わると、変えた処理が自分で `<案件>/log/queue-events/events.jsonl` に1行足し、Mac の通知とダッシュボードの「queue の最近の変化」（新しい順に20件）で知らせる。残すのは時刻・変えた処理・項目の番号だけで、項目の本文は記録にも通知にも入れない。

| 変え方 | 記録 | 通知 |
|---|---|---|
| `queue-edit end` / `insert`・`queue-optimize --apply` | する | 最初の変更から10秒の間に続いた分を1つにまとめる（例：`キューが変わった：Q12・Q13 を先頭に追加／Q8 を削除／並べ替えあり`。番号は5つまで、残りは件数）。取りまとめが止まっていても出る。コマンドの終わりは待たせない |
| 区切りの後始末・memory の棚卸し | する | 別の通知にはせず、「終わった」「止まった」の通知に、足した項目と「止めたもの」に置いた項目の番号を添える |
| エディタなどでの直接編集 | 取りまとめの見回り（`POLL_INTERVAL`。既定20秒ごと）で、続けて2回同じ内容を見たら「変更元不明」として記録する。その前にほかの処理が書き換えるときは、書き換えの分と分けて先に記録する | 上の1行目と同じ |
| 取りまとめが止まっていた間の直接編集 | 次の起動のときに記録する | しない |
| 番号の払い出しだけ・中身が同じ・失敗・プレビュー | しない | しない |

- 「止めたもの」（承認待ち・保留）が増えたときは、まとめを待たずにすぐ出す。まとめた通知には重ねて載せない
- 10秒の間に消して同じ番号を足し直したときは「「次にやる」へ戻した」と出る（本文が変わったかは見分けない）
- config に `QUEUE_NOTIFY=0` と書くと、通常の変更の通知だけを止める（記録は続く。「止めたもの」が増えた通知と、「終わった」の通知は止まらない）。止めていた間の分は、戻しても出ない
- 見る変化：追加・削除・本文や印の変更・済み・「止めたもの」へ・「次にやる」へ戻した・並べ替え（両方にある項目の順が変わったかどうかだけ）。項目以外の文（触らないもの・見出しなど）と、済んだものの文の直しや整理・番号のない行は数えない。番号のない項目は「番号なし」と件数だけ
- 空のファイル・「## 次にやる」がない状態は編集の途中とみなし、戻るまで待つ。項目のあった「止めたもの」「済んだもの」の見出しが消えたときも途中とみなすが、同じ内容が続けて15回（既定で約5分）続けば、消したものとして記録する
- ダッシュボードは「記録なし」（まだ始まっていない）・「0 件」・「読めない」を分けて出す。壊れた行は飛ばして件数を出す
- 限界：記録と通知は、途中で落ちると欠けることがある（厳密に1回だけとは保証しない）。書き換えの直後、記録の前に落ちた分は「変更元不明」になる。まとめを待つ処理が落ちた分は、次の変更の通知か、取りまとめの次の見回りで出る。通知を出している最中に落ちた分は出ない。区切りの後始末の直後に落ちると、足した項目は履歴には残るが通知には載らない。記録や通知に失敗しても、`queue.md` の更新と配分は続く。記録は自動では消さない
- `queue.md` を書き換える処理を足すときは、ロックの中で書いた直後に `bin/relay-ops` の `queue_changed()` を呼び、ロックを放したあと `bin/agent-relay` の `queue_flush` を呼ぶ。忘れると「変更元不明」になる

### state（`<案件>/state`）

1行目が状態：`CONTINUE`（次へ）・`RUNNING`（区切りの途中）・`STOP: 理由`（止まった。直したら `CONTINUE` に戻す）・`DONE`（queue が空）。
2行目からは監督への申し送り（例：`PUBLISH: viewer`）で、区切りの会話は消さない。

### 区切りの会話が従う決まりはどこにあるか

人が読まなくても、区切りの会話はこれを毎回読む。

| ファイル | 中身 |
|---|---|
| `common.md` | 全案件の区切りの進め方：inbox の答えの取り込み、暫定案で進める（`decisions.md` に1行）、止めるとき（`git stash` と STOP）、`[要承認]`、終わったら queue・state を直す |
| `<案件>/prompt.md` | 案件の約束（見本は `templates/prompt.md`。案件の指示と監督の手順は ~/.agent-relay を別途 private repo 等で管理） |
| `<案件>/queue.md` の「## 書き方」 | 番号・並べ方・[Opus] |
| `bin/agent-relay` の冒頭のコメント | コマンド・config の項目・環境変数・窓口が書くファイル |
| `desk.md` | 窓口（Teams）の受け答えの表 |
| `<案件>/supervisor.md`（案件にあれば） | 監督の会話の手順：回し方・終わったら何をするか（公開・問いを人に聞く） |

### 自動で止める・知らせる

- `CODE_PATHS` が変わったのに、レビューのエージェントを呼んでいなければ STOP（`REVIEW_BACKEND=claude` 時）
- レビューのモデルが `REVIEW_MODEL` でない・`FLOW_PATTERN` のコマンド（アプリを起こして通す）がないときは通知に ⚠
- 区切りが終わるたびに macOS の通知と `usage.tsv` に1行（足した項目の番号も載る）
- `queue.md` が変わったら macOS の通知（上の「キューの変化の記録と通知」）

### レビューだけ Codex（`codex exec`）で回す

実装は Claude Code のまま、コミット後のコードレビューだけを `agent-relay` 本体から独立して `codex exec`（`--sandbox read-only`）で回せる（詳細設計は `plans/codex-review.md`）。

#### 切り替え方（優先順位の高い順）

1. **項目単位（`queue.md`）**：行に `[レビュー:codex]` または `[レビュー:claude]` を付ける（`[Review:codex]` / `[Review:claude]` も可）。同じ案件内で混在できる
2. **起動単位（環境変数）**：`REVIEW_BACKEND=codex agent-relay <案件> 5`（今回だけ試す／戻すときに `config` を触らず使える）
3. **案件単位（`<案件>/config`）**：`REVIEW_BACKEND=codex`（既定は `claude`）

#### 動きと主な設定（`<案件>/config`）

- `CODE_PATHS` に変更があるときだけ、`merge.lock` の外で `bin/relay-review` 経由の Codex レビューを実行する（`CODE_PATHS` が空、または対象外ファイルの変更のみならスキップ）
- 指摘は `blocking`（今回変更の実害バグ）・`separate_bugs`（別箇所のバグ）・`notes`（改善案・メモ）に分けて判定する
- `blocking` が出たら `--resume` で Claude に直させて確認レビューを行う（2回目以降は前回 `blocking` の解消と修正の回帰のみ確認し、後出しループを抑える）。上限回数まで直しても残れば `main` には入れず **STOP**（`relay/stopped` に退避）
- `rebase` 衝突や `VERIFY_CMD` 失敗の起こし直しでコードが変わった場合も、直した差分を自動で Codex 再レビューする
- 対象 repo に「コミット前に Claude のレビュー Agent を必須にする hook」がある場合、Codex 対象の項目では環境変数 `RELAY_REVIEW_EXTERNAL=1` が渡されるため、hook 側でスキップ条件にしておくと衝突しない（`prompt.md` は書き換えなくてもプロンプト末尾に案内が自動挿入される）
- `VERIFY_CMD` の再試行は `VERIFY_RETRY` で選ぶ。未設定または `legacy` は従来どおり失敗なら1回流し直す。`transient` は終了値 75（一時障害）のときだけ最大2回まで流し、ビルド・テスト失敗（1 など）は流し直さず取り込まない。各試行のログとメタ情報は `<案件>/log/verify-L<レーン>.*/` に残る。ログの記録に失敗したときは過去の `verify.out` を使わず、流し直さず、取り込まない
  ```sh
  # <案件>/config の例：コンパイルとテストの失敗は1、ネットワーク等の一時障害だけ75にするラッパー
  VERIFY_RETRY=transient
  VERIFY_CMD="./scripts/verify-wrapper.sh"
  ```
- 流し直しで成功工程を使い回す（opt-in）：本体は `VERIFY_CMD` に、1回の取り込みの試行で共通の `RELAY_VERIFY_ID`、試行番号 `RELAY_VERIFY_ATTEMPT`、記録先 `RELAY_VERIFY_DIR`（その検証のログフォルダ）を渡す。案件の検証スクリプトが `templates/verify_steps.py` の `run_steps` で工程と依存を宣言したときだけ効き、使わないスクリプトの動きは変わらない（書き方は同ファイルの冒頭）
  - 再利用するのは、同じ ID の前の試行で成功した `reuse=True` の工程のうち、入力・環境変数・settings・コマンド（引数と、実行ファイルの場所・サイズ・更新時刻・権限）・worktree（未コミットの追跡ファイルの差分を含む）・revision・依存先の成果物・自分の成果物がすべて一致し、この試行で依存先をどれも実行していないもの
  - 必ず実行するもの：`reuse` を付けない工程（DB など副作用のある工程）と `deps` で宣言した下流、前回失敗・未実行の工程、確定できない（列挙の失敗・入力が空・git 外）工程、最初の試行と新しい検証。失敗した工程で止め、後ろは起動しない（終了値はその工程の値なので `VERIFY_RETRY=transient` の 75 もそのまま伝わる）
  - 履歴は `<案件>/log/verify-L<レーン>.*/steps-<試行>.jsonl`（工程名・run/reused/not-started・理由・終了値・実行秒・判定秒。コマンドや環境変数の値は残さない）
  - 判定にも時間がかかる（工程ごとに git の呼び出しと入力のハッシュを前後で取る。小さなスタブで流し直し1回の合計約0.1秒）。ごく短い工程には `reuse` を付けない
  - 限界：`inputs` に挙げていないファイル（git の追跡外を含む）、すでに未コミット変更があるサブモジュールの中身、実行ファイルが内部で読む別のプログラム、外部の状態の変化は検出できない。案件が保証できない工程には `reuse` を付けない
- 検証履歴の重複候補は `bin/verify-dups <案件>/log` で読み取り専用に集計する（書き換え・実行の省略はしない。生のコマンド・パス・環境変数は出さない）。重複 = 案件・worktree・revision・`input_id` がすべて同じ試行。`input_id` は案件が `VERIFY_INPUT_ID_CMD`（worktree で実行し、英数字と `._:-` の128字まで・非秘密を出力。例：入力と設定を含むツリーのハッシュ）を設定したときだけ `.meta` に記録される。未設定・失敗・形式違反・古い記録は空で「判定不能」とし、同じ revision だけでは重複扱いしない。限界：識別子が入力と設定を完全に表すかは案件側の責任で、再試行（意図した流し直し）も候補に数える。記録なし・判定不能・重複0組は別の表示になる
- 取り込み中の検証の時刻表示：`verify_attempt` が実行前に `lanes/N/verify_active`（項目・レーン・試行・ログ名）を書き、終了時に空にする。`dashboard/verify_activity.py` が `relay-service status` と `dashboard/now.py` で共通に、現項目・同レーン・phase/pid の書き直し後の記録だけを採り、「検証中（試行N）・検証の最終出力 N秒前・会話ログ N分前」と出す（ログの中身・パスは出さず、空ログは「出力はまだない」で時刻を水増ししない）。記録がない旧版の稼働中は、phase=merging 開始後に作られた同レーンの `verify-LN.*` が1つだけで、その最大の試行に `.meta` がないときだけ採り、特定できなければ現在の項目の会話ログ時刻だけを表示する
  段階ごと（ビルド→対象テスト→全体）に検証し入力・成果物の変化も検出する例は `templates/verify_steps.py`
- 生ログと判定 JSON は `<案件>/review/`、時間・トークン計測は `<案件>/review-usage.tsv` に分かれる（`usage.tsv`・ダッシュボード・Teams 窓口の通知とは干渉しない）

| config 項目 | 既定値 | 役割 |
|---|---|---|
| `REVIEW_BACKEND` | `claude` | `claude`（会話内 Agent）または `codex`（本体側ゲート） |
| `CODEX_MODEL` | `gpt-6.2-sol` | Codex のモデル（環境変数 `CODEX_MODEL` で上書き可。利用可能 ID は `~/.codex/models_cache.json` の `.models[].slug` で確認） |
| `CODEX_EFFORT` | `medium` | Codex の推論強度（`model_reasoning_effort`。環境変数 `CODEX_EFFORT` で上書き可） |
| `REVIEW_MAX_FIX_CYCLES` | `2` | `blocking` 指摘を受けて Claude が直す上限回数（超えても残れば STOP） |
| `REVIEW_FIX_MODEL` | `""` | 2回目以降のレビュー修正だけ切り替える Claude モデル（例：`opus`） |
| `REVIEW_SEPARATE_BUGS` | `handover` | 別箇所のバグの扱い：`handover`（申し送り）／`new_md`（`queue.md` へ自動起票）／`log`（ログのみ） |
| `REVIEW_SEPARATE_BUGS_MAX` | `2` | 1区切りで `handover` / `new_md` へ出す別件バグの上限件数 |
| `REVIEW_PROMPT_FILE` | `""` | 案件固有のレビュー観点ファイル（任意） |
| `REVIEW_TIMEOUT` | `600` | Codex 実行の無進捗タイムアウト秒 |

### memory の手入れ（config の `MEMORY_INDEX` があるとき）

区切りの会話の memory は、索引（MEMORY.md）が毎回読み込まれ、区切りごとの引き継ぎで伸び続ける。本体が区切りのたびに `bin/memory-upkeep` を呼ぶ。

- 索引から引き継ぎの行（目印 `HANDOFF_MARK`）を新しい `HANDOFF_KEEP` 件（既定5）だけ残す。ファイルは消さない（古いものは grep で探す）
- `INVENTORY_EVERY` 区切りごとに、`queue.md` の一番上に「`[Opus] [要承認] [排他:All]` memory の棚卸し」の項目を足す。区切りの会話は共通の指示の「memory の棚卸し」に従って一覧（`<案件>/memory-inventory-日付.md`）を作り、要承認で止まる（`SKIP_ON_STOP=1` なら「止めたもの」に移って次へ）
- 監督は一覧を人に見せ、了承を得たものだけを消す（`trash`）・直す・リポジトリへ移す。済んだら項目を「済んだもの」へ。人の了承なしには消さない

## ダッシュボード（案件の進み具合と、時間・費用）

    python3 /path/to/agent-relay/dashboard/build.py <案件>   # 作り直す（数秒）
    open ~/.agent-relay/<案件>/dashboard.html                       # 見る

### LocalOps メニューバーからダッシュボードを開く（読み取り専用ローカルサーバー）

```bash
# 登録（~/Library/LaunchAgents/jp.agent-relay.dashboard.plist に LOCALOPS_NAME / LOCALOPS_URL 付きで配置）
agent-relay dashboard-server install --port 18790

# 状態確認・疎通確認
agent-relay dashboard-server status

# 登録解除
agent-relay dashboard-server uninstall
```

- `http://127.0.0.1:18790/` で全案件の状態（`RUNNING` / `WAITING` / `RECOVERING` / `STOPPED` / `DONE` / `UNKNOWN`）・残件・受信箱件数と各案件のダッシュボードへのリンクを一覧表示する。
- LocalOps は `~/Library/LaunchAgents/*.plist` の `LOCALOPS_NAME` / `LOCALOPS_URL` を自動で読み取るため、LocalOps 側の改修なしでメニューバーの「Web UI」に **Agent Relay** のリンクが表示される。
- `127.0.0.1` 限定バインドの読み取り専用サーバーであり、案件の実装リレー本体（`~/.agent-relay/<案件>/service/launchd.plist`）を自動起動することはない。

### 通知クリックで関連ダッシュボードへ戻る（macOS）

```bash
# 導入（./install.sh でも自動導入される。初回のみ macOS の通知許可ダイアログが出る）
agent-relay notifier install

# 状態確認・テスト通知（押すと該当案件のダッシュボードへ遷移）
agent-relay notifier status
agent-relay notifier test --project demo

# アンインストール（従来の osascript 通知へ戻す）
agent-relay notifier uninstall
```

- 既定の遷移先は `AGENT_RELAY_DASHBOARD_URL` → `AGENT_RELAY_DASHBOARD_PORT` → `dashboard-server` 登録 plist の `LOCALOPS_URL` → `http://127.0.0.1:18790` の順で決まり、`/project/<案件>/dashboard.html` を開く（ローカルサーバー未応答時かつ手元に `dashboard.html` がある場合はローカル HTML へフォールバック）。
- 既定ブラウザ（Chrome・Safari・Arc 等）にその案件のダッシュボードタブが既に開いている場合は新しいタブを増やさず既存タブへ戻り、戻った瞬間に最新状態を再読み込みする。

- ループの起動時・区切りを終えるたび、`queue-edit end` / `insert`・`queue-optimize --apply` で `queue.md` を書き換えたときにも裏で作り直す（dashboard.json がある案件だけ）。開いたページは5分ごとに読み直す
- 一番上の「いま」と下の「queue：次にやる」「止めたもの」・queue 件数 KPI・「ループの区切りごと」と放置ループの回数・時間・実額 KPI（usage.tsv の集計は `dashboard/loop_usage.py` が build.py と now.py の単一ソース）は、ループが待つたび（20秒ごと）に書く `dashboard-now.js`（`dashboard/now.py`）を30秒ごとに読み直して同じソース（`dashboard/queue_view.py`）から描く。レーンごとの項目・状態・最後に話したこと・直近の動きも出る
- すぐ最新にしたいときは build.py を流す
- 材料：`usage.tsv`（ループの実額）・`queue.md`・案件の要件一覧・`~/.claude/projects/` の会話の記録（対話の会話の時間と、推定の費用）
- 案件ごとの設定は `~/.agent-relay/<案件>/dashboard.json`：題・目的・会話の記録の場所（`~/.claude/projects/` の下のフォルダ名）・要件の番号の数え方（なくてもよい）・画面ごとの「できた／一部／未着手」（scope。これだけは手で直す）。repo の場所は `~/.agent-relay/<案件>/config` の REPO から読む
- 節目の数字は `~/.agent-relay/<案件>/devlog.md` の表に1行ずつ書き足す（数え方は `dashboard/cost.py` の冒頭）
- ほかの案件では `~/.agent-relay/<見本案件>/dashboard.json` を `~/.agent-relay/<案件>/` に写して直すだけで、スクリプトは直さない

## ほかの案件で使う

案件ごとに `~/.agent-relay/<名前>/` を作れば、別々に回せる（`agent-relay` だけで案件の一覧と状態が出る）。

    mkdir -p ~/.agent-relay/foo
    cp templates/config templates/prompt.md templates/queue.md ~/.agent-relay/foo/
    # config の REPO、prompt.md の案件の約束、queue.md の「## 次にやる」を書く
    agent-relay foo 10

- 2つの案件を同時に回してもよい（案件ごとに state・log が分かれる）。週の利用の上限は共有なので、合わせて考える
- common.md は全案件に効く。案件だけの決まりは prompt.md に書く
- 共通の指示ごと分けて試すときは `AGENT_RELAY_HOME=~/.agent-relay-try agent-relay foo` で全部を別のフォルダにする
