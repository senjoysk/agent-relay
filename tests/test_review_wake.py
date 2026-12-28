"""bin/relay-review-wake の包括テスト（会話単位単一見張り・全イベント検知・期限切れ予告・二重通知防止）。"""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401
import quiet_notify  # noqa: E402,F401

ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = ROOT / "bin"
WAKE_BIN = BIN_DIR / "relay-review-wake"
AGENT_RELAY = BIN_DIR / "agent-relay"
RELAY_OPS = BIN_DIR / "relay-ops"
RELAY_DONE = BIN_DIR / "relay-done"


def _load_wake_module():
    loader = importlib.machinery.SourceFileLoader("relay_review_wake_mod", str(WAKE_BIN))
    spec = importlib.util.spec_from_loader("relay_review_wake_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _git(repo, *args):
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_AUTHOR_NAME"] = "Test"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "Test"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


class TestRelayReviewWake(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test-review-wake-"))
        self.home = self.tmp / "home"
        self.proj = self.home / "demo"
        self.proj.mkdir(parents=True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-b", "main")
        (self.repo / "a.txt").write_text("1\n", encoding="utf-8")
        _git(self.repo, "add", "a.txt")
        _git(self.repo, "commit", "-m", "init")
        self.c1 = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        (self.repo / "a.txt").write_text("2\n", encoding="utf-8")
        _git(self.repo, "add", "a.txt")
        _git(self.repo, "commit", "-m", "v2")
        self.c2 = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        (self.proj / "config").write_text(
            f'REPO="{self.repo}"\nLANES=1\nLANE_ROOT="{self.tmp / "lanes"}"\n',
            encoding="utf-8",
        )
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 20 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        # 稼働中ループを模擬（自プロセス PID を running.pid に書いておく）
        (self.proj / "running.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _env(self, **extra):
        e = dict(os.environ)
        e.pop("RELAY_LANE", None)
        e["AGENT_RELAY_HOME"] = str(self.home)
        e["GIT_CONFIG_GLOBAL"] = "/dev/null"
        e["GIT_CONFIG_NOSYSTEM"] = "1"
        e["RELAY_WAKE_POLL_INTERVAL"] = "0.05"
        e["RELAY_WAKE_TIMEOUT"] = "2.0"
        e.update(extra)
        return e

    def _run_wake(self, sid="sess-1", hook_name="Stop", extra_event=None, env_extra=None, timeout=5):
        ev = {"hook_event_name": hook_name, "session_id": sid}
        if extra_event:
            ev.update(extra_event)
        return subprocess.run(
            [sys.executable, "-I", str(WAKE_BIN)],
            input=json.dumps(ev),
            env=self._env(**(env_extra or {})),
            text=True,
            capture_output=True,
            timeout=timeout,
        )

    def _set_requester(self, qid, sid="sess-1"):
        r = subprocess.run(
            [str(AGENT_RELAY), "demo", "requester", "set", qid, f"claude:{sid}"],
            env=self._env(),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    def _record_done(self, qid, *, cid="cid-1", done_line="", decisions=None, state_tail=None, sid="sess-1"):
        pf = self.tmp / f"finish-{qid}-{cid}.json"
        pf.write_text(
            json.dumps(
                {
                    "recorded": True,
                    "item": qid,
                    "completion_id": cid,
                    "done_line": done_line or f"{qid} 完了",
                    "decisions": decisions or [],
                    "state_tail": state_tail or [],
                    "base_oid": self.c1,
                    "head_oid": self.c2,
                    "commits": [self.c2],
                    "requester": {"tool": "claude", "session_id": sid, "label": "親"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        r = subprocess.run(
            [str(RELAY_DONE), "record", str(self.proj), str(self.repo), str(pf)],
            env=self._env(),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_default_timeout_exceeds_one_hour_and_warns_on_expiry(self):
        mod = _load_wake_module()
        self.assertGreater(mod.DEFAULT_WATCH_SECONDS, 3600)

        # 未完了項目が残ったまま内部期限に達すると黙って終わらず exit 2 で張り直しを促す
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 20 -->\n## 次にやる\n- Q10 長時間かかる作業\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        self._set_requester("Q10", "sess-long")
        r = self._run_wake(sid="sess-long", hook_name="Stop", env_extra={"RELAY_WAKE_TIMEOUT": "0.25"})
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("見張りが上限時間", r.stderr)
        self.assertIn("Q10", r.stderr)
        self.assertIn("張り直", r.stderr)

    def test_all_terminal_states_and_dedup_and_script_insert(self):
        # 1) スクリプト・後付け（コマンド文パース不要）で担当記録 → 完全完了（done）でも通知される
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 20 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q10 完了\n- Q11 公開待ち\n- Q12 仮完了\n",
            encoding="utf-8",
        )
        self._set_requester("Q10", "sess-all")
        self._record_done("Q10", cid="Q10:done1", sid="sess-all")

        # PostToolUse でコマンドが `cd /tmp && ./batch.sh` でも requesters.json から拾える
        r_done = self._run_wake(
            sid="sess-all",
            hook_name="PostToolUse",
            extra_event={"tool_name": "Bash", "tool_input": {"command": "cd /tmp && ./batch.sh"}},
        )
        self.assertEqual(r_done.returncode, 2, r_done.stderr)
        self.assertIn("Q10", r_done.stderr)
        self.assertIn("完全完了", r_done.stderr)

        # 同じ Q10 は二重通知されない
        r_dup = self._run_wake(sid="sess-all", hook_name="Stop")
        self.assertEqual(r_dup.returncode, 0, r_dup.stderr)

        # 2) publish_pending（公開待ち）でも通知される
        self._set_requester("Q11", "sess-all")
        self._record_done("Q11", cid="Q11:pub1", state_tail=["PUBLISH: viewer"], sid="sess-all")
        r_pub = self._run_wake(sid="sess-all", hook_name="Stop")
        self.assertEqual(r_pub.returncode, 2, r_pub.stderr)
        self.assertIn("Q11", r_pub.stderr)
        self.assertIn("公開待ち", r_pub.stderr)
        self.assertIn("resolve-publish", r_pub.stderr)

        # 3) provisional（仮完了）で通知され、自分で resolve して done になっても同じ completion_id なので再通知されない
        self._set_requester("Q12", "sess-all")
        self._record_done("Q12", cid="Q12:prov1", state_tail=["CHECK: 画面確認"], sid="sess-all")
        r_prov = self._run_wake(sid="sess-all", hook_name="Stop")
        self.assertEqual(r_prov.returncode, 2, r_prov.stderr)
        self.assertIn("Q12", r_prov.stderr)
        self.assertIn("仮完了", r_prov.stderr)
        self.assertIn("done-status takeover Q12", r_prov.stderr)

        r_res = subprocess.run(
            [str(AGENT_RELAY), "demo", "done-status", "resolve", "Q12", "C1", "確認OK"],
            env=self._env(),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r_res.returncode, 0, r_res.stderr)
        self.assertEqual(self._run_wake(sid="sess-all", hook_name="Stop").returncode, 0)

        # 4) 「止めたもの（人が見る）」への移動で通知され、同じ内容のままなら再通知されない
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 20 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n- Q13 テスト失敗で停止\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        self._set_requester("Q13", "sess-all")
        r_stop = self._run_wake(sid="sess-all", hook_name="Stop")
        self.assertEqual(r_stop.returncode, 2, r_stop.stderr)
        self.assertIn("Q13", r_stop.stderr)
        self.assertIn("止めたもの", r_stop.stderr)
        self.assertEqual(self._run_wake(sid="sess-all", hook_name="Stop").returncode, 0)

    def test_loop_stopped_and_single_watcher_per_session(self):
        # 1) ループ停止検知（running.pid を消す）
        (self.proj / "running.pid").unlink()
        (self.proj / "state").write_text("STOP 利用上限で停止\n", encoding="utf-8")
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 20 -->\n## 次にやる\n- Q15 待機中\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        self._set_requester("Q15", "sess-loop")

        r_ls = self._run_wake(sid="sess-loop", hook_name="Stop")
        self.assertEqual(r_ls.returncode, 2, r_ls.stderr)
        self.assertIn("ループが停止", r_ls.stderr)
        self.assertIn("Q15", r_ls.stderr)

        # 同じ停止のまま 2 回目は即座に再通知せず待機に入る（期限切れで終了するまで待つ）
        # ループを再起動扱いに戻して、単一プロセス排他＆完了検知を検証する
        (self.proj / "running.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        (self.proj / "state").write_text("RUNNING\n", encoding="utf-8")

        ev = json.dumps({"hook_event_name": "Stop", "session_id": "sess-loop"})
        p1 = subprocess.Popen(
            [sys.executable, "-I", str(WAKE_BIN)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._env(RELAY_WAKE_TIMEOUT="5.0"),
            text=True,
        )
        assert p1.stdin is not None
        p1.stdin.write(ev)
        p1.stdin.close()

        # p1 がロックを取るまで少し待ってから、同じセッションで 2 個目を起動 → 即 exit 0 で譲る
        time.sleep(0.25)
        t0 = time.monotonic()
        r2 = self._run_wake(sid="sess-loop", hook_name="Stop", env_extra={"RELAY_WAKE_TIMEOUT": "5.0"})
        elapsed = time.monotonic() - t0
        self.assertEqual(r2.returncode, 0)
        self.assertLess(elapsed, 1.5)

        # 待機中の p1 に対して Q15 を完了させると、p1 が即座に検知して exit 2 する
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 20 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q15 完了\n",
            encoding="utf-8",
        )
        self._record_done("Q15", cid="Q15:done1", sid="sess-loop")
        p1.wait(timeout=5)
        err1 = p1.stderr.read() if p1.stderr else ""
        if p1.stdout:
            p1.stdout.close()
        if p1.stderr:
            p1.stderr.close()
        self.assertEqual(p1.returncode, 2, err1)
        self.assertIn("Q15", err1)
        self.assertIn("完全完了", err1)

    def test_ignores_unrelated_session_subagent_and_lane(self):
        # 担当項目がない会話は .wake-state を作らず即 exit 0
        r_none = self._run_wake(sid="sess-empty", hook_name="Stop")
        self.assertEqual(r_none.returncode, 0)
        self.assertFalse((self.home / ".wake-state").exists())

        # RELAY_LANE 内および agent_id 付き（サブエージェント）は即 exit 0
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 20 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q16 完了\n",
            encoding="utf-8",
        )
        self._set_requester("Q16", "sess-ign")
        self._record_done("Q16", cid="Q16:done1", sid="sess-ign")
        self.assertEqual(self._run_wake(sid="sess-ign", env_extra={"RELAY_LANE": "1"}).returncode, 0)
        self.assertEqual(
            self._run_wake(sid="sess-ign", extra_event={"agent_id": "sub-1"}).returncode,
            0,
        )


if __name__ == "__main__":
    unittest.main()
