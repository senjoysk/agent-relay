#!/usr/bin/env python3
"""relay-ops select-item の依存の読み方のテスト。python3 tests/test_select_item.py で流す。"""
import json
import pathlib
import subprocess
import tempfile
import unittest

RELAY_OPS = pathlib.Path(__file__).resolve().parent.parent / "bin" / "relay-ops"


def select(d):
    out = subprocess.run(["python3", str(RELAY_OPS), "select-item", str(d), "0"],
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out)


class SelectItemDeps(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, todo, running=None):
        (self.d / "queue.md").write_text("次の番号：Q90\n\n## 次にやる\n" + "".join(f"- {l}\n" for l in todo) + "\n## 済んだもの\n", encoding="utf-8")
        if running:
            lane = self.d / "lanes" / "1"
            lane.mkdir(parents=True)
            (lane / "item").write_text(running + "\n", encoding="utf-8")
            (lane / "line").write_text(f"- {running} 動いている\n", encoding="utf-8")

    def test_joined_deps_wait_for_every_item(self):
        # 12/13：「Q252・Q261 のあと」の Q252 を依存と見ていなかった
        for sep in ["・", "、", " と ", ","]:
            with self.subTest(sep=sep):
                self.setUp()
                self.write([f"Q03 Q01{sep}Q02 のあと 何か", "Q04 ほか"], running="Q01")
                r = select(self.d)
                self.assertEqual(r.get("item"), "Q04", r)
                self.tearDown()

    def test_separate_deps(self):
        self.write(["Q03 Q01 のあと Q02 のあと 何か", "Q04 ほか"], running="Q01")
        self.assertEqual(select(self.d).get("item"), "Q04")

    def test_deps_done_then_picked(self):
        self.write(["Q03 Q01・Q02 のあと 何か", "Q04 ほか"])
        self.assertEqual(select(self.d).get("item"), "Q03")

    def test_stopped_dep_is_not_done(self):
        # 12/16：依存の Q01 が「止めたもの」にあるのに Q03 を配った
        (self.d / "queue.md").write_text("次の番号：Q90\n\n## 次にやる\n- Q03 Q01 のあと 何か\n- Q04 ほか\n\n## 止めたもの（人が見る）\n- Q01 止めた\n\n## 済んだもの\n- Q02 済み\n", encoding="utf-8")
        self.assertEqual(select(self.d).get("item"), "Q04")

    def test_done_dep_still_picked_with_stopped_section(self):
        (self.d / "queue.md").write_text("次の番号：Q90\n\n## 次にやる\n- Q03 Q02 のあと 何か\n\n## 止めたもの（人が見る）\n- Q01 止めた\n\n## 済んだもの\n- Q02 済み\n", encoding="utf-8")
        self.assertEqual(select(self.d).get("item"), "Q03")


if __name__ == "__main__":
    unittest.main()
