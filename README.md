# agent-relay

Claude Code の会話を区切りごとに新しく起こし、queue の項目を順に人の操作なしに進める放置ループと、その周りの道具。

## 入れる

    ./install.sh     # ~/.local/bin/agent-relay と ~/.agent-relay/{common.md,desk.*} をこの repo への symlink にする

要るもの：Claude Code（`claude`）・jq・zsh。新しい Mac では mac-setup の setup.sh が clone して流す。

## 置き場所

| 場所 | 中身 | git |
|---|---|---|
| `bin/agent-relay` | ループ本体 | 入れる |
| `common.md`・`desk.md`・`desk.py` | どの案件にも渡す共通の指示・窓口 | 入れる |
| `tools/<案件>/` | 案件ごとの道具（ダッシュボード・手元で画面を確かめるスクリプト）。ループは使わない | 入れる |
| `devlog/<案件>.md` | この手法でどれだけの時間と費用で作れたかの記録 | 入れる |
| `~/.agent-relay/<案件>/` | 案件の設定と動いている状態（config・prompt.md・queue.md・state・log・usage.tsv・回答） | 入れない |

案件の中身（会社の情報）が tools/ と devlog/ に入る。repo は private のままにする。

## ほかの案件で使う

案件ごとに `~/.agent-relay/<名前>/` を作れば、別々に回せる（`agent-relay` だけで案件の一覧と状態が出る）。

    mkdir -p ~/.agent-relay/foo
    # config：REPO=/path/to/repo・MODEL=sonnet・PERMISSION_MODE=auto・CODE_PATHS・FLOW_PATTERN・REVIEW_MODEL（templates/config を見本に）
    # prompt.md：案件の約束（common.md の「この案件の約束」に続く）
    # queue.md：「## 次にやる」の下に「- Q01 …」を並べる
    agent-relay foo 10

- 2つの案件を同時に回してもよい（案件ごとに state・log が分かれる）。週の利用の上限は共有なので、合わせて考える
- common.md は全案件に効く。案件だけの決まりは prompt.md に書く
- 共通の指示ごと分けて試すときは `AGENT_RELAY_HOME=~/.agent-relay-try agent-relay foo` で全部を別のフォルダにする
