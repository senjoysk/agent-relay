"""new.md 追加項目の依頼主自動引き継ぎと、見張り通知の未担当項目添え書きテスト。"""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import clean_env  # noqa: E402,F401
import quiet_notify  # noqa: E402,F401

ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = ROOT / "bin"
RELAY_OPS = BIN_DIR / "relay-ops"
RELAY_DONE = BIN_DIR / "relay-done"
WAKE_BIN = BIN_DIR / "relay-review-wake"


def _load_mod(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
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


class TestRequesterInheritanceAndUnownedNotice(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test-req-inherit-"))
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
            f'REPO="{self.repo}"\nLANES=2\nLANE_ROOT="{self.tmp / "lanes"}"\n',
            encoding="utf-8",
        )
        (self.proj / "running.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        self._write_queue(
            "次の番号：Q20\n"
            "## 次にやる\n"
            "- Q10 親タスク\n\n"
            "## 止めたもの（人が見る）\n\n"
            "## 済んだもの\n"
        )

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _env(self, **extra):
        e = dict(os.environ)
        e.pop("RELAY_LANE", None)
        e["AGENT_RELAY_HOME"] = str(self.home)
        e["GIT_CONFIG_GLOBAL"] = "/dev/null"
        e["GIT_CONFIG_NOSYSTEM"] = "1"
        e["RELAY_WAKE_POLL_INTERVAL"] = "0.05"
        e["RELAY_WAKE_TIMEOUT"] = "0.4"
        e.update(extra)
        return e

    def _write_queue(self, text, proj_dir=None):
        (proj_dir or self.proj).joinpath("queue.md").write_text(text, encoding="utf-8")

    def _read_requesters(self, proj_dir=None):
        p = (proj_dir or self.proj) / "requesters.json"
        if not p.is_file():
            return {}
        return json.loads(p.read_text(encoding="utf-8")).get("items") or {}

    def _set_requester(self, qid, spec, label="", proj_dir=None):
        p = proj_dir or self.proj
        cmd = [sys.executable, str(RELAY_OPS), "requester", str(p), "set", qid, spec]
        if label:
            cmd += ["--label", label]
        r = subprocess.run(cmd, env=self._env(), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def _prepare_lane(self, lane_no, item, *, done_md="", new_md="", notes_md="", state="CONTINUE\n", line=None, proj_dir=None):
        p = proj_dir or self.proj
        ld = p / "lanes" / str(lane_no)
        if ld.exists():
            shutil.rmtree(ld)
        ld.mkdir(parents=True)
        (ld / "item").write_text(f"{item}\n", encoding="utf-8")
        (ld / "line").write_text(f"{line or f'- {item} 作業'}\n", encoding="utf-8")
        (ld / "phase").write_text("finishing\n", encoding="utf-8")
        (ld / "state").write_text(state, encoding="utf-8")
        if done_md:
            (ld / "done.md").write_text(done_md, encoding="utf-8")
        if new_md:
            (ld / "new.md").write_text(new_md, encoding="utf-8")
        if notes_md:
            (ld / "notes.md").write_text(notes_md, encoding="utf-8")
        (ld / "merge-receipt.json").write_text(
            json.dumps({"base_oid": self.c1, "head_oid": self.c2, "commits": [self.c2]}),
            encoding="utf-8",
        )
        return ld

    def _finish_and_record(self, lane_dir, kind="continue", *, mark_reaped=True, proj_dir=None):
        p = proj_dir or self.proj
        r = subprocess.run(
            [sys.executable, str(RELAY_OPS), "finish-lane", str(p), str(lane_dir), kind, "--intent-review", "0"],
            env=self._env(),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        fpath = lane_dir / "finish-state.json"
        if fpath.is_file():
            fstate = json.loads(fpath.read_text(encoding="utf-8"))
            if not fstate.get("done_recorded"):
                r2 = subprocess.run(
                    [sys.executable, str(RELAY_DONE), "record", str(p), str(self.repo), str(fpath)],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r2.returncode, 0, r2.stderr)
                r3 = subprocess.run(
                    [sys.executable, str(RELAY_OPS), "mark-done-recorded", str(lane_dir)],
                    env=self._env(),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r3.returncode, 0, r3.stderr)
        if mark_reaped:
            (lane_dir / "phase").write_text("reaped\n", encoding="utf-8")
        return r

    def _record_done_payload(self, qid, *, cid="cid-1", done_line="", state_tail=None, proj_dir=None):
        p = proj_dir or self.proj
        pf = self.tmp / f"payload-{p.name}-{qid}-{cid}.json"
        pf.write_text(
            json.dumps(
                {
                    "recorded": True,
                    "item": qid,
                    "completion_id": cid,
                    "done_line": done_line or f"{qid} 完了",
                    "decisions": [],
                    "state_tail": state_tail or [],
                    "base_oid": self.c1,
                    "head_oid": self.c2,
                    "commits": [self.c2],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        r = subprocess.run(
            [sys.executable, str(RELAY_DONE), "record", str(p), str(self.repo), str(pf)],
            env=self._env(),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    def _run_wake(self, sid="sess-a", env_extra=None):
        ev = {"hook_event_name": "Stop", "session_id": sid}
        return subprocess.run(
            [sys.executable, "-I", str(WAKE_BIN)],
            input=json.dumps(ev),
            env=self._env(**(env_extra or {})),
            text=True,
            capture_output=True,
            timeout=5,
        )

    def test_inherit_single_child_and_wake_continues(self):
        """依頼主ありの親が new.md で 1 件足して完了 → 子へ引き継がれ、見張りが続き、子完了でも起きる。"""
        self._set_requester("Q10", "claude:sess-a", label="担当A")
        parent_aid = self._read_requesters()["Q10"]["assignment_id"]

        ld1 = self._prepare_lane(1, "Q10", done_md="- Q10 親タスク完了\n", new_md="- Q?1 子タスクの実装\n")
        self._finish_and_record(ld1, "continue")

        reqs = self._read_requesters()
        self.assertIn("Q20", reqs)
        self.assertEqual(reqs["Q20"]["tool"], "claude")
        self.assertEqual(reqs["Q20"]["session_id"], "sess-a")
        self.assertEqual(reqs["Q20"]["label"], "担当A")
        self.assertNotEqual(reqs["Q20"]["assignment_id"], parent_aid)

        w1 = self._run_wake("sess-a")
        self.assertEqual(w1.returncode, 2, w1.stderr)
        self.assertIn("Q10", w1.stderr)
        self.assertIn("Q20", w1.stderr)

        w_mid = self._run_wake("sess-a", env_extra={"RELAY_WAKE_TIMEOUT": "0.15"})
        self.assertEqual(w_mid.returncode, 2, w_mid.stderr)
        self.assertIn("Q20", w_mid.stderr)

        ld2 = self._prepare_lane(1, "Q20", done_md="- Q20 子タスク完了\n")
        self._finish_and_record(ld2, "done")
        w2 = self._run_wake("sess-a")
        self.assertEqual(w2.returncode, 2, w2.stderr)
        self.assertIn("Q20", w2.stderr)
        self.assertIn("完全完了", w2.stderr)

        self.assertEqual(self._run_wake("sess-a").returncode, 0)

    def test_inherit_three_generations(self):
        """3代続けて足しても順に引き継がれ、最後の項目の完了で親会話が起きる。"""
        self._set_requester("Q10", "claude:sess-a", label="三代")
        self._finish_and_record(self._prepare_lane(1, "Q10", done_md="- Q10 完了\n", new_md="- Q?1 二代目\n"))
        self._finish_and_record(self._prepare_lane(1, "Q20", done_md="- Q20 完了\n", new_md="- Q?1 三代目\n"))
        self._finish_and_record(self._prepare_lane(1, "Q21", done_md="- Q21 完了\n", new_md="- Q?1 四代目\n"))

        reqs = self._read_requesters()
        for qid in ("Q10", "Q20", "Q21", "Q22"):
            self.assertEqual(reqs[qid]["session_id"], "sess-a")
            self.assertEqual(reqs[qid]["label"], "三代")
        self.assertEqual(len({reqs[q]["assignment_id"] for q in ("Q10", "Q20", "Q21", "Q22")}), 4)

        self.assertEqual(self._run_wake("sess-a").returncode, 2)
        self._finish_and_record(self._prepare_lane(1, "Q22", done_md="- Q22 最終完了\n"), "done")
        w2 = self._run_wake("sess-a")
        self.assertEqual(w2.returncode, 2, w2.stderr)
        self.assertIn("Q22", w2.stderr)

    def test_no_parent_requester_does_not_record(self):
        """元に依頼主がない場合および inbox からの追加は記録しない。"""
        self._finish_and_record(self._prepare_lane(1, "Q10", done_md="- Q10 完了\n", new_md="- Q?1 追加\n"))
        self.assertEqual(self._read_requesters(), {})
        self._finish_and_record(self._prepare_lane(2, "inbox", new_md="- Q?1 受信箱から\n"))
        self.assertEqual(self._read_requesters(), {})

    def test_pending_approval_and_consistency_hold_inherit_only_new_items(self):
        """承認待ち・整合性保留で「止めたもの」に入った新規項目だけ引き継ぎ、既存移動項目や重複提案は誤継承しない。"""
        self._write_queue(
            "次の番号：Q20\n"
            "## 次にやる\n"
            "- Q10 要承認タスク [要承認]\n"
            "- Q15 既存の未担当タスク\n\n"
            "## 止めたもの（人が見る）\n\n"
            "## 済んだもの\n"
        )
        self._set_requester("Q10", "claude:sess-a", label="承認係")
        self._finish_and_record(
            self._prepare_lane(1, "Q10", done_md="- Q10 完了\n", new_md="- Q?1 承認待ちの子\n"),
            "approve_halt",
        )
        reqs = self._read_requesters()
        self.assertIn("Q20", reqs)
        self.assertNotIn("Q15", reqs)

        # 整合性保留で既存 Q15 が「止めたもの」へ移動し新規 Q22 も「止めたもの」へ入る
        self._write_queue(
            "次の番号：Q22\n"
            "## 次にやる\n"
            "- Q12 親3\n"
            "- Q15 既存の未担当タスク\n\n"
            "## 止めたもの（人が見る）\n\n"
            "## 済んだもの\n"
        )
        self._set_requester("Q12", "claude:sess-a", label="保留移動係")
        self._finish_and_record(
            self._prepare_lane(
                1,
                "Q12",
                done_md="- Q12 完了\n",
                new_md="- Q15 既存重複\n- Q22 循環する新規（Q22 のあと）\n",
                notes_md="Q15 Q22 のあと\n",
            ),
            "continue",
        )
        reqs2 = self._read_requesters()
        self.assertIn("Q22", reqs2)
        self.assertNotIn("Q15", reqs2)

        # 既存追記対象 Q15 の実移動（new.md に Q15 を入れないケース）でも Q15 に誤継承しない
        self._write_queue(
            "次の番号：Q23\n"
            "## 次にやる\n"
            "- Q13 親4\n"
            "- Q15 既存の未担当タスク\n\n"
            "## 止めたもの（人が見る）\n\n"
            "## 済んだもの\n"
        )
        self._set_requester("Q13", "claude:sess-a")
        self._finish_and_record(
            self._prepare_lane(
                2,
                "Q13",
                done_md="- Q13 完了\n",
                new_md="- Q23 循環する新規（Q23 のあと）\n",
                notes_md="Q15 Q23 のあと\n",
            ),
            "continue",
        )
        stopped_sec = (self.proj / "queue.md").read_text(encoding="utf-8").split("## 止めたもの（人が見る）", 1)[1].split("## 済んだもの", 1)[0]
        self.assertIn("- Q15 ", stopped_sec)
        self.assertIn("- Q23 ", stopped_sec)
        reqs3 = self._read_requesters()
        self.assertIn("Q23", reqs3)
        self.assertNotIn("Q15", reqs3)

    def test_existing_keys_colon_id_and_other_lane_reserved_protection(self):
        """既存有効キー・形式不正既存キー・他レーン予約番号を保護し、直結コロン（Q21：続き）も正しく引き継ぐ。"""
        self._set_requester("Q10", "claude:sess-a", label="親A")
        self._set_requester("Q20", "claude:sess-b", label="既存B")
        old_b_aid = self._read_requesters()["Q20"]["assignment_id"]
        rp = self.proj / "requesters.json"
        raw = json.loads(rp.read_text(encoding="utf-8"))
        raw["items"]["Q22"] = {"tool": "bad-tool", "session_id": ""}
        rp.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

        other_lane = self.proj / "lanes" / "2"
        other_lane.mkdir(parents=True, exist_ok=True)
        (other_lane / "newnums").write_text("Q23\n", encoding="utf-8")

        ld = self._prepare_lane(
            1,
            "Q10",
            done_md="- Q10 完了\n",
            new_md="- Q20 既存別担当\n- Q21：コロン直結子\n- Q22 不正既存あり\n- Q23 他レーン予約\n",
        )
        r = self._finish_and_record(ld, "continue")
        self.assertIn("形式不正の既存記録", r.stderr)
        reqs = self._read_requesters()
        self.assertEqual(reqs["Q20"]["session_id"], "sess-b")
        self.assertEqual(reqs["Q20"]["assignment_id"], old_b_aid)
        self.assertEqual(reqs["Q21"]["session_id"], "sess-a")
        self.assertEqual(reqs["Q22"]["tool"], "bad-tool")
        self.assertNotIn("Q23", reqs)

    def test_write_order_requesters_before_queue_md(self):
        """queue.md 書き換え前に requesters.json に子の依頼主が書かれていること。"""
        ops = _load_mod("relay_ops_order_slim", RELAY_OPS)
        self._set_requester("Q10", "claude:sess-a", label="順序確認")
        ld = self._prepare_lane(1, "Q10", done_md="- Q10 完了\n", new_md="- Q?1 子タスク\n")

        observed = {}
        orig_atomic = ops.atomic_write
        q_path = self.proj / "queue.md"

        def spy_atomic(path, content):
            if Path(path).resolve() == q_path.resolve():
                observed["items"] = self._read_requesters()
            return orig_atomic(path, content)

        with mock.patch.object(ops, "atomic_write", side_effect=spy_atomic):
            rc = ops.cmd_finish_lane([str(self.proj), str(ld), "continue", "--intent-review", "0"])
        self.assertEqual(rc, 0)
        self.assertIn("Q20", observed.get("items") or {})
        self.assertEqual(observed["items"]["Q20"]["session_id"], "sess-a")

    def test_finish_retry_idempotent_and_crash_recovery(self):
        """finish やり直し冪等性、手動解除保持、queue 交換後クラッシュ復旧、曖昧状態での安全停止を検証する。"""
        ops = _load_mod("relay_ops_crash_slim", RELAY_OPS)
        self._set_requester("Q10", "claude:sess-a")
        ld = self._prepare_lane(1, "Q10", done_md="- Q10 完了\n", new_md="- Q?1 子20\n")

        # 1) 正常終了後のやり直し：assignment_id / recorded_at 不変
        self._finish_and_record(ld, "continue", mark_reaped=False)
        before_q20 = dict(self._read_requesters()["Q20"])
        self.assertEqual(ops.cmd_finish_lane([str(self.proj), str(ld), "continue", "--intent-review", "0"]), 0)
        self.assertEqual(self._read_requesters()["Q20"], before_q20)

        # 2) steps.requester_inherit 完了後・queue.md 交換前クラッシュ → 手動解除 → 再開しても巻き戻さない
        self._write_queue("次の番号：Q30\n## 次にやる\n- Q11 親2\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n")
        self._set_requester("Q11", "claude:sess-a")
        ld2 = self._prepare_lane(2, "Q11", done_md="- Q11 完了\n", new_md="- Q?1 子30\n")
        q_path = self.proj / "queue.md"
        orig_atomic = ops.atomic_write
        orig_save = ops._save_finish_state

        def crash_before_q(path, content):
            if Path(path).resolve() == q_path.resolve():
                raise RuntimeError("crash before queue write")
            return orig_atomic(path, content)

        with mock.patch.object(ops, "atomic_write", side_effect=crash_before_q):
            with self.assertRaises(RuntimeError):
                ops.cmd_finish_lane([str(self.proj), str(ld2), "continue", "--intent-review", "0"])

        self.assertIn("Q30", self._read_requesters())
        subprocess.run(
            [sys.executable, str(RELAY_OPS), "requester", str(self.proj), "remove", "Q30"],
            env=self._env(),
            check=True,
            capture_output=True,
        )
        self.assertEqual(ops.cmd_finish_lane([str(self.proj), str(ld2), "continue", "--intent-review", "0"]), 0)
        self.assertNotIn("Q30", self._read_requesters())

        # 3) queue.md 交換直後・steps.queue 保存前クラッシュ → 再開で二重挿入しない
        self._write_queue("次の番号：Q40\n## 次にやる\n- Q12 親3\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n")
        self._set_requester("Q12", "claude:sess-a")
        ld3 = self._prepare_lane(1, "Q12", done_md="- Q12 完了\n", new_md="- Q?1 子40\n")
        swapped = {"done": False}

        def spy_atomic(path, content):
            res = orig_atomic(path, content)
            if Path(path).resolve() == q_path.resolve():
                swapped["done"] = True
            return res

        def crash_after_q(fpath, state):
            if swapped["done"] and state.get("steps", {}).get("queue"):
                raise RuntimeError("crash after queue write")
            return orig_save(fpath, state)

        with mock.patch.object(ops, "atomic_write", side_effect=spy_atomic), mock.patch.object(
            ops, "_save_finish_state", side_effect=crash_after_q
        ):
            with self.assertRaises(RuntimeError):
                ops.cmd_finish_lane([str(self.proj), str(ld3), "continue", "--intent-review", "0"])

        self.assertEqual(ops.cmd_finish_lane([str(self.proj), str(ld3), "continue", "--intent-review", "0"]), 0)
        q_txt = q_path.read_text(encoding="utf-8")
        self.assertEqual(q_txt.count("- Q40 "), 1)
        self.assertEqual(q_txt.count("- Q12 完了"), 1)

        # 4) 交換後に第三者編集が入って前後ハッシュ不一致になった場合はキューを壊さず安全停止（return 1）
        self._write_queue("次の番号：Q50\n## 次にやる\n- Q13 親4\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n")
        self._set_requester("Q13", "claude:sess-a")
        ld4 = self._prepare_lane(2, "Q13", done_md="- Q13 完了\n", new_md="- Q?1 子50\n")
        swapped["done"] = False
        with mock.patch.object(ops, "atomic_write", side_effect=spy_atomic), mock.patch.object(
            ops, "_save_finish_state", side_effect=crash_after_q
        ):
            with self.assertRaises(RuntimeError):
                ops.cmd_finish_lane([str(self.proj), str(ld4), "continue", "--intent-review", "0"])

        tampered = q_path.read_text(encoding="utf-8") + "\n- Q99 別編集\n"
        q_path.write_text(tampered, encoding="utf-8")
        rc_amb = ops.cmd_finish_lane([str(self.proj), str(ld4), "continue", "--intent-review", "0"])
        self.assertEqual(rc_amb, 1)
        self.assertEqual(q_path.read_text(encoding="utf-8"), tampered)

    def test_requester_save_failure_warns_without_stopping_finish(self):
        """JSON 破損・非通常ファイル・書込例外・handover 不可でも finish は止めず警告する。"""
        (self.proj / "requesters.json").write_text("{broken", encoding="utf-8")
        ld1 = self._prepare_lane(1, "Q10", done_md="- Q10 完了\n", new_md="- Q?1 破損時子\n")
        r1 = self._finish_and_record(ld1, "continue")
        self.assertIn("依頼主の引き継ぎ失敗", r1.stderr)
        self.assertIn("Q20", (self.proj / "handover").read_text(encoding="utf-8"))
        self.assertIn("- Q20 破損時子", (self.proj / "queue.md").read_text(encoding="utf-8"))

        # 書込例外＋handover 不可でも finish は exit 0
        ops = _load_mod("relay_ops_fail_slim", RELAY_OPS)
        rp = self.proj / "requesters.json"
        rp.unlink()
        self._write_queue("次の番号：Q40\n## 次にやる\n- Q12 親\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n")
        self._set_requester("Q12", "claude:sess-a")
        ho = self.proj / "handover"
        ho.unlink()
        ho.mkdir()
        ld2 = self._prepare_lane(2, "Q12", done_md="- Q12 完了\n", new_md="- Q?1 書込失敗子\n")
        with mock.patch.object(ops, "_save_requesters_store", side_effect=PermissionError("readonly")):
            rc = ops.cmd_finish_lane([str(self.proj), str(ld2), "continue", "--intent-review", "0"])
        self.assertEqual(rc, 0)
        self.assertIn("- Q40 書込失敗子", (self.proj / "queue.md").read_text(encoding="utf-8"))
        shutil.rmtree(ho)

        # 非通常ファイル（ディレクトリ）でも警告して継続
        rp.unlink()
        rp.mkdir()
        self._write_queue("次の番号：Q50\n## 次にやる\n- Q13 親\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n")
        ld3 = self._prepare_lane(1, "Q13", done_md="- Q13 完了\n", new_md="- Q?1 ディレクトリ時子\n")
        r3 = subprocess.run(
            [sys.executable, str(RELAY_OPS), "finish-lane", str(self.proj), str(ld3), "continue", "--intent-review", "0"],
            env=self._env(),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertIn("通常ファイルではない", r3.stderr)
        shutil.rmtree(rp)

    def test_repair_blocks_incomplete_finish_state_and_repairs_valid(self):
        """done-status repair は未完了 finish-state.json を回収せず、完了済み有効ジャーナルは修復する。"""
        ld = self._prepare_lane(1, "Q10", done_md="- Q10 完了\n")
        (ld / "finish-state.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "item": "Q10",
                    "kind": "continue",
                    "steps": {"handover": True, "requester_inherit": False, "queue": False},
                    "done_recorded": False,
                    "done_payload": {"recorded": False},
                }
            ),
            encoding="utf-8",
        )
        r_bad = subprocess.run(
            [sys.executable, str(RELAY_DONE), "repair", str(self.proj), str(self.repo)],
            env=self._env(),
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(r_bad.returncode, 0)
        self.assertEqual((ld / "phase").read_text(encoding="utf-8").strip(), "finishing")

        (ld / "finish-state.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "item": "Q10",
                    "kind": "continue",
                    "steps": {"handover": True, "requester_inherit": True, "queue": True, "decisions": True, "handoff": True},
                    "done_recorded": False,
                    "done_payload": {
                        "recorded": True,
                        "item": "Q10",
                        "completion_id": "Q10:c1",
                        "done_line": "Q10 完了",
                        "decisions": [],
                        "state_tail": [],
                        "base_oid": self.c1,
                        "head_oid": self.c2,
                        "commits": [self.c2],
                    },
                }
            ),
            encoding="utf-8",
        )
        r_ok = subprocess.run(
            [sys.executable, str(RELAY_DONE), "repair", str(self.proj), str(self.repo)],
            env=self._env(),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        self.assertEqual((ld / "phase").read_text(encoding="utf-8").strip(), "reaped")

    def test_reused_id_new_completion_syncs_or_clears_requester(self):
        """番号再利用時の新完了世代では requesters.json の現行担当を同期し、正常未担当なら旧担当を残さない。"""
        self._set_requester("Q20", "claude:sess-old")
        self._record_done_payload("Q20", cid="Q20:gen1", done_line="Q20 旧完了")

        # 別担当へ交代して新完了
        self._set_requester("Q20", "claude:sess-new")
        self._record_done_payload("Q20", cid="Q20:gen2", done_line="Q20 新完了")
        lp = self.proj / "done-status.json"
        self.assertEqual(json.loads(lp.read_text(encoding="utf-8"))["items"]["Q20"]["requester"]["session_id"], "sess-new")

        # 担当解除して新完了 → 旧担当が残らない
        subprocess.run(
            [sys.executable, str(RELAY_OPS), "requester", str(self.proj), "remove", "Q20"],
            env=self._env(),
            check=True,
            capture_output=True,
        )
        ldata = json.loads(lp.read_text(encoding="utf-8"))
        ldata["items"]["Q20"]["requester"] = {"tool": "claude", "session_id": "sess-new", "label": ""}
        lp.write_text(json.dumps(ldata, ensure_ascii=False), encoding="utf-8")
        self._record_done_payload("Q20", cid="Q20:gen3", done_line="Q20 未担当新完了")
        self.assertNotIn("requester", json.loads(lp.read_text(encoding="utf-8"))["items"]["Q20"])

    def test_pending_inherited_reused_id_does_not_notify_stale_completion(self):
        """先行保存直後〜queue.md 交換前に見張りが走査しても、再利用番号の旧完了を誤通知しない。"""
        ops = _load_mod("relay_ops_stale_slim", RELAY_OPS)
        self._record_done_payload("Q20", cid="Q20:old-stale", done_line="Q20 旧完了")
        self._set_requester("Q10", "claude:sess-a")
        ld = self._prepare_lane(1, "Q10", done_md="- Q10 完了\n", new_md="- Q20 再利用子\n")

        q_path = self.proj / "queue.md"
        orig_atomic = ops.atomic_write

        def pause_before_q(path, content):
            if Path(path).resolve() == q_path.resolve():
                raise RuntimeError("pause before queue swap")
            return orig_atomic(path, content)

        with mock.patch.object(ops, "atomic_write", side_effect=pause_before_q):
            with self.assertRaises(RuntimeError):
                ops.cmd_finish_lane([str(self.proj), str(ld), "continue", "--intent-review", "0"])

        self.assertIn("Q20", self._read_requesters())
        w_mid = self._run_wake("sess-a", env_extra={"RELAY_WAKE_TIMEOUT": "0.15"})
        self.assertEqual(w_mid.returncode, 2, w_mid.stderr)
        self.assertIn("上限時間", w_mid.stderr)
        self.assertNotIn("旧完了", w_mid.stderr)

    def test_two_sessions_only_own_session_wakes(self):
        """依頼主の違う 2 つの会話が同じ案件にいるとき、それぞれの会話だけが起きる。"""
        self._write_queue(
            "次の番号：Q20\n"
            "## 次にやる\n"
            "- Q10 会話Aの親\n"
            "- Q11 会話Bの親\n\n"
            "## 止めたもの（人が見る）\n\n"
            "## 済んだもの\n"
        )
        self._set_requester("Q10", "claude:sess-a")
        self._set_requester("Q11", "claude:sess-b")
        self._finish_and_record(self._prepare_lane(1, "Q10", done_md="- Q10 完了\n", new_md="- Q?1 Aの子\n"))
        self._finish_and_record(self._prepare_lane(2, "Q11", done_md="- Q11 完了\n", new_md="- Q?1 Bの子\n"))
        self.assertEqual(self._run_wake("sess-a").returncode, 2)
        self.assertEqual(self._run_wake("sess-b").returncode, 2)

        self._finish_and_record(self._prepare_lane(1, "Q20", done_md="- Q20 完了\n"))
        wa = self._run_wake("sess-a")
        self.assertEqual(wa.returncode, 2)
        self.assertIn("Q20", wa.stderr)
        self.assertNotIn("Q21", wa.stderr)

        wb = self._run_wake("sess-b", env_extra={"RELAY_WAKE_TIMEOUT": "0.15"})
        self.assertEqual(wb.returncode, 2)
        self.assertIn("上限時間", wb.stderr)
        self.assertNotIn("Q20", wb.stderr)

    def test_unowned_notice_filters_and_does_not_wake_alone(self):
        """提案2：未担当の4状態だけ添え、HOLD・止めたもの・完了・取消・他担当・他案件を除外し、単独では起こさない。"""
        proj2 = self.home / "demo2"
        proj2.mkdir(parents=True)
        (proj2 / "config").write_text(f'REPO="{self.repo}"\nLANES=1\nLANE_ROOT="{self.tmp / "lanes2"}"\n', encoding="utf-8")
        (proj2 / "running.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        self._write_queue("次の番号：Q90\n## 次にやる\n- Q80 別案件未担当\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n", proj_dir=proj2)
        self._set_requester("Q81", "claude:sess-a", proj_dir=proj2)

        self._write_queue(
            "次の番号：Q30\n"
            "## 次にやる\n"
            "- Q10 自分の担当\n"
            "- Q20 未担当の次タスク\n"
            "- Q28 他ツール担当\n\n"
            "## 止めたもの（人が見る）\n"
            "- Q25 未担当の止めたもの\n\n"
            "## 済んだもの\n"
            "- Q26 未担当の完全完了\n"
            "- Q27 未担当の取り消し（取り消し：不要）\n"
        )
        self._set_requester("Q10", "claude:sess-a")
        self._set_requester("Q28", "codex:other-1")

        for lno, item, ph, hold in ((2, "Q21", "running", False), (3, "Q24", "held", True), (4, "inbox", "running", False)):
            ld = self.proj / "lanes" / str(lno)
            ld.mkdir(parents=True)
            (ld / "item").write_text(f"{item}\n", encoding="utf-8")
            (ld / "phase").write_text(f"{ph}\n", encoding="utf-8")
            if hold:
                (ld / "HOLD").write_text("conflict\n", encoding="utf-8")

        self._record_done_payload("Q22", cid="Q22:c1", done_line="Q22 仮完了", state_tail=["CHECK: 確認"])
        self._record_done_payload("Q23", cid="Q23:c1", done_line="Q23 公開待ち", state_tail=["PUBLISH: 公開"])
        self._record_done_payload("Q26", cid="Q26:c1", done_line="Q26 完全完了")
        self._record_done_payload("Q29", cid="Q29:c1", done_line="Q29 台帳別担当", state_tail=["CHECK: 確認"])
        lp = self.proj / "done-status.json"
        ldata = json.loads(lp.read_text(encoding="utf-8"))
        ldata["items"]["Q29"]["requester"] = {"tool": "claude", "session_id": "sess-other", "label": ""}
        lp.write_text(json.dumps(ldata, ensure_ascii=False), encoding="utf-8")

        self._finish_and_record(self._prepare_lane(1, "Q10", done_md="- Q10 完了\n"), "done")
        w = self._run_wake("sess-a")
        self.assertEqual(w.returncode, 2, w.stderr)
        self.assertIn("依頼主の記録がない項目（demo）：Q20・Q21・Q22・Q23", w.stderr)
        self.assertIn("agent-relay demo requester set Q20 claude:sess-a", w.stderr)
        for excluded in ("Q24", "Q25", "Q26", "Q27", "Q28", "Q29", "Q80", "inbox"):
            self.assertNotIn(excluded, w.stderr)

        self.assertEqual(self._run_wake("sess-a").returncode, 0)

    def test_unowned_notice_corrupted_requesters_duplicates_and_limit(self):
        """破損台帳・停止重複・台帳の不正担当を除外し、9件以上は残数表示する（単独隔離実行対応）。"""
        dsv = _load_mod("dsv_chk_slim", ROOT / "dashboard" / "done_status_view.py")
        wake = _load_mod("wake_chk_slim", WAKE_BIN)

        (self.proj / "requesters.json").write_text("{corrupt", encoding="utf-8")
        st, rmap, inv = dsv.load_requesters_checked(self.proj)
        self.assertEqual((st, rmap, inv), ("error", {}, set()))
        self.assertEqual(
            wake._collect_unowned_items("error", {}, set(), "ok", {}, {"Q20": "Q20"}, {"Q21"}, {}, {}, {}, dsv),
            [],
        )

        unowned = wake._collect_unowned_items(
            "ok",
            {},
            set(),
            "ok",
            {"Q60": {"completion_id": "Q60:1", "requester": {"tool": "bad"}, "checks": [{"id": "C1", "kind": "verify", "state": "open"}]}},
            {f"Q{n}": f"Q{n} テスト" for n in range(60, 71)},
            set(),
            {},
            {"Q61": "Q61 停止重複"},
            {},
            dsv,
        )
        self.assertNotIn("Q60", unowned)
        self.assertNotIn("Q61", unowned)
        self.assertEqual(len(unowned), 9)
        lines = wake._format_unowned_lines(["demo"], {"demo": unowned}, sid="sess-a")
        self.assertIn("ほか1件", lines[0])

    def test_stop_skip_and_malformed_journal_type_safety(self):
        """stop_skip が正常完了し、不正型の inherit_entries でも TypeError にならない。"""
        ld = self._prepare_lane(1, "Q10", state="STOP: 停止テスト\n")
        r = subprocess.run(
            [sys.executable, str(RELAY_OPS), "finish-lane", str(self.proj), str(ld), "stop_skip", "--intent-review", "0"],
            env=self._env(),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((ld / "queue_note").is_file())

        bad_lane = self.proj / "lanes" / "9"
        bad_lane.mkdir(parents=True, exist_ok=True)
        (bad_lane / "item").write_text("Q99\n", encoding="utf-8")
        (bad_lane / "phase").write_text("finishing\n", encoding="utf-8")
        (bad_lane / "finish-state.json").write_text(
            json.dumps({"schema_version": 1, "item": "Q99", "steps": {"queue": False}, "inherit_entries": 123}),
            encoding="utf-8",
        )
        ops = _load_mod("relay_ops_type_slim", RELAY_OPS)
        wake = _load_mod("wake_type_slim", WAKE_BIN)
        self.assertIsInstance(ops.reserved_lane_q_ids(self.proj, exclude_lane="1"), set)
        _, _, pending = wake._scan_lanes_raw(self.proj)
        self.assertEqual(pending, {})


if __name__ == "__main__":
    unittest.main()
