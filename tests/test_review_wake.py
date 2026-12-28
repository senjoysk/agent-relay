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
        self.assertIn("ループが停止", r.stderr)
        self.assertIn("Q28", r.stderr)


if __name__ == "__main__":
    unittest.main()
