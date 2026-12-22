#!/usr/bin/env python3
"""取りまとめに SIGTERM を送ると、見回りの合間の待ち（POLL_INTERVAL）の明けを待たずに止まり始めるテスト。

python3 tests/test_stop_signal.py で流す。
"""
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # python3 -I でも読めるように
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY = ROOT / "bin" / "agent-relay"
INTERVAL = 60

STUB_CLAUDE = """#!/usr/bin/env python3
import os
import pathlib
import time

sync = pathlib.Path(os.environ["TEST_SYNC_DIR"])
(sync / "stub.tmp").write_text(str(os.getpid()), encoding="utf-8")
(sync / "stub.tmp").rename(sync / "stub.pid")
time.sleep(120)
"""


def git(env, repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], env=env, check=True, capture_output=True)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def poll(fn, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(0.05)
    return None


def poll_sleep_pid(parent):
    r = subprocess.run(["pgrep", "-P", str(parent), "-f", f"^sleep {INTERVAL}$"], capture_output=True, text=True)
    return int(r.stdout.split()[0]) if r.stdout.split() else None


class StopSignalTest(unittest.TestCase):
    def test_sigterm_interrupts_poll_wait(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home, repo, sync = base / "relay-home", base / "repo", base / "sync"
            sync.mkdir()
            repo.mkdir()
            env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
            git(env, repo, "init", "-b", "main")
            git(env, repo, "config", "user.name", "Test User")
            git(env, repo, "config", "user.email", "test@example.com")
            git(env, repo, "commit", "--allow-empty", "-m", "init")
            d = home / "demo"
            d.mkdir(parents=True)
            (d / "config").write_text(f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\n', encoding="utf-8")
            (d / "queue.md").write_text("次の番号：Q10\n\n## 次にやる\n- Q01 wait\n\n## 済んだもの\n", encoding="utf-8")
            stub = base / "fake-claude"
            stub.write_text(STUB_CLAUDE, encoding="utf-8")
            stub.chmod(0o755)
            env.update(AGENT_RELAY_HOME=str(home), CLAUDE_BIN=str(stub), TEST_SYNC_DIR=str(sync),
                       POLL_INTERVAL=str(INTERVAL))

            stub_pid = sleep_pid = None
            with (base / "relay.out").open("w", encoding="utf-8") as out:
                proc = subprocess.Popen([str(RELAY), "demo", "1"], env=env, stdout=out,
                                        stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    pid_file = sync / "stub.pid"
                    self.assertTrue(poll(pid_file.exists, 60), "stub did not start")
                    stub_pid = int(pid_file.read_text(encoding="utf-8"))
                    sleep_pid = poll(lambda: poll_sleep_pid(proc.pid), 60)
                    self.assertIsNotNone(sleep_pid, "coordinator did not reach the poll wait")

                    started = time.monotonic()
                    proc.terminate()
                    rc = proc.wait(timeout=INTERVAL - 20)
                    self.assertLess(time.monotonic() - started, INTERVAL - 20)
                    self.assertEqual(rc, 130)
                    self.assertTrue(poll(lambda: not alive(sleep_pid), 5), "poll sleep was left behind")
                    self.assertTrue(poll(lambda: not alive(stub_pid), 15), "lane conversation was left behind")
                finally:
                    # このテストが起こした分だけを、専用のプロセスグループごと片付ける
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                    proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
