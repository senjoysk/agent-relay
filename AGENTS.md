# agent-relay 開発契約

このリポジトリは公開前提の汎用ツールです。コード・ドキュメント・テスト・コミットメッセージには **`agent-relay` 自身の設計・実装・一般化した事象・合成テストのみ** を記載してください。

- 例示・テストデータには汎用名（`<案件>`・`demo`・`/path/to/...`）を使い、個別案件名・他リポジトリ名・他案件の項目番号・個人パスや秘密情報は書かない。
- 予防策として `.githooks/{pre-commit,commit-msg,pre-push}`（`bin/relay-repo-guard`）および GitHub Actions（`.github/workflows/repo-guard.yml`）で機械検査する（`./install.sh` で `core.hooksPath` を有効化）。
- 追加の禁止語・許可語・追加スキャン先はリポジトリ外ファイル `~/.agent-relay/{.repo-guard-deny,.repo-guard-allow,.repo-guard-scan-dirs}`（各1行1項目）で調整できる。
