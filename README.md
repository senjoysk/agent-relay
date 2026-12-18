# agent-relay

Claude Code の会話を区切りごとに新しく起こし、queue の項目を順に人の操作なしに進める放置ループと、その周りの道具。

## 入れる

    ./install.sh     # ~/.local/bin/agent-relay と ~/.agent-relay/{common.md,desk.*} をこの repo への symlink にする

要るもの：Claude Code（`claude`）・jq・zsh（レビューだけ Codex で回す場合は Codex CLI `codex` も）。新しい Mac では mac-setup の setup.sh が clone して流す。

## 置き場所

| 場所 | 中身 | git |
|---|---|---|
| `bin/agent-relay` | ループ本体 | 入れる |
| `bin/relay-review` | 独立 Codex レビューの実行・JSON 判定・別件バグ起票ヘルパー（`REVIEW_BACKEND=codex` 時） | 入れる |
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
| `agent-relay <案件> [数]` | 回す。`queue.md` の「## 次にやる」の一番上から、1項目＝1会話（`claude -p`）で順に進める。数は区切りの上限（既定 6） |
| `agent-relay <案件> watch [N]` | レーンごとの今の区切りのログを、頭に `[N]` を付けて読みやすく追う（別の端末で。N でそのレーンだけ） |
| `agent-relay <案件> status` / `usage` | 取りまとめが動いているか・レーンごとの項目と状態（取り込み待ち・起こし直し・HOLD）・state と次の項目 ／ 区切りごとの時間・費用・トークン |
| `agent-relay <案件> stop` | 今の区切りが終わったら止める |
| `agent-relay <案件> queue-edit begin\|end` | ロックと差分で安全に `queue.md` を直す（`begin` で `queue.md.edit` を作り、`end` で反映・マージ） |
| `agent-relay <案件> queue-edit insert --top "<行>"` / `--after Qnn "<行>"` | 「## 次にやる」の見出し直下または指定項目 `Qnn` の直下に1行を挿入（`begin → 挿入 → end` を一括実行。`--exclusive <名前\|Qnn\|All>`（複数可）・`--barrier`（`--exclusive All` と同じ）で印を付けられる。`Qnn` が「次にやる」になければ何も書かずに止める。`- Q? ...` で自動採番） |
| `agent-relay <案件> desk` | Teams の自分あてメモを窓口にする（知らせる・`r ` で始まる指示を受ける） |

長く回すときの形（Claude Code の監督の会話から run_in_background で流すことが多い）：

    caffeinate -is env SKIP_ON_STOP=1 UNTIL=23:30 agent-relay <案件> 30

- `UNTIL=HH:MM`：その時刻を過ぎたら新しい区切りを始めない
- `SKIP_ON_STOP=1`：止まった項目を「## 止めたもの（人が見る）」に移して次へ（3回続けば全体が止まる）
- `IDLE_KILL=秒`：区切りが終わったのに裏のプロセスが残って抜けないとき、止めるまでの秒（既定 600）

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
- 区切りが終わるたびに macOS の通知と `usage.tsv` に1行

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

- ループの起動時・区切りを終えるたび、`queue-edit end` / `insert` で `queue.md` を書き換えたときにも裏で作り直す（dashboard.json がある案件だけ）。開いたページは5分ごとに読み直す
- 一番上の「いま」と下の「queue：次にやる」「止めたもの」・queue 件数 KPI は、ループが待つたび（20秒ごと）に書く `dashboard-now.js`（`dashboard/now.py`）を30秒ごとに読み直して同じソース（`dashboard/queue_view.py`）から描く。レーンごとの項目・状態・最後に話したこと・直近の動きも出る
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
