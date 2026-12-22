#!/usr/bin/env python3
"""queue-optimize（queue の並べ替え最適化）のテスト。python3 tests/test_verify_queue_optimize.py で流す。"""
import contextlib
import fcntl
import importlib.machinery
import importlib.util
import io
import os
import pathlib
import random
import re
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # python3 -I でも読めるように
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
AGENT_RELAY = ROOT / "bin" / "agent-relay"


def load_ops():
    loader = importlib.machinery.SourceFileLoader("relay_ops_opt", str(ROOT / "bin" / "relay-ops"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


OPS = load_ops()
# 2レーンで今の順は3段（A,B / C / D）、C を先にすれば2段
CHAIN = ["- Q1 甲", "- Q2 乙", "- Q3 丙", "- Q4 Q3 のあと 丁"]


class QueueOptimize(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        self.d = self.home / "p"
        self.d.mkdir()
        self.config(2)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENT_RELAY_", "RELAY_"))}
        self.env["AGENT_RELAY_HOME"] = str(self.home)
        self.env["AGENT_RELAY_NOTIFIER_APP"] = str(quiet_notify.APP)

    def tearDown(self):
        self.tmp.cleanup()

    def config(self, lanes):
        (self.d / "config").write_text(f'REPO="{self.home}"\nLANES={lanes}\nEXCLUSIVE_GROUPS="db"\n', encoding="utf-8")

    def queue(self, todo, stopped=(), done=()):
        text = "".join(["次の番号：Q100\n\n## 次にやる\n"] + [l + "\n" for l in todo]
                       + ["\n## 止めたもの（人が見る）\n"] + [l + "\n" for l in stopped]
                       + ["\n## 済んだもの\n"] + [l + "\n" for l in done])
        (self.d / "queue.md").write_text(text, encoding="utf-8")
        return text

    def lane(self, n, item, hold=False):
        lane = self.d / "lanes" / str(n)
        lane.mkdir(parents=True, exist_ok=True)
        (lane / "item").write_text(item + "\n", encoding="utf-8")
        (lane / "line").write_text(f"- {item}\n", encoding="utf-8")
        if hold:
            (lane / "HOLD").write_text("", encoding="utf-8")

    def run_cli(self, *args):
        return subprocess.run([str(AGENT_RELAY), "p", "queue-optimize", *args],
                              capture_output=True, text=True, env=self.env)

    def text(self):
        return (self.d / "queue.md").read_text(encoding="utf-8")

    def todo(self):
        return self.text().split("## 次にやる\n")[1].split("\n## 止めたもの")[0].splitlines()

    def assert_unchanged(self, before, code, *args):
        r = self.run_cli(*(args or ["--apply"]))
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertEqual(self.text(), before)
        return r

    def test_preview_does_not_write_then_apply_does(self):
        before = self.queue(CHAIN, done=["- Q9 済み"])
        files = sorted(p.name for p in self.d.iterdir())
        for args in ([], ["--dry-run"]):
            r = self.run_cli(*args)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("同じ時間", r.stdout)
            self.assertIn("今の並び：3 段（平均の並列度 1.33・最大 2", r.stdout)
            self.assertIn("並べ替え後：2 段（平均の並列度 2.00・最大 2", r.stdout)
            self.assertIn("変更後の順：", r.stdout)
            self.assertNotIn("甲", r.stdout)
            self.assertEqual(self.text(), before)
            self.assertEqual(sorted(p.name for p in self.d.iterdir()), files)
        r = self.run_cli("--apply")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(self.todo()), sorted(CHAIN))
        self.assertLess(self.todo().index(CHAIN[2]), 2)
        self.assertEqual(self.text().split("## 止めたもの")[1], before.split("## 止めたもの")[1])
        after = self.text()
        self.assertIn("変えない", self.assert_unchanged(after, 0).stdout)

    def test_one_lane_and_bad_arguments(self):
        self.config(1)
        before = self.queue(CHAIN)
        self.assert_unchanged(before, 0)
        self.assert_unchanged(before, 2, "--force")
        self.assert_unchanged(before, 2, "--apply", "--dry-run")

    def test_boundaries_and_comments_are_not_crossed(self):
        for wall in ("- Q50 [排他:All] 反映", "- Q50 [仕切り] 反映", "- Q50 [要承認] 計画", "- Q50 [最後] まとめ",
                     "- inbox 答え", "<!-- ここから後半 -->", ""):
            with self.subTest(wall=wall):
                before = self.queue([CHAIN[0], CHAIN[1], wall, CHAIN[2], CHAIN[3]])
                self.assert_unchanged(before, 0)

    def test_improves_inside_segment_only(self):
        self.queue(["- Q50 [排他:All] 反映", *CHAIN, "- Q60 [最後] まとめ"])
        self.assertEqual(self.run_cli("--apply").returncode, 0)
        self.assertEqual((self.todo()[0], self.todo()[-1]), ("- Q50 [排他:All] 反映", "- Q60 [最後] まとめ"))
        self.assertLess(self.todo().index(CHAIN[2]), 3)

    def test_continuation_line_stays_with_its_item(self):
        self.queue([*CHAIN[:1], "  甲の続き", *CHAIN[1:]])
        self.assertEqual(self.run_cli("--apply").returncode, 0)
        self.assertEqual(self.todo()[:2], [CHAIN[0], "  甲の続き"])

    def test_notes_around_items_are_not_reattached(self):
        for todo in (["- Q1 甲", "- Q2 乙", "- Q3 丙", "", "  丙の続き", "- Q4 Q3 のあと"],
                     ["<!-- 次の行は急ぎ -->", "- Q1 甲", "- Q2 乙", "- Q3 丙", "- Q4 Q3 のあと"]):
            with self.subTest(todo=todo):
                before = self.queue(todo)
                r = self.run_cli("--apply")
                self.assertEqual(r.returncode, 0, r.stderr)
                after = self.todo()
                for n, line in enumerate(todo):
                    if line.startswith("<!--"):
                        self.assertEqual(after[n:n + 2], todo[n:n + 2])
                    if line.startswith("  "):
                        self.assertEqual(after[n - 2:n + 1], todo[n - 2:n + 1])

    def test_unnumbered_lines_with_same_first_word_are_all_counted(self):
        self.queue(["- 調査 A", "- 調査 B", "- 調査 C", *CHAIN])
        r = self.run_cli()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("今の並び：4 段（平均の並列度 1.75", r.stdout)

    def test_same_group_order_is_kept(self):
        before = self.queue(["- Q1 甲", "- Q2 乙", "- Q5 [排他:db] 前", "- Q3 [排他:db] 丙", "- Q4 Q3 のあと 丁"])
        r = self.run_cli("--apply")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotEqual(self.text(), before)
        self.assertLess(self.todo().index("- Q5 [排他:db] 前"), self.todo().index("- Q3 [排他:db] 丙"))

    def test_running_and_hold_lines_stay(self):
        for hold in (False, True):
            with self.subTest(hold=hold):
                self.config(3)
                self.lane(1, "Q7", hold)
                self.queue(["- Q7 実行中", *CHAIN])
                r = self.run_cli("--apply")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.todo()[0], "- Q7 実行中")
                self.assertNotEqual(self.todo()[1:], CHAIN)

    def test_stopped_dependency_keeps_reachability(self):
        self.queue([*CHAIN, "- Q5 Q8 のあと 保留待ち"], stopped=["- Q8 人の答え待ち"])
        r = self.run_cli("--apply")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2 段", r.stdout)
        self.assertEqual(sorted(self.todo()), sorted([*CHAIN, "- Q5 Q8 のあと 保留待ち"]))

    def test_contradiction_or_unknown_changes_nothing(self):
        for extra, code in (("- Q5 Q6 のあと", 1), ("- Q1 重複", 1), ("- Q5 [排他:nope] 不正", 1),
                            ("- Q5 Q500 のあと", 1), ("<!--\n- Q90 消した項目\n-->", 2)):
            with self.subTest(extra=extra):
                before = self.queue([*CHAIN, extra, *(["- Q6 Q5 のあと"] if "Q6" in extra else [])])
                r = self.assert_unchanged(before, code)
                self.assertNotIn("nope", r.stdout + r.stderr)

    def test_edit_in_progress_and_crlf_change_nothing(self):
        before = self.queue(CHAIN)
        (self.d / "queue.md.edit").write_text(before, encoding="utf-8")
        self.assert_unchanged(before, 3)
        (self.d / "queue.md.edit").rename(self.d / "old")
        (self.d / "queue.md").write_bytes(before.replace("\n", "\r\n").encode())
        raw = (self.d / "queue.md").read_bytes()
        self.assertEqual(self.run_cli("--apply").returncode, 2)
        self.assertEqual((self.d / "queue.md").read_bytes(), raw)

    def test_apply_waits_for_lock_and_recomputes_latest(self):
        self.queue(CHAIN)
        with open(self.d / "lock", "a") as lock:
            fcntl.lockf(lock, fcntl.LOCK_EX)
            p = subprocess.Popen([str(AGENT_RELAY), "p", "queue-optimize", "--apply"], env=self.env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(1.5)
            self.assertIsNone(p.poll(), "ロックを待たずに終わった")
            self.queue([*CHAIN, "- Q5 待つ間に足した"], done=["- Q9 待つ間に済んだ"])
            fcntl.lockf(lock, fcntl.LOCK_UN)
        out, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, out + err)
        self.assertEqual(sorted(self.todo()), sorted([*CHAIN, "- Q5 待つ間に足した"]))
        self.assertIn("待つ間に済んだ", self.text())

    def test_change_during_calculation_is_not_overwritten(self):
        def edit_queue():
            self.queue([*CHAIN, "- Q5 直接編集"])

        def take_lane():
            self.lane(1, "Q1")

        original = OPS.plan_optimize
        for change in (edit_queue, take_lane):
            with self.subTest(change=change.__name__):
                self.queue(CHAIN)

                def racing(*args):
                    result = original(*args)
                    change()
                    return result

                OPS.plan_optimize = racing
                try:
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        code = OPS.cmd_queue_optimize([str(self.d), "2", "--apply"])
                finally:
                    OPS.plan_optimize = original
                self.assertEqual(code, 3)
                self.assertIn(CHAIN[0] + "\n" + CHAIN[1], self.text())

    def test_verify_rejects_unsafe_reorders(self):
        todo = ["- Q1 [排他:db] 甲", "- Q2 [排他:db] 乙", "- Q3 丙", "- Q4 Q3 のあと", "- Q50 [排他:All]", "- Q6 後"]
        before = self.queue(todo)
        for order in ([1, 0, 2, 3, 4, 5], [0, 1, 3, 2, 4, 5], [0, 1, 2, 3, 5, 4], [0, 1, 2, 3, 4, 5]):
            with self.subTest(order=order):
                after = OPS._with_body(before, [todo[i] for i in order] + [""])
                self.assertTrue(OPS.verify_reorder(before, after, [], 2, {"db"}))
        self.assertTrue(OPS.verify_reorder(before, before.replace("甲", "変更"), [], 2, {"db"}))

    def test_random_queues_keep_invariants(self):
        rng = random.Random(100)
        improved = 0
        for case in range(40):
            todo = []
            for n in range(1, rng.randint(4, 8) + 1):
                tags = rng.choice(["", "", "", " [排他:db]", " [排他:All]" if n % 3 == 0 else ""])
                if n > 1 and rng.random() < 0.1:
                    tags += f" [排他:Q{rng.randint(1, n - 1)}]"
                dep = f" Q{rng.randint(1, n - 1)} のあと" if n > 1 and rng.random() < 0.45 else ""
                todo.append(f"- Q{n}{tags}{dep} 項目")
            lanes = rng.randint(2, 3)
            before = self.queue(todo)
            after, old, new, _ = OPS.plan_optimize(before, [], lanes, {"db"})
            if after is None:
                continue
            improved += 1
            with self.subTest(case=case, todo=todo):
                order = OPS.parse_todo_section(after)[2]
                lines = [l for _, l in order]
                self.assertEqual(sorted(lines), sorted(todo))
                self.assertLess(len(new[0][0]), len(old[0][0]))
                self.assertEqual(new[0][1], old[0][1])
                grouped = [l for l in todo if "[排他:db]" in l]
                self.assertEqual([l for l in lines if "[排他:db]" in l], grouped)
                for n, line in enumerate(todo):
                    if "[排他:All]" in line:
                        self.assertEqual((lines[n], sorted(lines[:n])), (line, sorted(todo[:n])))
                    for dep in re.findall(r"(Q\d+) のあと", line):
                        ids = [i for i, _ in order]
                        self.assertLess(ids.index(dep), ids.index(line.split()[1]))
        self.assertGreater(improved, 0)


if __name__ == "__main__":
    unittest.main()
