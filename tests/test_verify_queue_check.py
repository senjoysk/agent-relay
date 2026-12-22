#!/usr/bin/env python3
"""queue-check（queue の整合性検査）のテスト。python3 tests/test_verify_queue_check.py で流す。"""
import json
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
AGENT_RELAY = ROOT / "bin" / "agent-relay"

# Q1577 完了後の実例
INCIDENT = [
    "Q1578 Q1760・Q1761 のあと 本体",
    "Q1586 [排他:All] Q1578 のあと 反映",
    "Q1760 前提その1",
    "Q1761 Q1760 のあと 前提その2",
]


class QueueCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        self.d = self.home / "p"
        self.d.mkdir()
        (self.d / "config").write_text('EXCLUSIVE_GROUPS="db ui"\n', encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def queue(self, todo, stopped=(), done=("Q1577 済み",), lanes=(), lane_tags=""):
        parts = ["次の番号：Q2000\n\n## 次にやる\n"] + [f"- {l}\n" for l in todo]
        parts += ["\n## 止めたもの（人が見る）\n"] + [f"- {l}\n" for l in stopped]
        parts += ["\n## 済んだもの\n"] + [f"- {l}\n" for l in done]
        (self.d / "queue.md").write_text("".join(parts), encoding="utf-8")
        for n, (item, hold) in enumerate(lanes, 1):
            lane = self.d / "lanes" / str(n)
            lane.mkdir(parents=True, exist_ok=True)
            (lane / "item").write_text(item + "\n", encoding="utf-8")
            (lane / "line").write_text(f"- {item} {lane_tags}\n", encoding="utf-8")
            if hold:
                (lane / "HOLD").write_text("", encoding="utf-8")

    def check(self):
        r = subprocess.run(["python3", str(RELAY_OPS), "queue-check", str(self.d), "--json"],
                           capture_output=True, text=True)
        res = json.loads(r.stdout)
        self.assertEqual(r.returncode, 0 if res["ok"] else 1, r.stderr)
        return res

    def types(self, res):
        return [i["type"] for i in res["issues"]]

    def assert_clean(self, res):
        self.assertEqual((res["ok"], res["complete"], res["issues"], res["held"]), (True, True, [], []), res)

    def test_incident_is_stuck_in_select_item_and_diagnosed(self):
        self.queue(INCIDENT)
        sel = json.loads(subprocess.run(["python3", str(RELAY_OPS), "select-item", str(self.d), "0"],
                                        check=True, capture_output=True, text=True).stdout)
        self.assertEqual(sel["status"], "blocked")
        res = self.check()
        self.assertEqual((res["ok"], res["complete"], res["order"]), (False, False, []))
        self.assertEqual(self.types(res), ["barrier_reverse_dependency"])
        issue = res["issues"][0]
        self.assertEqual(issue["items"], ["Q1578", "Q1586", "Q1760", "Q1761"])
        self.assertIn("Q1586", issue["cause"])
        self.assertIn("Q1760・Q1761 をこの順で Q1578 の直前へ", issue["fix"])

    def test_incident_fixed_order_has_no_issue(self):
        self.queue([INCIDENT[2], INCIDENT[3], INCIDENT[0], INCIDENT[1]])
        res = self.check()
        self.assert_clean(res)
        self.assertEqual(res["order"], ["Q1760", "Q1761", "Q1578", "Q1586"])

    def test_dependency_cycle_and_self(self):
        self.queue(["Q1 Q3 のあと", "Q2 Q1 のあと", "Q3 Q2 のあと", "Q4 Q4 のあと", "Q5 Q1 のあと"])
        res = self.check()
        self.assertEqual(self.types(res), ["dependency_cycle", "dependency_cycle", "blocked_by_issue"], res)
        self.assertEqual(res["issues"][0]["items"], ["Q1", "Q2", "Q3"])
        self.assertEqual(res["issues"][2]["items"], ["Q5"])

    def test_cycle_through_stopped_item(self):
        self.queue(["Q1 Q2 のあと"], stopped=["Q2 Q1 のあと"])
        self.assertEqual(self.types(self.check()), ["dependency_cycle"])

    def test_duplicates(self):
        self.queue(["Q1 a", "Q1 b", "Q2 c", "Q3 d"], stopped=["Q2 c"], done=["Q3 済み"])
        res = self.check()
        self.assertEqual([i["items"] for i in res["issues"]], [["Q1"], ["Q2"], ["Q3"]], res)
        self.assertEqual(set(self.types(res)), {"duplicate"})

    def test_missing_dependency(self):
        self.queue(["Q1 Q9999 のあと"])
        res = self.check()
        self.assertEqual((res["ok"], self.types(res)), (False, ["missing_dependency"]))
        self.queue(["Q1 Q5 のあと"])
        res = self.check()
        self.assertEqual((res["ok"], res["complete"], res["issues"][0]["severity"]), (True, True, "warning"))

    def test_hold_is_not_an_issue(self):
        self.queue(["Q2 Q1 のあと", "Q3 [排他:All] Q2 のあと", "Q4 ほか", "Q6 独立"],
                   stopped=["Q1 人の答え待ち"])
        res = self.check()
        self.assertEqual((res["ok"], res["complete"], res["issues"]), (True, False, []), res)
        self.assertEqual([h["item"] for h in res["held"]], ["Q2", "Q3", "Q4", "Q6"])
        self.assertIn("Q1", res["held"][0]["waiting_on"])
        self.assertIn("Q3", res["held"][2]["waiting_on"])

    def test_hold_does_not_hide_an_issue(self):
        self.queue(["Q8 Q1 のあと"] + INCIDENT, stopped=["Q1 待ち"])
        res = self.check()
        self.assertEqual(self.types(res), ["barrier_reverse_dependency"], res)
        self.assertEqual([h["item"] for h in res["held"]], ["Q8"])

    def test_transitive_reverse_dependency_over_barrier(self):
        self.queue(["Q1 Q4 のあと", "Q2 Q1 のあと", "Q3 [仕切り] Q2 のあと", "Q4 下"])
        res = self.check()
        self.assertEqual(self.types(res), ["barrier_reverse_dependency"])
        self.assertIn("Q4 をこの順で Q1 の直前へ", res["issues"][0]["fix"])

    def test_upper_item_may_wait_for_below_barrier_without_issue(self):
        # 仕切りが上の項目を待たなければ、上の項目が下を待っていても仕切りが先に配れる
        self.queue(["Q1 Q3 のあと", "Q2 [排他:All]", "Q3 下"])
        res = self.check()
        self.assert_clean(res)
        self.assertEqual(res["order"], ["Q2", "Q3", "Q1"])

    def test_group_order_reverse_has_no_unsafe_fix(self):
        self.queue(["Q1 [排他:db] Q2 のあと", "Q2 [排他:db]"])
        res = self.check()
        self.assertEqual(self.types(res), ["group_order_reverse_dependency"])
        self.assertIn("安全な並べ替え案はない", res["issues"][0]["fix"])

    def test_group_order_via_other_item(self):
        self.queue(["Q1 [排他:db] Q3 のあと", "Q2 [排他:db]", "Q3 Q2 のあと"])
        self.assertEqual(self.types(self.check()), ["group_order_reverse_dependency"])
        self.queue(["Q1 [排他:db]", "Q2 [排他:db] Q3 のあと", "Q3 [排他:ui]", "Q4 [排他:Q1]"])
        self.assert_clean(self.check())

    def test_last(self):
        self.queue(["Q1 [最後]", "Q2 ほか"])
        res = self.check()
        self.assert_clean(res)
        self.assertEqual(res["order"], ["Q2", "Q1"])
        self.queue(["Q1 [最後]", "Q2 Q1 のあと"])
        self.assertEqual(self.types(self.check()), ["last_conflict"])
        self.queue(["Q1 [最後]", "Q2 [最後]"])
        self.assertEqual(self.types(self.check()), ["last_conflict"])

    def test_invalid_tag(self):
        self.queue(["Q1 [排他:ない]", "Q2 Q1 のあと"])
        self.assertEqual(self.types(self.check()), ["invalid_tag", "blocked_by_issue"])

    def test_running_and_lane_hold(self):
        self.queue(INCIDENT[:2] + ["Q1760 前提"], lanes=[("Q1760", False), ("Q1761", False)])
        res = self.check()
        self.assert_clean(res)
        self.assertEqual(res["running"], ["Q1760", "Q1761"])
        self.queue(["Q1 a", "Q2 Q1 のあと"], lanes=[("Q1", True), ("Q1761", False)])
        res = self.check()
        self.assertEqual((res["ok"], res["complete"]), (True, False), res)
        self.assertEqual([h["item"] for h in res["held"]], ["Q1", "Q2"])

    def test_lane_hold_blocks_like_running(self):
        for todo, tags in [(["Q2 独立"], "[要承認]"), (["Q2 [排他:All]"], ""),
                           (["Q2 [最後]"], ""), (["Q2 [排他:db]"], "[排他:db]")]:
            with self.subTest(todo=todo, tags=tags):
                self.queue(todo, lanes=[("Q1", True)], lane_tags=tags)
                res = self.check()
                self.assertEqual((res["ok"], res["complete"], res["order"]), (True, False, []), res)
                self.assertIn("Q1", res["held"][1]["waiting_on"])

    def test_fix_never_crosses_another_barrier(self):
        self.queue(["Q1 Q4 のあと", "Q2 [要承認] 本番反映", "Q3 [排他:All] Q1 のあと", "Q4 下"])
        res = self.check()
        self.assertEqual(self.types(res), ["barrier_reverse_dependency"], res)
        self.assertIn("安全な並べ替え案はない", res["issues"][0]["fix"])

    def test_stopped_reason_is_not_a_dependency(self):
        self.queue(["Q1 独立"], stopped=["Q5 保留 【止めた理由：Q5 のあと再開】", "Q6 Q7 のあと", "Q7 Q6 のあと"])
        self.assert_clean(self.check())

    def test_unreadable_lane_is_not_an_issue_exit(self):
        self.queue(["Q1 a"], lanes=[("Q2", False)])
        (self.d / "lanes" / "1" / "line").write_bytes(b"\xff")
        r = subprocess.run(["python3", str(RELAY_OPS), "queue-check", str(self.d)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_cli_is_read_only(self):
        self.queue(INCIDENT)
        before = {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file()}
        names = sorted(self.home.rglob("*"))
        env = dict(os.environ, AGENT_RELAY_HOME=str(self.home))
        human = subprocess.run(["zsh", str(AGENT_RELAY), "p", "queue-check"], env=env, capture_output=True, text=True)
        self.assertEqual(human.returncode, 1, human.stderr)
        self.assertIn("異常あり", human.stdout)
        self.assertNotIn("本体", human.stdout)
        js = subprocess.run(["zsh", str(AGENT_RELAY), "p", "queue-check", "--json"], env=env, capture_output=True, text=True)
        self.assertFalse(json.loads(js.stdout)["ok"])
        self.assertEqual(names, sorted(self.home.rglob("*")))
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        (self.d / "queue.md").write_text("見出しなし\n", encoding="utf-8")
        bad = subprocess.run(["zsh", str(AGENT_RELAY), "p", "queue-check"], env=env, capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)


if __name__ == "__main__":
    unittest.main()
