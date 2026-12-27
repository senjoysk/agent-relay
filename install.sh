#!/usr/bin/env bash
# agent-relay を使えるようにする。何度実行しても安全（既存のファイルは *.bak.<日時> に退避してからリンク）。
set -euo pipefail
REPO="$(cd "$(dirname "$0")" && pwd)"
HOME_DIR="${AGENT_RELAY_HOME:-$HOME/.agent-relay}"
STAMP="$(date +%Y%m%d%H%M%S)"
link() { local src="$REPO/$1" dst="$2"
  if [[ -L "$dst" && "$(readlink "$dst")" == "$src" ]]; then echo "ok      $dst"; return; fi
  if [[ -e "$dst" || -L "$dst" ]]; then mv "$dst" "$dst.bak.$STAMP"; echo "backup  $dst -> $dst.bak.$STAMP"; fi
  ln -s "$src" "$dst"; echo "link    $dst -> $src"; }
mkdir -p ~/.local/bin "$HOME_DIR" ~/.agents/skills
link bin/agent-relay ~/.local/bin/agent-relay
link bin/relay-mcp ~/.local/bin/relay-mcp
link skills/agent-relay-supervisor ~/.agents/skills/agent-relay-supervisor
for f in common.md desk.md desk.py; do link "$f" "$HOME_DIR/$f"; done
if [ -d "$REPO/.githooks" ] && git -C "$REPO" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  git -C "$REPO" config core.hooksPath .githooks && echo "hook    core.hooksPath -> .githooks"
fi
if [ "$(uname -s)" = "Darwin" ] && command -v swiftc >/dev/null 2>&1 && [ -x "$REPO/bin/relay-notify" ]; then
  if "$REPO/bin/relay-notify" install --home "$HOME_DIR" --no-authorize >/dev/null 2>&1; then
    echo "notify  $HOME_DIR/.notifier/AgentRelayNotifier.app"
  else
    echo "注意：通知アプリのビルドに失敗した（agent-relay notifier install で再試行可）"
  fi
fi
command -v jq >/dev/null || echo "注意：jq が要る（brew install jq）"
command -v python3 >/dev/null || echo "注意：python3 が要る"
command -v claude >/dev/null || echo "注意：Claude Code（claude）が要る"
