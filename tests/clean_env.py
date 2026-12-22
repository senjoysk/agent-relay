"""親の agent-relay の環境変数を外す。読み込むだけで効く（テストが値を設定する前に import する）。

レーン内（agent-relay 配下）で流すと、親ループの設定が子の agent-relay に漏れ、件数上限なしの管理起動になる・
最初の STOP で全体停止しない、などでテストが落ちる。テストは必要な値を自分で与える。
tests/test_*.py はすべて読み込む（新しいテストも。tests/test_notifier.py が確かめる）。
bin/relay-service の ALLOWED_PASSTHROUGH_ENV に名前を足したら、ここにも足す（tests/test_notifier.py が確かめる）。
"""
import os

PREFIXES = ("AGENT_RELAY_", "RELAY_")
NAMES = (
    # ループの起動時に渡る設定
    "SKIP_ON_STOP", "UNTIL", "MAX_FAILS", "ITEM_MAX_FAILS", "IDLE_KILL", "IDLE_KILL_MAX",
    "POLL_INTERVAL", "BACKOFF_SEC", "MERGE_RETRY_SEC", "REVIEW_BACKEND",
    "CLAUDE_BIN", "CODEX_BIN", "CODEX_MODEL", "CODEX_EFFORT", "TEST_SYNC_DIR",
)

for _k in [k for k in os.environ if k.startswith(PREFIXES) or k in NAMES]:
    del os.environ[_k]
