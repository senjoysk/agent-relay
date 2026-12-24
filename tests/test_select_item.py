#!/usr/bin/env python3
"""relay-ops select-item の依存の読み方のテスト。python3 tests/test_select_item.py で流す。"""
import json
import pathlib
import subprocess
import tempfile
import unittest
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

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


class SelectItemExclusive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write_case(self, todo, groups=None, running=None, done=None, stopped=None):
        if groups is not None:
            (self.d / "config").write_text(f'EXCLUSIVE_GROUPS="{" ".join(groups)}"\n', encoding="utf-8")
        parts = ["次の番号：Q900\n", "\n## 次にやる\n"]
        parts.extend(f"- {l}\n" for l in todo)
        if stopped:
            parts.append("\n## 止めたもの（人が見る）\n")
            parts.extend(f"- {l}\n" for l in stopped)
        parts.append("\n## 済んだもの\n")
        if done:
            parts.extend(f"- {l}\n" for l in done)
        (self.d / "queue.md").write_text("".join(parts), encoding="utf-8")
        if running:
            for idx, r in enumerate(running, 1):
                lane = self.d / "lanes" / str(idx)
                lane.mkdir(parents=True, exist_ok=True)
                (lane / "item").write_text(r["item"] + "\n", encoding="utf-8")
                (lane / "line").write_text(r["line"] + "\n", encoding="utf-8")
                if r.get("phase"):
                    (lane / "phase").write_text(r["phase"] + "\n", encoding="utf-8")
                if r.get("waiting_merge"):
                    (lane / "waiting_merge").write_text("1\n", encoding="utf-8")

    def test_group_exclusive_skips_same_group_and_picks_unmarked(self):
        self.write_case(
            todo=[
                "Q01 [排他:マイグレーション] A",
                "Q02 [排他:マイグレーション] B",
                "Q03 C（印なし）",
            ],
            groups=["マイグレーション", "画面の枠"],
            running=[{"item": "Q01", "line": "- Q01 [排他:マイグレーション] A"}],
        )
        r = select(self.d)
        self.assertEqual(r.get("status"), "pick", r)
        self.assertEqual(r.get("item"), "Q03", r)

    def test_group_exclusive_preserves_order_when_upper_waits_on_dep(self):
        self.write_case(
            todo=[
                "Q01 [排他:マイグレーション] Q05 のあと A",
                "Q02 [排他:マイグレーション] B",
                "Q03 C（印なし）",
                "Q05 先行作業",
            ],
            groups=["マイグレーション"],
        )
        r = select(self.d)
        self.assertEqual(r.get("status"), "pick", r)
        self.assertEqual(r.get("item"), "Q03", r)

    def test_group_exclusive_waits_and_reports_exclusive_wait_when_no_other_runnable(self):
        self.write_case(
            todo=[
                "Q653 [排他:マイグレーション] A",
                "Q654 [排他:マイグレーション] B",
            ],
            groups=["マイグレーション"],
            running=[{"item": "Q653", "line": "- Q653 [排他:マイグレーション] A"}],
        )
        r = select(self.d)
        self.assertEqual(r.get("status"), "wait", r)
        ew = r.get("exclusive_wait")
        self.assertIsInstance(ew, dict, r)
        self.assertEqual(ew.get("item"), "Q654")
        self.assertEqual(ew.get("tag"), "[排他:マイグレーション]")
        self.assertEqual(ew.get("blocker"), "Q653")

    def test_multiple_exclusive_tags_on_one_line(self):
        self.write_case(
            todo=[
                "Q01 [排他:画面の枠] 枠の作業",
                "Q02 [排他:マイグレーション] [排他:画面の枠] 両方触る",
                "Q03 [排他:マイグレーション] マイグレだけ",
            ],
            groups=["マイグレーション", "画面の枠"],
            running=[{"item": "Q01", "line": "- Q01 [排他:画面の枠] 枠の作業"}],
        )
        # Q02 は画面の枠で待たされるが、Q02 がマイグレーションも持つため上の順序規則で Q03 も待つか確認：
        # Q02 が「次にやる」に残っているので同じグループ（マイグレーション）の Q03 も追い越さない
        r = select(self.d)
        self.assertEqual(r.get("status"), "wait", r)

        # 印なし Q04 があれば Q04 は配る
        self.write_case(
            todo=[
                "Q01 [排他:画面の枠] 枠の作業",
                "Q02 [排他:マイグレーション] [排他:画面の枠] 両方触る",
                "Q04 関係ない作業",
            ],
            groups=["マイグレーション", "画面の枠"],
            running=[{"item": "Q01", "line": "- Q01 [排他:画面の枠] 枠の作業"}],
        )
        r2 = select(self.d)
        self.assertEqual(r2.get("item"), "Q04", r2)

    def test_item_exclusive_bidirectional(self):
        # Q20 にだけ [排他:Q10] を書く
        todo = [
            "Q10 相手側（印なし）",
            "Q20 [排他:Q10] 書いた側",
            "Q30 ほか",
        ]
        # 1) Q10 が回っているとき Q20 は配らず Q30 を配る
        self.write_case(
            todo=todo,
            running=[{"item": "Q10", "line": "- Q10 相手側（印なし）"}],
        )
        self.assertEqual(select(self.d).get("item"), "Q30")

        # 2) Q20 が回っているとき Q10 は配らず Q30 を配る
        self.tearDown()
        self.setUp()
        self.write_case(
            todo=todo,
            running=[{"item": "Q20", "line": "- Q20 [排他:Q10] 書いた側"}],
        )
        self.assertEqual(select(self.d).get("item"), "Q30")

    def test_item_exclusive_allows_pick_when_target_is_done_or_stopped(self):
        self.write_case(
            todo=["Q20 [排他:Q10] 済みが相手", "Q21 [排他:Q11] 止めが相手"],
            done=["Q10 済み"],
            stopped=["Q11 止めた"],
        )
        self.assertEqual(select(self.d).get("item"), "Q20")

        self.tearDown()
        self.setUp()
        self.write_case(
            todo=["Q21 [排他:Q11] 止めが相手"],
            stopped=["Q11 止めた"],
        )
        r = select(self.d)
        self.assertEqual(r.get("item"), "Q21", r)
        self.assertFalse(r.get("invalid_exclusive"), r)

    def test_stopped_item_does_not_block_same_group(self):
        self.write_case(
            todo=["Q02 [排他:マイグレーション] 次"],
            groups=["マイグレーション"],
            stopped=["Q01 [排他:マイグレーション] 止めた"],
        )
        self.assertEqual(select(self.d).get("item"), "Q02")

    def test_unknown_group_and_unknown_q_not_picked_and_reported(self):
        self.write_case(
            todo=[
                "Q01 [排他:存在しない名前] タイポ",
                "Q02 [排他:Q999] ない番号",
                "Q03 正常な項目",
            ],
            groups=["マイグレーション"],
        )
        r = select(self.d)
        self.assertEqual(r.get("status"), "pick", r)
        self.assertEqual(r.get("item"), "Q03", r)
        inv = r.get("invalid_exclusive") or []
        self.assertEqual(len(inv), 2, r)
        self.assertEqual({x["item"] for x in inv}, {"Q01", "Q02"})

    def test_only_invalid_exclusive_becomes_blocked_with_report(self):
        self.write_case(
            todo=["Q01 [排他:存在しない名前] タイポ"],
            groups=["マイグレーション"],
        )
        r = select(self.d)
        self.assertEqual(r.get("status"), "blocked", r)
        inv = r.get("invalid_exclusive") or []
        self.assertEqual(len(inv), 1, r)
        self.assertEqual(inv[0]["item"], "Q01")

    def test_malformed_unclosed_mixed_or_spaced_exclusive_tags_are_not_picked(self):
        self.write_case(
            todo=[
                "Q01 [排他:マイグレーション 閉じ忘れ",
                "Q02 [排他:マイグレーション］ 混在括弧1",
                "Q03 ［排他:マイグレーション] 混在括弧2",
                "Q04 [ 排他:マイグレーション] 先頭空白",
                "Q05 排他制御の説明だけでタグなし",
            ],
            groups=["マイグレーション"],
        )
        r = select(self.d)
        self.assertEqual(r.get("status"), "pick", r)
        self.assertEqual(r.get("item"), "Q05", r)
        inv = r.get("invalid_exclusive") or []
        self.assertEqual({x["item"] for x in inv}, {"Q01", "Q02", "Q03", "Q04"}, r)

    def test_barrier_behavior_unchanged(self):
        # [仕切り] と [排他:All] の両方が同じ仕切りとして動く（EXCLUSIVE_GROUPS なしでも All は使える）
        for tag in ("[仕切り]", "[排他:All]"):
            with self.subTest(tag=tag):
                self.tearDown()
                self.setUp()
                self.write_case(
                    todo=[
                        "Q01 稼働中",
                        f"Q02 {tag} 仕切り",
                        "Q03 下の項目",
                    ],
                    running=[{"item": "Q01", "line": "- Q01 稼働中"}],
                )
                r = select(self.d)
                self.assertEqual(r.get("status"), "wait", r)
                self.assertEqual(r.get("barrier_item"), "Q02", r)
                self.assertEqual(r.get("blocked_runnable"), 1, r)

                # 稼働中がなければ配る
                self.tearDown()
                self.setUp()
                self.write_case(todo=[f"Q02 {tag} 仕切り", "Q03 下の項目"])
                r2 = select(self.d)
                self.assertEqual(r2.get("status"), "pick", r2)
                self.assertEqual(r2.get("item"), "Q02", r2)
                self.assertTrue(r2.get("is_barrier"), r2)

                # 稼働中が [排他:All] / [仕切り] のときは下を一切配らない
                self.tearDown()
                self.setUp()
                self.write_case(
                    todo=[f"Q02 {tag} 仕切り", "Q03 下の項目"],
                    running=[{"item": "Q02", "line": f"- Q02 {tag} 仕切り"}],
                )
                r3 = select(self.d)
                self.assertEqual(r3.get("status"), "wait", r3)
                self.assertEqual(r3.get("reason"), "barrier_running", r3)

    def test_exclusive_all_with_group_is_treated_as_all_and_works_with_or_without_config(self):
        # EXCLUSIVE_GROUPS に All があってもなくてもエラーにならず、[排他:All] + [排他:マイグレーション] は All 扱い
        for groups in (["マイグレーション"], ["All", "マイグレーション"]):
            with self.subTest(groups=groups):
                self.tearDown()
                self.setUp()
                self.write_case(
                    todo=[
                        "Q01 無印の稼働中",
                        "Q02 [排他:All] [排他:マイグレーション] 両方付き",
                        "Q03 無印の待機",
                    ],
                    groups=groups,
                    running=[{"item": "Q01", "line": "- Q01 無印の稼働中"}],
                )
                r = select(self.d)
                self.assertEqual(r.get("status"), "wait", r)
                self.assertEqual(r.get("barrier_item"), "Q02", r)
                self.assertEqual(r.get("blocked_runnable"), 1, r)
                self.assertFalse(r.get("invalid_exclusive"), r)

    def test_inbox_item_has_exclusive_all_tag(self):
        self.write_case(todo=["Q01 通常項目"])
        out = subprocess.run(
            ["python3", str(RELAY_OPS), "select-item", str(self.d), "1"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        r = json.loads(out)
        self.assertEqual(r.get("status"), "pick", r)
        self.assertEqual(r.get("item"), "inbox", r)
        self.assertTrue(r.get("is_barrier"), r)
        self.assertIn("[排他:All]", r.get("line", ""), r)

    def test_inbox_overlaps_work_but_blocks_new_dispatch(self):
        def pick():
            return json.loads(subprocess.check_output(
                [sys.executable, str(RELAY_OPS), "select-item", str(self.d), "1"]))

        self.write_case(["Q01 通常", "Q02 次"], running=[{"item": "Q01", "line": "- Q01 通常"}])
        r = pick()
        self.assertEqual(r["item"], "inbox")
        self.assertIn("[排他:All]", r["line"])
        self.assertIn("Q01", r["line"])
        self.assertTrue(r["is_barrier"])
        lane = self.d / "lanes" / "1"
        (lane / "phase").write_text("held")
        self.assertEqual(pick()["status"], "wait")
        (lane / "phase").write_text("work")
        (lane / "line").write_text("- Q01 [排他:All] 通常")
        self.assertEqual(pick()["status"], "wait")
        (lane / "item").write_text("inbox")
        (lane / "line").write_text(r["line"])
        self.assertEqual(pick()["status"], "wait")
        self.assertEqual(select(self.d)["status"], "wait")

    def test_common_md_scopes_answer_exclusivity(self):
        common = (RELAY_OPS.parent.parent / "common.md").read_text(encoding="utf-8")
        self.assertIn("先頭: - Q40 #236", common)
        self.assertIn("先頭: - Q40 [排他:All]", common)
        self.assertIn("迷ったら `[排他:All]`", common)
        self.assertNotIn("[仕切り]", common)

    def test_fixing_and_waiting_merge_lanes_count_as_running_for_exclusive(self):
        # 起こし直し中（phase=fixing）
        self.write_case(
            todo=[
                "Q01 [排他:マイグレーション] 起こし直し中",
                "Q02 [排他:マイグレーション] 同じグループ",
                "Q03 [排他:Q01] Q01 と排他",
                "Q04 印なし",
            ],
            groups=["マイグレーション"],
            running=[{"item": "Q01", "line": "- Q01 [排他:マイグレーション] 起こし直し中", "phase": "fixing"}],
        )
        self.assertEqual(select(self.d).get("item"), "Q04")

        # 取り込み待ち（waiting_merge）
        self.tearDown()
        self.setUp()
        self.write_case(
            todo=[
                "Q01 [排他:マイグレーション] 取り込み待ち",
                "Q02 [排他:マイグレーション] 同じグループ",
                "Q03 [排他:Q01] Q01 と排他",
                "Q04 印なし",
            ],
            groups=["マイグレーション"],
            running=[{"item": "Q01", "line": "- Q01 [排他:マイグレーション] 取り込み待ち", "phase": "merging", "waiting_merge": True}],
        )
        self.assertEqual(select(self.d).get("item"), "Q04")


if __name__ == "__main__":
    unittest.main()
