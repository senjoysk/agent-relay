#!/usr/bin/env python3
"""キューの変化の記録・Mac の通知・dashboard の「最近の変化」のテスト。python3 tests/test_queue_events.py で流す。

本物の通知は出さない（呼ばれた文を残すだけの代わりの通知アプリを使う）。
"""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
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
RELAY, OPS, EVENTS, UPKEEP = (ROOT / "bin" / n for n in ("agent-relay", "relay-ops", "relay-queue-events", "memory-upkeep"))
sys.path.insert(0, str(ROOT / "dashboard"))
import now as relay_now  # noqa: E402
import queue_events as view  # noqa: E402
import serve as relay_serve  # noqa: E402


def load_events():
    loader = importlib.machinery.SourceFileLoader("relay_queue_events", str(EVENTS))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    sys.dont_write_bytecode = True
    loader.exec_module(module)
    return module


EV = load_events()

NOTIFIER = """#!/usr/bin/env python3
import os, pathlib, sys, time
d = pathlib.Path(os.environ["FAKE_NOTIFY_DIR"])
if (d / "hang").exists():
    (d / "pid").write_text(str(os.getpid()))
    time.sleep(60)
a = sys.argv
with open(d / "sent", "a", encoding="utf-8") as f:
    f.write(a[a.index("--body") + 1].replace("\\n", " ") + "\\n")
"""

CLAUDE = """#!/usr/bin/env python3
import json, os, pathlib, re, sys, time
prompt = sys.argv[sys.argv.index("-p") + 1]
lane = pathlib.Path(re.search(r"レーンのフォルダ：([^（\\n]+)", prompt).group(1).strip())
item = re.search(r"^- 項目：(?:-\\s+)?([A-Z]+\\d+)", prompt, re.M).group(1)
d = pathlib.Path(os.environ["FAKE_NOTIFY_DIR"])
(d / ("started_" + item)).write_text("")
end = time.time() + 25
while (d / "wait").exists() and time.time() < end:
    time.sleep(0.05)
for name, body in json.loads((d / "lane.json").read_text(encoding="utf-8")).get(item, {}).items():
    (lane / name).write_text(body, encoding="utf-8")
print(json.dumps({"type": "system", "subtype": "init", "session_id": "s-" + item}))
print(json.dumps({"type": "result", "subtype": "success", "duration_ms": 50, "total_cost_usd": 0.01,
                  "usage": {"input_tokens": 1, "output_tokens": 1}, "num_turns": 1, "result": "ok"}))
"""


def queue(todo, stopped=(), done=(), nxt=50):
    return "".join([f"次の番号：Q{nxt}\n\n## 次にやる\n"] + [f"- {x}\n" for x in todo]
                   + ["\n## 止めたもの（人が見る）\n"] + [f"- {x}\n" for x in stopped]
                   + ["\n## 済んだもの\n"] + [f"- {x}\n" for x in done])


def wait_until(pred, timeout=15, msg="条件"):
    end = time.time() + timeout
    while not pred():
        if time.time() > end:
            raise AssertionError(f"timed out: {msg}")
        time.sleep(0.05)


def alive(pid):
    r = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
    return bool(r.stdout.strip()) and not r.stdout.strip().startswith("Z")


def diff(before, after):
    return EV.diff(EV.state_of(before), EV.state_of(after))


class Diff(unittest.TestCase):
    BASE = queue(["Q1 甲", "Q2 乙", "Q3 丙"], ["Q8 止め"], ["Q9 済み"])

    def check(self, after, **want):
        self.assertEqual(diff(self.BASE, after), want)

    def test_each_kind(self):
        rest = (["Q8 止め"], ["Q9 済み"])
        self.check(queue(["Q12 新", "Q13 新", "Q1 甲", "Q2 乙", "Q14 新", "Q3 丙"], *rest), top=["Q12", "Q13"], added=["Q14"])
        self.check(queue(["Q1 甲", "Q3 丙"], *rest), removed=["Q2"])
        self.check(queue(["Q1 甲", "Q2 [排他:All] 乙", "Q3 丙"], *rest), changed=["Q2"])
        self.check(queue(["Q1 甲", "Q2 乙", "Q3 丙"], ["Q8 止め 追記"], ["Q9 済み"]), changed=["Q8"])
        self.check(queue(["Q2 乙", "Q3 丙"], ["Q8 止め"], ["Q1 できた", "Q9 済み"]), done=["Q1"])
        self.check(queue(["Q1 甲", "Q3 丙"], ["Q2 乙 理由", "Q14 新", "Q8 止め"], ["Q9 済み"]), held=["Q2", "Q14"])
        self.check(queue(["Q8 止め", "Q1 甲", "Q2 乙", "Q3 丙"], [], ["Q9 済み"]), returned=["Q8"])
        self.check(queue(["Q3 丙", "Q1 甲", "Q2 乙"], *rest), reordered=True)

    def test_nothing_to_tell(self):
        rest = (["Q8 止め"], ["Q9 済み"])
        self.check(self.BASE)
        self.check(queue(["Q1 甲", "Q2 乙", "Q3 丙"], *rest, nxt=53))            # 番号の払い出しだけ
        self.check(self.BASE.replace("## 次にやる", "## 触らないもの\nメモ\n\n## 次にやる"))

    def test_add_and_remove_are_not_a_reorder(self):
        self.check(queue(["Q5 新", "Q2 乙", "Q3 丙"], ["Q8 止め"], ["Q9 済み"]), top=["Q5"], removed=["Q1"])

    def test_continuation_unnumbered_and_duplicate(self):
        more = self.BASE.replace("- Q2 乙\n", "- Q2 乙\n  続きの行\n")
        self.check(more, changed=["Q2"])
        c = diff(self.BASE, self.BASE.replace("- Q2 乙\n", "- Q2 乙\n- 秘密の本文 です\n"))
        self.assertEqual(c, {"added": ["番号なし"]})
        self.check(self.BASE.replace("- Q2 乙\n", "- Q2 乙\n- Q2 乙\n"), added=["Q2"])

    def test_unnumbered_done_line_is_not_counted(self):
        a = self.BASE + "- 前の週の済み\n"
        self.assertEqual(diff(a, a.replace("前の週", "先週")), {})

    def test_mid_edit_is_not_a_state(self):
        for text in ("", "次の番号：Q5\n", self.BASE.replace("## 次にやる\n", "")):
            self.assertIsNone(EV.state_of(text))


class Words(unittest.TestCase):
    def test_example_and_five_numbers(self):
        self.assertEqual(EV.describe({"top": ["Q12", "Q13"], "removed": ["Q8"], "reordered": True}, 5),
                         "Q12・Q13 を先頭に追加／Q8 を削除／並べ替えあり")
        ids = [f"Q{n}" for n in range(1, 8)]
        self.assertEqual(EV.describe({"added": ids, "removed": ["Q20", "Q21"]}, 5),
                         "Q1・Q2・Q3・Q4・Q5 ほか 2 件を追加／2 件を削除")
        self.assertEqual(EV.describe({"added": ["Q1", "番号なし", "番号なし"]}, 5), "Q1・番号なし 2 件を追加")

    def test_merge(self):
        m = EV.merge
        self.assertEqual(m([{"top": ["Q1"]}, {"top": ["Q2"]}, {"changed": ["Q1"]}]), {"top": ["Q1", "Q2"]})
        self.assertEqual(m([{"added": ["Q1"]}, {"removed": ["Q1"]}]), {})
        self.assertEqual(m([{"removed": ["Q1"]}, {"added": ["Q1"]}]), {"returned": ["Q1"]})
        self.assertEqual(m([{"added": ["Q1"]}, {"held": ["Q1"]}]), {})       # 保留はすぐの通知で言う
        self.assertEqual(m([{"reordered": True}, {"changed": ["Q3"]}]), {"changed": ["Q3"], "reordered": True})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name).resolve()
        self.repo, self.fake, self.d = self.base / "repo", self.base / "fake", self.base / "home" / "p"
        app = self.base / "AgentRelayNotifier.app" / "Contents" / "MacOS"
        for p in (self.repo, self.fake, self.d, app):
            p.mkdir(parents=True)
        for path, body in ((app / "AgentRelayNotifier", NOTIFIER), (self.fake / "claude", CLAUDE)):
            path.write_text(body, encoding="utf-8")
            path.chmod(0o755)
        self.env = dict(os.environ, AGENT_RELAY_HOME=str(self.base / "home"), FAKE_NOTIFY_DIR=str(self.fake),
                        AGENT_RELAY_NOTIFIER_APP=str(self.base / "AgentRelayNotifier.app"), AGENT_RELAY_QUEUE_NOTIFY_SEC="1.5",
                        CLAUDE_BIN=str(self.fake / "claude"), POLL_INTERVAL="0.5",
                        GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        self.env.pop("SKIP_ON_STOP", None)      # レーンの中で流すと入っている
        self.config()

    def config(self, extra=""):
        (self.d / "config").write_text(f'REPO="{self.repo}"\nMODEL=sonnet\nLANES=2\n{extra}', encoding="utf-8")

    def queue(self, *a, **kw):
        text = a[0] if len(a) == 1 and isinstance(a[0], str) else queue(*a, **kw)
        (self.d / "queue.md").write_text(text, encoding="utf-8")
        return text

    def text(self):
        return (self.d / "queue.md").read_text(encoding="utf-8")

    def cli(self, *args, code=0):
        # パイプで受けると、取りまとめの見張り（sleep 20）が閉じるまで待たされるのでファイルに出す
        with open(self.fake / "out", "w+", encoding="utf-8") as f:
            rc = subprocess.run([str(RELAY), "p", *args], env=self.env, stdout=f, stderr=subprocess.STDOUT, timeout=60).returncode
            f.seek(0)
            out = f.read()
        self.assertEqual(rc, code, out)
        return out

    def run_py(self, path, *args):
        r = subprocess.run([sys.executable, str(path), *args], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def observe(self, *args):
        return self.run_py(EVENTS, "observe", str(self.d), *args).strip()

    def flush(self, *args):
        self.run_py(EVENTS, "flush", str(self.d), *args)

    def edit(self, change):
        """queue-edit begin → 書き換え → end"""
        self.cli("queue-edit", "begin")
        p = self.d / "queue.md.edit"
        p.write_text(change(p.read_text(encoding="utf-8")), encoding="utf-8")
        self.cli("queue-edit", "end")

    @property
    def log(self):
        return self.d / "log" / "queue-events" / "events.jsonl"

    def events(self):
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def kinds(self):
        """(変えた処理, 変化) の一覧"""
        return [(e["by"], {k: v for k, v in e.items() if k in EV.KINDS or k == "reordered"}) for e in self.events()]

    def sent(self):
        p = self.fake / "sent"
        return p.read_text(encoding="utf-8").splitlines() if p.exists() else []

    def wait_sent(self, n):
        wait_until(lambda: len(self.sent()) >= n, msg=f"通知 {n} 件（今 {self.sent()}）")

    def lane(self, item, **files):
        lane = self.d / "lanes" / "1"
        lane.mkdir(parents=True, exist_ok=True)
        for name, body in {"item": item, "line": f"- {item}", "phase": "merged", "state": "CONTINUE\n", **files}.items():
            (lane / name.replace("_md", ".md")).write_text(body, encoding="utf-8")
        return lane

    def finish(self, kind, item="Q1", **files):
        lane = self.lane(item, **files)
        self.run_py(OPS, "finish-lane", str(self.d), str(lane), kind)
        note = lane / "queue_note"
        return note.read_text(encoding="utf-8").strip() if note.exists() else ""


class Commands(Base):
    def test_inserts_are_sent_as_one_and_do_not_wait(self):
        self.env["AGENT_RELAY_QUEUE_NOTIFY_SEC"] = "4"
        self.queue(["Q1 甲"])
        t = time.time()
        for body in ("秘密の本文", "二つ目", "三つ目"):
            self.cli("queue-edit", "insert", "--top", f"- Q? {body}")
        self.assertLess(time.time() - t, 4)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.kinds(), [("edit", {"top": [q]}) for q in ("Q50", "Q51", "Q52")])
        self.assertNotIn("秘密", self.log.read_text(encoding="utf-8"))
        self.wait_sent(1)
        time.sleep(1)
        self.assertEqual(self.sent(), ["キューが変わった：Q50・Q51・Q52 を先頭に追加"])

    def test_end_and_merged_end(self):
        self.queue(["Q1 甲", "Q2 乙", "Q3 丙", "Q4 丁", "Q5 戊"])
        self.edit(lambda t: t.replace("- Q2 乙\n", ""))
        self.cli("queue-edit", "begin")
        self.queue(self.text().replace("次の番号：Q50", "次の番号：Q53"))          # 番号の払い出しが先に入った
        p = self.d / "queue.md.edit"
        p.write_text(p.read_text(encoding="utf-8").replace("戊", "戊 直した"), encoding="utf-8")
        self.assertIn("マージ", self.cli("queue-edit", "end"))
        self.assertEqual(self.kinds(), [("edit", {"removed": ["Q2"]}), ("edit", {"changed": ["Q5"]})])
        self.wait_sent(1)
        self.assertEqual(self.sent(), ["キューが変わった：Q2 を削除／Q5 の内容を変更"])

    def test_hold_is_sent_at_once_and_not_repeated(self):
        self.env["AGENT_RELAY_QUEUE_NOTIFY_SEC"] = "4"
        self.queue(["Q1 甲", "Q2 乙", "Q3 丙"])
        t = time.time()
        self.edit(lambda t: t.replace("- Q2 乙\n", "").replace("- Q3 丙\n", "").replace("（人が見る）\n", "（人が見る）\n- Q2 乙\n"))
        self.wait_sent(1)
        self.assertLess(time.time() - t, 3.5)
        self.wait_sent(2)
        self.assertEqual(self.sent(), ["「止めたもの」が増えた：Q2（人が見る）", "キューが変わった：Q3 を削除"])

    def test_setting_stops_only_ordinary_notices(self):
        self.config("QUEUE_NOTIFY=0\n")
        self.queue(["Q1 甲", "Q2 乙"])
        self.cli("queue-edit", "insert", "--top", "- Q? 新しい")
        self.edit(lambda t: t.replace("- Q2 乙\n", "").replace("（人が見る）\n", "（人が見る）\n- Q2 乙\n"))
        self.wait_sent(1)
        offsets = self.d / "log" / "queue-events" / "sent-batch.json"
        wait_until(offsets.exists, msg="止めていた間の分を飛ばす")
        self.config()                                                        # 戻しても、止めていた間の分は出さない
        self.cli("queue-edit", "insert", "--top", "- Q? 次")
        self.wait_sent(2)
        self.assertEqual(self.sent(), ["「止めたもの」が増えた：Q2（人が見る）", "キューが変わった：Q51 を先頭に追加"])
        self.assertEqual(len(self.events()), 3)

    def test_optimize_records_tells_and_refreshes_dashboard(self):
        (self.d / "dashboard.json").write_text(json.dumps({"title": "demo", "goal": "g", "scope": []}), encoding="utf-8")
        self.queue(["Q1 甲", "Q2 乙", "Q3 丙", "Q4 Q3 のあと 丁"])
        self.cli("queue-optimize")
        self.assertFalse(self.log.exists())
        self.cli("queue-optimize", "--apply")
        self.assertEqual(self.kinds(), [("optimize", {"reordered": True})])
        page = self.d / "dashboard.html"
        wait_until(lambda: page.is_file() and "並べ替えあり" in page.read_text(encoding="utf-8"), msg="画面の作り直し")
        self.wait_sent(1)
        self.assertEqual(self.sent(), ["キューが変わった：並べ替えあり"])

    def test_failure_allocation_and_no_change_are_silent(self):
        before = self.queue(["Q1 甲"])
        self.cli("queue-edit", "insert", "--top", "- Q1 重複", code=1)
        self.edit(lambda t: t)
        self.run_py(OPS, "allocate-nums", str(self.d), "3")
        self.assertNotEqual(self.text(), before)
        self.flush()
        self.assertEqual((self.events(), self.sent()), ([], []))

    def test_broken_record_place_does_not_stop_updates(self):
        (self.d / "log").mkdir()
        (self.d / "log" / "queue-events").write_text("壊れた置き場", encoding="utf-8")
        self.queue(["Q1 甲", "Q2 乙"])
        self.cli("queue-edit", "insert", "--top", "- Q? 新しい")
        self.assertIn("- Q50 新しい", self.text())
        self.assertEqual(self.finish("continue", done_md="Q1 済み\n", new_md="Q51 足した\n"), "新しく Q51 を追加")
        self.assertIn("- Q51 足した", self.text())
        self.observe()
        self.flush()


class Finish(Base):
    def test_added_items_go_to_the_finish_notice(self):
        self.queue(["Q1 甲", "Q2 乙"])
        self.assertEqual(self.finish("continue", done_md="Q1 済み\n", new_md="先頭: - Q50 上\nQ51 下\n"), "新しく Q50・Q51 を追加")
        self.assertEqual(self.kinds(), [("finish", {"top": ["Q50"], "added": ["Q51"], "done": ["Q1"]})])
        self.assertEqual(self.events()[0]["item"], "Q1")
        self.flush()
        self.assertEqual(self.sent(), [])                                     # 別の通知にはしない

    def test_nothing_added(self):
        self.queue(["Q1 甲", "Q2 乙"])
        self.assertEqual(self.finish("continue", done_md="Q1 済み\n"), "")
        self.assertEqual(self.finish("continue", item="Q2", done_md=""), "")              # 続きを残した
        self.assertEqual(self.kinds(), [("finish", {"done": ["Q1"]})])

    def test_approval_is_told_once(self):
        self.queue(["Q1 [要承認] 計画", "Q2 乙"])
        note = self.finish("approve_skip", done_md="Q1 計画\n", new_md="Q50 作る\n", state="STOP: 要承認 Q1 見て\n")
        self.assertEqual(note, "")                                            # 今の「承認待ちにした」に番号がある
        self.assertIn("Q50 を承認待ちにした", (self.d / "lanes/1/warnings").read_text(encoding="utf-8"))
        self.assertEqual(self.kinds(), [("finish", {"held": ["Q50"], "done": ["Q1"]})])

    def test_integrity_hold_tells_numbers(self):
        self.queue(["Q1 甲", "Q2 乙", "Q3 [排他:All] 壁"])
        note = self.finish("continue", done_md="Q1 済み\n", new_md="Q50 新\n", notes_md="Q2 Q99 のあと\n")
        self.assertEqual(note, "Q50 を「止めたもの」に置いた")
        self.assertIn("Q2 も「止めたもの」へ移した", (self.d / "lanes/1/warnings").read_text(encoding="utf-8"))
        self.assertEqual(self.kinds()[0][1]["held"], ["Q50", "Q2"] if self.kinds()[0][1]["held"][0] == "Q50" else ["Q2", "Q50"])

    def test_number_in_continue_line_is_not_taken_as_told(self):
        self.queue(["Q1 甲", "Q2 乙", "Q3 [排他:All] 壁"])
        note = self.finish("continue", done_md="Q1 済み\n", new_md="Q50 新\n", notes_md="Q2 Q99 のあと\n", state="CONTINUE Q50 を追加\n")
        self.assertEqual(note, "Q50 を「止めたもの」に置いた")

    def test_stop_skip_tells_number_only_when_missing(self):
        self.queue(["Q1 甲", "Q2 乙"])
        self.assertEqual(self.finish("stop_skip", state="STOP: Q1 前提が壊れている\n"), "")
        self.assertEqual(self.finish("stop_skip", item="Q2", state="STOP: Q20 が先\n"), "Q2 を「止めたもの」に置いた")
        self.assertEqual(self.kinds(), [("finish", {"held": ["Q1"]}), ("finish", {"held": ["Q2"]})])

    def test_inventory_item(self):
        self.queue(["Q1 甲"])
        index = self.d / "MEMORY.md"
        index.write_text("# m\n", encoding="utf-8")
        (self.d / "usage.tsv").write_text("h\n1\n2\n", encoding="utf-8")
        (self.d / "memory-inventory.at").write_text("0\n", encoding="utf-8")
        self.assertIn("Q50", self.run_py(UPKEEP, str(self.d), str(index), "5", "2"))
        self.assertEqual(self.kinds(), [("upkeep", {"top": ["Q50"]})])
        self.flush()
        self.assertEqual(self.sent(), [])


class DirectEdit(Base):
    def setUp(self):
        super().setUp()
        self.queue(["Q1 甲", "Q2 乙"])
        self.observe("--startup")

    def test_told_after_two_same_looks(self):
        self.queue(["Q1 甲", "Q2 乙", "Q3 途中"])
        self.assertEqual(self.observe(), "")
        self.queue(["Q1 甲", "Q2 乙", "Q3 書けた"])
        self.assertEqual(self.observe(), "")
        self.assertEqual(self.observe(), "send")
        self.flush()
        self.assertEqual(self.observe(), "")
        self.assertEqual(self.kinds(), [("unknown", {"added": ["Q3"]})])
        self.assertEqual(self.sent(), ["キューが変わった（変更元不明）：Q3 を追加"])

    def test_mid_edit_is_not_a_deletion(self):
        whole = self.queue(["Q1 甲", "Q2 乙"], ["Q8 止め"], ["Q9 済み"])
        self.observe()
        self.observe()
        self.assertEqual(len(self.events()), 1)
        for broken in ("", whole.replace("## 次にやる\n", ""), whole.replace("## 止めたもの（人が見る）\n", ""), whole.replace("## 済んだもの\n", "")):
            self.queue(broken)
            for _ in range(3):
                self.observe()
        self.queue(whole)
        self.observe()
        self.observe()
        self.assertEqual(len(self.events()), 1)

    def test_heading_removed_for_good_is_accepted_later(self):
        self.queue(["Q1 甲", "Q2 乙"], ["Q8 止め"])
        self.observe()
        self.observe()
        self.queue("次の番号：Q50\n\n## 次にやる\n- Q1 甲\n- Q2 乙\n\n## 済んだもの\n")
        for _ in range(EV.PARTIAL_LOOKS):
            self.observe()
        self.assertEqual(self.kinds()[-1], ("unknown", {"removed": ["Q8"]}))

    def test_direct_hold_is_told_as_unknown(self):
        self.queue(["Q2 乙"], ["Q1 甲"])
        self.observe()
        self.observe()
        self.flush()
        self.assertEqual(self.sent(), ["「止めたもの」が増えた（変更元不明）：Q1（人が見る）"])

    def test_position_moves_past_records_without_notice(self):
        text = self.text()
        while not self.log.exists() or self.log.stat().st_size < EV.SKIP_BYTES:
            new = queue([f"Q{n} 新" for n in range(1000, 2000)]) if "Q1000" not in text else queue(["Q1 甲"])
            EV.record(self.d, text, new, "finish")
            text = new
        self.flush()
        for kind in ("now", "batch"):
            self.assertEqual(EV.unsent(self.d, kind), ([], self.log.stat().st_size, self.log.stat().st_size))
        self.assertEqual(self.sent(), [])

    def test_change_while_stopped_is_recorded_but_silent(self):
        self.queue(["Q2 乙"], ["Q1 甲"])
        self.assertEqual(self.observe("--startup"), "")
        self.flush()
        self.assertEqual(self.kinds(), [("unknown", {"held": ["Q1"]})])
        self.assertEqual(self.sent(), [])

    def test_direct_edit_before_another_write_is_kept(self):
        self.queue(["Q1 甲", "Q2 乙", "Q3 手で足した"])
        self.finish("continue", done_md="Q1 済み\n")
        self.assertEqual(self.kinds(), [("unknown", {"added": ["Q3"]}), ("finish", {"done": ["Q1"]})])
        self.observe()
        self.observe()
        self.assertEqual(len(self.events()), 2)
        self.flush()
        self.assertEqual(self.sent(), ["キューが変わった（変更元不明）：Q3 を追加"])

    def test_crash_between_event_and_last_state_is_not_repeated(self):
        last = self.d / "log" / "queue-events" / "last.json"
        old = last.read_text(encoding="utf-8")
        self.cli("queue-edit", "insert", "--top", "- Q? 新しい")
        last.write_text(old, encoding="utf-8")
        for _ in range(3):
            self.observe()
        self.assertEqual(self.kinds(), [("edit", {"top": ["Q50"]})])

    def test_crash_before_record_is_unknown(self):
        self.queue(["Q50 新しい", "Q1 甲", "Q2 乙"])                          # 書いた直後に落ちたのと同じ
        self.observe()
        self.observe()
        self.assertEqual(self.kinds(), [("unknown", {"top": ["Q50"]})])

    def test_torn_line_is_skipped(self):
        with open(self.log, "ab") as f:
            f.write(b'{"by": "edit", "to')
        self.cli("queue-edit", "insert", "--top", "- Q? 新しい")
        self.wait_sent(1)
        self.assertEqual(self.sent(), ["キューが変わった：Q50 を先頭に追加"])
        got = view.recent(str(self.d))
        self.assertEqual(len(got["rows"]), 1)
        self.assertIn("読めない行が 1 件", got["note"])

    def test_busy_lock_is_not_waited_for(self):
        self.queue(["Q2 乙"])
        held = self.fake / "held"
        p = subprocess.Popen([str(RELAY), "p", "lock", "--", "sh", "-c", 'touch "$1"; exec sleep 5', "_", str(held)], env=self.env)
        wait_until(held.exists, msg="取りまとめ側（zsh）のロック")
        t = time.time()
        self.observe()
        self.observe()
        self.assertLess(time.time() - t, 3)
        self.assertIsNone(p.poll())
        self.assertEqual(self.events(), [])
        p.wait(timeout=20)


class Waiting(Base):
    def flusher(self):
        return subprocess.Popen([sys.executable, str(EVENTS), "flush", str(self.d)], env=self.env)

    def record(self, before, after):
        EV.record(self.d, before, self.queue(after), "edit")

    def test_killed_waiter_leaves_nothing_and_next_change_tells_both(self):
        self.env["AGENT_RELAY_QUEUE_NOTIFY_SEC"] = "30"
        a, b, c = queue(["Q1 甲"]), queue(["Q1 甲", "Q2 乙"]), queue(["Q2 乙"])
        self.record(a, b)
        p = self.flusher()
        time.sleep(0.6)
        self.assertIsNone(p.poll())
        p.kill()
        p.wait()
        self.assertEqual(self.sent(), [])
        self.env["AGENT_RELAY_QUEUE_NOTIFY_SEC"] = "0.2"
        self.record(b, c)
        self.assertEqual(self.flusher().wait(timeout=10), 0)
        self.assertEqual(self.sent(), ["キューが変わった：Q2 を追加／Q1 を削除"])

    def test_second_waiter_leaves_at_once_and_first_tells_all(self):
        a, b, c = queue(["Q1 甲"]), queue(["Q1 甲", "Q2 乙"]), queue(["Q1 甲", "Q2 乙", "Q3 丙"])
        self.record(a, b)
        p = self.flusher()
        time.sleep(0.4)
        self.record(b, c)
        t = time.time()
        self.assertEqual(self.flusher().wait(timeout=10), 0)
        self.assertLess(time.time() - t, 1)
        self.assertEqual(p.wait(timeout=10), 0)
        self.assertEqual(self.sent(), ["キューが変わった：Q2・Q3 を追加"])

    def test_term_while_sending_stops_the_child(self):
        self.env["AGENT_RELAY_QUEUE_NOTIFY_SEC"] = "0"
        (self.fake / "hang").write_text("")
        self.record(queue(["Q1 甲"]), queue(["Q2 乙"]))
        p = self.flusher()
        pid = self.fake / "pid"
        wait_until(lambda: pid.exists() and pid.read_text(), msg="通知アプリの起動")
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=5)
        wait_until(lambda: not alive(int(pid.read_text())), msg="通知アプリの停止")

    def test_deleted_project_is_not_recreated(self):
        self.record(queue(["Q1 甲"]), queue(["Q2 乙"]))
        p = self.flusher()
        time.sleep(0.4)
        self.d.rename(self.base / "gone")
        p.wait(timeout=10)
        self.assertFalse(self.d.exists())


class Loop(Base):
    """取りまとめを本当に回す"""
    def setUp(self):
        super().setUp()
        for args in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@example.com"],
                     ["commit", "-q", "--allow-empty", "-m", "init"]):
            subprocess.run(["git", "-C", str(self.repo), *args], env=self.env, check=True)

    def lanes(self, **items):
        (self.fake / "lane.json").write_text(json.dumps(items), encoding="utf-8")

    def test_finish_notice_has_additions_and_inventory_is_not_repeated(self):
        index = self.d / "MEMORY.md"
        index.write_text("# m\n", encoding="utf-8")
        self.config(f'MEMORY_INDEX="{index}"\nINVENTORY_EVERY=1\n')
        (self.d / "usage.tsv").write_text("h\n1\n", encoding="utf-8")
        (self.d / "memory-inventory.at").write_text("0\n", encoding="utf-8")
        self.queue(["Q1 甲"])
        self.lanes(Q1={"done.md": "Q1 済み\n", "new.md": "Q40 [Q8 待ち] 足した\n", "state": "CONTINUE\n"})
        self.cli("1")
        done = [x for x in self.sent() if "Q1 が終わった" in x]
        self.assertEqual(len(done), 1, self.sent())
        self.assertEqual(done[0].count("新しく Q40 を追加"), 1)
        self.assertEqual(done[0].count("Q53"), 1)
        self.assertEqual([b for b, _ in self.kinds()], ["finish", "upkeep"])
        time.sleep(2)
        self.assertFalse([x for x in self.sent() if "キューが変わった" in x], self.sent())

    def test_stop_and_approval_notices_have_numbers(self):
        self.env["SKIP_ON_STOP"] = "1"
        self.queue(["Q1 甲", "Q2 [要承認] 計画"])
        self.lanes(Q1={"state": "STOP: 前提が壊れている\n"},
                   Q2={"done.md": "Q2 計画\n", "new.md": "Q41 作る\n", "state": "STOP: 要承認 Q2 見て\n"})
        self.cli("2")
        skipped = [x for x in self.sent() if "飛ばして次へ" in x]
        self.assertEqual(len(skipped), 1, self.sent())
        self.assertIn("Q1 を「止めたもの」に置いた", skipped[0])
        self.assertEqual(sum("Q41" in x for x in self.sent()), 1, self.sent())
        self.assertFalse([x for x in self.sent() if "増えた" in x], self.sent())

    def test_start_records_edits_made_while_stopped_without_notice(self):
        self.queue(["Q1 甲"])
        self.observe()
        self.queue(["Q1 甲"], ["Q7 手で止めた"])
        self.lanes(Q1={"done.md": "Q1 済み\n", "state": "CONTINUE\n"})
        self.cli("1")
        self.assertEqual(self.kinds(), [("unknown", {"held": ["Q7"]}), ("finish", {"done": ["Q1"]})])
        time.sleep(2)
        self.assertFalse([x for x in self.sent() if "Q7" in x], self.sent())

    def test_direct_edit_while_running(self):
        (self.fake / "wait").write_text("")
        self.lanes(Q1={"done.md": "Q1 済み\n", "state": "CONTINUE\n"})
        self.queue(["Q1 甲", "Q2 Q1 のあと 乙"])
        p = subprocess.Popen([str(RELAY), "p", "1"], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            wait_until(lambda: (self.fake / "started_Q1").exists(), msg="区切りの開始")
            self.queue(self.text().replace("## 止めたもの", "- Q3 Q1 のあと 手で足した\n\n## 止めたもの", 1))
            wait_until(lambda: "キューが変わった（変更元不明）：Q3 を追加" in self.sent(), msg="直接編集の通知")
        finally:
            os.replace(self.fake / "wait", self.fake / "go")
            p.wait(timeout=30)
        self.assertEqual([b for b, _ in self.kinds()], ["unknown", "finish"])


class Screen(Base):
    def test_none_zero_and_unreadable_differ(self):
        self.queue(["Q1 甲"])
        self.assertEqual(view.recent(str(self.d))["state"], "none")
        self.observe()
        zero = view.recent(str(self.d))
        self.assertEqual((zero["state"], zero["rows"]), ("ok", []))
        self.log.write_text("こわれた\n", encoding="utf-8")
        broken = view.recent(str(self.d))
        self.assertEqual(broken["state"], "error")
        os.replace(self.log, self.fake / "old")
        self.log.mkdir()
        self.assertEqual(view.recent(str(self.d))["state"], "error")
        self.assertEqual(len({view.recent(str(self.d))["note"], zero["note"], "記録なし"}), 3)

    def test_newest_twenty_first(self):
        text = self.queue(["Q1 甲"])
        for n in range(100, 125):
            new = queue([f"Q{n} 新"])
            EV.record(self.d, text, new, "edit")
            text = new
        rows = view.recent(str(self.d))["rows"]
        self.assertEqual(len(rows), 20)
        self.assertIn("Q124", rows[0]["text"])
        self.assertEqual(rows[0]["by"], "queue-edit")

    def test_values_in_the_record_cannot_inject(self):
        self.log.parent.mkdir(parents=True)
        bad = "<script>alert(1)</script>"
        rows = [{"at": bad, "by": bad, "added": [bad], "item": bad}, {"at": "2026-01-02 03:04:05", "by": "finish", "item": bad, "added": [bad, "Q7"]},
                {"by": "edit", "added": 5}, [1], {"at": "2026-01-02 03:04:05", "by": bad, "added": ["Q6"]}]
        self.log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        got = view.recent(str(self.d))
        self.assertNotIn("<script", json.dumps(got))
        self.assertIn("Q7", got["rows"][-1]["text"])
        self.assertNotIn("<b>", view.html_of({"rows": [{"at": "<b>", "by": "<b>", "text": "<b>"}], "note": "<b>"}))

    def test_now_page_and_server(self):
        self.queue(["Q1 甲"])
        self.cli("queue-edit", "insert", "--top", "- Q? 新しい")
        snap = relay_now.snapshot(str(self.d))
        self.assertIn("Q50 を先頭に追加", snap["queue_events"]["rows"][0]["text"])
        self.assertIn("Q50 を先頭に追加", relay_serve.render_fallback_project_html("p", snap))
        (self.d / "dashboard.json").write_text(json.dumps({"title": "demo", "goal": "g", "scope": []}), encoding="utf-8")
        self.run_py(ROOT / "dashboard" / "build.py", "p")
        page = (self.d / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn('<div id="queue-events">', page)
        self.assertIn("Q50 を先頭に追加", page)
        self.assertIn("d.queue_events", page)

    def test_html_of_folds_after_five_rows(self):
        def row(n):
            return {"at": f"2026-01-02 03:04:{n:02d}", "by": "queue-edit", "text": f"Q{n} を追加"}

        zero = view.html_of({"rows": [], "note": "0 件"})
        self.assertIn("0 件", zero)
        self.assertNotIn("<ul>", zero)
        self.assertNotIn("<details", zero)

        five = view.html_of({"rows": [row(i) for i in range(5)], "note": ""})
        self.assertEqual(five.count("<li>"), 5)
        self.assertNotIn("<details", five)

        six = view.html_of({"rows": [row(i) for i in range(6)], "note": ""})
        head, tail = six.split('<details class="fold-more">', 1)
        self.assertEqual(head.count("<li>"), 5)
        self.assertIn("Q0 を追加", head)
        self.assertIn("Q4 を追加", head)
        self.assertNotIn("Q5 を追加", head)
        self.assertNotIn("<details open", six)
        self.assertTrue(tail.startswith("<summary>前の1件</summary><ul>"), tail)
        self.assertEqual(tail.count("<li>"), 1)
        self.assertIn("Q5 を追加", tail)

        twenty = view.html_of({"rows": [row(i) for i in range(20)], "note": "注意"})
        self.assertTrue(twenty.startswith("<p><small>注意</small></p><ul>"))
        self.assertIn('<details class="fold-more"><summary>前の15件</summary><ul>', twenty)
        self.assertEqual(twenty.count("<li>"), 20)

    def test_fold_in_build_serve_and_js_sync(self):
        text = self.queue(["Q1 甲"])
        for n in range(100, 108):
            new = queue([f"Q{n} 新"])
            EV.record(self.d, text, new, "edit")
            text = new
        snap = relay_now.snapshot(str(self.d))
        want = view.html_of(snap["queue_events"])
        self.assertIn('<details class="fold-more"><summary>前の3件</summary>', want)
        fallback = relay_serve.render_fallback_project_html("p", snap)
        self.assertIn(want, fallback)
        self.assertIn('details.fold-more[open]>summary::after{content:"を閉じる"}', fallback)
        (self.d / "dashboard.json").write_text(json.dumps({"title": "demo", "goal": "g", "scope": []}), encoding="utf-8")
        self.run_py(ROOT / "dashboard" / "build.py", "p")
        page = (self.d / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn(f'<div id="queue-events">{want}</div>', page)
        self.assertIn('details.fold-more[open]>summary::after{content:"を閉じる"}', page)

        node = shutil.which("node")
        if not node:
            self.skipTest("node がない")
        esc = page[page.index("function esc("):].split("\n", 1)[0]
        fn = page[page.index("let _eventsSig"):page.index("let _lastLoadNowAt")]
        js = esc + "\n" + fn + """
let det=null;
const el={_h:'',n:0,
  set innerHTML(v){this._h=v; this.n++; det=/<details\\b/.test(v)?{open:false}:null;},
  querySelector(s){return s==='details'?det:null;}};
const document={getElementById:id=>id==='queue-events'?el:null};
const cases=JSON.parse(require('fs').readFileSync(0,'utf8'));
const out={};
renderQueueEvents(cases.zero); out.zero=el._h;
renderQueueEvents(cases.five); out.five=el._h;
renderQueueEvents(cases.eight); out.eight=el._h;
const nBefore=el.n;
det.open=true;
renderQueueEvents(cases.eight);
out.sameNoRedraw=(el.n===nBefore && det.open===true);
renderQueueEvents(cases.nine);
out.keepOpen=(det.open===true && el._h.includes('<summary>前の4件</summary>'));
det.open=false;
renderQueueEvents(cases.ten);
out.keepClosed=(det.open===false && el._h.includes('<summary>前の5件</summary>'));
renderQueueEvents(cases.five);
out.shrinkNoDetails=(det===null && !el._h.includes('<details'));
console.log(JSON.stringify(out));"""
        def make_data(k):
            return {"state": "ok", "note": "" if k else "0 件",
                    "rows": [{"at": f"2026-01-02 03:04:{i:02d}", "by": "queue-edit", "text": f"Q{i} を追加"} for i in range(k)]}
        cases = {"zero": make_data(0), "five": make_data(5), "eight": snap["queue_events"], "nine": make_data(9), "ten": make_data(10)}
        r = subprocess.run([node, "-e", js], input=json.dumps(cases), capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual(got["zero"], view.html_of(cases["zero"]))
        self.assertEqual(got["five"], view.html_of(cases["five"]))
        self.assertEqual(got["eight"], want)
        self.assertTrue(got["sameNoRedraw"])
        self.assertTrue(got["keepOpen"])
        self.assertTrue(got["keepClosed"])
        self.assertTrue(got["shrinkNoDetails"])


if __name__ == "__main__":
    unittest.main()
