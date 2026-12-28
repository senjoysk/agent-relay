"""親の agent-relay の環境変数を外す。読み込むだけで効く（テストが値を設定する前に import する）。

レーン内（agent-relay 配下）で流すと、親ループの設定が子の agent-relay に漏れ、件数上限なしの管理起動になる・
最初の STOP で全体停止しない、などでテストが落ちる。テストは必要な値を自分で与える。
tests/test_*.py はすべて読み込む（新しいテストも。tests/test_notifier.py が確かめる）。
bin/relay-service の ALLOWED_PASSTHROUGH_ENV に名前を足したら、ここにも足す（tests/test_notifier.py が確かめる）。
"""
import os

PREFIXES = ("AGENT_RELAY_", "RELAY_")
NAMES = (
    "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID",
    # ループの起動時に渡る設定
    "SKIP_ON_STOP", "UNTIL", "MAX_FAILS", "ITEM_MAX_FAILS", "IDLE_KILL", "IDLE_KILL_MAX",
    "POLL_INTERVAL", "BACKOFF_SEC", "MERGE_RETRY_SEC", "MERGE_BRANCH", "REVIEW_BACKEND",
    "CLAUDE_BIN", "CODEX_BIN", "CODEX_MODEL", "CODEX_EFFORT", "TEST_SYNC_DIR",
    "INTENT_REVIEW", "INTENT_REVIEW_FALLBACK_QUEUE", "INTENT_REVIEW_BACKEND",
    "INTENT_REVIEW_MODEL", "INTENT_REVIEW_EFFORT", "INTENT_REVIEW_IDLE_TIMEOUT",
    "INTENT_REVIEW_MAX_WALL_SEC", "DONE_CHECK_SUMMARY_REGEX", "DONE_CHECK_IGNORE_REGEX",
    "BROWSER_CHECK", "BROWSER_APP_URL", "BROWSER_APP_MANAGER_URL", "BROWSER_APP_BUILD_CMD",
    "BROWSER_APP_BUILD_TIMEOUT", "BROWSER_APP_FINGERPRINT_CMD", "BROWSER_APP_START_CMD",
    "BROWSER_APP_READY_URL", "BROWSER_APP_READY_TIMEOUT", "BROWSER_APP_STOP_CMD",
    "BROWSER_CHECK_MODEL", "BROWSER_CHECK_EFFORT", "BROWSER_CHECK_IDLE_TIMEOUT",
    "BROWSER_CHECK_MAX_WALL_SEC", "BROWSER_CHECK_CHROME_PATH", "BROWSER_CHECK_PLAYWRIGHT_DIR",
)

for _k in [k for k in os.environ if k.startswith(PREFIXES) or k in NAMES]:
    del os.environ[_k]
