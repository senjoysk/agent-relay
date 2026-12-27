# 完了後の自動「意図レビュー」（Intent Review）設計書

- 位置づけ：完了ステータス再分化（Step 1：コミット `155226a` で実装済みの `done-status.json`）に続く **Step 2** の統合設計書。
- ステータス：静的意図レビュー（Step 2-A）は設計レビュー（Rev 1〜Rev 3）反映済み。実ブラウザ検証・公開ゲート（Step 2-B）との統合方針を確定済み。
- ゴール（チェック → 公開 → 正式完了のパイプライン）：
  1. **静的意図レビュー（Step 2-A）**：`intents/<Qnn>.md` がある項目を正本として Codex（既定）／Claude（OS 隔離）がコード・docs と意図のズレを自動検出（案A・方針B）。
  2. **実ブラウザ検証（Step 2-B）**：`CHECK:` が付いた項目を Claude（ブラウザ権限付き・直列 1 本）が実機操作＋スクショ検証し、問題なければ `CHECK:` を自動 `resolved`（証跡スクショを保存）。バグがあれば公開をブロック。
  3. **公開（`PUBLISH`）ゲートと一括解消（Step 2-A）**：他のチェックがすべて通った項目だけを「公開可能（`publish_ready`）」とし、公開完了時に一括解消して正式完了（`done`）へ進める。
  4. **`CHECK:` 書き忘れ補助検出（Step 2-A）**：完了文に確認依頼があるのに `state` へ `CHECK:` を書き忘れた項目を機械補完し、未確認のまま `done` になる漏れを防ぐ。

---

## 1. 背景と目的
Step 1（`done-status.json`）では、完了キューを `done`（正式完了）と `provisional`（仮完了・要確認）に分け、仮決め・ヒアリング追加・確認依頼（`PUBLISH:`/`CHECK:`）の 3 条件を機械検出し、別対処 Q の連鎖解消とダッシュボード表示を実装した。

Step 2 の目的は、**「キュー発行時の要件・意図と、実装後の差分にズレがないか」** を、親セッションを生き残らせずに自動でチェックし、ズレや未完があれば Step 1 の台帳（`done-status.json`）上で `provisional`（仮完了・要確認）として可視化・解消管理できるようにすることである。

---

## 2. 設計原則・既存契約との整合
1. **`queue.md` の 1 行書式は変更しない**：`- Q? ...` のまま維持し、意図メモは別ファイル（`<DIR>/intents/<Qnn>.md`）として扱う。
2. **案A（ハイブリッド運用）**：
   - 配布時にスナップショットされた `intents/<Qnn>.md` がある項目は、それを正本として完了後に独立 read-only 意図レビューを実行する。
   - `intents/<Qnn>.md` が無い項目は既定ではレビューをスキップする（`INTENT_REVIEW_FALLBACK_QUEUE=1` が明示された場合のみ、完了時点の queue 行本文を基準に簡易レビューする）。
   - `INTENT_REVIEW=0` で案件単位の無効化を可能とする（既定は `INTENT_REVIEW=1`）。
3. **単一のステータス導出規則を維持（Step 1 不変条件）**：
   - `done_status_view.derive_status(rec)` は引き続き「`checks` に `state != 'resolved'` が 1 件でもあれば `provisional`、すべて `resolved`（または 0 件）なら `done`」の単一規則を維持する。
   - 意図レビューの `needs_fix`・`unclear`・`error` は `checks` 配列のチェック項目として表現する。これにより Step 1 の `resolve` / `link` / `unlink` / `reopen` / 連鎖解消 / ダッシュボード表示がそのまま効く。
4. **本体ループの安全境界を守る**：
   - 意図レビューの一時障害・タイムアウト・スキーマ不正・バイナリ／フラグ不足・中断で、リレー本体を `HOLD` や `STOP` にしない（`main` へのマージはすでに完了済み）。
   - 失敗・中断時は `intent_review.status = "error"` と `kind = "intent_review_error"` チェックを台帳に残し、`agent-relay <案件> done-status review <Qnn>` で後から再実行可能にする。
5. **ロック所有権・純粋読取・削除契約・公開リポ契約の維持**：
   - `bin/relay-done` の更新系コマンドは呼び出し元（`bin/agent-relay`）が `with_lock "$DIR/lock"` を保持した状態で呼ぶ（自己デッドロック禁止）。
   - `dashboard/done_status_view.py` と `serve.py` の GET/HEAD は引き続き純粋読取（副作用・`config` の source・外部コマンド実行なし）。
   - 新規機能のファイル削除・回収には `rm` / `unlink` を一切使わない（`intent remove` は `/usr/bin/trash`、レーン一時ファイルの回収は世代退避 `os.replace`＋必要時 `/usr/bin/trash`）。
   - 公開リポ契約（`AGENTS.md`）：汎用名（`<案件>`・`demo`・`/path/to/...`）のみ。

---

## 3. 意図メモの管理と CLI

### 3.1 保存場所・バリデーション・テンプレート
- 保存先：`<DIR>/intents/<Qnn>.md`
  - `<Qnn>` は `^Q\d+$` のみ許可。
  - パス解決時は `intents/` 直下の通常ファイル（symlink 不可、`resolve()` が `intents/` 配下であること）を検証する。
- サイズ上限：64 KiB（UTF-8 バイト長で `<= 65536` かつ空白除去後に 1 文字以上。違反時は拒否）。
- テンプレート：`templates/intent.md`（リポジトリ同梱）。
  ```markdown
  # 意図メモ

  ## 目的・背景
  -

  ## 合意した仕様・具体例
  -

  ## やらないこと（非ゴール・変えてはいけない動き）
  -

  ## 注意点・落とし穴
  -
  ```
- 内容ハッシュ：`intent_hash = sha256(utf8_bytes)[:16]`。

### 3.2 `queue-edit insert` の一体操作（先コミット順序）
- 書式：`agent-relay <案件> queue-edit insert --top|--after Qnn [--exclusive ...] [--barrier] [--intent-file <path> | --intent-stdin] "<行>"`
- 実行手順（すべて `with_lock "$DIR/lock"` 保持下、`bin/relay-ops` の `_queue_edit_insert` 内で実行）：
  1. `--intent-file` と `--intent-stdin` の排他チェック。意図本文を読み込み、サイズ上限（64 KiB）と非空を検証。
  2. 行構文・排他タグ・`used_ids` 重複チェックを行い、挿入する確定 ID（`assigned_id` または明示 `Qnn`）を決定する。確定 ID が `^Q\d+$` でなければエラー終了（`queue.md` 未変更）。
  3. `<DIR>/intents/<確定Qnn>.md` が既に存在する場合は上書き防止のためエラー終了（`queue.md` 未変更）。
  4. **先に意図メモを耐久配置する**：`<DIR>/intents/.staging/` に一時ファイルを書いて `flush` + `os.fsync` → `os.replace` で `<DIR>/intents/<確定Qnn>.md` へ配置（親ディレクトリも `fsync`）。ここで失敗したら `queue.md` 未変更のまま非 0 終了。
  5. 次に `_queue_edit_end` で `queue.md` を原子的更新する。
  6. `_queue_edit_end` が失敗（`rc != 0`）した場合は、手順 4 で新規配置した `<DIR>/intents/<確定Qnn>.md` を `<DIR>/intents/.trash/<確定Qnn>.rollback.<ts>.md` へ `os.replace` でロールバックして非 0 終了。
  7. 両方成功してロックを解放した時点で、`queue.md` と `intents/<確定Qnn>.md` の両方が必ず揃っている。既存の stdout 出力（自動採番された `Qnn` 等）は維持する。

### 3.3 単体 CLI：`agent-relay <案件> intent <subcommand>`
- `intent template`：`templates/intent.md` を標準出力へ出す（ロック不要）。
- `intent set <Qnn> [--file <path>]`：`Qnn` 検証・サイズ／非空検証のうえ、`with_lock "$DIR/lock"` 下で `<DIR>/intents/.staging/` 経由 `fsync` + `os.replace` により `<DIR>/intents/<Qnn>.md` へ原子的保存。
- `intent show <Qnn>`：`<DIR>/intents/<Qnn>.md` を出力（未存在時は終了コード 1）。
- `intent remove <Qnn>`：`with_lock "$DIR/lock"` 下で検証済み通常ファイル `<DIR>/intents/<Qnn>.md` を `/usr/bin/trash <path>` でゴミ箱へ移す（`/usr/bin/trash` が存在しない非 macOS 環境のみ `<DIR>/intents/.trash/<Qnn>.removed.<ts>.md` へ `os.replace`）。`unlink` は使用しない。未存在時は終了コード 1。

---

## 4. 意図レビューのライフサイクル・耐久境界・クラッシュ復旧

### 4.1 配布時の耐久順序とメタデータ固定
`dispatch_lane_locked()`（`bin/agent-relay`、`$DIR/lock` 保持中）の書き込み順序を以下のように固定する：
1. `clear_lane_files "$lane_dir"` を呼ぶ（先頭で `archive_lane_intent_files` を 1 度だけ実行し、前回の新規意図関連ファイルを世代退避する）。
2. **`item` と `phase` を書く前に**、`bin/relay-ops snapshot-lane-intent "$DIR" "$lane_dir" "$item" "$INTENT_REVIEW" "$INTENT_REVIEW_FALLBACK_QUEUE"` を実行し、以下を原子的書き込み＋`fsync` で完成させる：
   - 一意な `dispatch_id`（`YYYYMMDDTHHMMSSZ-<8hex>`）を発行する。
   - `item` が `^Q\d+$` で `<DIR>/intents/<item>.md` が存在する場合：
     - `<DIR>/intents/<item>.md` を `$lane_dir/intent.md` へ原子的コピー＋`fsync`。
     - `source = "intent_file"`, `intent_hash = sha256(bytes)[:16]`。
   - 存在しない場合：
     - `$lane_dir/intent.md` は作らない。
     - `INTENT_REVIEW_FALLBACK_QUEUE == 1` かつ `item` が `^Q\d+$` なら `source = "queue_line"`、そうでなければ `source = "none"`。`intent_hash = ""`。
   - `review_required = (INTENT_REVIEW == "1") and bool(QID_RE.match(item)) and (source in ("intent_file", "queue_line"))`。
   - `$lane_dir/intent_meta.json` を原子的書き込み＋`fsync`：
     ```json
     {
       "schema_version": 1,
       "item": "Q12",
       "dispatch_id": "20261227T025500Z-a1b2c3d4",
       "review_required": true,
       "source": "intent_file",
       "intent_hash": "<16hex or empty>",
       "intent_review_enabled": true,
       "fallback_queue": false,
       "snapshotted_at": "2026-12-27 02:55:00"
     }
     ```
   - `snapshot-lane-intent` が失敗した場合は `item` を書かずにエラーを返し配布を中止する。
3. 次に `line`、`newnums`、`phase=work` を書き、**最後に `item` を原子的書き込みする**（起動時回収は `[ -s "$lane_dir/item" ]` を残存レーンのゲートとしているため、`item` が見えた時点で `intent_meta.json` / `intent.md` が確実に完成済みとなる）。

### 4.2 0コミット完了の接続と no-op receipt の耐久境界
- `bin/relay-ops merge-receipt noop <lane_dir> <repo>` を新設する：
  - 既存 `merge-receipt` と **完全に同一のスキーマ**（`state = "committed"`, `short_commits = []`）で `$lane_dir/merge-receipt.json` を原子的書き込み＋`fsync` する：
    ```json
    {
      "schema_version": 1,
      "state": "committed",
      "noop": true,
      "base_oid": "<main 40hex>",
      "head_oid": "<main 40hex>",
      "commits": [],
      "short_commits": []
    }
    ```
- `run_lane_worker()` の `COMMITS == 0` 枝（`CONTINUE*|DONE*` および `STOP: 要承認*`）：
  1. 既存の `restore_temp_stash` / `leftover` 処理を実行する。
  2. `HOLD` が無く、`lane_dir/done.md` が非空かつ `item` が `^Q\d+$` なら：
     - `"$OPS" merge-receipt noop "$lane_dir" "$REPO"` を実行。
     - **直後に `echo merged > "$lane_dir/phase"` を書く**（完了状態の耐久化）。
     - 共通関数 `run_intent_review_phase "$n" "$item"` を呼ぶ。
  3. それ以外（`HOLD` あり・`done.md` 空・`inbox` 等）は従来どおり `echo finished > "$lane_dir/phase"`。
- さらに `merge-receipt noop` 書き込み後・`phase=merged` 書き込み前の窓も塞ぐため、起動時回収の `work|fixing|""` 枝の先頭で、`$lane_dir/merge-receipt.json` が `state == "committed"` かつ `noop == true` であれば `echo merged > "$lane_dir/phase"` として即 `reap_lane "$n"` へ進める（会話再実行を完全に防止）。

### 4.3 共通関数 `run_intent_review_phase` と `stop --now` 接続
`commit_and_merge_phase` の `mrc == 0`（`phase=merged` かつ `leftover` 処理完了直後、`HOLD` なし）または 0 コミット完了枝の `phase=merged` 直後に呼ぶ：
1. `$lane_dir/done.md` が空、または `$lane_dir/intent_meta.json` の `review_required != true` の場合：
   - 対象外の理由（`skipped_disabled` または `skipped_no_intent`）を `$lane_dir/intent_review_result.json` へ原子的書き込みし、`echo finished > "$lane_dir/phase"` で return 0。
2. レビュー対象（`review_required == true`）の場合：
   - `echo intent_review > "$lane_dir/phase"` を書く。
   - **既存の `watch_new_id` + `CPID` + `watch_start_stop_only` + `lane_wait_child` 契約へ接続する**：
     ```zsh
     watch_new_id
     lane_cut_check
     "$INTENT_REVIEW_BIN" run \
       --dir "$DIR" --repo "$REPO" --lane-dir "$lane_dir" --item "$item" \
       --out "$lane_dir/intent_review_result.json" \
       --log "$lane_dir/intent_review.log" \
       --backend "$INTENT_REVIEW_BACKEND" \
       --model "$INTENT_REVIEW_MODEL" \
       --effort "$INTENT_REVIEW_EFFORT" \
       --idle-timeout "$INTENT_REVIEW_IDLE_TIMEOUT" \
       --max-wall-sec "$INTENT_REVIEW_MAX_WALL_SEC" &
     CPID=$!
     watch_start_stop_only "$CPID"
     lane_wait_child
     ```
   - `stop --now` による SIGTERM 到着時：
     - `lane_cut()` が `CPID` へ TERM を送り、`watch_start_stop_only` の `WPID` 側で `CPID` とそのモデル子孫グループの終了完了まで待機してから抜ける。
     - これにより、`cut_active_lanes()` が即座に `reap_lane`・レーン再利用へ進んだ後で旧 helper が遅れて result/log を書き戻す競合を完全に防ぐ。
   - `lane_wait_child` が通常終了後、万一 `$lane_dir/intent_review_result.json` が未生成・破損していた場合は、呼び出し側で構造化 `status="error"` JSON を原子的書き込みする。
   - 最後に `echo finished > "$lane_dir/phase"` を書いて return 0。

### 4.4 `merged` / `intent_review` 回収時の `temp_stash` 保護とクラッシュ補完
1. **`reap_lane` 先頭での `temp_stash` 保護**：
   - `reap_lane` が `ph` = `merged` / `intent_review` / `finished` を回収する際、`$lane_dir/temp_stash` が存在し非空であれば、`finish_and_upkeep_locked` の前に `save_sha_as_leftover` を実行する（成功時は `$lane_dir/temp_stash` を `prev_intent/` へ退避、失敗時は `write_leftover_hold` で `HOLD` を立てて未コミット残りを保護）。
2. **`cmd_finish_lane` 内のクラッシュ補完と `completion_id`**：
   - `cmd_finish_lane` は `$lane_dir/intent_meta.json` を読む（非 export 環境変数に依存しない）。
   - `dispatch_id` を `intent_meta.json` から取得し、初回 `finish-state.json` 生成時に：
     - `content_hash = sha256(json([commits, done_line]))[:16]`
     - `completion_id = sha256(json([dispatch_id, commits, done_line]))[:16]`（`dispatch_id` が無い旧レーン互換時のみ従来の `sha256(json([commits, done_line]))[:16]`）
     を確定して `finish-state.json` に固定する。
   - `is_completed_q == True` のとき：
     - `$lane_dir/intent_review_result.json` が存在し JSON 妥当なら、そのまま `done_payload.intent_review` に固定する。
     - 存在しない／破損している場合：
       - `intent_meta.json` の `review_required == True` であれば、**自動的に `status = "error"` の構造化結果を合成して `done_payload.intent_review` に固定する**（`source`, `intent_hash` は `intent_meta.json` から取得、`review_id` を新規採番、`error = "意図レビューが中断された（クラッシュまたはすぐ停止）— done-status review で再実行可"`）。
       - `intent_meta.json` の `review_required == False` なら `status = "skipped_disabled"`（`intent_review_enabled == False`）または `"skipped_no_intent"` を固定。
       - 旧互換（`intent_meta.json` 自体が無い場合）のみ、`finish-lane` の明示引数 `--intent-review` / `--intent-fallback-queue` をフォールバック参照する。

### 4.5 レーン新規ファイルの回収（`rm`/`unlink` 不使用・単一所有箇所）
- 新規 4 ファイル（`intent.md`, `intent_meta.json`, `intent_review_result.json`, `intent_review.log`）は `clear_lane_files()` の既存 `rm -f` リストに **追加しない**。
- `bin/relay-ops archive-lane-intent <lane_dir>` を新設し、**`clear_lane_files()` の先頭 1 か所だけ**から呼ぶ（二重呼出しなし）：
  - 存在する新規 4 ファイルを検証済みレーン内パスから `$lane_dir/prev_intent/<ts>-<pid>/` へ `os.replace` で移動する。
  - `$lane_dir/prev_intent/` 内の過去世代が 5 件を超えたら、古い世代ディレクトリを `/usr/bin/trash` で片付ける。
  - 非 macOS で `/usr/bin/trash` が存在しない場合は、過去世代が上限（例：20 件）を超えたときに警告ログを出して管理者向け手動整理を案内する（`rm`・`unlink` は使用しない）。

### 4.6 全フェーズ状態遷移表と更新分岐一覧

| phase | 耐久済みファイル | 通常遷移先 | クラッシュ後 `start` | `stop`（終わったら停止） | `stop --now`（すぐ停止） | `relay-service` / `now.py` 表示 |
|---|---|---|---|---|---|---|
| `work` / `fixing` | `intent.md`, `intent_meta.json`, `line`, `newnums`, `item` | `reviewing` / `merging` / `merged`(0commit) / `finished` | `noop committed receipt` あれば即 `reap_lane`、それ以外は resume | 完遂して `reap_lane` | 中断・`left_why` 記録 | 作業中 / 起こし直し |
| `reviewing` / `review_fixing` / `review_stopped` | 同上 + `state` | `merging` / `finished` | `merge_only` 再開 | 完遂して `reap_lane` | 中断・`left_why` 記録 | レビュー中 等 |
| `merging` | 同上 + `merge-receipt(pending)` | `merged` | `merge_only` 再開 | 完遂して `reap_lane` | 短時間で完遂または中断 | 取り込み中 |
| `merged` | `merge-receipt(state=committed)` | `intent_review` / `finished` | `reap_lane`（`temp_stash` 保護 + クラッシュ補完） | 完遂して `reap_lane` | `cut_active_lanes` で即 `reap_lane`（`temp_stash` 保護 + クラッシュ補完） | 取り込み済み・後始末 |
| `intent_review` | 同上 + `intent_meta.json` | `finished` | `reap_lane`（結果あれば採用、無ければクラッシュ補完） | 意図レビュー完了まで待ち `reap_lane` | `lane_cut` → `WPID` が `CPID`/子グループ終了を完全待機 → `cut_active_lanes` で即 `reap_lane`（クラッシュ補完） | 意図レビュー中 |
| `finished` | `intent_review_result.json` | `finishing` | `reap_lane` | `reap_lane` | `cut_active_lanes` で即 `reap_lane` | 後始末待ち |
| `finishing` | `finish-state.json` | `reaped` / `held` | `reap_lane`（`done_record_fails>=3` 時は自動復旧抑止） | `reap_lane` | `reap_lane` | 後始末中 |
| `reaped` | `done-status.json` 更新済 | `clear_lane` | `clear_lane` | `clear_lane` | `clear_lane` | 空き（後始末済み） |

更新対象となる全 `phase` 分岐：
1. `bin/relay-service`: `VALID_LANE_PHASES` に `"intent_review"` 追加、`terminate_lane_workers()` の `left_why` 除外タプルに `"intent_review"`, `"finishing"` 追加、`cmd_status()` に `intent_review`（`意図レビュー中`）・`finishing`（`後始末中`）追加。
2. `bin/agent-relay`: `cut_active_lanes()` と起動時回収に `intent_review` 追加、起動時 `work` 枝に `noop committed receipt` 検出追加、`mark_left_why` で `merged|intent_review|finished|finishing` を除外。
3. `dashboard/now.py`: phase ラベル分岐に `intent_review`（`意図レビュー中`）・`finishing`（`後始末中`）追加。

---

## 5. 手動実行・再実行 CLI と楽観ロック・回復可能な不変レポート

### 5.1 CLI 契約
```text
agent-relay <案件> done-status review <Qnn> [--backend codex|claude] [--fallback-queue] [--force]
```
- 対象：`done-status.json` に記録済みの `<Qnn>`。
- OID 検証：`base_oid`・`head_oid` が `^[0-9a-f]{40}([0-9a-f]{24})?$` に一致し、`git -C "$REPO" cat-file -t <oid>` が両方 `commit` であることを確認。
- 意図ソース優先順位：
  1. `<DIR>/intents/<Qnn>.md` が存在すれば `source = "intent_file"`。
  2. 不在で `--fallback-queue` 指定あり OR `INTENT_REVIEW_FALLBACK_QUEUE == 1` なら台帳 `summary` を使用（`source = "queue_line"`）。
  3. いずれも無ければ終了コード 1 で案内して終了。
- `--force`：`--force` なしでは同一 `intent_hash`・`base_oid`・`head_oid` で既に `status == "ok"` ならスキップ（終了コード 0）。`--force` ありは再実行するが、**CAS は絶対に無効化しない**。

### 5.2 ロック境界・厳格 CAS・回復可能な不変レポート
1. ロックなし読取：`done-status.json` から `completion_id`, `base_oid`, `head_oid`, `cur_gen = (intent_review.review_generation or 0)` と意図スナップショットを取得。
2. ロックなしレビュー実行：一時ファイルへ `bin/relay-intent-review run ...` を実行（一意 `review_id = YYYYMMDDTHHMMSSZ-<8hex>` を発行）。
3. 短時間 `with_lock "$DIR/lock"` での `bin/relay-done apply-review`：
   - **CAS 検証**：`completion_id`, `review_generation`, `base_oid`, `head_oid` が一致し、`source == "intent_file"` なら現行 `<DIR>/intents/<Qnn>.md` のハッシュも `expected_intent_hash` と一致すること。不一致なら中止（終了コード 1）。
   - **回復可能な不変レポート配置**：
     1. レポート本体をシリアライズし、`report_bytes` と `report_sha256` を算出。
     2. 確定先 `<DIR>/intents/reviews/<Qnn>.<review_id>.json` が既に存在する場合：内容が `report_sha256` と完全一致すれば再利用（前回台帳保存前クラッシュからの回復）、異なれば衝突エラーで中止（既存レポートを絶対に上書きしない）。
     3. 未存在の場合：`<DIR>/intents/reviews/.tmp.<Qnn>.<review_id>.<pid>.json` に権限 `0600` で書いて `fsync` → 確定先へ `os.replace`（親ディレクトリ `fsync`）。
     4. 続けて `done-status.json` を `review_generation = cur_gen + 1`、`report_path = "intents/reviews/<Qnn>.<review_id>.json"`、`checks` 遷移＋`_apply_transitions` を適用して原子的保存。
   - 終了後 `refresh_dashboard` & `refresh_now`。

---

## 6. 独立意図レビュー実行ヘルパー（`bin/relay-intent-review`）

### 6.1 設定変数と環境変数上書き
以下 **7 変数すべて** を `bin/relay-service` の `ALLOWED_PASSTHROUGH_ENV` タプルに個別列挙する。さらに `ALLOW_EMPTY_PASSTHROUGH_ENV = {"INTENT_REVIEW_MODEL"}` を設け、`build_service_env()` は `k in ALLOW_EMPTY_PASSTHROUGH_ENV` かつ `k in os.environ` なら空文字 `""` でもそのまま透過する。

`bin/agent-relay` でも `config` を source する前に **存在フラグ付き** で退避し（`HAS_ENV_INTENT_REVIEW_MODEL="${INTENT_REVIEW_MODEL+1}"`; `ENV_INTENT_REVIEW_MODEL="${INTENT_REVIEW_MODEL:-}"`）、source 後に `[ -n "$HAS_ENV_INTENT_REVIEW_MODEL" ] && INTENT_REVIEW_MODEL="$ENV_INTENT_REVIEW_MODEL"` で空文字も含めて復元＋型検証する。

| 変数名 | 既定値 | 検証規則 | 備考 |
|---|---|---|---|
| `INTENT_REVIEW` | `1` | `0` または `1` | 全体トグル |
| `INTENT_REVIEW_FALLBACK_QUEUE` | `0` | `0` または `1` | 案A既定 `0` |
| `INTENT_REVIEW_BACKEND` | `codex` | `codex` または `claude` | 実行エンジン |
| `INTENT_REVIEW_MODEL` | `""` | 空白なし文字列（空文字を正規値として許可） | 空＝バックエンド既定（Codex時は `CODEX_MODEL`）。環境変数空文字で既定復帰可 |
| `INTENT_REVIEW_EFFORT` | `medium` | `medium` または `high` | Codex・Claude 共通（Codex: `model_reasoning_effort`、Claude: `--effort`） |
| `INTENT_REVIEW_IDLE_TIMEOUT` | `180` | 正の整数（秒） | 無進捗タイムアウト |
| `INTENT_REVIEW_MAX_WALL_SEC` | `600` | 正の整数（秒、`>= IDLE_TIMEOUT`） | 総時間上限 |

### 6.2 バックエンド別の厳格な read-only 隔離と capability check

#### 起動前 capability check
各バックエンドの実行直前に `<bin> --help`（Codex は `codex exec --help`）を 1 回検査し、必須フラグが揃っていることを確認する。不足時・バイナリ不在時はモデルを呼ばず構造化 `status = "error"`（`error_code = "unsupported_cli_flags"` 等）を返す。

#### Codex バックエンド（既定）
- 必須フラグ：`--ignore-user-config`, `--ignore-rules`, `--skip-git-repo-check`, `--sandbox`, `--ephemeral`, `--output-schema`, `--output-last-message`, `--json`, `--cd`。
- 実行コマンド：
  ```text
  codex exec --ignore-user-config --ignore-rules --skip-git-repo-check \
    --sandbox read-only --ephemeral --output-schema <schema> --output-last-message <out> \
    --json --cd <REPO> [--model <M>] --config model_reasoning_effort="<E>"
  ```
- 独自プロセスグループ（`start_new_session=True`）で起動し、SIGTERM/SIGINT・`IDLE_TIMEOUT`・`MAX_WALL_SEC` でグループごと停止する。
- プロンプトに意図メモ・`git log --oneline <base>..<head>`・`git diff --stat <base>..<head>` を埋め込み、`<base>..<head>` および `git show <head>:<path>` を一次根拠にするよう明示する（0コミット時は差分なしと明示）。

#### Claude バックエンド（OS サンドボックス＋空一時 cwd＋全カスタマイズ無効）
1. **OS サンドボックス必須境界（macOS `/usr/bin/sandbox-exec`）**：
   - `/usr/bin/sandbox-exec` が存在しない環境（非 macOS 等）では安全境界未達として Claude バックエンドの実行を拒否し、構造化 `status = "error"`（`error_code = "sandbox_unavailable"`）を返す。
   - Seatbelt プロファイル（実装時に default deny ベースの最小 allowlist をコード固定し、実 Claude・モック両方で実機テストする）：
     - 実行バイナリ・動的ライブラリ・認証読取・API HTTPS 通信・プロセス専用一時領域への書込のみ許可。
     - `(deny file-read* (subpath "<REAL_REPO>"))`
     - `(deny file-write* (subpath "<REAL_REPO>"))`
     - `(deny file-write* (subpath "<REAL_DIR>"))`
     - 専用一時領域以外への書込を全面遮断。
2. **信頼済み空作業ディレクトリ**：
   - 毎実行ごとに `tempfile.TemporaryDirectory(prefix="relay-intent-claude-")`（権限 `0700`）を作成し、`cwd` をその空ディレクトリに固定する（`REPO` を `cwd` にしない）。
3. **CLI 隔離フラグ（capability check 対象）**：
   ```text
   /usr/bin/sandbox-exec -f <profile.sb> \
     claude -p --safe-mode --restricted --tools "" \
     --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
     --disable-slash-commands --permission-mode plan --permission-prompts none \
     --no-session-persistence --output-format json \
     --json-schema <schema_str> --effort <medium|high> [--model <M>]
   ```
4. **スナップショット入力と 120 KiB 切詰め完全性ルール**：
   - Python 側で `git -C <REPO> diff <base> <head> --` と `git -C <REPO> log --stat <base>..<head>` を取得する（0コミット時は空差分）。
   - `diff` の UTF-8 バイト長が `CLAUDE_MAX_DIFF_BYTES = 120000` を超えた場合は、**モデルを呼ばずに即座に `status = "unclear"`, `diff_truncated = true`** を返す。
   - 安全側正規化でも `diff_truncated == true` なら絶対に `ok` を許さず `unclear` に強制する。

### 6.3 出力 JSON Schema・サイズ上限・サニタイズ
- `schema_version: 1`, `verdict: ok|needs_fix|unclear`, `summary (<=400)`, `findings (<=20)`（各要素 `id<=24`, `severity: mismatch|missing|unintended|note`, `title<=120`, `expected<=300`, `actual<=300`, `location<=200`）。
- 安全側正規化：`mismatch`/`missing`/`unintended` が 1 件以上あれば `verdict="needs_fix"` 強制、`needs_fix` なのに重大指摘 0 件なら合成 1 件、`diff_truncated==true` なら `unclear` 強制。
- 捕捉上限 4 MiB、保存レポート上限 128 KiB、権限 `0600`、制御文字除去＋秘密パターンマスキング。
- 使用量記録：`<DIR>/intent-review-usage.tsv` へ `flock` 保護で追記。

---

## 7. `done-status.json` スキーマ拡張・冪等性・状態遷移
- `schema_version: 1` 後方互換維持。`VALID_KINDS` に `'intent_mismatch'`, `'intent_review_error'` 追加。
- `items[Qnn]` にオプショナルな `content_hash` と `intent_review`（`review_id`, `review_generation`, `status`, `source`, `intent_hash`, `reviewed_at`, `backend`, `model`, `base_oid`, `head_oid`, `summary`, `findings_count`, `error`, `report_path`）を追加。
- **`cmd_record` 冪等・巻き戻し防止規則**：
  - 新規イベント（`existing is None` または `existing.completion_id != completion_id` — `dispatch_id` を含むため再完了は必ず別 ID）：初回 `intent_review` を `review_generation = 1` で記録し、不変レポート保存＋チェック反映。
  - 同一イベント再適用（`existing.completion_id == completion_id`）：既存の `intent_review` に `review_generation >= 1` が既にあれば **絶対に上書き・巻き戻ししない**。未設定時のみ初回適用。
- **チェック反映規則（初回 & `apply-review`）**：
  - `needs_fix`：重大指摘を最大 10 件（超過は要約 1 件）`kind: "intent_mismatch"` で追加（同一 `fingerprint` 重複なし、手動 `resolved`/`linked` 保護）。既存 `open` な `intent_review_error` は自動 `resolved`。
  - `unclear` / `error`：`open` な `intent_review_error` を最新化、無ければ 1 件追加（過去に `resolved` されていた場合は `g{new_gen}` 付き新 `fingerprint`）。
  - `ok`：`open` な `intent_review_error`・`intent_mismatch` を自動 `resolved`（`resolved_by = "intent_review"`）。`linked` と既存 `resolved` は不変。
  - 全更新後に `_apply_transitions(data, before_statuses, now_str)` で前向き連鎖解消・逆伝播を貫徹。

---

## 8. ダッシュボードと CLI 表示の拡張
- `dashboard/done_status_view.py`（純粋読取維持）：`counts` に `'intent_mismatch'`, `'intent_ok'`, `'intent_error'` を全返却枝（`missing`/`invalid`/`unsupported_schema`/`ok`）で数値返却。欠損・破損した `intent_review` フィールドは安全に無表示へフォールバック。
- `dashboard/build.py` / `dashboard/serve.py` / `dashboard/now.py`：`意図ズレ` フィルタ・バッジ追加、`serve.py` サマリー行へ反映、`now.py` へ `intent_review` / `finishing` phase ラベル追加。
- `bin/relay-done show <Qnn>`：`report_path` を `<DIR>/intents/reviews/` 配下の通常ファイル（symlink 不可、`<= 128 KiB`、JSON 妥当）に限定して安全読取し、全指摘の `expected` / `actual` / `location` を表示。破損・不正パスでもクラッシュせず警告 1 行で要約表示を継続。

---

## 9. テスト計画（`tests/test_intent_review.py`）
1. `intent template / set / show / remove`（境界値・パストラバーサル・symlink 拒否、`/usr/bin/trash` または `.trash/` 移動、`unlink` 不使用）。
2. `queue-edit insert --intent-file / --intent-stdin`（先コミット順序、競合時ロールバック、既存上書き拒否）。
3. 配布時スナップショット順序（`item` 書込み前クラッシュでゴミが残らない、`item` 存在時は必ず `intent_meta.json` あり、配布後 `intent set/remove` の影響を受けない）。
4. 0 コミット完了（`state="committed"` + `noop=true` + `short_commits=[]` receipt、直後クラッシュで会話再実行せず `reap_lane` に進むこと、自動レビュー実行）。
5. `phase=merged` 直後クラッシュ（`temp_stash` 保護＋クラッシュ補完）、`phase=intent_review` 中の `stop --now`（`watch_start_stop_only` + `CPID` → 回収後の残存プロセス 0 件・遅延再生成なし＋クラッシュ補完）。
6. `completion_id` 衝突防止（0 コミット・同一 `done_line` の再完了が別 `dispatch_id` で新イベントとして記録されること）と `finish-state.json` 再適用での巻き戻し防止。
7. `bin/relay-intent-review`（モック Codex・モック Claude・実 `sandbox-exec`）：
   - capability check、`ok`/`needs_fix`/`unclear`/タイムアウト/不正JSON/矛盾正規化。
   - Claude バックエンド：macOS `sandbox-exec` 上で `REPO` 読取・書込と `DIR` 書込が実際に `EPERM` で拒否されること、`--safe-mode --restricted --tools ""` 付与、120 KiB 超でモデル非呼出・即 `unclear`。
   - プロンプトインジェクション文字列・制御文字・秘密パターンマスキング。
8. `apply-review` の厳格 CAS・不変レポート回復（同一内容再利用・別内容衝突拒否）・再レビュー `needs_fix ↔ ok` での前向き連鎖解消＆逆伝播。
9. `relay-service` の 7 変数透過（特に `INTENT_REVIEW_MODEL=""` 空文字上書き）と `agent-relay` 環境変数復元・バリデーション、全 `phase` 表示。
10. レーン回収の世代退避（`prev_intent/` 移動・`rm`/`unlink` 不使用）、`done_status_view.py` / `serve.py` 純粋読取・旧レコード互換・破損 `report_path` 耐性。

---

## 10. 設計レビュー経緯（Rev 1〜Rev 3 で解消した主要論点）
- **マージ後クラッシュ窓**：`intent_meta.json` への `review_required` 固定＋`cmd_finish_lane` での欠損補完（`intent_review_error`）＋`reap_lane` 先頭での `temp_stash` 保護で解消。
- **0 コミット完了**：`merge-receipt noop`（`state="committed"`, `short_commits=[]`）＋直後 `phase=merged`＋起動時 `noop` 検出で解消。
- **`queue-edit insert` 部分成功**：案件ロック内で意図メモ先コミット → `queue.md` 更新 → 失敗時 `.trash/` ロールバックで解消。
- **発行時意図の揺れ・並行再レビュー競合**：配布時スナップショット（`item` より先に耐久配置）＋一意 `dispatch_id` 含む `completion_id`＋`review_generation` / `intent_hash` 含む厳格 CAS＋回復可能な不変レポートで解消。
- **`finish-state.json` 再適用巻き戻し**：同一 `completion_id` 再適用時は既存 `review_generation >= 1` を不変保護することで解消。
- **Claude 実行隔離・大規模差分**：`sandbox-exec` 必須化＋空一時 cwd＋`--safe-mode --restricted --tools ""`＋120 KiB 超でモデル非呼出・即 `unclear` で解消。
- **`stop --now` 回収競合**：`watch_new_id` + `CPID` + `watch_start_stop_only "$CPID"` + `lane_wait_child` で完全終了待ちに接続。
- **環境変数空値上書き・削除契約**：`ALLOW_EMPTY_PASSTHROUGH_ENV` と存在フラグ退避、`intent remove` は `/usr/bin/trash`、レーン新規ファイルは `prev_intent/` 世代退避（`rm`/`unlink` 不使用）で解消。

---

## 11. 統合拡張：公開（`PUBLISH`）ゲート・書き忘れ補強・実ブラウザ検証（Step 2-A / 2-B）

### 11.1 `PUBLISH` ゲートと一括解消（Step 2-A に含める）
- **目的**：`PUBLISH:`（例：`PUBLISH: viewer`）が付いた項目について、未確認やバグが残ったまま公開する事故を防ぎ、内容チェック通過後に公開したらまとめて正式完了（`done`）へ進める。
- **ダッシュボード評価（`dashboard/done_status_view.py`）**：
  - `source == "state:PUBLISH"` かつ `state == "open"` のチェックについて、同一項目内に「`state:PUBLISH` 以外の未解消チェック（`intent_mismatch`, `intent_review_error`, `browser_bug`, `CHECK:`, `provisional_decision`, `hearing_added`）」があるかでカテゴリを自動分類する：
    - 他に未解消チェックあり → `publish_blocked`（バッジ：`公開待ち・先にチェック`）
    - 残りが `PUBLISH:` のみ → `publish_ready`（バッジ：`チェック済・公開可能`）
  - フィルタに `公開可能`（`publish_ready`）と `公開待ち`（`publish_blocked`）を追加する。
- **一括解消 CLI（`bin/relay-done` / `bin/agent-relay`）**：
  ```text
  agent-relay <案件> done-status resolve-publish [ターゲット例:viewer] [--note "<メモ>"] [--dry-run]
  ```
  - 対象は **その項目内で他の未解消チェックが 0 件（`publish_ready`）である `state:PUBLISH` チェックのみ**（未チェック・NG が残る項目は絶対に解消しない）。
  - ターゲット指定ありなら `PUBLISH: <ターゲット>`（完全一致または prefix 一致）のみを対象、省略時は全 `publish_ready` な `PUBLISH:` を対象。
  - すべて `with_lock "$DIR/lock"` 内で原子的更新し、`_apply_transitions`（前向き連鎖解消）を実行してダッシュボードを更新する。案件の公開スクリプト末尾から 1 行呼べる。

### 11.2 `CHECK:` 書き忘れ補助検出（Step 2-A に含める）
- **背景**：実運用で `done.md` に確認依頼文を書いたのに `state` へ `CHECK:` を書き忘れて誤って `done` になる事象が発生した。
- **対策（opt-in / 汎用設定）**：
  - 設定変数 `DONE_CHECK_SUMMARY_REGEX`（正規表現。未設定なら無効、または案件設定で `監督に頼むこと[:：]\s*(.+)` のように指定）と `DONE_CHECK_IGNORE_REGEX`（例：`不要|なし`）を導入し、`bin/relay-done record` で既に `state:CHECK` が 0 件のときだけ `done_line` を照合して `kind: "manual_check"`, `source: "done_line:fallback"` として自動補完する。
  - `ALLOWED_PASSTHROUGH_ENV` にも個別列挙する。

### 11.3 実ブラウザ検証ワーカー（Step 2-B：詳細設計・Codex レビュー後に実装）
- **目的**：`CHECK:`（画面の確かめ・見た目・2タブ操作等）を Claude（ブラウザ／Playwright 権限付き・**直列 1 本**）が実際にアプリを起動して操作＋スクリーンショット検証し、問題なければ **自動で `CHECK:` を `resolved`（`resolved_by = "browser_check"`）** にする（証跡スクショは保存）。バグがあれば公開をブロックする。
- **アーキテクチャ方針**：
  1. **静的意図レビューとの分離**：並列レーンには混ぜず、**直列 1 本**で実行する（`agent-relay <案件> done-status browser-check [Qnn|--all]`、およびループ内での直列実行オプション `BROWSER_CHECK=1`）。
  2. **アプリ起動管理（案件設定で汎用化）**：
     - `BROWSER_APP_URL`（確認先 URL、既に稼働中なら再利用可）
     - `BROWSER_APP_START_CMD` / `BROWSER_APP_READY_URL` / `BROWSER_APP_READY_TIMEOUT`（未稼働時に専用プロセスグループで起動→準備待ち→終了時確実に停止）
  3. **Claude 実行権限境界**：
     - コード編集系ツールを禁止（`--disallowedTools "Edit,Write,NotebookEdit"`）、ブラウザ操作ツール（Playwright / Chrome）とスクショ出力専用ディレクトリのみ許可。
  4. **結果と証跡（`done-status.json` との統合）**：
     - 証跡保存先：`<DIR>/intents/browser-checks/<Qnn>.<check_id>.<run_id>.json` および同ディレクトリ配下の `*.png`。
     - 各チェック（`checks[]`）にオプショナルフィールド `evidence`（`{"kind": "browser_check", "run_id": "...", "report_path": "...", "screenshots": ["intents/browser-checks/...png"], "summary": "..."}`）を持てるように Step 2-A 時点でスキーマを予約する。
     - `verdict == "ok"`：対象 `CHECK:` を自動 `resolved`（`resolved_by = "browser_check"`）＋ `evidence` 記録 → 残りが `PUBLISH:` だけなら自動的に `publish_ready` へ、0 件なら `done` へ昇格。
     - `verdict == "needs_fix"`：対象 `CHECK:` は `open` のまま残し、`kind: "browser_bug"` チェック（または `evidence`＋赤バッジ）で `publish_blocked` に固定。
     - `verdict == "unclear"` / `error`：対象 `CHECK:` は `open` のまま残し、エラー詳細を記録（再実行可）。
  5. **ダッシュボード表示**：
     - `dashboard/serve.py` に `<DIR>/intents/browser-checks/` 配下の `.png` のみを安全に返す読み取り専用エンドポイントを追加（パストラバーサル・symlink 拒否）。ダッシュボード上で証跡スクショを確認できる。

### 11.4 実装ロードマップ（手戻りゼロの 2 段階）
- **Step 2-A（今すぐ実装）**：統合スキーマ予約（`intent_review` + `checks[].evidence`）＋ 静的意図レビュー一式（§3〜§9）＋ `PUBLISH` ゲート＆ `resolve-publish`（§11.1）＋ `CHECK:` 書き忘れ補助検出（§11.2）。
- **Step 2-B（Step 2-A 完了後）**：§11.3 の実ブラウザ検証ワーカーの詳細設計（アプリ起動/停止・ポート競合・Claude ブラウザ権限・スクショ配信・クラッシュ復旧）を固めて Codex 設計レビュー後に実装。
