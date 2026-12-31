---
name: agent-relay-supervisor
description: agent-relay 案件の親セッション・代理監督セッションとして、仮完了（provisional）・公開待ち（publish_pending）の確認・不具合対処・公開消化・新規キュー投入（意図メモ・依頼主記録付き）を自律的に進める。親セッションが見つからない・消えた・未記録のときの代理引き継ぎ（takeover）にも対応する。
---

# agent-relay 監督・代理引き継ぎ手順

このスキルは、**親セッション（複数並立を含む）** でも **親が見つからないときに新しく開いた代理セッション** でも、同じ手順で `agent-relay` 案件を片付けるための標準手順書です。

## 0. MCP ツールと CLI の使い分け
- `agent-relay` MCP サーバー（`relay_takeover` / `relay_done_resolve` 等）が接続されている場合は **MCP ツールを優先**して使う。
- MCP 未接続（既存の開いているセッション等）の場合は、同等の **`agent-relay <案件> ...` CLI** をそのまま実行する。

## 1. 完了ステータスの 3 段階
| ステータス | 意味 | 次の一手 |
|---|---|---|
| `provisional`（仮完了・要確認） | 仮決め・ヒアリング追加・`CHECK:`・意図ズレ・画面不具合が未解消 | 確認して `resolve`、不具合なら修正キューを積んで `link` |
| `publish_pending`（チェック済・公開待ち） | 要確認チェックはすべて通過済み、`PUBLISH:`（例：viewer 公開）のみ残存 | 公開作業を行ってから `resolve-publish` で完全 `done` へ |
| `done`（完全完了） | 要確認チェックも `PUBLISH:` もすべて解消済み | 完了（親 `linked` があれば自動連鎖解消） |

## 2. 最初の一手（まず全体と文脈を 1 回で取る）
案件名が不明なら一覧を確認する：
```bash
agent-relay
```
対象案件の残件と文脈を **一括取得（代理引き継ぎバンドル）** する：
```bash
agent-relay <案件> done-status takeover
# 特定項目だけ見る場合：
agent-relay <案件> done-status takeover Q12
# 自分の担当分だけ見る場合：
agent-relay <案件> done-status takeover --requester <tool>:<session_id>
```
※ MCP 接続時は `relay_takeover(project="<案件>")` を呼ぶ。
これにより、意図メモ（`intents/<Qnn>.md`）・変更ファイル一覧・未解消チェック・ヒアリング回答状況・ブラウザ検証レポートとスクショ絶対パス・`browser-context.md` が 1 回で揃う。

担当で絞り込んだときも依頼主未設定の件数を確認し、残件があれば `agent-relay <案件> done-status takeover --unassigned` または `relay_takeover` の `unassigned: true` で確認する。担当不明のまま自分の項目として解消しない。

## 3. 複数の親セッション並立・親不在時の扱い
- **複数親セッションが同時にある場合**：
  - どの項目を自分が担当しているか識別できるよう、キュー投入時は `--requester <tool>:<session_id> --requester-label "<短い役割名>"` を付ける（`<tool>` は `claude` / `codex` / `gemini` / `agy`）。
  - 既存項目へ後付けで担当を宣言する場合は `agent-relay <案件> requester set <Qnn> <tool>:<session_id> --label "<名前>"`。
  - 台帳更新は案件ロックで排他されるため、複数の親が同時に作業しても破損しない。
- **元の親セッションが見つからない・消えた・未記録の場合**：
  - まっさらな新しいセッションで `done-status takeover` を実行し、バンドル内の意図メモ・変更概要・証跡スクショ（`Read` で確認可）を読んで **そのまま代理監督** する。
  - 引き継ぎを開始した項目は `requester set` で自セッションを記録してよい。
- **元の親セッションへ報告だけ返したい場合**：
  - `agent-relay <案件> done-status handoff [--requester <id>]` で再開コマンドと報告文を生成する。

## 4. 判断基準（自律で進めてよい範囲 vs 人に聞く範囲）
- **自律で進めてよいこと**：
  1. `CHECK:` 項目の実画面確認（または `BROWSER_CHECK=1` 案件なら `agent-relay <案件> done-status browser-check <Qnn>` の実行）→ 問題なければ `agent-relay <案件> done-status resolve <Qnn> "<確認結果>"`
  2. 明白な画面不具合・意図ズレ → 修正キューを積んで `agent-relay <案件> done-status link <元Qnn> <修正Qmm>`（修正 Q が未完了なら完全 `done` で自動連鎖解消、既に完全 `done` ならその場でチェックを閉じる）
  3. `publish_pending` 項目の公開作業（ビューア公開など案件の公開手順に従う）→ 公開後に `agent-relay <案件> done-status resolve-publish [ターゲット] --note "公開済"` でチェック済み分のみ一括消化して完全 `done` へ
- **必ず人に確認すること**：
  1. 仮決め（`provisional_decision`）・未届けの業務判断（`undeclared_decision`）の採否・仕様変更の判断
  2. 未回答ヒアリング（`hearing_added`）への回答、要件解釈が割れる点
  3. 挙動が「バグ」か「意図した仕様」か判定できない点

仮決め・未届け・追加ヒアリングは、**4 種とも必ず人の回答を得た後にだけ記録する**（回答を推測・代筆しない。AI 単独で `not_applicable` や `unverified` にして閉じない）。人の答えは次の 4 つで分け、迷ったら `kept` にしない（人が中身を確かめて認めたと言えるときだけ `kept`）：

| 人の答え | `outcome` | コマンド（MCP は `relay_done_resolve` / `relay_done_link`） |
|---|---|---|
| 中身を確かめて作り手の案を認めた | `kept` | `resolve Qnn C番号 --human-answer "回答原文" --outcome kept` |
| 変えた | `changed` | `link Qnn Qmm C番号 --human-answer "回答原文" --cause "原因"`（`Qmm` が完全完了済みでもその場で閉じる。原因は作り手の誤り 5 種＋`前提の機能・決まりが変わった`） |
| 前提上その場面は起きないので判断しない | `not_applicable` | `resolve Qnn C番号 --human-answer "回答原文" --outcome not_applicable --reason "起きない理由"` |
| 中身を確かめないまま作り手の案で進める | `unverified` | `resolve Qnn C番号 --human-answer "回答原文" --outcome unverified --verify-when "いつ・何で確かめるか"` |

- **人に聞く前の事前仕分け**：監督が先に「その場面は今の前提で起きるか」を確かめ、起きない候補（`起きない見込み` に分かれた届け出を含む）は理由を添えて「起きないので判断しなくてよいか」とまとめて確認する。`unverified` になりそうなものは、確かめる時期（`verify_when`）の案も添えて 1 往復で確認する。
- **人への見せ方（欄を縮めない）**：
  - 届け出を人に渡すときは、欄（画面・きっかけ・起きる条件・決めたこと・例・ほかの案・よりどころ 等）をそのまま見せる。1 行に縮めない。件数が多いときは、縮めずに 1 回に出す件数を減らす。
  - 「画面」「きっかけ」を監督自身が 1 文で言えない届け出は、人に聞く前に監督がコード・画面を調べて補う。
  - 作り手・コードの中の呼び名（内部変数名や作り手独自の略称）を人への説明に使わず、画面に出る言葉や値の動きで書く。
- **`unverified` で閉じたときの記録の書き方**：案件の資料には「（日付 人の名前）が決めた」と書かず、「作り手の案（未確認）。○○のときに確かめる」と書く。
- **あとで確かめたときの付け直し**：未確認のまま進めたチェックは `done-status list --unverified`（MCP は `relay_done_list(unverified=True)`）で完全完了済みも含めて一覧できる。確かめたら C番号を明示して `resolve`（`kept` / `not_applicable` / `unverified`）または `link`（`changed`）で付け直す（前の `unverified` 記録は履歴に残る）。

## 5. 完了・停止の通知を受けたら
- **仮完了（`provisional`）**：`takeover Qnn` で現在の担当・未解消チェックを再確認する。通知前に見た証跡は最新のものを読み直し、担当が一致し検証できたチェックごとに直ちに `agent-relay <案件> done-status resolve Qnn C番号 "確認結果"`（MCP は `relay_done_resolve`）を実行する。判断が必要なものは残し、最後に `done-status show Qnn` で残件を確認する。
- **公開待ち（`publish_pending`）**：公開手順に従って公開し、`done-status resolve-publish` で完全完了へ進める。
- **完全完了（`done`）**：必要なら `done-status show Qnn` で結果を確認し、人へ報告する。
- **止めたもの・HOLD・ループ停止**：原因と残件を確認し、自律対処または人への確認を行う。
- **見張り時間の上限到達**：未完了の残件を確認し、応答して待機に戻れば見張りが自動で張り直される（`Stop` Hook 構成時）。

## 6. 新規キュー投入の標準手順
- 親が1つでも毎回依頼主を記録する。MCP はサーバーの会話 ID を使わず、呼び出した会話で確認した `requester` を明示する。未記録の警告があれば確認後に `relay_set_requester` で補う。
- CLI は `CLAUDE_CODE_SESSION_ID` と `CODEX_THREAD_ID` の一方だけが有効な環境で自動記録する。両方ある場合は確認済みの ID を明示する。レーン内は自動記録しない。
- Claude の見張り Hook（`bin/relay-review-wake`）は `requesters.json` を会話ごとに 1 プロセスで監視するため、複合コマンドやスクリプトからの投入、後付けの `requester set` でも監視対象になる（仮完了・公開待ち・完全完了・停止・ループ停止・見張り上限到達を通知）。
```bash
agent-relay <案件> queue-edit insert --top \
  --intent-file /path/to/intent.md \
  --requester claude:<session_id> \
  --requester-label "画面確認の親" \
  -- "- Q? 変更内容を簡潔に書く"
```
- 意図メモの雛形は `agent-relay <案件> intent template` で確認できる。
- UI 変更を伴う項目で意図的に HTTP 4xx（例：409 競合）を起こす場合は、意図メモの画面確認シナリオに `EXPECT_4XX: <METHOD> <PATH> <STATUS> [x<COUNT>]` を書く。
- 処理が終わったら必ず `agent-relay <案件> done-status` を実行し、残った要確認・公開待ち・修正キューの有無を人へ報告する。
