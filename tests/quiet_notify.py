"""テスト中に本物の通知を出さない。読み込むだけで効く（AGENT_RELAY_* を環境変数から取り除いたあとに import する）。

テストは空の AGENT_RELAY_HOME を使うので、そこに通知アプリがなく、relay-notify が osascript に切り替わって画面に出てしまう。
何もしない代わりの通知アプリを AGENT_RELAY_NOTIFIER_APP で渡す。
osascript への切り替えを確かめるテストは、この変数を空にして、記録用の osascript を PATH に置く。
"""
import atexit
import os
import pathlib
import tempfile

_tmp = tempfile.TemporaryDirectory(prefix="relay-quiet-notify-")
atexit.register(_tmp.cleanup)
APP = pathlib.Path(_tmp.name) / "AgentRelayNotifier.app"
_bin = APP / "Contents" / "MacOS" / "AgentRelayNotifier"
_bin.parent.mkdir(parents=True)
_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
_bin.chmod(0o755)
os.environ["AGENT_RELAY_NOTIFIER_APP"] = str(APP)
