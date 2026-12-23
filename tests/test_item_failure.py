#!/usr/bin/env python3
"""区切りを終えられなかったときの分け方（全体で待つ／その項目だけ止める）のテスト。

python3 tests/test_item_failure.py で流す（クラスごとに分けて並行に流してよい）。偽の claude と短い秒数だけを使う。
"""
import importlib.machinery
import importlib.util
import json
import pathlib
import re
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）
import test_idle_watch as iw  # noqa: E402（環境変数を除き、本物の通知を止める）

wait_for = iw.wait_for
CUT = "result(); loop('w' + str(nth)).wait()\n"
NO_STATE = "result()\n"
LIMIT = ("print(json.dumps({'type':'result','subtype':'success','is_error':True,'api_error_status':429,"
         "'result':\"You've hit your session limit\"}),flush=True)\n")


def load_ops():
    old, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        loader = importlib.machinery.SourceFileLoader("relay_ops_fail", str(iw.ROOT / "bin" / "relay-ops"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = old
    return mod


class ClassifyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ops = load_ops()

    def kind(self, *events, rc=1, phase="work"):
        return self.ops.classify_failure(phase, rc, [e if isinstance(e, str) else json.dumps(e) for e in events])

    @staticmethod
    def result(text="ok", **kw):
        return dict({"type": "result", "subtype": "success", "is_error": False, "result": text}, **kw)

    OK_MSG = {"type": "assistant", "message": {"content": [{"type": "text", "text": "usage limit と API Error の話"}]}}

    def test_global_errors(self):
        for ev, why in (
            (self.result("You've hit your session limit · resets 3pm", is_error=True), "使用量"),
            (self.result("x", is_error=True, api_error_status=429), "使用量"),
            (self.result("Credit balance is too low", is_error=True), "使用量"),
            (self.result("Not logged in · Please run /login", is_error=True), "認証"),
            (self.result("API Error: 401 {}", is_error=True), "認証"),
            (self.result("API Error: 529 Overloaded", is_error=True), "通信"),
            (self.result("API Error: 429 x", is_error=True), "使用量"),
            (self.result("5-hour limit reached ∙ resets 3pm", is_error=True), "使用量"),
            (self.result("Claude usage limit reached."), "使用量"),
            (self.result("Unable to connect to API", is_error=True), "通信"),
            ({"type": "assistant", "error": "rate_limit"}, "使用量"),
            ({"type": "system", "subtype": "api_retry", "error": "unknown", "error_status": None}, "通信"),
            ({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "isUsingOverage": False}}, "使用量"),
        ):
            with self.subTest(ev=ev):
                kind, reason = self.kind(self.OK_MSG, ev)
                self.assertEqual(kind, "global")
                self.assertIn(why, reason)

    def test_item_only(self):
        for events, rc in (
            ([self.OK_MSG, self.result()], 0),
            ([self.result("usage limit の扱いを直した。API Error も見た")], 0),
            ([self.result("API Error の表示を直した")], 0),
            ([self.result("", subtype="error_max_turns", is_error=True)], 1),
            ([self.result("Prompt is too long", is_error=True)], 1),
            ([self.OK_MSG], 139),
            ([self.OK_MSG], 134),
        ):
            with self.subTest(events=events, rc=rc):
                self.assertEqual(self.kind(*events, rc=rc)[0], "item")

    def test_unknown(self):
        for events, rc in (([], 1), (["壊れた行", "[1]"], 1), ([self.OK_MSG], 1), ([self.OK_MSG], 137), ([], 0),
                           ([self.result()], 143), ([self.result()], 1)):
            with self.subTest(events=events, rc=rc):
                self.assertEqual(self.kind(*events, rc=rc), ("unknown", ""))
        self.assertEqual(self.kind(self.result(), rc=0, phase="reviewing"), ("unknown", ""))
        for ev in (self.result("何か", is_error=True), self.result("API Error: 400 x", is_error=True),
                   {"type": "assistant", "error": "unknown"},
                   self.result("", subtype="error_during_execution", is_error=True)):
            with self.subTest(ev=ev):
                self.assertEqual(self.kind(ev), ("error", ""))

    def test_failed_items_looks_at_the_last_reason(self):
        sys.path.insert(0, str(iw.ROOT / "dashboard"))
        import queue_view
        a = "Q01 x 【止めた理由：Q01 この項目だけ止めた：古い】"
        self.assertEqual(queue_view.failed_items([a, a + " 【止めた理由：Q01 人に聞く】", "Q02 y"]), ["Q01：古い"])

    def test_recovered_error_is_not_blamed(self):
        retry = {"type": "system", "subtype": "api_retry", "error": "unknown"}
        sub = {"type": "assistant", "error": "rate_limit", "parent_tool_use_id": "t"}
        self.assertEqual(self.kind(retry, self.OK_MSG, sub, self.result(), rc=0)[0], "item")
        self.assertEqual(self.kind(retry, self.OK_MSG, rc=139)[0], "item")
        self.assertEqual(self.kind(self.result(), retry, rc=0)[0], "global")


class FailBase(iw.RelayBase):
    def lanes(self, n):
        with (self.proj / "config").open("a") as f:
            f.write(f"LANES={n}\n")

    def queue(self):
        return (self.proj / "queue.md").read_text()

    def section(self, name):
        m = re.search(r"^## " + name + r"[^\n]*\n(.*?)(?=^## |\Z)", self.queue(), re.S | re.M)
        return m.group(1) if m else ""

    def items(self):
        return [re.search(r"^- 項目：(?:-\s+)?(Q\d+|inbox)", x, re.M).group(1) for x in self.prompts()]

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.dir / "repo"), *a], capture_output=True, text=True, env=self.env).stdout

    def status(self):
        return subprocess.run([str(iw.RELAY), "demo", "status"], env=self.env, capture_output=True, text=True).stdout

    def stop(self, p):
        (self.proj / "stop").write_text("now\n")
        self.assertEqual(p.wait(timeout=40), 4, self.out())


class ItemOnlyTest(FailBase):
    def test_other_lane_keeps_going_and_the_work_is_kept(self):
        """Q01 が打ち切られる間も Q02〜Q04 を配り（2回目の Q01 は Q03 が配られるまで終わらない）、上限で Q01 だけを退避して止める。MAX_FAILS が大きくても2回まで。"""
        self.project("if item == 'Q01':\n"
                     "    open('made.txt','a').write('kept\\n')\n"
                     "    if not (D/'c').exists():\n"
                     "        (D/'c').touch(); open('done.txt','w').write('x')\n"
                     "        for a in (['add','done.txt'],['-c','user.name=t','-c','user.email=t@example.invalid','commit','-qm','x']): subprocess.run(['git']+a,check=True)\n"
                     "    else:\n"
                     "        while '項目：- Q03' not in ' '.join(json.loads(x) for x in (D/'prompts.jsonl').read_text().splitlines()): time.sleep(0.1)\n"
                     "    " + CUT + "finish(); result()\n", items=("Q01", "Q02", "Q03", "Q04"))
        self.lanes(2)
        self.env["MAX_FAILS"] = "20"
        p = self.start("9")
        self.assertEqual(p.wait(timeout=90), 0, self.out())
        items = self.items()
        self.assertEqual(items.count("Q01"), 2, items)
        for q in ("Q02", "Q03", "Q04"):
            self.assertIn(f"{q} 済んだ", self.section("済んだもの"))
        held = self.section("止めたもの")
        self.assertRegex(held, r"Q01.*この項目だけ止めた：2回.*見張りが止めた.*退避：relay/stopped/Q01-")
        self.assertFalse((self.proj / "backoff").exists())
        ref = re.search(r"relay/stopped/Q01-[\d-]+", held).group(0)
        self.assertEqual(self.git("show", ref + ":made.txt"), "kept\nkept\n")
        self.assertEqual(self.git("show", ref + "^1:done.txt"), "x")
        self.assertIn("ほかの項目は続ける", self.out())
        self.assertIn("失敗が続いて止めた項目：Q01：", self.status())
        now = (self.proj / "dashboard-now.js")
        if now.exists():
            self.assertIn("failed_items", now.read_text())

    def test_no_state_is_told_to_the_next_conversation(self):
        self.project("if nth == 1:\n    result(); sys.exit(0)\nfinish(); result()\n")
        p = self.start("1")
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual(len(self.prompts()), 2)
        self.assertIn("state が書かれていない", self.prompts()[1])
        self.assertNotIn("切れた理由", self.prompts()[0])

    def test_count_survives_restart_and_stop_request(self):
        """2回目の途中ですぐ停止の印：起こし直さず、回数は残る。起動し直したあとの1回で上限に達する。"""
        self.project("if nth == 2: (D/'home/demo/stop').write_text('now\\n'); time.sleep(60)\n" + CUT)
        p = self.start()
        self.assertEqual(p.wait(timeout=60), 4, self.out())
        self.assertEqual((self.proj / "lanes/1/item_fails").read_text().strip(), "1")
        self.assertIn("起こし直し1回：", self.status())
        self.assertNotIn("Q01", self.section("止めたもの"))
        p = self.start()
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual(len(self.prompts()), 3)
        self.assertIn("Q01", self.section("止めたもの"))

    def test_dependents_are_not_dispatched(self):
        self.project(NO_STATE, items=("Q01", "Q02 Q01 のあと"))
        p = self.start("9")
        self.assertEqual(p.wait(timeout=60), 2, self.out())
        self.assertEqual(self.items(), ["Q01", "Q01"])
        self.assertIn("Q02", self.section("次にやる"))
        self.assertIn("配れる項目がない", self.out())

    def test_barrier_follows_the_current_rule(self):
        """[排他:All] が効くのは「次にやる」にある間だけ（STOP を飛ばすときと同じ）。止まるまでは越えない。"""
        self.project("if item == 'Q02': finish()\nresult()\n", items=("Q01 [排他:All]", "Q02"))
        self.lanes(2)
        p = self.start("9")
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual(self.items(), ["Q01", "Q01", "Q02"])

    def test_work_is_not_lost_when_git_is_locked(self):
        self.project("open('made.txt','w').write('kept')\n"
                     "if nth == 2: open(subprocess.check_output(['git','rev-parse','--git-path','index.lock'],text=True).strip(),'w').close()\n"
                     "result()\n", items=("Q01", "Q02"))
        p = self.start("9")
        self.assertEqual(p.wait(timeout=60), 2, self.out())
        self.assertTrue((self.proj / "lanes/1/HOLD").exists())
        self.assertEqual((self.dir / "lanes/1/made.txt").read_text(), "kept")
        self.assertEqual(self.items(), ["Q01", "Q01"])

    def test_interrupted_hold_is_finished_at_next_start(self):
        """退避の途中で取りまとめが落ちた形から起動すると、会話を起こさずに退避と移動を終える。"""
        self.project(NO_STATE)
        self.env["ITEM_MAX_FAILS"] = "9"
        p = self.start()
        wait_for(lambda: self.out().count("待たずに続きから起こし直す") >= 1)
        self.stop(p)
        lane = self.proj / "lanes/1"
        n = len(self.prompts())
        (lane / "state").write_text("STOP: Q01 この項目だけ止めた：理由\n")
        (lane / "item_failed").write_text("1\n")
        wt = self.dir / "lanes/1"
        (wt / "stashed.txt").write_text("stashed")
        self.git("-C", str(wt), "add", "stashed.txt")
        sha = self.git("-C", str(wt), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "stash", "create").strip()
        self.git("-C", str(wt), "reset", "-q", "--hard")
        (lane / "temp_stash").write_text(sha + "\n")
        (lane / "phase").write_text("review_stopped\n")
        (self.dir / "lanes/1/left.txt").write_text("left")
        p = self.start()
        self.assertEqual(p.wait(timeout=60), 0, self.out())
        self.assertEqual(len(self.prompts()), n)
        held = self.section("止めたもの")
        self.assertIn("この項目だけ止めた：理由", held)
        ref = re.search(r"relay/stopped/Q01-[\d-]+", held).group(0)
        self.assertEqual(self.git("show", ref + ":left.txt"), "left")
        self.assertEqual(self.git("show", ref + ":stashed.txt"), "stashed")

    def test_inbox_stops_the_loop(self):
        self.project(NO_STATE)
        (self.proj / "inbox").mkdir()
        (self.proj / "inbox/1.md").write_text("種類：指示\n")
        p = self.start()
        self.assertEqual(p.wait(timeout=60), 3, self.out())
        self.assertEqual(self.items(), ["inbox", "inbox"])
        self.assertIn("inbox が2回", (self.proj / "state").read_text())


class GlobalTest(FailBase):
    def test_usage_limit_waits_on_all_lanes_once(self):
        """2レーンが同時に上限に当たっても1回と数え、全体で待つ（MAX_FAILS=2 で止まらない）。"""
        self.project("time.sleep(1)\n" + LIMIT + "sys.exit(1)\n", items=("Q01", "Q02", "Q03"))
        self.lanes(2)
        p = self.start("9")
        wait_for(lambda: self.out().count("待ってやり直す") >= 2)
        self.assertIsNone(p.poll())
        wait_for(lambda: "全体で待機（Q0" in self.status())
        self.assertIn("使用量の上限", self.status())
        self.assertEqual(sorted(self.items()), ["Q01", "Q02"])
        self.assertNotIn("止めたもの", self.queue())
        self.stop(p)

    def test_cut_after_usage_limit_is_global(self):
        """使用量の上限で終わった会話が裏の待ちを残し、見張りが止めたときは、項目のせいにしない。"""
        self.project(LIMIT + "loop('w').wait()\n")
        p = self.start()
        wait_for(lambda: "待ってやり直す" in self.out())
        self.assertTrue((self.proj / "backoff").exists())
        self.assertIn("使用量の上限", self.out())
        self.assertFalse((self.proj / "lanes/1/item_fails").exists())
        self.stop(p)

    def test_unknown_failure_holds_the_other_lane(self):
        self.project("if item == 'Q01': sys.exit(1)\ntime.sleep(3); finish(); result()\n", items=("Q01", "Q02", "Q03"))
        self.lanes(2)
        p = self.start("9")
        wait_for(lambda: "Q02 済んだ" in self.queue())
        wait_for(lambda: self.status().count("空き") >= 1)
        iw.time.sleep(2)
        self.assertEqual(sorted(self.items()), ["Q01", "Q02"])
        self.stop(p)

    def test_different_items_in_a_row_are_a_global_trouble(self):
        """別々の3項目が続けて失敗：3つ目は止めずに全体で待ち、明けても同じならループを止める。1回に2時間かかっても数える。"""
        clock = self.dir / "clock"
        clock.write_text("+0")
        self.project("c = pathlib.Path(os.environ['AGENT_RELAY_CLOCK_FILE']); c.write_text('+%d' % (int(c.read_text()) + 7200))\n" + NO_STATE,
                     items=("Q01", "Q02", "Q03", "Q04"), AGENT_RELAY_CLOCK_FILE=str(clock))
        self.env["BACKOFF_SEC"] = "6"
        p = self.start("9")
        wait_for(lambda: (self.proj / "backoff").exists(), 60)
        self.assertEqual(self.items(), ["Q01", "Q01", "Q02", "Q02", "Q03"])
        self.assertEqual(p.wait(timeout=60), 3, self.out())
        self.assertEqual(self.items(), ["Q01", "Q01", "Q02", "Q02", "Q03", "Q03"])
        self.assertIn("別々の項目（Q01・Q02・Q03）", (self.proj / "state").read_text())
        todo = self.section("次にやる")
        self.assertIn("Q03", todo)
        self.assertIn("Q04", todo)
        self.assertEqual((self.proj / "item_fails").read_text(), "")   # 人が見たあとの起動では数え直す

    def test_a_finished_item_resets_the_row(self):
        self.project("if item == 'Q03': finish()\nresult()\n", items=("Q01", "Q02", "Q03", "Q04", "Q05"))
        p = self.start("9")
        self.assertEqual(p.wait(timeout=90), 0, self.out())
        self.assertNotIn("全体の不調", self.out())
        for q in ("Q01", "Q02", "Q04", "Q05"):
            self.assertIn(q, self.section("止めたもの"))


if __name__ == "__main__":
    unittest.main()
