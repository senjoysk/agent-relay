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

    def test_decision_warning(self):
        (self.proj / "queue.md").write_text("## 次にやる\n\n## 済んだもの\n- Q20 完了\n")
        self._set_requester("Q20")
        for n in range(1, 21):
            self._record_done(f"Q{n}", cid=str(n))
        self.assertIn("直近20項目", self._run_wake().stderr)
        def status():
            return subprocess.check_output([str(RELAY_DONE), "list", str(self.proj)], text=True)
        self.assertIn("直近20項目", status())
        self._record_done("Q21", decisions=["通知先を追加"])
        self.assertNotIn("直近20項目", status())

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

        # 4) 「止めたもの（人が見る）」への移動で通知され、同じ内容のままなら再通知せず見張りを継続する
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 20 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n- Q13 テスト失敗で停止\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        self._set_requester("Q13", "sess-all")
        r_stop = self._run_wake(sid="sess-all", hook_name="Stop")
        self.assertEqual(r_stop.returncode, 2, r_stop.stderr)
        self.assertIn("Q13", r_stop.stderr)
        self.assertIn("止めたもの", r_stop.stderr)
        # 同じ「止めたもの」のまま再起動しても再通知せず、見張りを維持して上限到達予告になる
        r_stop2 = self._run_wake(sid="sess-all", hook_name="Stop", env_extra={"RELAY_WAKE_TIMEOUT": "0.2"})
        self.assertEqual(r_stop2.returncode, 2, r_stop2.stderr)
        self.assertIn("見張りが上限時間", r_stop2.stderr)
        self.assertNotIn("へ移りました", r_stop2.stderr)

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

    def _spawn_wake(self, sid, **env_extra):
        p = subprocess.Popen(
            [sys.executable, "-I", str(WAKE_BIN)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._env(**env_extra),
            text=True,
        )
        assert p.stdin is not None
        p.stdin.write(json.dumps({"hook_event_name": "Stop", "session_id": sid}))
        p.stdin.close()
        return p

    def _wait_wake(self, proc, timeout=5):
        proc.wait(timeout=timeout)
        err = proc.stderr.read() if proc.stderr else ""
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()
        return proc.returncode, err

    def test_hold_only_keeps_watching_no_loop_stop_and_notifies_on_resume_done(self):
        # ループは停止扱いでも、HOLD 項目だけのときはループ停止通知を出さず見張り続ける
        (self.proj / "running.pid").unlink()
        (self.proj / "state").write_text("STOP 手動停止\n", encoding="utf-8")
        lane = self.proj / "lanes" / "1"
        lane.mkdir(parents=True)
        (lane / "item").write_text("Q21\n", encoding="utf-8")
        (lane / "phase").write_text("held\n", encoding="utf-8")
        (lane / "HOLD").write_text("確認待ち\n", encoding="utf-8")
        self._set_requester("Q21", "sess-hold")

        # 1回目：HOLD 通知が 1 回届く（ループ停止は出ない）
        r1 = self._run_wake(sid="sess-hold", hook_name="Stop")
        self.assertEqual(r1.returncode, 2, r1.stderr)
        self.assertIn("HOLD", r1.stderr)
        self.assertNotIn("ループが停止", r1.stderr)

        # 2回目：同じ HOLD のまま見張り開始 → 終了コード 0 で終わらず待機し続ける
        p = self._spawn_wake("sess-hold", RELAY_WAKE_TIMEOUT="5.0")
        time.sleep(0.3)
        self.assertIsNone(p.poll(), "HOLD のみの状態で監視プロセスが早期終了した")

        # HOLD を解除して再開・完了させる → そのまま見張りが検知して通知が届く
        (self.proj / "running.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        (lane / "HOLD").unlink()
        (lane / "phase").write_text("reaped\n", encoding="utf-8")
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q21 再開完了\n",
            encoding="utf-8",
        )
        self._record_done("Q21", cid="Q21:done1", sid="sess-hold")
        rc, err = self._wait_wake(p)
        self.assertEqual(rc, 2, err)
        self.assertIn("Q21", err)
        self.assertIn("完全完了", err)
        self.assertNotIn("HOLD", err)

    def test_stopped_only_keeps_watching_no_loop_stop_and_notifies_when_requeued_and_done(self):
        # ループ停止状態でも、「止めたもの」だけのときはループ停止通知を出さず見張り続ける
        (self.proj / "running.pid").unlink()
        (self.proj / "state").write_text("STOP 停止\n", encoding="utf-8")
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n- Q22 一時停止中\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        self._set_requester("Q22", "sess-stop")

        # 1回目：「止めたもの」通知が届く（ループ停止は出ない）
        r1 = self._run_wake(sid="sess-stop", hook_name="Stop")
        self.assertEqual(r1.returncode, 2, r1.stderr)
        self.assertIn("止めたもの", r1.stderr)
        self.assertNotIn("ループが停止", r1.stderr)

        # 2回目：「止めたもの」のまま見張り継続（終了せず待機）
        p = self._spawn_wake("sess-stop", RELAY_WAKE_TIMEOUT="5.0")
        time.sleep(0.3)
        self.assertIsNone(p.poll(), "止めたもののみの状態で監視プロセスが早期終了した")

        # 「止めたもの」から戻してループ稼働→完了させる
        (self.proj / "running.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n- Q22 再実行\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        time.sleep(0.15)
        self.assertIsNone(p.poll())

        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q22 完了\n",
            encoding="utf-8",
        )
        self._record_done("Q22", cid="Q22:done1", sid="sess-stop")
        rc, err = self._wait_wake(p)
        self.assertEqual(rc, 2, err)
        self.assertIn("Q22", err)
        self.assertIn("完全完了", err)

    def test_queue_done_before_record_waits_and_notifies_provisional_only_once(self):
        # queue.md が先に「済んだもの」へ動き、done-status.json は少し遅れて仮完了が書かれる
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q23 仮完了予定\n",
            encoding="utf-8",
        )
        self._set_requester("Q23", "sess-race")

        p = self._spawn_wake("sess-race", RELAY_WAKE_TIMEOUT="5.0", RELAY_WAKE_RECORD_GRACE="2.0")
        # 猶予期間中は即座に「完全完了」と誤通知しない
        time.sleep(0.3)
        self.assertIsNone(p.poll(), "done-status.json 記録前に誤って終了した")

        # 遅れて done-status.json に仮完了が記録される
        self._record_done("Q23", cid="Q23:prov1", state_tail=["CHECK: 実画面確認"], sid="sess-race")
        rc, err = self._wait_wake(p)
        self.assertEqual(rc, 2, err)
        self.assertIn("Q23", err)
        self.assertIn("仮完了", err)
        self.assertNotIn("完全完了", err)

        # 2回目呼んでも完全完了など二重通知は届かず即 exit 0
        r2 = self._run_wake(sid="sess-race", hook_name="Stop", env_extra={"RELAY_WAKE_RECORD_GRACE": "0.1"})
        self.assertEqual(r2.returncode, 0, r2.stderr)

    def test_queue_done_without_record_notifies_after_grace_without_file_changes(self):
        # queue.md だけ「済んだもの」にあり、その後ファイル変化ゼロのまま猶予時間が過ぎる
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q24 記録漏れ\n",
            encoding="utf-8",
        )
        self._set_requester("Q24", "sess-missing")

        t0 = time.monotonic()
        r = self._run_wake(
            sid="sess-missing",
            hook_name="Stop",
            env_extra={"RELAY_WAKE_TIMEOUT": "5.0", "RELAY_WAKE_RECORD_GRACE": "0.3"},
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertGreaterEqual(elapsed, 0.25)
        self.assertIn("Q24", r.stderr)
        self.assertIn("済んだもの", r.stderr)
        self.assertIn("完了の記録", r.stderr)
        self.assertNotIn("完全完了", r.stderr)

        # 同じ未記録状態は二重通知しない
        r2 = self._run_wake(
            sid="sess-missing",
            hook_name="Stop",
            env_extra={"RELAY_WAKE_TIMEOUT": "1.0", "RELAY_WAKE_RECORD_GRACE": "0.1"},
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)

    def test_requeued_item_with_old_done_record_waits_for_new_generation(self):
        # B-01: 旧レコードあり→再投入→同文done行→新 provisional が 1 回だけ通知される／更新なければ欠落通知
        mod = _load_wake_module()
        self.assertEqual(mod.DEFAULT_RECORD_GRACE_SECONDS, 60.0)

        # 初回完了（cid1）を通知済みにする
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q25 同じ完了行\n",
            encoding="utf-8",
        )
        self._set_requester("Q25", "sess-requeue")
        self._record_done("Q25", cid="Q25:cid1", done_line="Q25 同じ完了行", sid="sess-requeue")
        r1 = self._run_wake(sid="sess-requeue", hook_name="Stop")
        self.assertEqual(r1.returncode, 2, r1.stderr)
        self.assertIn("完全完了", r1.stderr)

        # 再投入（done-status.json には旧 cid1 が残ったまま queue.md で「次にやる」へ戻る）
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n- Q25 同じ完了行\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        p = self._spawn_wake("sess-requeue", RELAY_WAKE_TIMEOUT="5.0", RELAY_WAKE_RECORD_GRACE="2.0")
        time.sleep(0.25)
        self.assertIsNone(p.poll())

        # queue.md だけ先に「済んだもの」へ戻る（done-status.json はまだ旧 cid1）
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q25 同じ完了行\n",
            encoding="utf-8",
        )
        time.sleep(0.3)
        # 旧レコードが残っていても早期終了 (exit 0) せず猶予監視を継続すること
        self.assertIsNone(p.poll(), "旧レコード残存により新世代の記録待ちに入らず終了した")

        # 遅れて新世代 cid2 の仮完了が書かれる → 仮完了が 1 回だけ通知される
        self._record_done("Q25", cid="Q25:cid2", done_line="Q25 同じ完了行", state_tail=["CHECK: 再確認"], sid="sess-requeue")
        rc, err = self._wait_wake(p)
        self.assertEqual(rc, 2, err)
        self.assertIn("Q25", err)
        self.assertIn("仮完了", err)
        self.assertNotIn("完全完了", err)

        # さらに再投入して、今度は旧 cid2 のまま更新されず猶予満了 → 記録欠落通知が出る
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n- Q25 同じ完了行\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        p2 = self._spawn_wake("sess-requeue", RELAY_WAKE_TIMEOUT="5.0", RELAY_WAKE_RECORD_GRACE="0.3")
        time.sleep(0.2)
        self.assertIsNone(p2.poll())
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q25 同じ完了行\n",
            encoding="utf-8",
        )
        rc2, err2 = self._wait_wake(p2)
        self.assertEqual(rc2, 2, err2)
        self.assertIn("Q25", err2)
        self.assertIn("完了の記録", err2)

    def test_missing_record_sig_resets_after_requeue_with_same_done_line(self):
        # B-02: 記録欠落通知→再投入→同文完了行→再度記録欠落が通知される
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q26 同文の完了行\n",
            encoding="utf-8",
        )
        self._set_requester("Q26", "sess-miss2")
        r1 = self._run_wake(
            sid="sess-miss2",
            hook_name="Stop",
            env_extra={"RELAY_WAKE_TIMEOUT": "3.0", "RELAY_WAKE_RECORD_GRACE": "0.2"},
        )
        self.assertEqual(r1.returncode, 2, r1.stderr)
        self.assertIn("完了の記録", r1.stderr)

        # 再投入（active を観測させる）
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n- Q26 同文の完了行\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        p = self._spawn_wake("sess-miss2", RELAY_WAKE_TIMEOUT="5.0", RELAY_WAKE_RECORD_GRACE="0.25")
        time.sleep(0.2)
        self.assertIsNone(p.poll())

        # 再び同じ文言で「済んだもの」へ移動（また記録なし）→ 新世代として再び欠落通知が出る
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q26 同文の完了行\n",
            encoding="utf-8",
        )
        rc, err = self._wait_wake(p)
        self.assertEqual(rc, 2, err)
        self.assertIn("Q26", err)
        self.assertIn("完了の記録", err)

    def test_unassign_and_reassign_resets_awaiting_record_grace(self):
        # B-03: 猶予中の担当解除→担当外で再投入・再完了→再担当しても旧猶予を引き継がず新しく猶予開始する
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q27 再担当テスト\n",
            encoding="utf-8",
        )
        self._set_requester("Q27", "sess-reass")

        # 猶予中に見張りを起動して awaiting_records を保存させる（見張り上限を短くして途中終了）
        r_start = self._run_wake(
            sid="sess-reass",
            hook_name="Stop",
            env_extra={"RELAY_WAKE_TIMEOUT": "0.15", "RELAY_WAKE_RECORD_GRACE": "60.0"},
        )
        self.assertEqual(r_start.returncode, 2, r_start.stderr)
        self.assertIn("見張りが上限時間", r_start.stderr)

        # 状態ファイルの since_epoch を十分古い時刻（120秒前）に改変して 60 秒超過状態を模擬
        state_files = list((self.home / ".wake-state").glob("*.json"))
        self.assertEqual(len(state_files), 1)
        st_obj = json.loads(state_files[0].read_text(encoding="utf-8"))
        st_obj["awaiting_records"]["demo"]["Q27"]["since_epoch"] = time.time() - 120.0
        state_files[0].write_text(json.dumps(st_obj, ensure_ascii=False), encoding="utf-8")

        # 担当解除（requester remove）→ 1 回走らせて掃除確認（さらに担当外で再投入・再完了→別時刻で再担当）
        r_rm = subprocess.run(
            [str(AGENT_RELAY), "demo", "requester", "remove", "Q27"],
            env=self._env(),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r_rm.returncode, 0, r_rm.stderr)
        self.assertEqual(self._run_wake(sid="sess-reass", hook_name="Stop").returncode, 0)
        st_after = json.loads(state_files[0].read_text(encoding="utf-8"))
        self.assertEqual(st_after.get("awaiting_records"), {})

        # 再担当しても即座に欠落通知せず、新しい猶予（2.0秒）を待つ間に仮完了が入れば仮完了を通知する
        self._set_requester("Q27", "sess-reass")
        p = self._spawn_wake("sess-reass", RELAY_WAKE_TIMEOUT="5.0", RELAY_WAKE_RECORD_GRACE="2.0")
        time.sleep(0.3)
        self.assertIsNone(p.poll(), "再担当時に旧 awaiting_records を引き継いで即欠落通知された")
        self._record_done("Q27", cid="Q27:prov1", state_tail=["CHECK: 確認"], sid="sess-reass")
        rc, err = self._wait_wake(p)
        self.assertEqual(rc, 2, err)
        self.assertIn("仮完了", err)
        self.assertNotIn("完了の記録", err)

    def test_mixed_active_and_paused_still_notifies_loop_stop_for_active(self):
        # active + paused 混在時は active 分についてループ停止通知が出る（paused は巻き込まない）
        (self.proj / "running.pid").unlink()
        (self.proj / "state").write_text("STOP 異常終了\n", encoding="utf-8")
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 30 -->\n## 次にやる\n- Q28 実行待ち\n\n## 止めたもの（人が見る）\n- Q29 停止中\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        self._set_requester("Q28", "sess-mix")
        self._set_requester("Q29", "sess-mix")
        r = self._run_wake(sid="sess-mix", hook_name="Stop")
        self.assertEqual(r.returncode, 2, r.stderr)
        loop_lines = [l for l in r.stderr.splitlines() if "ループが停止" in l]
        self.assertEqual(len(loop_lines), 1, r.stderr)
        self.assertIn("Q28", loop_lines[0])
        self.assertNotIn("Q29", loop_lines[0])

    def test_requeue_with_unnotified_old_cid_does_not_false_notify_and_waits(self):
        # B-01: 未通知の旧 completion_id がある状態で再投入された進行中項目を完了誤通知せず新世代を待つ
        self._record_done("Q30", cid="Q30:old1", done_line="Q30 同文行", sid="sess-unnotified")
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 40 -->\n## 次にやる\n- Q30 同文行\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        self._set_requester("Q30", "sess-unnotified")

        p = self._spawn_wake("sess-unnotified", RELAY_WAKE_TIMEOUT="5.0", RELAY_WAKE_RECORD_GRACE="2.0")
        time.sleep(0.3)
        self.assertIsNone(p.poll(), "進行中の項目に対して未通知の旧完了レコードが誤通知された")

        # queue.md だけ先に「済んだもの」へ移動（台帳は未通知の旧 Q30:old1 のまま）
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 40 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q30 同文行\n",
            encoding="utf-8",
        )
        time.sleep(0.3)
        self.assertIsNone(p.poll(), "未通知の旧レコードのまま新世代の記録待ちに入らず終了した")

        # 新世代 Q30:new2 の仮完了が書かれると仮完了を 1 回だけ通知
        self._record_done("Q30", cid="Q30:new2", done_line="Q30 同文行", state_tail=["CHECK: 新確認"], sid="sess-unnotified")
        rc, err = self._wait_wake(p)
        self.assertEqual(rc, 2, err)
        self.assertIn("Q30", err)
        self.assertIn("仮完了", err)
        self.assertNotIn("完全完了", err)

        # 未通知の旧 CID がそのまま猶予満了したケース：記録欠落を通知し、次走査で旧 CID を誤通知しない
        self._record_done("Q31", cid="Q31:old1", done_line="Q31 同文行", sid="sess-unnotified-exp")
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 40 -->\n## 次にやる\n- Q31 同文行\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        self._set_requester("Q31", "sess-unnotified-exp")
        p2 = self._spawn_wake("sess-unnotified-exp", RELAY_WAKE_TIMEOUT="5.0", RELAY_WAKE_RECORD_GRACE="0.25")
        time.sleep(0.2)
        self.assertIsNone(p2.poll())
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 40 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q31 同文行\n",
            encoding="utf-8",
        )
        rc2, err2 = self._wait_wake(p2)
        self.assertEqual(rc2, 2, err2)
        self.assertIn("Q31", err2)
        self.assertIn("完了の記録", err2)
        # 次走査で旧 Q31:old1 を完全完了として誤通知しないこと
        r_after = self._run_wake(sid="sess-unnotified-exp", hook_name="Stop")
        self.assertEqual(r_after.returncode, 0, r_after.stderr)

    def test_unassign_and_owner_generation_cleans_transient_state(self):
        # B-03: 担当0件・一部解除・解除未走査での再担当のいずれでも世代依存状態が残り妨害しない
        # (1) 担当0件時の掃除（expect_new_after_cid は消え、completion_id 重複防止履歴は残る）
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 40 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q32 完了\n",
            encoding="utf-8",
        )
        self._set_requester("Q32", "sess-b03")
        self._record_done("Q32", cid="Q32:cid1", done_line="Q32 完了", sid="sess-b03")
        self.assertEqual(self._run_wake(sid="sess-b03", hook_name="Stop").returncode, 2)

        # 再投入して expect_new_after_cid を保存させる
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 40 -->\n## 次にやる\n- Q32 完了\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        r_act = self._run_wake(sid="sess-b03", hook_name="Stop", env_extra={"RELAY_WAKE_TIMEOUT": "0.15"})
        self.assertEqual(r_act.returncode, 2, r_act.stderr)
        state_path = self.home / ".wake-state" / f"{_load_wake_module()._sid_hash('sess-b03')}.json"
        st_before = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(st_before["notified_items"]["demo"]["Q32"].get("expect_new_after_cid"), "Q32:cid1")

        # 担当解除（残 0 件）→ 1 回走らせて expect_new_after_cid が掃除され completion_id は残ることを確認
        r_rm = subprocess.run(
            [str(AGENT_RELAY), "demo", "requester", "remove", "Q32"],
            env=self._env(),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r_rm.returncode, 0, r_rm.stderr)
        self.assertEqual(self._run_wake(sid="sess-b03", hook_name="Stop").returncode, 0)
        st_zero = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertNotIn("expect_new_after_cid", st_zero["notified_items"]["demo"]["Q32"])
        self.assertEqual(st_zero["notified_items"]["demo"]["Q32"].get("completion_id"), "Q32:cid1")

        # (2) 解除を走査できなかった再担当（recorded_at 更新）でも旧 missing_record_sig が妨害しない
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 40 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q34 同文行\n",
            encoding="utf-8",
        )
        self._set_requester("Q34", "sess-b03-missed")
        r_m1 = self._run_wake(
            sid="sess-b03-missed",
            hook_name="Stop",
            env_extra={"RELAY_WAKE_TIMEOUT": "3.0", "RELAY_WAKE_RECORD_GRACE": "0.15"},
        )
        self.assertEqual(r_m1.returncode, 2, r_m1.stderr)
        self.assertIn("完了の記録", r_m1.stderr)

        # 担当解除を走査せずに real requester remove + set で再担当（同一秒でも assignment_id が更新される）
        subprocess.run(
            [str(AGENT_RELAY), "demo", "requester", "remove", "Q34"],
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
        )
        self._set_requester("Q34", "sess-b03-missed")

        p = self._spawn_wake("sess-b03-missed", RELAY_WAKE_TIMEOUT="5.0", RELAY_WAKE_RECORD_GRACE="2.0")
        time.sleep(0.25)
        self.assertIsNone(p.poll(), "再担当後に旧 missing_record_sig が残って即終了した")
        self._record_done("Q34", cid="Q34:prov1", done_line="Q34 同文行", state_tail=["CHECK: 確認"], sid="sess-b03-missed")
        rc, err = self._wait_wake(p)
        self.assertEqual(rc, 2, err)
        self.assertIn("仮完了", err)

        # (3) 一部解除（他項目が担当に残る状態）でも外れた項目の missing_record_sig が掃除される
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 45 -->\n## 次にやる\n- Q33 継続担当\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q39 記録なし\n",
            encoding="utf-8",
        )
        self._set_requester("Q33", "sess-b03-partial")
        self._set_requester("Q39", "sess-b03-partial")
        r_p1 = self._run_wake(
            sid="sess-b03-partial",
            hook_name="Stop",
            env_extra={"RELAY_WAKE_TIMEOUT": "3.0", "RELAY_WAKE_RECORD_GRACE": "0.15"},
        )
        self.assertEqual(r_p1.returncode, 2, r_p1.stderr)
        self.assertIn("Q39", r_p1.stderr)
        self.assertIn("完了の記録", r_p1.stderr)
        p_state_path = self.home / ".wake-state" / f"{_load_wake_module()._sid_hash('sess-b03-partial')}.json"
        st_part_before = json.loads(p_state_path.read_text(encoding="utf-8"))
        self.assertIn("missing_record_sig", st_part_before.get("notified_items", {}).get("demo", {}).get("Q39", {}))
        subprocess.run(
            [str(AGENT_RELAY), "demo", "requester", "remove", "Q39"],
            env=self._env(),
            capture_output=True,
            text=True,
            check=True,
        )
        # Q33 が残っているので _scan_once が走って Q39 の transient 状態を掃除する
        self._run_wake(sid="sess-b03-partial", hook_name="Stop", env_extra={"RELAY_WAKE_TIMEOUT": "0.15"})
        st_part = json.loads(p_state_path.read_text(encoding="utf-8"))
        self.assertNotIn("Q39", st_part.get("notified_items", {}).get("demo", {}))

    def test_paused_with_old_cid_waits_for_new_record_on_direct_done(self):
        # B-04: 旧 CID 通知済み→HOLD / 止めたもの→active 未観測で queue 先行 done→新 CID 到着
        for idx, mode in enumerate(("hold", "stopped")):
            qid = f"Q{35 + idx}"
            sid = f"sess-b04-{mode}"
            (self.proj / "queue.md").write_text(
                f"<!-- next_q: 45 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- {qid} 同じ行\n",
                encoding="utf-8",
            )
            self._set_requester(qid, sid)
            self._record_done(qid, cid=f"{qid}:old1", done_line=f"{qid} 同じ行", sid=sid)
            r1 = self._run_wake(sid=sid, hook_name="Stop")
            self.assertEqual(r1.returncode, 2, r1.stderr)
            self.assertIn("完全完了", r1.stderr)

            lane = self.proj / "lanes" / str(idx + 1)
            if mode == "hold":
                lane.mkdir(parents=True, exist_ok=True)
                (lane / "item").write_text(f"{qid}\n", encoding="utf-8")
                (lane / "phase").write_text("held\n", encoding="utf-8")
                (lane / "HOLD").write_text("確認待ち\n", encoding="utf-8")
                (self.proj / "queue.md").write_text(
                    "<!-- next_q: 45 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
                    encoding="utf-8",
                )
            else:
                (self.proj / "queue.md").write_text(
                    f"<!-- next_q: 45 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n- {qid} 停止理由\n\n## 済んだもの\n",
                    encoding="utf-8",
                )

            # HOLD / stopped 通知を受領（この時点で expect_new_after_cid = old1 が保存される）
            r_pause = self._run_wake(sid=sid, hook_name="Stop")
            self.assertEqual(r_pause.returncode, 2, r_pause.stderr)

            # 監視起動後に active を経由せず直接 queue.md だけ「済んだもの」へ移す（台帳は旧 old1）
            p = self._spawn_wake(sid, RELAY_WAKE_TIMEOUT="5.0", RELAY_WAKE_RECORD_GRACE="2.0")
            time.sleep(0.2)
            self.assertIsNone(p.poll())
            if mode == "hold":
                (lane / "HOLD").unlink()
                (lane / "phase").write_text("reaped\n", encoding="utf-8")
                (lane / "item").write_text("", encoding="utf-8")
            (self.proj / "queue.md").write_text(
                f"<!-- next_q: 45 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- {qid} 同じ行\n",
                encoding="utf-8",
            )
            time.sleep(0.3)
            self.assertIsNone(p.poll(), f"{mode} からの直接再完了で猶予に入らず早期終了した")

            self._record_done(qid, cid=f"{qid}:new2", done_line=f"{qid} 同じ行", state_tail=["CHECK: 再確認"], sid=sid)
            rc, err = self._wait_wake(p)
            self.assertEqual(rc, 2, err)
            self.assertIn(qid, err)
            self.assertIn("仮完了", err)
            self.assertNotIn("完全完了", err)

    def test_awaiting_mono_resets_when_done_line_changes_a_b_a(self):
        # B-05: 猶予キーが A→B→A と変化したとき旧時刻が復活せず、継続実行と再起動で結果が一致する
        mod = _load_wake_module()
        dash_dir = str(ROOT / "dashboard")
        if dash_dir not in sys.path:
            sys.path.insert(0, dash_dir)
        import done_status_view as view
        import queue_view
        import stop_view

        self._set_requester("Q37", "sess-aba")
        state = {
            "schema_version": 1,
            "session_id": "sess-aba",
            "notified_items": {},
            "notified_loops": {},
            "awaiting_records": {},
        }
        awaiting_mono = {}
        base_epoch = 1700000000.0

        def set_done_line(body):
            (self.proj / "queue.md").write_text(
                f"<!-- next_q: 45 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- {body}\n",
                encoding="utf-8",
            )

        # t=0: 行 A
        set_done_line("Q37 完了行A")
        ev0, w0, rem0, _ = mod._scan_once(
            self.home, "sess-aba", state, view, queue_view, stop_view,
            record_grace_seconds=60.0, awaiting_mono=awaiting_mono, now_mono=0.0, now_epoch=base_epoch,
        )
        self.assertEqual(ev0, [])
        self.assertEqual(w0["awaiting"], {"demo": ["Q37"]})
        self.assertAlmostEqual(rem0, 60.0, places=3)
        sig_a = state["awaiting_records"]["demo"]["Q37"]["done_sig"]

        # t=50: 行 B に変化 → 猶予がリセットされ awaiting_mono も 1 件のみ
        set_done_line("Q37 完了行B")
        ev50, _, rem50, _ = mod._scan_once(
            self.home, "sess-aba", state, view, queue_view, stop_view,
            record_grace_seconds=60.0, awaiting_mono=awaiting_mono, now_mono=50.0, now_epoch=base_epoch + 50.0,
        )
        self.assertEqual(ev50, [])
        self.assertEqual(len(awaiting_mono), 1)
        self.assertAlmostEqual(rem50, 60.0, places=3)
        self.assertNotEqual(state["awaiting_records"]["demo"]["Q37"]["done_sig"], sig_a)

        # t=55: 行 A に戻る → 旧 t=0 時刻は復活せず、永続状態も行 A・t=55 に同期される
        set_done_line("Q37 完了行A")
        ev55, _, rem55, _ = mod._scan_once(
            self.home, "sess-aba", state, view, queue_view, stop_view,
            record_grace_seconds=60.0, awaiting_mono=awaiting_mono, now_mono=55.0, now_epoch=base_epoch + 55.0,
        )
        self.assertEqual(ev55, [])
        self.assertEqual(len(awaiting_mono), 1)
        self.assertAlmostEqual(rem55, 60.0, places=3)
        self.assertEqual(state["awaiting_records"]["demo"]["Q37"]["done_sig"], sig_a)
        self.assertAlmostEqual(state["awaiting_records"]["demo"]["Q37"]["since_epoch"], base_epoch + 55.0, places=3)

        # t=60: 継続実行と途中再起動（空の awaiting_mono）の両方で残り 55 秒と一致する
        ev60_cont, _, rem60_cont, _ = mod._scan_once(
            self.home, "sess-aba", state, view, queue_view, stop_view,
            record_grace_seconds=60.0, awaiting_mono=awaiting_mono, now_mono=60.0, now_epoch=base_epoch + 60.0,
        )
        self.assertEqual(ev60_cont, [])
        self.assertAlmostEqual(rem60_cont, 55.0, places=3)

        restarted_mono = {}
        ev60_rst, _, rem60_rst, _ = mod._scan_once(
            self.home, "sess-aba", json.loads(json.dumps(state)), view, queue_view, stop_view,
            record_grace_seconds=60.0, awaiting_mono=restarted_mono, now_mono=60.0, now_epoch=base_epoch + 60.0,
        )
        self.assertEqual(ev60_rst, [])
        self.assertAlmostEqual(rem60_rst, 55.0, places=3)

        # t=115: 新しい 60 秒が経過して初めて欠落通知になる
        ev115, _, _, _ = mod._scan_once(
            self.home, "sess-aba", state, view, queue_view, stop_view,
            record_grace_seconds=60.0, awaiting_mono=awaiting_mono, now_mono=115.0, now_epoch=base_epoch + 115.0,
        )
        self.assertEqual(len(ev115), 1)
        self.assertEqual(ev115[0]["kind"], "missing_done_record")

    def test_canceled_item_from_notes_notifies_canceled_not_missing_record(self):
        # B-06: 別項目の notes.md による正規の取り消しを完了記録欠落として誤通知しない
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 45 -->\n## 次にやる\n- Q38 取り消し対象\n- Q39 実行する項目\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        self._set_requester("Q38", "sess-cancel")

        lane = self.proj / "lanes" / "1"
        lane.mkdir(parents=True)
        (lane / "item").write_text("Q39\n", encoding="utf-8")
        (lane / "item_line").write_text("- Q39 実行する項目\n", encoding="utf-8")
        (lane / "done.md").write_text("- Q39 実行する項目\n", encoding="utf-8")
        (lane / "state").write_text("CONTINUE\n", encoding="utf-8")
        (lane / "notes.md").write_text("Q38 取り消し：重複のため不要\n", encoding="utf-8")
        (lane / "commit").write_text("", encoding="utf-8")

        r_fin = subprocess.run(
            [str(RELAY_OPS), "finish-lane", str(self.proj), str(lane), "continue"],
            env=self._env(),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r_fin.returncode, 0, r_fin.stderr)

        # 60 秒猶予のまま実行しても記録欠落待ちで止まらず、即座に「取り消し」を 1 回だけ通知
        r1 = self._run_wake(
            sid="sess-cancel",
            hook_name="Stop",
            env_extra={"RELAY_WAKE_TIMEOUT": "3.0", "RELAY_WAKE_RECORD_GRACE": "60.0"},
        )
        self.assertEqual(r1.returncode, 2, r1.stderr)
        self.assertIn("Q38", r1.stderr)
        self.assertIn("取り消し", r1.stderr)
        self.assertNotIn("完了の記録", r1.stderr)

        # 2 回目は重複通知せず終了コード 0
        r2 = self._run_wake(
            sid="sess-cancel",
            hook_name="Stop",
            env_extra={"RELAY_WAKE_TIMEOUT": "1.0", "RELAY_WAKE_RECORD_GRACE": "60.0"},
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)

    def test_torn_read_mid_scan_and_finishing_phase_retry_without_false_notify(self):
        # B-01: 走査途中に queue.md と done-status.json が更新された場合、引き裂き結果を確定せず再走査して新 CID を通知する
        import io
        from contextlib import redirect_stderr

        mod = _load_wake_module()
        for case_idx, pre_notify in enumerate((False, True)):
            qid = f"Q{41 + case_idx}"
            sid = f"sess-torn-{case_idx}"
            self._record_done(qid, cid=f"{qid}:oldA", done_line=f"{qid} 同文行", sid=sid)
            (self.proj / "queue.md").write_text(
                f"<!-- next_q: 60 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- {qid} 同文行\n",
                encoding="utf-8",
            )
            self._set_requester(qid, sid)
            if pre_notify:
                r0 = self._run_wake(sid=sid, hook_name="Stop")
                self.assertEqual(r0.returncode, 2, r0.stderr)

            # 再投入（active 未観測のまま走査開始し、_inspect_lanes 実行中に再完了が発生する状況を模擬）
            (self.proj / "queue.md").write_text(
                f"<!-- next_q: 60 -->\n## 次にやる\n- {qid} 同文行\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
                encoding="utf-8",
            )
            orig_inspect = mod._inspect_lanes
            triggered = {"done": False}

            def racing_inspect(proj_dir):
                if not triggered["done"]:
                    triggered["done"] = True
                    (self.proj / "queue.md").write_text(
                        f"<!-- next_q: 60 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- {qid} 同文行\n",
                        encoding="utf-8",
                    )
                    self._record_done(
                        qid,
                        cid=f"{qid}:newB",
                        done_line=f"{qid} 同文行",
                        state_tail=["CHECK: 引き裂き後の確認"],
                        sid=sid,
                    )
                return orig_inspect(proj_dir)

            mod._inspect_lanes = racing_inspect
            buf = io.StringIO()
            try:
                with redirect_stderr(buf):
                    rc = mod.watch_session(self.home, sid, seconds=3.0, poll_interval=0.1, record_grace=1.0)
            finally:
                mod._inspect_lanes = orig_inspect
            err = buf.getvalue()
            self.assertEqual(rc, 2, err)
            self.assertIn(qid, err)
            self.assertIn("仮完了", err)
            self.assertNotIn("完全完了", err)

        # finishing フェーズ（queue 先行更新・done_recorded=False・台帳は旧 A）では旧 A を誤通知せず猶予待機
        qid_fin = "Q43"
        sid_fin = "sess-finishing"
        self._record_done(qid_fin, cid="Q43:oldA", done_line="Q43 完了行", sid=sid_fin)
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 60 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q43 完了行\n",
            encoding="utf-8",
        )
        self._set_requester(qid_fin, sid_fin)
        lane = self.proj / "lanes" / "2"
        lane.mkdir(parents=True, exist_ok=True)
        (lane / "item").write_text("Q43\n", encoding="utf-8")
        (lane / "phase").write_text("finishing\n", encoding="utf-8")
        (lane / "finish-state.json").write_text(
            json.dumps({"done_recorded": False, "done_payload": {"recorded": True, "completion_id": "Q43:newB"}}),
            encoding="utf-8",
        )
        p = self._spawn_wake(sid_fin, RELAY_WAKE_TIMEOUT="5.0", RELAY_WAKE_RECORD_GRACE="2.0")
        time.sleep(0.3)
        self.assertIsNone(p.poll(), "finishing 中の未反映旧 CID で誤通知または早期終了した")
        self._record_done(qid_fin, cid="Q43:newB", done_line="Q43 完了行", state_tail=["CHECK: 新確認"], sid=sid_fin)
        (lane / "phase").write_text("reaped\n", encoding="utf-8")
        rc_f, err_f = self._wait_wake(p)
        self.assertEqual(rc_f, 2, err_f)
        self.assertIn("仮完了", err_f)
        self.assertNotIn("完全完了", err_f)

    def test_owner_label_update_during_awaiting_and_legacy_v1_state_migration(self):
        # B-03 & B-03-legacy:
        # (1) 新世代記録待ち中に同一セッションの recorded_at（ラベル更新等）が変わっても旧 CID を誤通知・早期終了しない
        mod = _load_wake_module()
        dash_dir = str(ROOT / "dashboard")
        if dash_dir not in sys.path:
            sys.path.insert(0, dash_dir)
        import done_status_view as view
        import queue_view
        import stop_view

        for case_idx, pre_notify in enumerate((False, True)):
            qid = f"Q{44 + case_idx}"
            sid = f"sess-lbl-{case_idx}"
            self._record_done(qid, cid=f"{qid}:oldA", done_line=f"{qid} 同文行", sid=sid)
            (self.proj / "queue.md").write_text(
                f"<!-- next_q: 60 -->\n## 次にやる\n- {qid} 同文行\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
                encoding="utf-8",
            )
            self._set_requester(qid, sid)
            state = mod._load_wake_state(self.home / ".wake-state" / "missing.json", sid)
            if pre_notify:
                state["notified_items"].setdefault("demo", {})[qid] = {"completion_id": f"{qid}:oldA"}
            awaiting_mono = {}
            base = 1700001000.0
            # active を観測して expect_new_after_cid = oldA を保存
            ev1, w1, _, _ = mod._scan_once(
                self.home, sid, state, view, queue_view, stop_view,
                record_grace_seconds=60.0, awaiting_mono=awaiting_mono, now_mono=0.0, now_epoch=base,
            )
            self.assertEqual(ev1, [])
            self.assertEqual(w1["active"], {"demo": [qid]})
            # queue 先行で done → 猶予開始
            (self.proj / "queue.md").write_text(
                f"<!-- next_q: 60 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- {qid} 同文行\n",
                encoding="utf-8",
            )
            ev2, w2, _, _ = mod._scan_once(
                self.home, sid, state, view, queue_view, stop_view,
                record_grace_seconds=60.0, awaiting_mono=awaiting_mono, now_mono=10.0, now_epoch=base + 10.0,
            )
            self.assertEqual(ev2, [])
            self.assertEqual(w2["awaiting"], {"demo": [qid]})
            # 猶予中に同一セッションのラベル・recorded_at を複数回更新しても、猶予期限が延長されず
            # 旧完了誤通知も早期終了も起きず、元の開始時刻から 60 秒で満了する
            for step_t in (30.0, 50.0):
                r_lbl = subprocess.run(
                    [str(AGENT_RELAY), "demo", "requester", "set", qid, f"claude:{sid}", "--label", f"更新{int(step_t)}"],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r_lbl.returncode, 0, r_lbl.stderr)
                # 同一秒実行でも recorded_at が確実に変化する状態を明示検証
                req_p = self.proj / "requesters.json"
                rd = json.loads(req_p.read_text(encoding="utf-8"))
                rd["items"][qid]["recorded_at"] = f"2099-02-02 00:00:{int(step_t):02d}"
                req_p.write_text(json.dumps(rd, ensure_ascii=False), encoding="utf-8")
                ev_l, w_l, rem_l, _ = mod._scan_once(
                    self.home, sid, state, view, queue_view, stop_view,
                    record_grace_seconds=60.0, awaiting_mono=awaiting_mono, now_mono=step_t, now_epoch=base + step_t,
                )
                self.assertEqual(ev_l, [], f"ラベル更新で旧完了が誤通知された: {ev_l}")
                self.assertEqual(w_l["awaiting"], {"demo": [qid]}, "ラベル更新で記録待ちから抜けた")
                self.assertAlmostEqual(rem_l, 70.0 - step_t, places=3)
            ev_exp, _, _, _ = mod._scan_once(
                self.home, sid, state, view, queue_view, stop_view,
                record_grace_seconds=60.0, awaiting_mono=awaiting_mono, now_mono=70.0, now_epoch=base + 70.0,
            )
            self.assertEqual([e["kind"] for e in ev_exp], ["missing_done_record"])

        # (1b) B-03-label: 同一担当のラベル更新で継続中の held / stopped / canceled が再通知されない
        sid_lbl = "sess-lbl-nodup"
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 70 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n- Q57 停止中\n\n## 済んだもの\n- Q58 作業（取り消し：重複）\n",
            encoding="utf-8",
        )
        lane_lbl = self.proj / "lanes" / "8"
        lane_lbl.mkdir(parents=True, exist_ok=True)
        (lane_lbl / "item").write_text("Q56\n", encoding="utf-8")
        (lane_lbl / "phase").write_text("held\n", encoding="utf-8")
        (lane_lbl / "HOLD").write_text("確認待ち\n", encoding="utf-8")
        for q_l in ("Q56", "Q57", "Q58"):
            self._set_requester(q_l, sid_lbl)
        st_lbl = mod._load_wake_state(self.home / ".wake-state" / "missing.json", sid_lbl)
        ev_init, _, _, _ = mod._scan_once(self.home, sid_lbl, st_lbl, view, queue_view, stop_view)
        self.assertEqual({e["kind"] for e in ev_init}, {"held", "stopped", "canceled"})
        for q_l in ("Q56", "Q57", "Q58"):
            subprocess.run(
                [str(AGENT_RELAY), "demo", "requester", "set", q_l, f"claude:{sid_lbl}", "--label", "別ラベル"],
                env=self._env(),
                capture_output=True,
                text=True,
                check=True,
            )
        ev_after_lbl, _, _, _ = mod._scan_once(self.home, sid_lbl, st_lbl, view, queue_view, stop_view)
        self.assertEqual(ev_after_lbl, [], f"同一担当ラベル更新で再通知が発生した: {ev_after_lbl}")
        (lane_lbl / "HOLD").unlink()
        (lane_lbl / "phase").write_text("reaped\n", encoding="utf-8")
        (lane_lbl / "item").write_text("", encoding="utf-8")

        # (2) 旧版（schema_version=1・owner_recorded_at なし）の missing_record_sig が再担当を妨げない
        #     かつ有効な awaiting_records に紐づく expect_new_after_cid は移行時に引き継ぐ（B-03-legacy-awaiting）
        sid_v1 = "sess-legacy-v1"
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 70 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q46 同文完了\n",
            encoding="utf-8",
        )
        self._set_requester("Q46", sid_v1)
        state_dir = self.home / ".wake-state"
        state_dir.mkdir(parents=True, exist_ok=True)
        v1_path = state_dir / f"{mod._sid_hash(sid_v1)}.json"
        v1_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "session_id": sid_v1,
                    "notified_items": {
                        "demo": {
                            "Q46": {"missing_record_sig": mod._sha16("Q46 同文完了")},
                            "Q99": {"completion_id": "Q99:keep"},
                        }
                    },
                    "notified_loops": {},
                    "awaiting_records": {},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        p = self._spawn_wake(sid_v1, RELAY_WAKE_TIMEOUT="5.0", RELAY_WAKE_RECORD_GRACE="0.25")
        rc, err = self._wait_wake(p)
        self.assertEqual(rc, 2, err)
        self.assertIn("Q46", err)
        self.assertIn("完了の記録", err)
        migrated = json.loads(v1_path.read_text(encoding="utf-8"))
        self.assertEqual(migrated.get("schema_version"), 2)
        self.assertEqual(migrated["notified_items"]["demo"]["Q99"]["completion_id"], "Q99:keep")

        # 旧版（v1）が生成した awaiting_records + expect_new_after_cid の移行保持
        sid_v1_aw = "sess-legacy-v1-aw"
        req_path = self.proj / "requesters.json"
        req_data = json.loads(req_path.read_text(encoding="utf-8"))
        req_data.setdefault("items", {})["Q59"] = {
            "tool": "claude",
            "session_id": sid_v1_aw,
            "label": "",
            "recorded_at": "2026-12-28 10:00:00",
        }
        req_path.write_text(json.dumps(req_data, ensure_ascii=False), encoding="utf-8")
        self._record_done("Q59", cid="Q59:oldA", done_line="Q59 同文行", sid=sid_v1_aw)
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 70 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q59 同文行\n",
            encoding="utf-8",
        )
        v1_aw_path = state_dir / f"{mod._sid_hash(sid_v1_aw)}.json"
        t0_ep = 1700005000.0
        v1_aw_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "session_id": sid_v1_aw,
                    "notified_items": {
                        "demo": {
                            "Q59": {"completion_id": "Q59:oldA", "expect_new_after_cid": "Q59:oldA"},
                        }
                    },
                    "notified_loops": {},
                    "awaiting_records": {
                        "demo": {
                            "Q59": {
                                "done_sig": mod._sha16("Q59 同文行"),
                                "base_cid": "Q59:oldA",
                                "owner_recorded_at": "2026-12-28 10:00:00",
                                "since_epoch": t0_ep,
                            }
                        }
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        st_aw = mod._load_wake_state(v1_aw_path, sid_v1_aw)
        am_aw = {}
        ev_aw, w_aw, rem_aw, _ = mod._scan_once(
            self.home, sid_v1_aw, st_aw, view, queue_view, stop_view,
            record_grace_seconds=60.0, awaiting_mono=am_aw, now_mono=100.0, now_epoch=t0_ep + 8.0,
        )
        self.assertEqual(ev_aw, [])
        self.assertEqual(w_aw["awaiting"], {"demo": ["Q59"]})
        self.assertAlmostEqual(rem_aw, 52.0, places=3)

    def test_post_merge_hold_with_new_done_and_repeat_pause_after_done(self):
        # B-04 & B-04-repeat:
        # (1) 取り込み成功・台帳記録後の HOLD で新 CID が待機基準に上書きされず、仮完了が通知され HOLD 解除後も欠落通知にならない
        mod = _load_wake_module()
        dash_dir = str(ROOT / "dashboard")
        if dash_dir not in sys.path:
            sys.path.insert(0, dash_dir)
        import done_status_view as view
        import queue_view
        import stop_view

        sid = "sess-post-hold"
        self._record_done("Q47", cid="Q47:oldA", done_line="Q47 同文行", sid=sid)
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 60 -->\n## 次にやる\n- Q47 同文行\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        self._set_requester("Q47", sid)
        state = mod._load_wake_state(self.home / ".wake-state" / "missing.json", sid)
        awaiting_mono = {}
        ev0, _, _, _ = mod._scan_once(self.home, sid, state, view, queue_view, stop_view, awaiting_mono=awaiting_mono)
        self.assertEqual(ev0, [])
        self.assertEqual(state["notified_items"]["demo"]["Q47"].get("expect_new_after_cid"), "Q47:oldA")

        # 取り込み成功 → queue done + 新 CID B provisional + leftover 退避失敗で HOLD が共存
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 60 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q47 同文行\n",
            encoding="utf-8",
        )
        self._record_done("Q47", cid="Q47:newB", done_line="Q47 同文行", state_tail=["CHECK: 確認"], sid=sid)
        lane = self.proj / "lanes" / "3"
        lane.mkdir(parents=True, exist_ok=True)
        (lane / "item").write_text("Q47\n", encoding="utf-8")
        (lane / "phase").write_text("held\n", encoding="utf-8")
        (lane / "HOLD").write_text("leftover 退避失敗\n", encoding="utf-8")
        (lane / "finish-state.json").write_text(
            json.dumps({"done_recorded": True, "done_payload": {"recorded": True, "completion_id": "Q47:newB"}}),
            encoding="utf-8",
        )
        ev1, w1, _, _ = mod._scan_once(self.home, sid, state, view, queue_view, stop_view, awaiting_mono=awaiting_mono)
        kinds1 = {e["kind"] for e in ev1}
        self.assertIn("provisional", kinds1)
        self.assertIn("held", kinds1)
        self.assertEqual(w1["paused"], {"demo": ["Q47"]})
        self.assertNotIn("expect_new_after_cid", state["notified_items"]["demo"]["Q47"])

        # HOLD 解除後は同じ B のまま欠落通知にならず静かに完了状態（かつ 2 回目の定常走査は dirty=False）
        (lane / "HOLD").unlink()
        (lane / "phase").write_text("reaped\n", encoding="utf-8")
        ev2, w2, _, _ = mod._scan_once(self.home, sid, state, view, queue_view, stop_view, awaiting_mono=awaiting_mono)
        self.assertEqual(ev2, [])
        self.assertEqual(w2["awaiting"], {})
        ev2b, _, _, dirty2b = mod._scan_once(self.home, sid, state, view, queue_view, stop_view, awaiting_mono=awaiting_mono)
        self.assertEqual(ev2b, [])
        self.assertFalse(dirty2b, "定常完了状態の連続走査で不要な state_dirty が立った")

        # (2) B-04-repeat: HOLD / 止めたもの → active 未観測で新完了 → 新世代で同じ HOLD / 停止が再発したら再通知する
        for idx, mode in enumerate(("hold", "stopped")):
            qid = f"Q{48 + idx}"
            sid_r = f"sess-repeat-{mode}"
            self._record_done(qid, cid=f"{qid}:oldA", done_line=f"{qid} 行", sid=sid_r)
            self._set_requester(qid, sid_r)
            st_r = mod._load_wake_state(self.home / ".wake-state" / "missing.json", sid_r)
            st_r["notified_items"].setdefault("demo", {})[qid] = {"completion_id": f"{qid}:oldA"}
            am_r = {}
            ln = self.proj / "lanes" / str(4 + idx)

            def enter_pause():
                if mode == "hold":
                    ln.mkdir(parents=True, exist_ok=True)
                    (ln / "item").write_text(f"{qid}\n", encoding="utf-8")
                    (ln / "phase").write_text("held\n", encoding="utf-8")
                    (ln / "HOLD").write_text("同じ理由\n", encoding="utf-8")
                    (self.proj / "queue.md").write_text(
                        "<!-- next_q: 60 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
                        encoding="utf-8",
                    )
                else:
                    (self.proj / "queue.md").write_text(
                        f"<!-- next_q: 60 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n- {qid} 同じ停止行\n\n## 済んだもの\n",
                        encoding="utf-8",
                    )

            enter_pause()
            e_p1, _, _, _ = mod._scan_once(self.home, sid_r, st_r, view, queue_view, stop_view, awaiting_mono=am_r)
            self.assertEqual([e["kind"] for e in e_p1], ["held" if mode == "hold" else "stopped"])
            # 継続中は重複通知しない
            e_p1_dup, _, _, _ = mod._scan_once(self.home, sid_r, st_r, view, queue_view, stop_view, awaiting_mono=am_r)
            self.assertEqual(e_p1_dup, [])

            # active 未観測のまま直接完了（新 CID B）
            if mode == "hold":
                (ln / "HOLD").unlink()
                (ln / "phase").write_text("reaped\n", encoding="utf-8")
                (ln / "item").write_text("", encoding="utf-8")
            (self.proj / "queue.md").write_text(
                f"<!-- next_q: 60 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- {qid} 行\n",
                encoding="utf-8",
            )
            self._record_done(qid, cid=f"{qid}:newB", done_line=f"{qid} 行", state_tail=["CHECK: 確認"], sid=sid_r)
            e_done, _, _, _ = mod._scan_once(self.home, sid_r, st_r, view, queue_view, stop_view, awaiting_mono=am_r)
            self.assertEqual([e["kind"] for e in e_done], ["provisional"])

            # 新世代で同じレーン・同じ理由（同じ停止行）が再発 → 前世代の署名は消えているので再通知される
            enter_pause()
            e_p2, _, _, _ = mod._scan_once(self.home, sid_r, st_r, view, queue_view, stop_view, awaiting_mono=am_r)
            self.assertEqual([e["kind"] for e in e_p2], ["held" if mode == "hold" else "stopped"])

    def test_canceled_with_old_cid_and_strict_cancel_marker_matching(self):
        # B-06 & B-06-match:
        # (1) 旧 CID 残存かつ active 未観測でも、正規の取り消し行（理由あり／なし）なら旧完了ではなく canceled を 1 回通知
        for idx, (pre_notify, suffix) in enumerate(
            ((False, "（取り消し：重複）"), (True, "（取り消し）"))
        ):
            qid = f"Q{50 + idx}"
            sid = f"sess-canc-old-{idx}"
            self._record_done(qid, cid=f"{qid}:oldA", done_line=f"{qid} 作業", sid=sid)
            (self.proj / "queue.md").write_text(
                f"<!-- next_q: 60 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- {qid} 作業\n",
                encoding="utf-8",
            )
            self._set_requester(qid, sid)
            if pre_notify:
                self.assertEqual(self._run_wake(sid=sid, hook_name="Stop").returncode, 2)
            # active 未観測のまま notes.md で取り消された完了行に変化
            (self.proj / "queue.md").write_text(
                f"<!-- next_q: 60 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- {qid} 作業{suffix}\n",
                encoding="utf-8",
            )
            r1 = self._run_wake(sid=sid, hook_name="Stop", env_extra={"RELAY_WAKE_RECORD_GRACE": "60.0"})
            self.assertEqual(r1.returncode, 2, r1.stderr)
            self.assertIn("取り消し", r1.stderr)
            self.assertNotIn("完全完了", r1.stderr)
            self.assertNotIn("完了の記録", r1.stderr)
            # 2 回目は重複通知せず exit 0
            r2 = self._run_wake(sid=sid, hook_name="Stop", env_extra={"RELAY_WAKE_RECORD_GRACE": "60.0"})
            self.assertEqual(r2.returncode, 0, r2.stderr)

        # (2) 通常の完了行（半角括弧・半角コロン・取り消しボタン・後ろにコミットハッシュ付き）を
        #     canceled と誤通知せず猶予待機→provisional を通知する（B-06-match / B-06-marker）
        for idx, done_text in enumerate(
            (
                "Q52 画面改善（取り消しボタンを追加）",
                "Q53 文言（取り消し：理由）を表示（abc1234）",
                "Q64 ボタンの表示を確認 (取り消し)",
                "Q65 ボタンを確認（取り消し:英語版）",
            )
        ):
            qid = done_text.split()[0]
            sid = f"sess-canc-false-{idx}"
            (self.proj / "queue.md").write_text(
                f"<!-- next_q: 80 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- {done_text}\n",
                encoding="utf-8",
            )
            self._set_requester(qid, sid)
            p = self._spawn_wake(sid, RELAY_WAKE_TIMEOUT="5.0", RELAY_WAKE_RECORD_GRACE="2.0")
            time.sleep(0.3)
            self.assertIsNone(p.poll(), f"通常説明文を canceled と誤通知した: {done_text}")
            self._record_done(
                qid,
                cid=f"{qid}:prov1",
                done_line=done_text,
                state_tail=["CHECK: UI確認"],
                sid=sid,
            )
            rc, err = self._wait_wake(p)
            self.assertEqual(rc, 2, err)
            self.assertIn("仮完了", err)
            self.assertNotIn("取り消し（canceled）", err)

        # (3) 理由に括弧や未対応の全角閉じ括弧（1）・「）」）を含む正規の取り消し（旧 CID あり含む）は
        #     canceled のみを通知する（B-06-reason）
        for idx, (qid, reason) in enumerate(
            (
                ("Q54", "別案（Q2）で対応"),
                ("Q66", "1）仕様変更のため"),
                ("Q67", "「）」の入力テストは不要"),
            )
        ):
            sid = f"sess-canc-reason-{idx}"
            self._record_done(qid, cid=f"{qid}:oldA", done_line=f"{qid} 作業", sid=sid)
            (self.proj / "queue.md").write_text(
                f"<!-- next_q: 80 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- {qid} 作業（取り消し：{reason}）\n",
                encoding="utf-8",
            )
            self._set_requester(qid, sid)
            r_rsn = self._run_wake(sid=sid, hook_name="Stop", env_extra={"RELAY_WAKE_RECORD_GRACE": "60.0"})
            self.assertEqual(r_rsn.returncode, 2, r_rsn.stderr)
            self.assertIn("取り消し（canceled）", r_rsn.stderr)
            self.assertNotIn("完全完了", r_rsn.stderr)
            self.assertEqual(self._run_wake(sid=sid, hook_name="Stop").returncode, 0)

    def test_hold_with_unrecorded_finishing_terminal_sigs_and_unstable_timeout(self):
        import io
        from contextlib import redirect_stderr

        mod = _load_wake_module()
        dash_dir = str(ROOT / "dashboard")
        if dash_dir not in sys.path:
            sys.path.insert(0, dash_dir)
        import done_status_view as view
        import queue_view
        import stop_view

        # (1) B-01-HOLD: HOLD と未記録 finishing が共存するとき、未通知旧 A を誤通知せず HOLD のみ通知し、B 記録後に仮完了通知
        sid_h = "sess-hold-fin"
        self._record_done("Q60", cid="Q60:oldA", done_line="Q60 行", sid=sid_h)
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 75 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q60 行\n",
            encoding="utf-8",
        )
        self._set_requester("Q60", sid_h)
        lane = self.proj / "lanes" / "6"
        lane.mkdir(parents=True, exist_ok=True)
        (lane / "item").write_text("Q60\n", encoding="utf-8")
        (lane / "phase").write_text("finishing\n", encoding="utf-8")
        (lane / "HOLD").write_text("退避失敗\n", encoding="utf-8")
        (lane / "finish-state.json").write_text(
            json.dumps({"done_recorded": False, "done_payload": {"recorded": True, "completion_id": "Q60:newB"}}),
            encoding="utf-8",
        )
        r_h1 = self._run_wake(sid=sid_h, hook_name="Stop")
        self.assertEqual(r_h1.returncode, 2, r_h1.stderr)
        self.assertIn("HOLD", r_h1.stderr)
        self.assertNotIn("完全完了", r_h1.stderr)

        # B が記録されると正しい仮完了が届く
        self._record_done("Q60", cid="Q60:newB", done_line="Q60 行", state_tail=["CHECK: 確認"], sid=sid_h)
        (lane / "finish-state.json").write_text(
            json.dumps({"done_recorded": True, "done_payload": {"recorded": True, "completion_id": "Q60:newB"}}),
            encoding="utf-8",
        )
        (lane / "phase").write_text("held\n", encoding="utf-8")
        r_h2 = self._run_wake(sid=sid_h, hook_name="Stop")
        self.assertEqual(r_h2.returncode, 2, r_h2.stderr)
        self.assertIn("仮完了", r_h2.stderr)
        self.assertNotIn("完全完了", r_h2.stderr)
        (lane / "HOLD").unlink()
        (lane / "phase").write_text("reaped\n", encoding="utf-8")
        (lane / "item").write_text("", encoding="utf-8")

        # (2) B-04-terminal-sigs: 新 CID 確定時に旧 missing_record_sig と canceled_sig がクリアされる
        sid_ts = "sess-term-sigs"
        self._set_requester("Q61", sid_ts)
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 75 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q61 同文行\n",
            encoding="utf-8",
        )
        st_ts = mod._load_wake_state(self.home / ".wake-state" / "missing.json", sid_ts)
        am_ts = {}
        t0 = 1700010000.0
        mod._scan_once(self.home, sid_ts, st_ts, view, queue_view, stop_view, record_grace_seconds=60.0, awaiting_mono=am_ts, now_mono=0.0, now_epoch=t0)
        ev_m, _, _, _ = mod._scan_once(self.home, sid_ts, st_ts, view, queue_view, stop_view, record_grace_seconds=60.0, awaiting_mono=am_ts, now_mono=60.0, now_epoch=t0 + 60.0)
        self.assertEqual([e["kind"] for e in ev_m], ["missing_done_record"])
        # 遅延して新 B が記録・通知される → missing_record_sig は消える
        self._record_done("Q61", cid="Q61:newB", done_line="Q61 同文行", state_tail=["CHECK: 確認"], sid=sid_ts)
        ev_b, _, _, _ = mod._scan_once(self.home, sid_ts, st_ts, view, queue_view, stop_view, record_grace_seconds=60.0, awaiting_mono=am_ts, now_mono=65.0, now_epoch=t0 + 65.0)
        self.assertEqual([e["kind"] for e in ev_b], ["provisional"])
        # 次世代で active 未観測のまま同文 done + finishing (予定 C、台帳は B) → 旧 missing_record_sig に妨害されず待機
        lane_ts = self.proj / "lanes" / "7"
        lane_ts.mkdir(parents=True, exist_ok=True)
        (lane_ts / "item").write_text("Q61\n", encoding="utf-8")
        (lane_ts / "phase").write_text("finishing\n", encoding="utf-8")
        (lane_ts / "finish-state.json").write_text(
            json.dumps({"done_recorded": False, "done_payload": {"recorded": True, "completion_id": "Q61:newC"}}),
            encoding="utf-8",
        )
        ev_c, w_c, _, _ = mod._scan_once(self.home, sid_ts, st_ts, view, queue_view, stop_view, record_grace_seconds=60.0, awaiting_mono=am_ts, now_mono=70.0, now_epoch=t0 + 70.0)
        self.assertEqual(ev_c, [])
        self.assertEqual(w_c["awaiting"], {"demo": ["Q61"]})
        (lane_ts / "phase").write_text("reaped\n", encoding="utf-8")
        (lane_ts / "item").write_text("", encoding="utf-8")

        # 取り消し → 新 B 完了 → active 未観測で同文取り消し再発 → 2 回目も canceled が通知される
        sid_tc = "sess-term-cancel"
        self._set_requester("Q62", sid_tc)
        st_tc = mod._load_wake_state(self.home / ".wake-state" / "missing.json", sid_tc)
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 75 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q62 作業（取り消し：重複）\n",
            encoding="utf-8",
        )
        ev_c1, _, _, _ = mod._scan_once(self.home, sid_tc, st_tc, view, queue_view, stop_view)
        self.assertEqual([e["kind"] for e in ev_c1], ["canceled"])
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 75 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q62 作業\n",
            encoding="utf-8",
        )
        self._record_done("Q62", cid="Q62:newB", done_line="Q62 作業", state_tail=["CHECK: 確認"], sid=sid_tc)
        ev_cb, _, _, _ = mod._scan_once(self.home, sid_tc, st_tc, view, queue_view, stop_view)
        self.assertEqual([e["kind"] for e in ev_cb], ["provisional"])
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 75 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q62 作業（取り消し：重複）\n",
            encoding="utf-8",
        )
        ev_c2, _, _, _ = mod._scan_once(self.home, sid_tc, st_tc, view, queue_view, stop_view)
        self.assertEqual([e["kind"] for e in ev_c2], ["canceled"])

        # (3) B-01-timeout: 初回から期限まで走査中スタンプが変化し続けても、黙って exit 0 せず上限到達を通知する
        sid_to = "sess-unstable-to"
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 75 -->\n## 次にやる\n- Q63 継続中\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        self._set_requester("Q63", sid_to)
        orig_stamp = mod._build_stamp
        seq = {"n": 0}

        def unstable_stamp(home, proj_dirs):
            seq["n"] += 1
            return (orig_stamp(home, proj_dirs), seq["n"])

        mod._build_stamp = unstable_stamp
        buf = io.StringIO()
        try:
            with redirect_stderr(buf):
                rc_to = mod.watch_session(self.home, sid_to, seconds=0.12, poll_interval=0.05, record_grace=1.0)
        finally:
            mod._build_stamp = orig_stamp
        err_to = buf.getvalue()
        self.assertEqual(rc_to, 2, err_to)
        self.assertIn("見張りが上限時間", err_to)

        # (4) B-03-owner-sync: requesters.json 更新直後・done-status.json 同期前の不一致は猶予待機し、
        #     同期完了で通知・恒久的不一致では猶予満了後に無限待機せず抜ける
        sid_old = "sess-sync-old"
        sid_new = "sess-sync-new"
        self._set_requester("Q68", sid_old)
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 80 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q68 同期テスト\n",
            encoding="utf-8",
        )
        self._record_done("Q68", cid="Q68:prov1", done_line="Q68 同期テスト", state_tail=["CHECK: 確認"], sid=sid_old)
        # requesters.json だけ新担当に更新し、done-status.json は旧担当のままにする（同期途中の模擬）
        req_p = self.proj / "requesters.json"
        rd = json.loads(req_p.read_text(encoding="utf-8"))
        rd["items"]["Q68"] = {
            "tool": "claude",
            "session_id": sid_new,
            "label": "",
            "recorded_at": "2099-03-01 00:00:00",
            "assignment_id": "assign-new-sync",
        }
        req_p.write_text(json.dumps(rd, ensure_ascii=False), encoding="utf-8")
        st_sync = mod._load_wake_state(self.home / ".wake-state" / "missing.json", sid_new)
        am_sync = {}
        ts0 = 1700020000.0
        ev_s0, w_s0, rem_s0, _ = mod._scan_once(
            self.home, sid_new, st_sync, view, queue_view, stop_view,
            record_grace_seconds=60.0, awaiting_mono=am_sync, now_mono=0.0, now_epoch=ts0,
        )
        self.assertEqual(ev_s0, [])
        self.assertEqual(w_s0["awaiting"], {"demo": ["Q68"]})
        self.assertAlmostEqual(rem_s0, 60.0, places=3)
        # 同期完了すると即座に仮完了が通知される
        ds_p = self.proj / "done-status.json"
        ds_d = json.loads(ds_p.read_text(encoding="utf-8"))
        ds_d["items"]["Q68"]["requester"] = dict(rd["items"]["Q68"])
        ds_p.write_text(json.dumps(ds_d, ensure_ascii=False), encoding="utf-8")
        ev_s1, _, _, _ = mod._scan_once(
            self.home, sid_new, st_sync, view, queue_view, stop_view,
            record_grace_seconds=60.0, awaiting_mono=am_sync, now_mono=5.0, now_epoch=ts0 + 5.0,
        )
        self.assertEqual([e["kind"] for e in ev_s1], ["provisional"])

        # 恒久的な不一致は猶予満了後に無限待機せず静かに抜ける
        st_perm = mod._load_wake_state(self.home / ".wake-state" / "missing.json", sid_new)
        ds_d["items"]["Q68"]["requester"] = {"tool": "claude", "session_id": sid_old, "label": "", "recorded_at": "2026-01-01 00:00:00"}
        ds_p.write_text(json.dumps(ds_d, ensure_ascii=False), encoding="utf-8")
        am_perm = {}
        mod._scan_once(self.home, sid_new, st_perm, view, queue_view, stop_view, record_grace_seconds=60.0, awaiting_mono=am_perm, now_mono=0.0, now_epoch=ts0)
        ev_p_exp, w_p_exp, _, _ = mod._scan_once(self.home, sid_new, st_perm, view, queue_view, stop_view, record_grace_seconds=60.0, awaiting_mono=am_perm, now_mono=60.0, now_epoch=ts0 + 60.0)
        self.assertEqual(ev_p_exp, [])
        self.assertEqual(w_p_exp["awaiting"], {})

        # (5) B-04-missed-generation: 欠落通知後に遅延記録 B を走査せず次世代 C の finishing へ進んでも旧欠落署名が妨害しない
        sid_mg = "sess-missed-gen"
        self._set_requester("Q69", sid_mg)
        self._record_done("Q69", cid="Q69:oldA", done_line="Q69 同文行", sid=sid_mg)
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 80 -->\n## 次にやる\n- Q69 同文行\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        st_mg = mod._load_wake_state(self.home / ".wake-state" / "missing.json", sid_mg)
        am_mg = {}
        mod._scan_once(self.home, sid_mg, st_mg, view, queue_view, stop_view, record_grace_seconds=60.0, awaiting_mono=am_mg, now_mono=0.0, now_epoch=ts0)
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 80 -->\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q69 同文行\n",
            encoding="utf-8",
        )
        mod._scan_once(self.home, sid_mg, st_mg, view, queue_view, stop_view, record_grace_seconds=60.0, awaiting_mono=am_mg, now_mono=10.0, now_epoch=ts0 + 10.0)
        ev_mg1, _, _, _ = mod._scan_once(self.home, sid_mg, st_mg, view, queue_view, stop_view, record_grace_seconds=60.0, awaiting_mono=am_mg, now_mono=70.0, now_epoch=ts0 + 70.0)
        self.assertEqual([e["kind"] for e in ev_mg1], ["missing_done_record"])
        # 見張り停止中に B が記録され、さらに再投入→次世代 C の finishing (done_recorded=False) まで進む
        self._record_done("Q69", cid="Q69:midB", done_line="Q69 同文行", sid=sid_mg)
        lane_mg = self.proj / "lanes" / "9"
        lane_mg.mkdir(parents=True, exist_ok=True)
        (lane_mg / "item").write_text("Q69\n", encoding="utf-8")
        (lane_mg / "phase").write_text("finishing\n", encoding="utf-8")
        (lane_mg / "finish-state.json").write_text(
            json.dumps({"done_recorded": False, "done_payload": {"recorded": True, "completion_id": "Q69:newC"}}),
            encoding="utf-8",
        )
        ev_mg2, w_mg2, _, _ = mod._scan_once(self.home, sid_mg, st_mg, view, queue_view, stop_view, record_grace_seconds=60.0, awaiting_mono=am_mg, now_mono=80.0, now_epoch=ts0 + 80.0)
        self.assertEqual(ev_mg2, [])
        self.assertEqual(w_mg2["awaiting"], {"demo": ["Q69"]}, "旧欠落署名が次世代 C の記録待ちを妨害した")
        self._record_done("Q69", cid="Q69:newC", done_line="Q69 同文行", state_tail=["CHECK: 新C確認"], sid=sid_mg)
        (lane_mg / "phase").write_text("reaped\n", encoding="utf-8")
        ev_mg3, _, _, _ = mod._scan_once(self.home, sid_mg, st_mg, view, queue_view, stop_view, record_grace_seconds=60.0, awaiting_mono=am_mg, now_mono=85.0, now_epoch=ts0 + 85.0)
        self.assertEqual([e["kind"] for e in ev_mg3], ["provisional"])


if __name__ == "__main__":
    unittest.main()
