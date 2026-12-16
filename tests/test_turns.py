#!/usr/bin/env python3
"""読み方をまとめる common.md の指示と、ログ内訳スクリプト dashboard/turns.py のテスト。

python3 tests/test_turns.py で流す。
"""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMMON_MD = ROOT / "common.md"


class CommonReadingGuidanceTest(unittest.TestCase):
    def test_common_md_has_batched_reading_and_starting_point_guidance(self):
        text = COMMON_MD.read_text(encoding="utf-8")
        self.assertIn('echo "==', text)
        self.assertIn("1回の `Bash` にまとめる", text)
        self.assertIn("案件の決まり", text)
        self.assertIn("読み始める場所", text)
        self.assertIn("資料を最初から読み直さない", text)
        # new.md の行にも読み始める場所を添える指示があること
        new_md_lines = [l for l in text.splitlines() if "{LANE}/new.md" in l and "新しく見つかった区切り" in l]
        self.assertEqual(len(new_md_lines), 1)
        self.assertIn("読み始める場所", new_md_lines[0])


if __name__ == "__main__":
    unittest.main()
