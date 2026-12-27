# 実ブラウザ検証ワーカー（Browser Check）設計書

- 位置づけ：完了ステータス台帳（Step 1）および静的意図レビュー・公開ゲート（Step 2-A：コミット `dd95352`・`d93f66c`）に続く **Step 2-B** の設計書。
- ステータス：Codex 設計レビュー（Rev 1〜Rev 3）の全指摘（B-01〜B-11, N-01〜N-07, N-03-R3, N-04-R3, R3-01）反映済み・実装準備完了。
- 方針：**選択 B（自動解消＋証跡保存）** — 厳格な安全境界・実アプリ版証明・機械的操作証明をすべて満たして `ok` になった `CHECK:` のみを自動で `resolved`（`resolved_by = "browser_check"`）にし、証跡スクショをダッシュボードへ残す。

---

## 1. 背景と目的
Step 1〜Step 2-A により、`done-status.json` で仮決め・ヒアリング追加・`CHECK:`・意図ズレを仮完了（`provisional`）として管理し、`PUBLISH:`（公開・反映タスク）は「チェック済・公開可能」と「先にチェックが必要」に分けてゲート制御できるようになった。

Step 2-B の目的は、**未解消の `CHECK:` 項目を対象に、専用ポートで起動した実アプリへヘッドレス Chrome（Playwright）経由で自律操作・スクリーンショット撮影・視覚判定を行い、問題なければ `CHECK:` を自動 `resolved`（証跡スクショ保存）して公開可能／正式完了へ進め、不具合があればスクショ＋再現手順付きで公開をブロックする** 仕組みを、厳格な安全境界と既存契約を保ったまま実現することである。

---

## 2. 設計原則・既存契約との整合
1. **静的意図レビュー（Step 2-A）との完全分離**：
   - 並列実装レーンには混ぜず、**独立した直列 1 本のバッチ実行ワーカー** として動かす。
   - 所有関係（バッチ単位 vs チェック単位）：
     - **バッチ単位**：`<DIR>/browser-check.lock`、`BUILD_CMD`、`START_CMD`、`STOP_CMD`、`app_revision`、`app_build_fingerprint`。
     - **チェック `(Qnn, Cnn)` 単位**：3 つの一時ディレクトリ（`CLAUDE_TD`/`MCP_TD`/`SHOTS_TD`）、`events.json`、`mcp.token`、ブラウザ層 MCP/Chrome プロセス、Claude プロセス（毎回新規生成→終了→退避し、先行チェックの証跡混入を構造的に防ぐ）。
   - 案件ロック `<DIR>/lock` は CAS 検証・保持 `dirfd` 相対の原子的 rename・台帳保存の数ミリ秒だけ取得する（PNG コピーと `fsync` はロック外 staging で完了）。
2. **2 プロセス独立 Seatbelt ＋ 3 ディレクトリ物理分離**：
   - チェックごとに 3 つの独立ディレクトリ（親ディレクトリ所有権確認のうえ `0700`）を作成する：
     - `<REAL_CLAUDE_TD>`：Claude の空作業ディレクトリ `<REAL_CLAUDE_TD>/cwd` と `mcp.json`（`0600`）のみ。
     - `<REAL_MCP_TD>`：コピー済み `relay-playwright-mcp.mjs`・`mcp.token`（`0600`, `O_CREAT|O_EXCL|O_NOFOLLOW`）・`mcp.port`（`0600`）・`events.json`（`0600`）。
     - `<REAL_SHOTS_TD>`：撮影済みスクショ PNG のみ（各 `0600`）。
   - macOS `sandbox-exec` はネスト不可のため、親プロセス（`bin/relay-browser-check`）が **ブラウザ層** と **Claude 層** を独立した 2 つの兄弟プロセスとして起動する：
     - **ブラウザ層**：OS loopback-only ネットワーク隔離＋`REPO` 読取/書込拒否＋`DIR` 書込拒否＋`<REAL_MCP_TD>` / `<REAL_SHOTS_TD>` / `<REAL_DARWIN_TMP>` / `/dev/null` のみ書込許可。
     - **Claude 層**：`cwd=<REAL_CLAUDE_TD>/cwd` かつ `--add-dir <REAL_SHOTS_TD>` で `--restricted` 下の `Read` 対象を空 cwd とスクショ専用ディレクトリのみに限定。Seatbelt で `<REAL_MCP_TD>` をディレクトリ丸ごと読取・書込拒否、`<REAL_SHOTS_TD>` を書込拒否、`<REAL_REPO>` を読取・書込拒否、`<REAL_DIR>` を書込拒否。
3. **自動解消（選択 B）＋改ざん不能な機械証明**：
   - `ok` による自動 `resolved` は、信頼側（ブラウザ層 `events.json` ＋ Claude `stream-json` トレース ＋ 事前宣言の期待 4xx 契約 ＋ 実アプリ版証明）のすべてを満たしたときのみ許可する。
4. **削除契約・公開リポ契約**：
   - Step 2-B 新規コードには `rm` / `unlink` を一切含めない（一時領域・失敗ファイルは `/usr/bin/trash`、失敗時は `<DIR>/intents/.trash/<name>.<ts>.<rand>` へ `os.replace`）。
   - 公開リポ契約（`AGENTS.md`）：汎用名（`<案件>`・`demo`・`/path/to/...`）のみ。

---

## 3. 設定変数（16 変数）の透過・復元・テスト整合

以下 **16 変数すべて** を：
1. `bin/relay-service` の `ALLOWED_PASSTHROUGH_ENV` タプルへ個別列挙する。
2. `ALLOW_EMPTY_PASSTHROUGH_ENV` に空文字による既定復帰／無効化が有効な `BROWSER_CHECK_MODEL`, `BROWSER_APP_URL`, `BROWSER_APP_MANAGER_URL`, `BROWSER_APP_BUILD_CMD`, `BROWSER_APP_FINGERPRINT_CMD`, `BROWSER_APP_START_CMD`, `BROWSER_APP_READY_URL`, `BROWSER_APP_STOP_CMD`, `BROWSER_CHECK_PLAYWRIGHT_DIR` を含める。
3. `bin/agent-relay` で `config` を source する前に全 16 変数を `HAS_ENV_<NAME>` + `ENV_<NAME>` で退避し、既定値 → `config` source → `[ -n "$HAS_ENV_<NAME>" ]` で復元 → 型・URL・範囲検証を行う。
4. `tests/clean_env.py` にも全 16 変数を追加し、`tests/test_notifier.py` の動的 allowlist 検査との整合を維持する。

| # | 変数名 | 既定値 | 検証規則 | 用途 |
|---|---|---|---|---|
| 1 | `BROWSER_CHECK` | `0` | `0` または `1` | 機能トグル（opt-in） |
| 2 | `BROWSER_APP_URL` | `""` | 空、または `http://(localhost\|127\.0\.0\.1):<port>` | 確認先 URL（主ロール） |
| 3 | `BROWSER_APP_MANAGER_URL` | `""` | 同上（空可、ポートは `BROWSER_APP_URL` と distinct） | 任意：別ロール URL |
| 4 | `BROWSER_APP_BUILD_CMD` | `""` | 文字列（空可） | バッチ開始時に 1 回実行するビルドコマンド |
| 5 | `BROWSER_APP_BUILD_TIMEOUT` | `300` | 正の整数（秒） | `BUILD_CMD` の wall timeout |
| 6 | `BROWSER_APP_FINGERPRINT_CMD` | `""` | 文字列（空可） | 起動後の実アプリ版指紋を stdout で返すコマンド（30 秒上限。環境変数 `APP_URL`, `APP_REVISION` を渡す） |
| 7 | `BROWSER_APP_START_CMD` | `""` | 文字列（空可。非 reuse 時は必須・foreground 契約） | 専用ポート起動＋見本データ投入コマンド |
| 8 | `BROWSER_APP_READY_URL` | `""` | 空（`BROWSER_APP_URL` 流用）またはループバック URL | HTTP 200 待ち受け先 |
| 9 | `BROWSER_APP_READY_TIMEOUT` | `90` | 正の整数（秒） | 起動待ち上限 |
| 10 | `BROWSER_APP_STOP_CMD` | `""` | 文字列（空可） | 停止・使い捨て DB 削除コマンド（`start_spawned_by_us` 時のみ実行） |
| 11 | `BROWSER_CHECK_MODEL` | `""` | 空白なし文字列（空可） | Claude モデル（空＝既定） |
| 12 | `BROWSER_CHECK_EFFORT` | `medium` | `medium` または `high` | Claude `--effort` |
| 13 | `BROWSER_CHECK_IDLE_TIMEOUT` | `180` | 正の整数（秒） | 無進捗打ち切り秒数 |
| 14 | `BROWSER_CHECK_MAX_WALL_SEC` | `600` | 正の整数（秒、`>= IDLE_TIMEOUT`） | 1 チェックあたりの総時間上限 |
| 15 | `BROWSER_CHECK_CHROME_PATH` | `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome` | 文字列 | システム Chrome 実行ファイルパス |
| 16 | `BROWSER_CHECK_PLAYWRIGHT_DIR` | `""`（空＝`~/.agent-relay/.browser-check`） | 文字列 | `playwright-core` 導入ディレクトリ |

### 3.2 案件共通ガイドと単一 `compute_scenario_hash()`
- 案件共通ガイド（任意）：`<DIR>/browser-context.md`（上限 64 KiB、symlink 拒否）。
  - CLI：`agent-relay <案件> browser-context template|set [--file <path>]|show|remove`（`templates/browser-context.md` 同梱、`remove` は `/usr/bin/trash`）。
- `templates/intent.md` に任意セクション `## 画面確認シナリオ（UI変更時のみ）`（前提ロール・タブ数・幅・手順・合格条件・必要時の `EXPECT_4XX:` 宣言）を追記。
- **単一正規化関数 `compute_scenario_hash()`（`dashboard/done_status_view.py` に 1 か所定義し、`bin/relay-browser-check` と `bin/relay-done` が共有）**：
  - 各フィールドを `(tag, value: Optional[bytes])` として、`None` は `b"<tag>:N\n"`、`bytes` は `b"<tag>:B:" + str(len(val)).encode() + b":" + val + b"\n"` で長さ付き曖昧性ゼロ直列化し、SHA-256 先頭 32 hex 文字を返す（欠損 `None` と空 `b""` を厳密分離）。
  - 全 12 入力フィールド（snapshot 時と `apply-browser-check` 時で完全同一）：
    1. `check_id`, 2. `check_kind`, 3. `check_source`, 4. `check_fingerprint`, 5. `check_text`,
    6. `item_head_oid` (`Optional[bytes]`), 7. `commit_msg_bytes` (`git log -1 --format=%B <item_head_oid>`, `Optional[bytes]`),
    8. `summary`, 9. `intent_bytes` (`Optional[bytes]`), 10. `context_bytes` (`Optional[bytes]`),
    11. `app_revision` (`Optional[bytes]`), 12. `app_build_fingerprint` (`Optional[bytes]`)。

---

## 4. バッチ CLI・実アプリ版証明・プロセス終了状態機械

### 4.1 CLI 契約と厳格な実アプリ版証明
```text
agent-relay <案件> done-status browser-check [Qnn | --all] [--check Cnn] [--max N] [--no-build] [--reuse-running] [--force]
```
- 排他ロック：バッチ全体で `<DIR>/browser-check.lock` を `fcntl.flock(LOCK_EX | LOCK_NB)` 取得。
- **実アプリ版証明（合成フォールバックなし）**：
  1. **`--reuse-running` 時**：`app_revision = None`, `app_build_fingerprint = None`, `allow_auto_resolve = False`。`BUILD_CMD` / `START_CMD` / `STOP_CMD` は一切実行せず、診断・スクショ保存のみ（`verdict: "ok_unverified_rev"`）。`needs_fix` スキップ無効。
  2. **非 reuse 時**：
     - Preflight で `REPO` が clean であることを確認し `app_revision = git rev-parse HEAD` を確定。
     - `START_CMD` 起動および `READY_URL` 200 確認後に、**`BROWSER_APP_FINGERPRINT_CMD`（環境変数 `APP_URL`, `APP_REVISION` を渡す）** が設定されていれば PGID 追跡・30 秒上限で実行し、非空出力（ビルド成果物ハッシュ・稼働アプリ version 応答等）の SHA-256[:16] を `app_build_fingerprint = f"fp:{sha16}"` として確定する（コマンド失敗時はバッチ中止）。
     - **`BROWSER_APP_FINGERPRINT_CMD` が未設定／空の場合**（`BUILD_CMD` の有無に関わらず）：稼働中アプリが現 `HEAD` 成果物である機械的証明がないため、**`app_build_fingerprint = None`, `allow_auto_resolve = False`** とし、診断・スクショ保存のみ行う（`verdict: "ok_unverified_rev"`、`needs_fix` スキップ無効）。
     - **`app_revision is not None and app_build_fingerprint is not None` のときのみ `allow_auto_resolve = True`**。
- 再実行スキップ契約：
  - `--force` なし かつ `allow_auto_resolve == True` のとき、直近 `evidence.kind == "browser_check"` が `app_revision`・`app_build_fingerprint`・`scenario_hash` すべて一致かつ `verdict == "needs_fix"` であればスキップ。`--force` はスキップ解除のみで **CAS は無効化しない**。

### 4.2 全段階 PGID 状態機械とポート・所有権保証
1. **Preflight**：
   - `BROWSER_APP_URL` 必須。指定された全 URL が `http://(localhost|127\.0\.0\.1):<port>` であり、`BROWSER_APP_URL` と `BROWSER_APP_MANAGER_URL` のポートが distinct であることを検証。
   - 非 reuse 時は `BROWSER_APP_START_CMD` 必須、全対象ポートが LISTEN していないことを TCP 接続で確認（使用中なら即終了コード 1、既存プロセス不干渉）。
2. **全段階 PGID 追跡**：
   - `BUILD_CMD`, `START_CMD`, `FINGERPRINT_CMD`, `MCP/Chrome`, `Claude`, `STOP_CMD` すべて `start_new_session=True` で起動し、PGID を追跡。停止は `_stop_pg(pgid, timeout)`（`SIGTERM` → 期限待ち → `SIGKILL` → `wait`）で完遂。
   - `START_CMD` は **foreground 実行（daemonize / setsid 禁止）** を設定テンプレートに明記。
3. **`start_spawned_by_us` フラグと終了時ポート検査**：
   - `BUILD_CMD` 失敗・preflight 失敗・reuse では `start_spawned_by_us == False` のまま終了し `STOP_CMD` を絶対に実行しない。
   - `START_CMD` の `Popen` 成功直後のみ `start_spawned_by_us = True` とし、`finally` で `_stop_pg(start_pgid)` → `STOP_CMD`（PGID 追跡・60 秒上限）→ 対象ポート解放確認を実施。未解放なら警告＋占有 PID 診断を stderr に出力し非 0 終了。

---

## 5. 2 プロセス分離 MCP アーキテクチャ・動的 Origin・事前宣言 4xx 照合

### 5.1 ブラウザ層：`bin/relay-playwright-mcp`（チェックごとに独立生成・loopback-only Seatbelt）
- **動的 `--allowed-origins`**：検証・正規化済み `BROWSER_APP_URL`（および `BROWSER_APP_MANAGER_URL`）から `scheme://host:port` 集合を動的生成（固定値なし）。
- **起動**：
  - 親が `0700` で `<REAL_MCP_TD>` と `<REAL_SHOTS_TD>` を作成（所有権・mode 検証）。
  - 親が `O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW`・mode `0600` で `<REAL_MCP_TD>/mcp.token` を作成し、検証済み `bin/relay-playwright-mcp` を `<REAL_MCP_TD>/relay-playwright-mcp.mjs` へコピー。
  - `chrome.sb`：
    ```scheme
    (version 1)
    (allow default)
    (deny file-write*)
    (allow file-write* (subpath "<REAL_MCP_TD>") (subpath "<REAL_SHOTS_TD>") (subpath "<REAL_DARWIN_TMP>") (literal "/dev/null"))
    (deny file-write* (subpath "<REAL_REPO>"))
    (deny file-write* (subpath "<REAL_DIR>"))
    (deny file-read* (subpath "<REAL_REPO>"))
    (deny network-outbound (remote ip "*:*"))
    (allow network-outbound (remote ip "localhost:*"))
    ```
  - 起動コマンド：
    ```text
    /usr/bin/sandbox-exec -f <REAL_MCP_TD>/chrome.sb \
      node <REAL_MCP_TD>/relay-playwright-mcp.mjs \
        --listen-port 0 --port-file <REAL_MCP_TD>/mcp.port \
        --auth-token-file <REAL_MCP_TD>/mcp.token \
        --allowed-origins "<DYNAMIC_ORIGINS_CSV>" \
        --shot-dir <REAL_SHOTS_TD> \
        --event-log <REAL_MCP_TD>/events.json \
        --chrome-path <CHROME_PATH>
    ```
- **多層ネットワーク隔離＆セッション／タブモデル**：
  - OS Seatbelt（loopback-only）＋ Chrome フラグ（`--no-sandbox --disable-crash-reporter --disable-background-networking --force-webrtc-ip-handling-policy=disable_non_proxied_udp`）＋ Playwright `serviceWorkers: 'block'` ＋ `context.route('**/*')` ＋ `context.routeWebSocket('**/*')` で `allowed-origins` 外を全遮断。
  - `open_tab(session?: "default"|"alt", tab: "A"|"B", url, width?: 1280, height?: 800)`：同一 `session` 内の 2 タブ（cookie/localStorage 共有）と別 `session`（別ロール独立 `BrowserContext`）を両立。
  - ツール一覧：`open_tab`, `set_viewport`, `navigate`, `inspect_page`, `click`, `hover`, `fill_and_key`, `wait`（上限 5000ms）, `screenshot`（`<REAL_SHOTS_TD>/<sanitized>.png`・`0600`・最大 6 枚・各 2 MiB 上限）, `get_diagnostics`。
  - `events.json`（`0600`）に全呼出し `{seq, ts, tool, args_summary, ok, error}` と `pageerrors[]`, `http_5xx[]`, `http_4xx[{seq, method, path, status}]`, `console_errors[]`, `screenshots[{name, path, sha256, bytes, after_seq}]` を機械記録。

### 5.2 Claude 層（`--add-dir <REAL_SHOTS_TD>` ＋ `MCP_TD` 全面読取拒否）
- **`mcp.json` 正本例（`<REAL_CLAUDE_TD>/mcp.json`、`0600`）**：
  ```json
  {
    "mcpServers": {
      "relay_browser": {
        "type": "http",
        "url": "http://127.0.0.1:<port>/mcp",
        "headers": {
          "Authorization": "Bearer <token>"
        }
      }
    }
  }
  ```
- **Seatbelt プロファイル `claude.sb`**：
  ```scheme
  (version 1)
  (allow default)
  (deny file-write*)
  (allow file-write* (subpath "<REAL_CLAUDE_TD>") (literal "/dev/null"))
  (deny file-write* (subpath "<REAL_REPO>"))
  (deny file-write* (subpath "<REAL_DIR>"))
  (deny file-write* (subpath "<REAL_MCP_TD>"))
  (deny file-write* (subpath "<REAL_SHOTS_TD>"))
  (deny file-read* (subpath "<REAL_REPO>"))
  (deny file-read* (subpath "<REAL_MCP_TD>"))
  ```
- **起動コマンド（`cwd=<REAL_CLAUDE_TD>/cwd`）**：
  ```text
  /usr/bin/sandbox-exec -f <REAL_CLAUDE_TD>/claude.sb \
    claude -p \
    --restricted \
    --add-dir <REAL_SHOTS_TD> \
    --strict-mcp-config --mcp-config <REAL_CLAUDE_TD>/mcp.json \
    --disable-slash-commands \
    --tools Read \
    --allowedTools "Read,mcp__relay_browser__open_tab,mcp__relay_browser__set_viewport,mcp__relay_browser__navigate,mcp__relay_browser__inspect_page,mcp__relay_browser__click,mcp__relay_browser__hover,mcp__relay_browser__fill_and_key,mcp__relay_browser__wait,mcp__relay_browser__screenshot,mcp__relay_browser__get_diagnostics" \
    --permission-mode dontAsk --permission-prompts none \
    --no-session-persistence \
    --output-format stream-json --verbose \
    --json-schema <schema_str> --effort <medium|high> [--model <M>]
  ```
- **起動前 capability check**：`/usr/bin/sandbox-exec`, `claude --help` 必須フラグ（`--add-dir` 含む）, `node`, `playwright-core`（`routeWebSocket` API）, `CHROME_PATH` の実在検査に加え、MCP 起動直後に親から `initialize` ＋ `tools/list` ヘルスチェックを実行。

### 5.3 信頼側シナリオ契約に基づく HTTP 4xx 完全照合と安全側正規化
- **事前宣言 4xx 契約（モデルによる事後追認を禁止）**：
  - 実行前に信頼側（Python）が `CHECK:` 本文および `<DIR>/intents/<Qnn>.md` の明示行 `EXPECT_4XX: <METHOD|*> <PATH_PREFIX|*> <STATUS(400-499)> [x<COUNT>]`（順序付きリスト）だけを解析して `declared_expected_4xx` を構築する。モデル出力から `expected_4xx` は受け取らない（事後追認を物理的に排除）。
  - 既定（`EXPECT_4XX:` 宣言なし）：`declared_expected_4xx = []`（＝ HTTP 4xx は 0 件のみ許容）。
- **信頼側（Python）による完全正規化規則**：
  1. `events.json` 欠損・破損・JSON 不正 → `verdict = "error"`。
  2. 実在スクショ検証：`events.json` 記載かつ `<REAL_SHOTS_TD>` 内の非 symlink 通常ファイル（PNG マジックバイト・`<= 2 MiB`・SHA-256 一致）のみ採用。
  3. **`pageerrors` または `http_5xx` が 1 件以上** → 強制 **`needs_fix`**（該当エラーを `findings` 先頭に自動追加）。
  4. **HTTP 4xx の順序・回数完全照合**：
     - `events.json` の観測列 `obs = [(method, path, status), ...]`（`seq` 昇順）を、事前宣言 `declared_expected_4xx`（`x<COUNT>` 展開済み期待列）と **順序・回数込みで完全照合** する：
       - 期待列に一致しない余剰の `401` / `403` が 1 件でもあれば → 強制 **`needs_fix`**。
       - 期待列に一致しないその他の余剰 `4xx`、重複過多、期待した `4xx` の欠落、または順序不一致があれば → 強制 **`unclear`**（自動解消禁止）。
  5. **操作・順序・`Read` 機械証明**：`ok` を許すのは、(a) 成功 `open_tab`/`navigate` >= 1、(b) その後の成功操作・検証ツール >= 1、(c) `after_seq >= last_action_seq` の実在 PNG >= 1、(d) `stream-json` トレース上で採用 PNG のうち 1 枚以上に対して `Read` ツールが成功呼出しされた事実あり、(e) `steps_executed` >= 1、をすべて満たす場合のみ。未達なら強制 **`unclear`**。
  6. `findings` に `bug`/`layout_broken`/`mismatch` が 1 件以上 → 強制 **`needs_fix`**。
  7. 全テキストへ制御文字除去＋秘密パターンマスキング。使用量を `<DIR>/browser-check-usage.tsv` へ追記。

---

## 6. 台帳反映（`bin/relay-done apply-browser-check`）・完全 `dirfd` TOCTOU 排除
1. 親生成の `run_id` を `^20\d{6}T\d{6}Z-[0-9a-f]{8}$` で厳格検証。
2. `<DIR>` → `intents` → `browser-checks` の各階層を `os.open(..., O_RDONLY | O_DIRECTORY | O_NOFOLLOW)` で順次開き、`bc_fd` を保持する（`REAL_DIR` 配下検証）。
3. **ロック外 staging（すべて保持 `dirfd` 相対）**：`os.mkdir(".staging", 0o700, dir_fd=bc_fd)` → `st_fd` → `os.mkdir(run_id, 0o700, dir_fd=st_fd)` → `run_fd` → 各 PNG とレポート JSON を `O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW`（`0600`）で書き `fsync` 完了＋`os.fsync(run_fd)`。
4. **短時間 `with_lock "$DIR/lock"` での CAS ＋ `dirfd` 相対 `os.replace`**：
   - CAS：`completion_id`, `Cnn` の `state == "open"`・`kind`・`source`・`fingerprint`、共有 `compute_scenario_hash()` の完全一致、非 reuse 時の clean `HEAD == expected_app_revision`。
   - 原子的配置：`bc_fd` 側既存時は `O_RDONLY | O_NOFOLLOW` + `fstat` + SHA-256 照合（一致再利用・不一致エラー）、未存在時は `os.replace(fname, fname, src_dir_fd=run_fd, dst_dir_fd=bc_fd)` → `os.fsync(bc_fd)`。失敗時は `.trash` も `dirfd` 相対で退避（`rm`/`unlink` 不使用）。
5. **証跡オブジェクト契約（`kind` 必須）**：
   ```json
   "evidence": {
     "kind": "browser_check",
     "run_id": "20261227T111000Z-a1b2c3d4",
     "verdict": "ok | ok_unverified_rev | needs_fix | unclear | error",
     "item_head_oid": "<40hex or null>",
     "app_revision": "<40hex or null>",
     "app_build_fingerprint": "<string or null>",
     "scenario_hash": "<32hex>",
     "checked_at": "YYYY-MM-DD HH:MM:SS",
     "report_path": "intents/browser-checks/Q12.C1.20261227T111000Z-a1b2c3d4.json",
     "screenshots": [
       "intents/browser-checks/Q12.C1.20261227T111000Z-a1b2c3d4-1.png"
     ],
     "summary": "..."
   }
   ```
6. **状態遷移**：
   - `allow_auto_resolve == True` かつ `verdict == "ok"`：`Cnn` を `resolved`（`resolved_by = "browser_check"`, `note = summary`, `evidence = ev`）、過去の同 `Cnn` 起因 `open` `browser_bug` も自動 `resolved`。
   - `allow_auto_resolve == False` かつ `verdict == "ok"`：`Cnn` は `open` 維持、`evidence.verdict = "ok_unverified_rev"` として診断保存のみ。
   - `verdict == "needs_fix"`：`Cnn` は `open` 維持＋`evidence` 記録＋重大指摘を `kind: "browser_bug"`, `source: f"browser_check:{Cnn}"` で追加（最大 5 件）。
   - `verdict in ("unclear", "error")`：`Cnn` は `open` 維持＋`evidence` 記録。
   - 必ず `_apply_transitions(data, before_statuses, now_str)` を実行して原子的保存。

---

## 7. `dashboard/serve.py` セキュリティ・PNG 配信・open/resolved 双方の証跡表示

### 7.1 `dashboard/serve.py` Host 検証・IPv6 整合・単一 `fd` PNG 配信
1. **IPv6 バインドと許可 `Host` 集合の整合**：
   - バインド先 `host` が IPv6（`::1` 等）なら `address_family = socket.AF_INET6` の `ThreadingHTTPServer` サブクラスを使用。
   - 実バインド後の `server_port` とアドレスファミリに基づき許可 `Host` 集合を構築（IPv4：`localhost:<port>`, `127.0.0.1:<port>`、IPv6：`localhost:<port>`, `[::1]:<port>`）。
   - `DashboardHandler._handle()` 先頭で `Host` の欠損・複数個・正規化後（ASCII 小文字、末尾ドット不可）の不一致を **403 Forbidden** で拒否。パスに `%2f`/`%2F`/`%5c`/`..` を含む場合は **400 Bad Request** で拒否。
2. **単一 `fd` PNG 配信（`GET` / `HEAD /project/<name>/evidence/<filename>`）**：
   - 登録済み案件名＋`<filename>` 正規表現 `^Q\d+\.C\d+\.20\d{6}T\d{6}Z-[0-9a-f]{8}-\d+\.png$` を検証。
   - `<DIR>` → `intents` → `browser-checks` を `O_RDONLY | O_DIRECTORY | O_NOFOLLOW` で辿り、`<filename>` を `os.open(..., O_RDONLY | O_NOFOLLOW, dir_fd=bc_fd)` で単一 `fd` オープン → `os.fstat(fd)`（通常ファイル・`<= 2 MiB`）→ 全バイト読取 → PNG マジックバイト検証 → `image/png` + `X-Content-Type-Options: nosniff` + `Cache-Control: no-store` で応答。純粋読取契約を維持。

### 7.2 ダッシュボード証跡表示（open・resolved 双方＋`PROJECT_NAME` 埋込み）
1. **open チェックへの証跡描画**：`done_status_view.py` の `html_of()` と `build.py` の `renderDoneStatusPanel()` の双方で、`c.evidence`（`kind == "browser_check"`）があれば verdict バッジ・要約・スクショリンク群（`data-shot-file`）を描画。
2. **resolved 済み証跡履歴枠**：`done_status_view.build_view()` が `all_items` から `evidence.kind == "browser_check"` を持つ解決済みチェックを新しい順に最大 10 件抽出し `recent_browser_checks` として返し、`<details class="ds-browser-history">` に描画。
3. **`PROJECT_NAME` 埋込みと `file://` / HTTP 両立**：`dashboard/build.py` の `<script>` 先頭に `const PROJECT_NAME = {json.dumps(name, ensure_ascii=False)};` を安全埋込みし、初期ロード時および `renderDoneStatusPanel()` 後の両方で `rewriteEvidenceLinks()` を実行。

---

## 8. テスト計画（`tests/test_browser_check.py`）
1. **実機 MCP ＋ Claude CLI 統合テスト**：`--restricted --add-dir <shots> --strict-mcp-config --permission-mode dontAsk --allowedTools` で実 PNG の `Read` 成功、`<REAL_MCP_TD>`（`events.json` / `mcp.token`）の `Read` 拒否、未許可ツール拒否を検証。
2. **動的 `allowed-origins` ＋ 多層ネットワーク隔離 negative test**：任意ポート・2 ロール origin の通信許可、外部 HTTP・外部 WebSocket・Service Worker 登録・`REPO` 読取/書込の全面遮断を外側 sandbox のない実 macOS 環境で検証。
3. **事前宣言 HTTP 4xx 完全照合＋操作・順序・`Read` 証明テスト**：未宣言 403 → `needs_fix`、未宣言 409 → `unclear`、宣言済み `EXPECT_4XX: PUT /api/... 409 x1` の完全一致 → `ok`、重複過多・欠落・順序不一致 → `unclear`、初期画面 PNG のみ／`Read` 未呼出 → `unclear`、`pageerror`/`5xx` → `needs_fix`。
4. **実アプリ版証明＋`compute_scenario_hash()` 統一 CAS テスト**：`BROWSER_APP_FINGERPRINT_CMD` 未設定（no-op `BUILD_CMD=true` 含む）・`--reuse-running` で自動解消抑止（`ok_unverified_rev`）、`FINGERPRINT_CMD` による版証明、バッチ中 `REPO` 変化で反映中止、commit message・`item.head_oid`・`intents/Qnn.md`・`browser-context.md` 各変更で CAS 拒否。
5. **所有権・チェック単位分離・全段階 PGID 停止テスト**：`--all` 複数チェック連続実行で先行チェックの `events.json`/PNG が後続へ混入しないこと、`BUILD`/preflight 失敗・reuse で `STOP_CMD` 非実行、SIGTERM/タイムアウトで全 PGID 終了・ポート解放。
6. **完全 `dirfd` 相対 staging・TOCTOU 排除テスト**：`.staging` symlink 差替え拒否、`run_id` 不正拒否、ロック外 staging 完了後の短時間ロック反映、`ok` → 親 Q 連鎖解消＆`PUBLISH:` `publish_ready` 昇格。
7. **`serve.py` Host テーブルテスト・PNG 配信・open/resolved 証跡表示テスト**：Host 欠損・重複・末尾ドット・大文字・誤ポート・IPv6、`%2f`/`..`/symlink/非 PNG/2 MiB 超拒否、正規 PNG 200 + `nosniff`、GET/HEAD 純粋読取、open チェック証跡描画＋`recent_browser_checks`＋`PROJECT_NAME` URL 切替。
8. **16 変数透過・存在フラグ復元・`clean_env.py` 整合・削除契約静的検査**。
