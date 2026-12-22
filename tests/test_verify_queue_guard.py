#!/usr/bin/env python3
"""queue の更新経路の整合性保護。python3 tests/test_verify_queue_guard.py で流す。"""
import os
import pathlib
import subprocess
import tempfile
import unittest
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY_OPS = ROOT / "bin" / "relay-ops"
UPKEEP = ROOT / "bin" / "memory-upkeep"

BASE = ["Q1577 調査", "Q1578 本体", "Q1586 [排他:All] Q1578 のあと 反映"]
NEW = "Q1760 前提その1\nQ1761 Q1760 のあと 前提その2\n"
NOTE = "Q1578 （前提）Q1760・Q1761 のあと\n"


class QueueGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        (self.d / "config").write_text('EXCLUSIVE_GROUPS="db"\n', encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def queue(self, todo, stopped=(), done=()):
        parts = ["次の番号：Q2000\n\n## 次にやる\n"] + [f"- {l}\n" for l in todo]
        parts += ["\n## 止めたもの（人が見る）\n"] + [f"- {l}\n" for l in stopped]
        parts += ["\n## 済んだもの\n"] + [f"- {l}\n" for l in done]
        (self.d / "queue.md").write_text("".join(parts), encoding="utf-8")

    def text(self):
        return (self.d / "queue.md").read_text(encoding="utf-8")

    def ids(self, heading):
        body = self.text().split(f"## {heading}", 1)[1].split("\n## ", 1)[0]
        return [l.split()[1] for l in body.splitlines() if l.startswith("- ")]

    def lane(self, n, item, **files):
        lane = self.d / "lanes" / str(n)
        lane.mkdir(parents=True, exist_ok=True)
        for name, body in {"item": item, "line": f"- {item}", "phase": "merged", "state": "CONTINUE", **files}.items():
            (lane / name.replace("_md", ".md")).write_text(body, encoding="utf-8")
        return lane

    def ops(self, *args):
        return subprocess.run(["python3", str(RELAY_OPS), *args], capture_output=True, text=True)

    def finish(self, kind="continue", item="Q1577", **files):
        files.setdefault("done_md", f"{item} 済み\n" if item != "inbox" else "")
        lane = self.lane(1, item, **files)
        r = self.ops("finish-lane", str(self.d), str(lane), kind)
        self.assertEqual(r.returncode, 0, r.stderr)
        warnings = lane / "warnings"
        return warnings.read_text(encoding="utf-8") if warnings.exists() else ""

    def rejected(self):
        return sorted((self.d / "rejected").glob("*.md")) if (self.d / "rejected").is_dir() else []

    def check_ok(self):
        r = self.ops("queue-check", str(self.d))
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_new_prerequisites_are_inserted_before_dependent(self):
        self.queue(BASE)
        warn = self.finish(new_md=NEW, notes_md=NOTE)
        self.assertEqual(self.ids("次にやる"), ["Q1760", "Q1761", "Q1578", "Q1586"], warn)
        self.assertEqual(self.ids("済んだもの"), ["Q1577"])
        self.assertIn("Q1760・Q1761 を Q1578 の直前", warn)
        self.assertEqual(self.rejected(), [])
        self.check_ok()

    def test_inbox_and_running_lane_are_kept(self):
        self.queue(["Q5 実行中"] + BASE[1:])
        self.lane(2, "Q5", phase="work")
        self.finish(item="inbox", new_md=NEW, notes_md=NOTE)
        self.assertEqual(self.ids("次にやる"), ["Q5", "Q1760", "Q1761", "Q1578", "Q1586"])

    def test_no_move_when_no_problem(self):
        self.queue(["Q1577 a", "Q1578 b", "Q9 c"])
        self.finish(new_md=NEW, notes_md=NOTE)
        self.assertEqual(self.ids("次にやる"), ["Q1578", "Q9", "Q1760", "Q1761"])

    def test_new_cycle_is_held_without_losing_anything(self):
        self.queue(BASE + ["Q9 独立"])
        warn = self.finish(new_md="Q1760 Q1578 のあと 前提\n", notes_md="Q1578 Q1760 のあと\nQ9 追記\n")
        self.assertIn("整合性の保留", warn)
        self.assertEqual(self.ids("次にやる"), ["Q1586", "Q9"])
        self.assertEqual(self.ids("止めたもの（人が見る）"), ["Q1578", "Q1760"])
        self.assertEqual(self.ids("済んだもの"), ["Q1577"])
        self.assertIn("Q9 独立 追記", self.text())
        self.assertIn("Q1578 Q1760 のあと", self.rejected()[0].read_text(encoding="utf-8"))
        self.assertIn("整合性の保留", (self.d / "handover").read_text(encoding="utf-8"))
        self.check_ok()

    def test_unsolvable_reverse_dependency_with_existing_item_is_held(self):
        self.queue(BASE + ["Q9 下の既存"])
        self.finish(notes_md="Q1578 Q9 のあと\n")
        self.assertEqual(self.ids("次にやる"), ["Q1586", "Q9"])
        self.assertEqual(self.ids("止めたもの（人が見る）"), ["Q1578"])
        self.check_ok()

    def test_duplicate_new_number_is_not_written_twice(self):
        self.queue(BASE)
        warn = self.finish(new_md="Q1586 別の依頼\n")
        self.assertIn("重複", warn)
        self.assertEqual(self.ids("次にやる"), ["Q1578", "Q1586"])
        self.assertEqual(self.ids("止めたもの（人が見る）"), [])
        self.assertIn("別の依頼", self.rejected()[0].read_text(encoding="utf-8"))

    def test_existing_problem_and_hold_do_not_block_updates(self):
        self.queue(["Q1577 a", "Q1 Q2 のあと", "Q2 Q1 のあと", "Q3 Q4 のあと"], stopped=["Q4 人の答え待ち"])
        warn = self.finish(new_md="Q50 無関係\nQ51 Q1 のあと 下流\nQ52 [排他:All] 仕切り\n")
        self.assertNotIn("整合性の保留", warn)
        self.assertEqual(self.ids("次にやる"), ["Q1", "Q2", "Q3", "Q50", "Q51", "Q52"])

    def test_approval_items_stay_pending(self):
        self.queue(BASE)
        self.finish(kind="approve_halt", new_md=NEW, notes_md=NOTE)
        self.assertEqual(self.ids("止めたもの（人が見る）"), ["Q1760", "Q1761"])
        self.assertEqual(self.ids("次にやる"), ["Q1578", "Q1586"])
        self.assertEqual(self.rejected(), [])

    def test_insert_rejects_and_keeps_line(self):
        self.queue(BASE)
        before = self.text()
        r = self.ops("queue-edit", str(self.d), "insert", "--top", "- Q? 独立の追加")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.queue(BASE)
        r = self.ops("queue-edit", str(self.d), "insert", "--top", "- Q? Q9999 のあと 未発行")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(self.text(), before)
        self.assertFalse((self.d / "queue.md.edit").exists())
        self.assertIn("未発行", self.rejected()[0].read_text(encoding="utf-8"))

    def test_edit_end_checks_merged_result(self):
        gap = [f"Q{n} 間" for n in range(10, 16)]
        self.queue(["Q1 a"] + gap + ["Q2 b"])
        self.assertEqual(self.ops("queue-edit", str(self.d), "begin").returncode, 0)
        edit = self.d / "queue.md.edit"
        edit.write_text(edit.read_text(encoding="utf-8").replace("- Q1 a", "- Q1 Q2 のあと a"), encoding="utf-8")
        # begin のあとの別の更新。単独ではどちらも正しいが、合わせると循環する
        self.queue(["Q1 a"] + gap + ["Q2 Q1 のあと b"])
        before = self.text()
        r = self.ops("queue-edit", str(self.d), "end")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("整合性の異常", r.stderr)
        self.assertEqual(self.text(), before)
        self.assertTrue(edit.exists())

    def test_held_path_is_checked_too(self):
        self.queue(["Q1 a", "Q2 b", "Q3 Q4 のあと", "Q4 d"])
        warn = self.finish(item="Q1", notes_md="Q3 [排他:All]\n")
        self.assertIn("整合性の保留", warn)
        self.assertEqual(self.ids("次にやる"), ["Q2", "Q4"])
        self.assertIn("反映していない追記：Q3 [排他:All]", self.text())
        self.check_ok()

    def test_replacement_cancel_is_held_with_new_items(self):
        self.queue(["Q1 a", "Q9 旧", "Q8 Q9 のあと", "Q7 [排他:All] Q8 のあと"])
        self.finish(item="Q1", new_md="Q50 Q8 のあと 置き換え\n", notes_md="Q9 取り消し\nQ8 Q50 のあと\n")
        self.assertNotIn("Q9", self.ids("済んだもの"))
        self.assertEqual(self.ids("次にやる"), ["Q7"])
        self.check_ok()

    def test_held_approval_items_keep_pending_mark(self):
        self.queue(BASE, stopped=["Q1760 既存"])
        self.finish(kind="approve_halt", new_md=NEW)
        self.assertIn("整合性の保留", (self.d / "handover").read_text(encoding="utf-8"))
        line = next(l for l in self.text().splitlines() if l.startswith("- Q1761"))
        self.assertIn("承認待ち", line)

    def test_memory_upkeep_refuses_duplicate_number(self):
        self.queue(["Q1 a"], done=["Q2000 済み"])
        index = self.d / "MEMORY.md"
        index.write_text("", encoding="utf-8")
        (self.d / "usage.tsv").write_text("h\nx\n", encoding="utf-8")
        (self.d / "memory-inventory.at").write_text("0\n")
        before = self.text()
        r = subprocess.run(["python3", str(UPKEEP), str(self.d), str(index), "5", "1"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("棚卸し", r.stdout)
        self.assertEqual(self.text(), before)
        self.assertEqual((self.d / "memory-inventory.at").read_text(), "0\n")


if __name__ == "__main__":
    unittest.main()
