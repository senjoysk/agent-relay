# レビューだけ Codex（`codex exec`）で回す設計

状態：実装済み（2026-12-18）。Codex 独立レビュー 1 回（`tmp/peer-teams/codex-review-feature-20261218`）で出た 8 件（major 6・minor 2）をすべて修正し、回帰テストを追加済み。

## ねらい

いまの `agent-relay` は 1 区切り＝1 回の `claude -p` を動かし、レビューもその会話の中から Claude Code の `Agent` / `Task` ツールで呼ぶ前提になっている（`bin/agent-relay` L935-958・L1170-1193）。

本設計では、実装はこれまで通り Claude Code に任せつつ、**コードレビューだけを `agent-relay` 本体（シェル側）から独立して `codex exec` で回すゲート（案B）** を追加する。

- 書き手（Claude）と審判（Codex）をプロセス・コンテキストの両面で分離し、レビューの省略や甘い自己評価を防ぐ
- 一方で「Claude 実装 − Codex レビュー」は指摘が尽きにくい傾向があるため、**「バグは `main` に残さない」を守りながら妥当なラインで収束させる**仕組みを最初から組み込む

## 決まったこと・方針

1. **実行方式**：`bin/agent-relay` から専用ラッパー（`bin/relay-review`）経由で `codex exec` を直接呼ぶ。テスト時は `CODEX_BIN` で偽バイナリに差し替えられるようにする（`CLAUDE_BIN` と同じ流儀）
2. **サンドボックス**：既定は `--sandbox read-only`（ワークツリー編集禁止・テストフル実行なし）。テスト実行は書き手（Claude）と `VERIFY_CMD` に任せ、Codex はコード・差分・仕様の精査とテスト漏れ検出に集中させる
3. **バグは残さない（出口は `STOP` 固定）**：上限回数まで直しても `blocking`（今回の変更で入れた実害バグ）が消えなければ、`main` へは入れずに `STOP` して既存の `relay/stopped` に退避する（夜間放置では既存の `SKIP_ON_STOP=1` で他項目を進められる）
4. **収束させるための 3 つの歯止め**：
   - 指摘を **`blocking`（今回直すバグ）／`separate_bug`（別箇所のバグ）／`note`（改善案・好み）** の 3 段階に厳密分離し、`blocking` は再現条件・経路を書ける実害バグ／要件違反だけに絞る
   - **2 回目以降は後出し禁止**：「前回の `blocking` が解消されたか」と「今回の修正コミット（`prev_head..HEAD`）で新たに壊した回帰」だけを判定する
   - **別箇所・既存コードのバグ（`separate_bug`）** は今の区切りに混ぜず、既存の `{LANE}/new.md`（または `handover`）経由で別項目として起票し、今の項目はクリーンにマージする
5. **切り替え単位と後方互換**：レビュー担当（`claude` / `codex`）は **案件単位（`config`）・起動単位（環境変数）・項目単位（`queue.md` のタグ）** の 3 階層で切り替え可能にする。既定は `claude` とし、既存案件の挙動は一切変えない

## 切り替え単位と優先順位

既存のモデル指定（`config` の `MODEL` → `queue.md` の `[Opus]`）に揃え、次の優先順位で項目ごとのレビュー担当（`lanes/N/review_backend`）を確定する：

1. **項目単位（`queue.md` のタグ）**：`[レビュー:codex]` または `[レビュー:claude]`（既存の `[排他:…]` と表記を揃える）
2. **起動単位（環境変数）**：`REVIEW_BACKEND=codex agent-relay <案件> 5`（`config` より優先）
3. **案件単位（`<案件>/config`）**：`REVIEW_BACKEND=codex`（既定は `claude`）

- 項目開始時に確定した値を `lanes/N/review_backend` に保存し、途中落ち・再起動・起こし直しでもぶれないようにする
- 項目単位で混在できるよう、`codex` が選ばれた項目だけ `agent-relay` がプロンプト末尾（`今回の区切り`）に「この項目はコミット後に agent-relay が Codex で自動レビューするため、会話内でレビュー Agent は呼ばない」と自動で差し込み、`RELAY_REVIEW_EXTERNAL=1` を渡す（`prompt.md` を書き換えずに混在可能）

## 全体フロー（どこに挟むか）

レビューは **`temp_stash` で未コミット残りを退避した直後、`merge_and_fix_lane`（`merge.lock`）の前** に置く。

```
Claude 実装・コミット（phase=work）
  │
  ├─ STOP（要承認以外） / コミット0件 → 従来どおり
  │
  └─ CONTINUE / STOP: 要承認 かつ コミットあり
       │
       ▼
  save_state_meta + temp_stash で未コミット残りを退避（既存）
       │
       ▼
  【新設】review_gate_lane（merge.lock の外で実行）
    ├─ CODE_PATHS が空、または merge-base..HEAD に CODE_PATHS の変更なし
    │    → スキップして merge_and_fix_lane へ
    └─ 変更あり → レビューサイクル（初回レビュー → 最大 REVIEW_MAX_FIX_CYCLES 回の「修正＋確認」）
         1. phase=reviewing：bin/relay-review で codex exec を実行
         2. separate_bug があれば記録（後述：最大数まで new.md または handover に反映予約）
         3. blocking が 0 件（PASS）
              → lanes/N/review_passed_head に HEAD を記録 → merge_and_fix_lane へ
         4. blocking が 1 件以上
              ├─ 修正回数が REVIEW_MAX_FIX_CYCLES 未満：
              │    phase=review_fixing：blocking 一覧を渡して claude -p --resume "$sid"
              │    Claude が直してコミット＆CONTINUE → 確認レビュー（次ラウンド）へ
              │    （修正で未コミット残りが出たら既存と同様に temp_stash 処理／衝突時は HOLD）
              └─ 上限到達：
                   STOP: Qnn Codex レビューの blocking 指摘が N 回の修正でも残った
                   → 既存の relay/stopped 退避ルートへ（main には入れない）
       │
       ▼
  merge_and_fix_lane（既存：rebase + VERIFY_CMD + ff-only）
    └─ 衝突／VERIFY 失敗の起こし直しで code-patch-changed != unchanged の場合：
         従来（bin/agent-relay L935-958）は Claude が Agent を呼んだかを検査していた。
         REVIEW_BACKEND=codex のときは、ここで review_gate_lane（対象：今回の修正差分）を
         自動実行する（修正サイクル上限は別枠で 1 回まで）
```

### この配置にする理由

- **`merge.lock` の外で回す**：Codex レビューは数分かかるため、ロック内で回すと `LANES>=2` の他レーンが詰まる
- **`temp_stash` の後に置く**：作業ツリーが clean な状態で `merge-base..HEAD` の確定コミットだけをレビューできる。途中で `STOP` になっても既存の `temp_stash` 復元→`relay/stopped` 退避（`bin/agent-relay` L1030-1047）がそのまま動く
- **`[要承認]` を壊さない**：既存の `save_state_meta` / `restore_orig_approval` を通すことで、レビュー修正の `--resume` を挟んでも承認待ち状態が消えない

## `config` と環境変数

| 項目 | 既定値 | 意味 |
|---|---|---|
| `REVIEW_BACKEND` | `claude` | `claude`（従来どおり会話内 Agent チェック）または `codex`（本体側ゲート）。起動時の環境変数で `config` を上書きでき、さらに `queue.md` の `[レビュー:codex]` / `[レビュー:claude]` が最優先 |
| `CODEX_MODEL` | `"gpt-6.2-sol"` | Codex の既定モデル（環境変数 `CODEX_MODEL` で上書き可。空指定なら `codex` CLI の既定） |
| `CODEX_EFFORT` | `"medium"` | Codex の推論強度（環境変数 `CODEX_EFFORT` で上書き可） |
| `REVIEW_MAX_FIX_CYCLES` | `2` | 指摘を受けて Claude が直す最大回数（`2` なら初回＋修正1＋確認1＋修正2＋確認2＝最大3回 Codex 実行） |
| `REVIEW_FIX_MODEL` | `""` | 空なら項目と同じモデル。指定すれば（例：`opus`）、2 回目以降のレビュー修正だけモデルを昇格させる |
| `REVIEW_SEPARATE_BUGS` | `"handover"` | `separate_bug` の扱い：`new_md`（`{LANE}/new.md` に自動起票）／`handover`（監督への申し送りに記載）／`log`（ログのみ） |
| `REVIEW_SEPARATE_BUGS_MAX` | `2` | 1 区切りで `new_md` / `handover` に出す `separate_bug` の上限件数（超えた分はログのみ） |
| `REVIEW_PROMPT_FILE` | `""` | 案件固有のレビュー観点ファイル（任意。空なら共通の既定観点） |
| `REVIEW_TIMEOUT` | `600` | 1 回の `codex exec` のタイムアウト秒 |
| `CODEX_BIN`（環境変数） | `codex` | バイナリ差し替え用（結合テストで偽スクリプトを渡す） |

### 既存設定との関係

- `REVIEW_BACKEND=codex` のときは、従来の以下を **無効化** する（二重チェック防止）：
  - `bin/agent-relay` L1170-1183 の `NREV`（`Agent`/`Task` 0 回で STOP）と `REVIEW_MODEL` 不一致警告
  - `bin/agent-relay` L1188-1193 の `count-review-rounds` 警告
  - `bin/agent-relay` L935-958 の起こし直し後 `Agent` 呼び出し検査（代わりに Codex 再レビューを自動実行）
- `FLOW_PATTERN` のチェックはレビューとは別軸（アプリ起動確認）なのでそのまま維持する

## `bin/relay-review` と判定規約

`bin/agent-relay`（zsh）に JSON 解析やプロンプト組み立てを直書きすると保守が難しいため、Python の小スクリプト `bin/relay-review` に切り出す。

### 入力（独立性の担保）

Claude の会話ログは渡さない。渡すのは次のみ：

1. 項目情報（`lanes/N/item`・`lanes/N/line`）
2. 変更範囲（`BASE..HEAD` のコミット一覧と変更ファイル一覧、`CODE_PATHS` の対象範囲）
3. レビュー観点（`REVIEW_PROMPT_FILE` があれば追記）
4. **2 回目以降のみ**：前回の `blocking` リスト（ID 付き）と、前回レビュー時点の HEAD から今回までの修正差分（`prev_head..HEAD`）

### 出力スキーマ（JSON）

```json
{
  "schema_version": 1,
  "verdict": "pass | request_changes",
  "blocking": [
    {
      "id": "B1",
      "file": "path/to/file",
      "line": "42-50",
      "summary": "何がどう壊れるか（1〜2文）",
      "repro": "具体的な入力・実行経路・起きる結果",
      "fix_hint": "直し方の案"
    }
  ],
  "previous_blocking_status": [
    {
      "id": "B1",
      "status": "resolved | unresolved",
      "note": "確認した箇所と根拠"
    }
  ],
  "separate_bugs": [
    {
      "priority": "high | normal",
      "title": "queue.md の1行にそのまま使える短い題",
      "locator": "path/to/file:func:L10-20",
      "repro": "具体的な不具合と再現条件"
    }
  ],
  "notes": [
    "今回のスコープ外・改善案・好みのメモ（止めない・起票しない）"
  ],
  "summary": "全体の要約（1〜2文）"
}
```

### プロンプト上の境界ルール

- **`blocking` に入れてよい条件（厳格）**：
  - 今回の変更（`BASE..HEAD`）に起因する明確なバグ・データ不整合／消失・セキュリティ欠陥・要件違反・既存機能の回帰
  - `file`・`line`・`repro`（具体的な入力と実行経路）を書けるもののみ
  - 推測・理論上の極端なエッジケース・設計の好み・スコープ外のリファクタは禁止（`notes` へ）
- **2 回目以降のルール（後出し禁止）**：
  - 前回の `blocking` 各 ID の `resolved` / `unresolved` を必ず判定する
  - 新規に `blocking` を足してよいのは **`prev_head..HEAD` の修正によって新しく入れた明確な回帰** のみ
  - 1 回目で見落とした別箇所・既存コードのバグに気づいた場合は、`blocking` ではなく **`separate_bugs`** に入れる（今の項目を無限に引き延ばさない）

### 機械判定と異常系の扱い

- **PASS**：`blocking` が空（かつ 2 回目以降なら `previous_blocking_status` に `unresolved` が無い）。`verdict` が食い違っていた場合は安全側（`blocking` 非空または `unresolved` ありなら FIX）を取る
- **dirty チェック**：`codex exec` 終了後に `git status --porcelain` が非空なら異常として `HOLD`（read-only 逸脱の検知）
- **タイムアウト・非 0 終了・JSON スキーマ違反**：
  - 1 回だけリトライする
  - それでも失敗した場合：使用量上限・一時的な通信失敗らしければ `FAIL` 扱い（既存の `backoff` に乗せる）、設定ミス・バイナリ不在・コマンド引数エラーなら `STOP` で人へ知らせる

## `separate_bugs` の起票ルール

`REVIEW_SEPARATE_BUGS` の設定に応じて、`review_gate_lane` が PASS したとき（＝取り込みに進むとき）にだけ反映する（`STOP` になった項目から重複起票しないため）。

- **`handover`（初期運用の既定）**：
  - 上限 `REVIEW_SEPARATE_BUGS_MAX` 件まで、`lanes/N/state` の 2 行目以降（＝`handover` に移る）へ `REVIEW_BUG: [locator] title（repro）` の形で残す。監督が内容を確認して必要なら `queue-edit insert` する
- **`new_md`（自動起票モード）**：
  - 上限 `REVIEW_SEPARATE_BUGS_MAX` 件まで、`lanes/N/new.md` の末尾に既存の `insert_new_items`（`bin/relay-ops` L584-649）がそのまま読める形式で追記する：
    - `priority == "high"` → `先頭: - Q?r1 [Codex指摘] <title>（<locator>・<repro>）`
    - `priority == "normal"` → `- Q?r2 [Codex指摘] <title>（<locator>・<repro>）`
  - ※注：`insert_new_items` の正規表現は `^(Q(?:\d+|\?\d+))`（数字のみ）なので、仮番号は `Q?r1` ではなく Claude が使った `Q?1` 等と衝突しない大きな仮番号（例：`Q?901`, `Q?902`）を使う。既存コード（`bin/relay-ops`）の修正なしで自動採番に乗る
- 上限を超えた分と `notes` はすべてレビュー結果 JSON（`$DIR/review/`）に保存し、完了通知の `extra` に件数だけ添える

## Claude 側（書き手・起こし直し）との調整

1. **二重レビュー・hook の衝突回避**
   - 項目の `review_backend` が `codex` のとき、Claude 起動時に環境変数 `RELAY_REVIEW_EXTERNAL=1` を渡し、プロンプト末尾（`今回の区切り`）にも「この項目はコミット後に agent-relay が Codex で自動レビューするため、会話内でレビュー Agent は呼ばない」を自動で差し込む
   - 対象 repo に「コミット前にレビュー Agent を要求する hook」がある場合は、`RELAY_REVIEW_EXTERNAL=1` を見てスキップできるようにする（案件側の調整）
   - 案件全体で常に Codex を使う場合のみ、必要に応じて `prompt.md` も簡潔に整える（項目単位で混在させる場合は `prompt.md` の変更不要）
2. **レビュー修正の起こし直し（`--resume`）プロンプト**
   - `blocking` の各項目（ID・場所・再現条件・直し方の案）をそのまま箇条書きで渡す
   - 指示内容：
     - 指摘された各 `blocking` を確認し、再現するバグなら直して関連テストを通し、コミットする
     - もし指摘が Codex 側の明らかな誤読（コードの実態と食い違う）である場合は、無理に壊さず「なぜ誤読か」の根拠（ファイル・行・実挙動）をコミットメッセージまたは `{LANE}/review_rebuttal.md` に書いて `CONTINUE` してよい（次ラウンドの Codex に反論として渡す）。ただし根拠が曖昧・判断に迷う場合は `STOP`
     - 終わったら `{LANE}/state` の 1 行目を `CONTINUE` にする
   - 起こし直しログは既存の `-L<n>-fix*.jsonl` 命名（または `-L<n>-rfix<r>.jsonl` とし `newest_lane_log`・`dashboard/now.py` も対象に追加）を使い、`fix_logs` 経由で既存の `usage.tsv` 集計に乗せる
3. **モデル昇格（任意）**
   - `REVIEW_FIX_MODEL` が指定されている場合、2 回目の修正（1 回目で直らなかったとき）だけ `--model "$REVIEW_FIX_MODEL"` で `--resume` する

## 状態ファイル・復旧・周辺ツールとの整合

### `lanes/N/` に足すファイル（`clear_lane_files` にも追加）

- `review_backend`：この項目で確定したレビュー担当（`claude` または `codex`）
- `review_rounds`：完了した Codex レビュー回数
- `review_fix_cycles`：完了したレビュー修正回数
- `review_passed_head`：PASS した時点の HEAD の SHA
- `review_last.json`：直近ラウンドの Codex 判定 JSON のパス
- `review_rebuttal.md`：書き手からの反論メモ（任意。ラウンドごとに消費）
- `review_separate_bugs.json`：PASS 時に `new.md` / `handover` へ流すための `separate_bugs` 蓄積

### `phase` とクラッシュ復旧・`stop` 印

- 新しい `phase` 値：`reviewing`（Codex 実行中）、`review_fixing`（指摘の修正中）
- 起動時復旧（`bin/agent-relay` L1515-1545）：
  - `phase=reviewing`：HEAD が `review_passed_head` と一致していれば `merge_only` へ、一致していなければ `review_and_merge`（レビューから再開）へ
  - `phase=review_fixing`：未完了の修正として既存の `fixing` と同様に `review_and_merge`（または作業ツリー確認付きで再開）へ
- `stop` 印：レビューと修正の間で `[ -e "$STOPFLAG" ]` を確認し、立っていれば次の Codex 実行・修正に入らず `phase=reviewing` のまま安全に抜ける（`merging` の中断と同じ扱い）
- シグナル：`CPID` に `codex exec` の PID を入れておき、既存の `trap`（`kill_tree`）で取りまとめ停止時に子プロセスが残らないようにする

### ログ・`usage.tsv`・`dashboard`・`desk.py` への影響

確認済みの既存コードから、以下の分離が安全：

- **Codex の生ログと判定 JSON の置き場所**：`$DIR/review/<日時>-L<n>-rev<r>.jsonl` と `.json`（`$DIR/log/*.jsonl` とは分ける）
  - 理由：`dashboard/cost.py`（L31）は `$DIR/log/*.jsonl` を Claude の stream-json として走査し、`bin/agent-relay` の `watch` や `dashboard/now.py` も Claude 形式を期待しているため。分ければ既存パーサーを一切壊さない
- **Codex の時間・トークン記録**：`$DIR/review-usage.tsv` に別記録する
  - 理由：`desk.py`（L55-58）は `usage.tsv` の 9 列以上の行をすべて `[区切りの終わり]` として Teams に通知し、`dashboard/build.py`（L63-70）も `usage.tsv` の行数を「放置ループの回数」として数えているため。Codex 実行行を `usage.tsv` に混ぜると Teams 通知と回数表示が壊れる
  - 一方、Claude の修正 `--resume` は既存の `fix_logs` で `usage.tsv` に記録される（結果列 `RFIX:CONTINUE` 等）
- **`status` / `dashboard/now.py`**：
  - `phase=reviewing` を「レビュー中（Codex）」、`phase=review_fixing` を「レビュー修正中」と表示する

## 実装前に実機確認が必要な事項（未確認）

この設計時点ではサンドボックス制限によりローカルの `codex` CLI を実行できていないため、実装着手前に以下を実機で確認する：

1. `codex exec` の正確なオプション名（モデル指定・推論 effort 指定・read-only サンドボックス指定・JSON スキーマ指定 `--output-schema`・最終メッセージ出力 `-o`・JSONL イベント出力 `--json` の有無）
2. `codex exec` が返すトークン使用量（`input_tokens` / `cached_input_tokens` / `output_tokens`）の取得方法（`tmp/peer-teams/*/peer_state/*.json` では取得できているため、同じ仕組みが使える見込み）
3. レート制限・認証切れ・ネットワーク断時の終了コードと stderr のパターン（`FAIL`→`backoff` と `STOP` の振り分け用）
4. `claude -p --resume "$sid" --model opus` で、元が `sonnet` のセッションを `opus` に切り替えて再開できるか（`REVIEW_FIX_MODEL` を使う場合）

## 作る順と検証

### 作る順

1. **段 1（CLI 実機確認＋`bin/relay-review` 単体）**
   - 上記の未確認事項 4 点を実機で確認
   - `bin/relay-review` と出力 JSON スキーマ・共通レビュープロンプトを作成し、単体テスト（偽 `CODEX_BIN` で PASS / FIX / 2回目後出し抑制 / タイムアウト / 不正JSON リトライ / dirty 検知）を通す
2. **段 2（`bin/agent-relay` 本体統合）**
   - `config` 読み込み、`review_gate_lane`、`commit_and_merge_phase` への組み込み、起こし直し後の再レビュー、`phase=reviewing|review_fixing` の復旧・`status`・`clear_lane_files`、`RELAY_REVIEW_EXTERNAL=1`、`separate_bugs` 反映（`handover` / `new_md`）
   - `templates/config`・`README.md` の更新
3. **段 3（結合テスト＋小規模実運用）**
   - `tests/test_codex_review.py` を追加し、偽 `CLAUDE_BIN` ＋偽 `CODEX_BIN` で以下をすべて自動検証：
     1. 初回 PASS → マージ成功、`review-usage.tsv` 記録
     2. 1 回目 FIX → `--resume` 修正 → 2 回目 PASS → マージ成功
     3. 2 回修正しても `blocking` 残存 → `STOP` して `relay/stopped` 退避（`main` は進まない）
     4. `CODE_PATHS` 外の変更のみ → Codex 未実行でマージ
     5. `[要承認]` 項目 → Codex PASS 後も `STOP: 要承認` が維持される
     6. `separate_bugs` が `handover` / `new_md`（`先頭:` 含む）に上限件数以内で正しく反映される
     7. `rebase` 衝突の起こし直しでコード変化 → 自動で再レビューが走る
     8. `phase=reviewing` 途中で落ちた後の再起動復旧（未承認は再レビュー、承認済みはマージのみ）
     9. `REVIEW_BACKEND=claude`（既定）の既存テスト全件が一切壊れないこと
     10. 優先順位（項目タグ `[レビュー:codex]` / `[レビュー:claude]` ＞ 環境変数 `REVIEW_BACKEND` ＞ `config`）と、同一案件内での Claude／Codex 混在動作
   - 実案件（またはテスト用リポジトリ）で 3〜5 項目だけ `REVIEW_SEPARATE_BUGS=handover` で試験稼働し、Codex の指摘の厳しさ・プロンプトを調整する
