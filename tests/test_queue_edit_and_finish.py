#!/usr/bin/env python3
"""queue-edit と finish-lane の組み合わせで、済んだ項目だけが移りほかの行が動かないことを保証するテスト。

python3 tests/test_queue_edit_and_finish.py で流す。
"""
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

# レーン内（agent-relay 配下）で流すと親の AGENT_RELAY_*・RELAY_NAME/LANE/TMP/REVIEW_EXTERNAL が子の agent-relay に漏れる（Q32・Q44）。
# テストは必要な値を自分で与えるので、読み込み時に取り除く。
for _k in [k for k in os.environ if k.startswith("AGENT_RELAY_") or k in ("RELAY_NAME", "RELAY_LANE", "RELAY_TMP", "RELAY_REVIEW_EXTERNAL")]:
    del os.environ[_k]
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # python3 -I でも読めるように
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY = ROOT / "bin" / "agent-relay"
RELAY_OPS = ROOT / "bin" / "relay-ops"


def run_git(repo, *args):
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


def init_repo(path):
    path.mkdir(parents=True)
    run_git(path, "init", "-b", "main")
    run_git(path, "config", "user.name", "Test User")
    run_git(path, "config", "user.email", "test@example.com")
    (path / "README.md").write_text("init\n", encoding="utf-8")
    run_git(path, "add", "README.md")
    run_git(path, "commit", "-m", "init")


def parse_sections(text):
    """queue.md のセクションごとの箇条書き行を返す。"""
    sections = {}
    cur = None
    for line in text.splitlines():
        if line.startswith("## "):
            cur = line[3:].strip()
            sections.setdefault(cur, [])
        elif cur is not None and line.startswith("- "):
            sections[cur].append(line)
    return sections


def wait_file(path, timeout=20):
    deadline = time.time() + timeout
    while not path.exists():
        if time.time() > deadline:
            raise AssertionError(f"timed out waiting for {path}")
        time.sleep(0.05)


def wait_until(pred, timeout=20, msg="condition not met"):
    deadline = time.time() + timeout
    while not pred():
        if time.time() > deadline:
            raise AssertionError(f"timed out: {msg}")
        time.sleep(0.05)


STUB_CLAUDE = """#!/usr/bin/env python3
import json
import os
import pathlib
import re
import subprocess
import sys
import time

args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
lane_dir = pathlib.Path(re.search(r"レーンのフォルダ：([^（\\n]+)", prompt).group(1).strip())
item = re.search(r"^- 項目：(?:-\\s+)?([A-Z]+\\d+)", prompt, re.M).group(1)
sync_dir = pathlib.Path(os.environ["TEST_SYNC_DIR"])

(sync_dir / f"started_{item}").write_text(str(lane_dir), encoding="utf-8")

release = sync_dir / f"release_{item}"
deadline = time.time() + 25
while not release.exists():
    if time.time() > deadline:
        raise RuntimeError(f"timed out waiting release for {item}")
    time.sleep(0.05)

f = pathlib.Path.cwd() / f"{item}.txt"
f.write_text(item + "\\n", encoding="utf-8")
env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
subprocess.run(["git", "add", f.name], env=env, check=True)
subprocess.run(["git", "commit", "-m", f"commit {item}"], env=env, check=True)

(lane_dir / "done.md").write_text(f"- {item} 資料だけ：{item} の要約\\n", encoding="utf-8")
(lane_dir / "state").write_text("CONTINUE\\n", encoding="utf-8")

print(json.dumps({"type": "system", "subtype": "init", "session_id": f"sess-{item}"}))
print(json.dumps({
    "type": "result",
    "subtype": "success",
    "duration_ms": 100,
    "total_cost_usd": 0.01,
    "usage": {"input_tokens": 10, "output_tokens": 5},
    "num_turns": 1,
    "result": f"done {item}",
}))
"""


class FinishLaneIsolationTest(unittest.TestCase):
    def test_finish_lane_moves_only_finished_item_leaving_adjacent_lines(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            queue = d / "queue.md"
            queue.write_text(
                "次の番号：Q90\n\n"
                "## 次にやる\n"
                "- Q82 似た接頭辞の項目\n"
                "- Q827 回っていた項目A\n"
                "- Q838 [仕切り] 監督がすぐ下に足した項目B\n"
                "- Q828 次の項目\n\n"
                "## 済んだもの\n"
                "- Q800 前の済み\n",
                encoding="utf-8",
            )
            lane = d / "lanes" / "1"
            lane.mkdir(parents=True)
            (lane / "item").write_text("Q827\n", encoding="utf-8")
            (lane / "phase").write_text("merged\n", encoding="utf-8")
            (lane / "state").write_text("CONTINUE\n", encoding="utf-8")
            (lane / "merged").write_text("712b7cdc\n", encoding="utf-8")
            (lane / "done.md").write_text("- Q827 資料だけ：要約\n", encoding="utf-8")

            subprocess.run(
                ["python3", str(RELAY_OPS), "finish-lane", str(d), str(lane), "continue"],
                check=True,
                capture_output=True,
                text=True,
            )

            secs = parse_sections(queue.read_text(encoding="utf-8"))
            self.assertEqual(
                secs["次にやる"],
                [
                    "- Q82 似た接頭辞の項目",
                    "- Q838 [仕切り] 監督がすぐ下に足した項目B",
                    "- Q828 次の項目",
                ],
            )
            self.assertEqual(
                secs["済んだもの"],
                [
                    "- Q827 資料だけ：要約（712b7cdc）",
                    "- Q800 前の済み",
                ],
            )

    def test_finish_lane_does_not_match_prefix_id(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            queue = d / "queue.md"
            queue.write_text(
                "次の番号：Q90\n\n"
                "## 次にやる\n"
                "- Q827 先に並んでいる長い番号\n"
                "- Q82 短い番号の項目\n"
                "- Q838 すぐ下の項目\n\n"
                "## 済んだもの\n",
                encoding="utf-8",
            )
            lane = d / "lanes" / "1"
            lane.mkdir(parents=True)
            (lane / "item").write_text("Q82\n", encoding="utf-8")
            (lane / "phase").write_text("merged\n", encoding="utf-8")
            (lane / "state").write_text("CONTINUE\n", encoding="utf-8")
            (lane / "done.md").write_text("- Q82 済んだ\n", encoding="utf-8")

            subprocess.run(
                ["python3", str(RELAY_OPS), "finish-lane", str(d), str(lane), "continue"],
                check=True,
                capture_output=True,
                text=True,
            )

            secs = parse_sections(queue.read_text(encoding="utf-8"))
            self.assertEqual(
                secs["次にやる"],
                [
                    "- Q827 先に並んでいる長い番号",
                    "- Q838 すぐ下の項目",
                ],
            )
            self.assertEqual(secs["済んだもの"], ["- Q82 済んだ"])


class QueueEditWithRunningLaneTest(unittest.TestCase):
    def _setup(self, base, items, lanes=2):
        home = base / "relay-home"
        repo = base / "repo"
        sync_dir = base / "sync"
        sync_dir.mkdir()
        init_repo(repo)

        proj_dir = home / "proj"
        proj_dir.mkdir(parents=True)
        (proj_dir / "config").write_text(
            f'REPO="{repo}"\nMODEL=sonnet\nLANES={lanes}\n',
            encoding="utf-8",
        )
        todo = "\n".join(f"- {it}" for it in items)
        (proj_dir / "queue.md").write_text(
            f"次の番号：Q90\n\n## 次にやる\n{todo}\n\n## 済んだもの\n- Q00 既存の済み\n",
            encoding="utf-8",
        )
        stub = base / "fake-claude"
        stub.write_text(STUB_CLAUDE, encoding="utf-8")
        stub.chmod(0o755)
        env = dict(
            os.environ,
            AGENT_RELAY_HOME=str(home),
            CLAUDE_BIN=str(stub),
            POLL_INTERVAL="1",
            BACKOFF_SEC="1",
            MAX_FAILS="1",
            TEST_SYNC_DIR=str(sync_dir),
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
        )
        return proj_dir, sync_dir, env

    def _insert_in_todo(self, edit_path, anchor_prefix, new_line, above=False):
        lines = edit_path.read_text(encoding="utf-8").splitlines(keepends=True)
        in_todo = False
        inserted = False
        out = []
        for line in lines:
            if line.startswith("## "):
                in_todo = line.strip() == "## 次にやる"
            if in_todo and not inserted and line.startswith(anchor_prefix):
                if above:
                    out.append(new_line + "\n")
                    out.append(line)
                else:
                    out.append(line)
                    out.append(new_line + "\n")
                inserted = True
            else:
                out.append(line)
        self.assertTrue(inserted, f"anchor not found in 次にやる: {anchor_prefix}")
        edit_path.write_text("".join(out), encoding="utf-8")

    def test_insert_below_running_item_then_finish_keeps_new_item_in_todo(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            proj_dir, sync_dir, env = self._setup(
                base, ["Q01 項目A", "Q02 項目A2", "Q03 項目C"], lanes=2
            )
            out_path = base / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen(
                    [str(RELAY), "proj", "2"], env=env, stdout=fo, stderr=subprocess.STDOUT
                )
                try:
                    wait_file(sync_dir / "started_Q01")
                    wait_file(sync_dir / "started_Q02")

                    r_begin = subprocess.run(
                        [str(RELAY), "proj", "queue-edit", "begin"],
                        env=env, check=True, capture_output=True, text=True,
                    )
                    self.assertIn("queue.md.edit", r_begin.stdout)

                    self._insert_in_todo(
                        proj_dir / "queue.md.edit",
                        "- Q01 ",
                        "- Q99 [仕切り] 監督がすぐ下に足した項目B",
                        above=False,
                    )
                    r_end = subprocess.run(
                        [str(RELAY), "proj", "queue-edit", "end"],
                        env=env, check=True, capture_output=True, text=True,
                    )
                    self.assertEqual(r_end.stdout.strip(), "queue.md を更新した")

                    (sync_dir / "release_Q01").write_text("1", encoding="utf-8")
                    wait_until(
                        lambda: "- Q01 資料だけ" in (proj_dir / "queue.md").read_text(encoding="utf-8"),
                        msg="Q01 finish",
                    )

                    secs_mid = parse_sections((proj_dir / "queue.md").read_text(encoding="utf-8"))
                    self.assertEqual(
                        secs_mid["次にやる"],
                        [
                            "- Q99 [仕切り] 監督がすぐ下に足した項目B",
                            "- Q02 項目A2",
                            "- Q03 項目C",
                        ],
                    )
                    self.assertEqual(len(secs_mid["済んだもの"]), 2)
                    self.assertTrue(secs_mid["済んだもの"][0].startswith("- Q01 資料だけ：Q01 の要約（"))
                    self.assertEqual(secs_mid["済んだもの"][1], "- Q00 既存の済み")

                    (sync_dir / "release_Q02").write_text("1", encoding="utf-8")
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)

            self.assertEqual(rc, 0, out_path.read_text(encoding="utf-8", errors="replace"))
            secs_final = parse_sections((proj_dir / "queue.md").read_text(encoding="utf-8"))
            self.assertEqual(
                secs_final["次にやる"],
                [
                    "- Q99 [仕切り] 監督がすぐ下に足した項目B",
                    "- Q03 項目C",
                ],
            )
            self.assertEqual(len(secs_final["済んだもの"]), 3)
            self.assertTrue(secs_final["済んだもの"][0].startswith("- Q02 資料だけ：Q02 の要約（"))
            self.assertTrue(secs_final["済んだもの"][1].startswith("- Q01 資料だけ：Q01 の要約（"))
            self.assertEqual(secs_final["済んだもの"][2], "- Q00 既存の済み")

    def test_insert_above_running_item_then_finish_keeps_new_item_in_todo(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            proj_dir, sync_dir, env = self._setup(base, ["Q01 項目A", "Q02 項目C"], lanes=1)
            out_path = base / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen(
                    [str(RELAY), "proj", "1"], env=env, stdout=fo, stderr=subprocess.STDOUT
                )
                try:
                    wait_file(sync_dir / "started_Q01")
                    subprocess.run(
                        [str(RELAY), "proj", "queue-edit", "begin"],
                        env=env, check=True, capture_output=True, text=True,
                    )
                    self._insert_in_todo(
                        proj_dir / "queue.md.edit",
                        "- Q01 ",
                        "- Q99 [仕切り] 監督がすぐ上に足した項目B",
                        above=True,
                    )
                    r_end = subprocess.run(
                        [str(RELAY), "proj", "queue-edit", "end"],
                        env=env, check=True, capture_output=True, text=True,
                    )
                    self.assertEqual(r_end.stdout.strip(), "queue.md を更新した")

                    (sync_dir / "release_Q01").write_text("1", encoding="utf-8")
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)

            self.assertEqual(rc, 0, out_path.read_text(encoding="utf-8", errors="replace"))
            secs = parse_sections((proj_dir / "queue.md").read_text(encoding="utf-8"))
            self.assertEqual(
                secs["次にやる"],
                ["- Q99 [仕切り] 監督がすぐ上に足した項目B", "- Q02 項目C"],
            )
            self.assertEqual(len(secs["済んだもの"]), 2)
            self.assertTrue(secs["済んだもの"][0].startswith("- Q01 資料だけ：Q01 の要約（"))

    def test_finish_between_begin_and_end_for_adjacent_insert_conflicts_safely(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            proj_dir, sync_dir, env = self._setup(base, ["Q01 項目A", "Q02 項目C"], lanes=1)
            out_path = base / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen(
                    [str(RELAY), "proj", "1"], env=env, stdout=fo, stderr=subprocess.STDOUT
                )
                try:
                    wait_file(sync_dir / "started_Q01")
                    subprocess.run(
                        [str(RELAY), "proj", "queue-edit", "begin"],
                        env=env, check=True, capture_output=True, text=True,
                    )
                    self._insert_in_todo(
                        proj_dir / "queue.md.edit",
                        "- Q01 ",
                        "- Q99 [仕切り] 監督がすぐ下に足した項目B",
                        above=False,
                    )

                    # Finish Q01 between begin and end
                    (sync_dir / "release_Q01").write_text("1", encoding="utf-8")
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)

            self.assertEqual(rc, 0, out_path.read_text(encoding="utf-8", errors="replace"))

            r_end = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "end"],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(r_end.returncode, 1)
            self.assertIn("衝突したため反映しなかった", r_end.stderr)
            self.assertTrue((proj_dir / "queue.md.edit").is_file())

            secs = parse_sections((proj_dir / "queue.md").read_text(encoding="utf-8"))
            self.assertEqual(secs["次にやる"], ["- Q02 項目C"])
            self.assertEqual(len(secs["済んだもの"]), 2)
            self.assertTrue(secs["済んだもの"][0].startswith("- Q01 資料だけ：Q01 の要約（"))
            self.assertEqual(secs["済んだもの"][1], "- Q00 既存の済み")

    def test_finish_between_begin_and_end_for_distant_insert_merges_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            proj_dir, sync_dir, env = self._setup(
                base, ["Q01 項目A", "Q02 項目C", "Q03 項目D", "Q04 項目E"], lanes=1
            )
            out_path = base / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen(
                    [str(RELAY), "proj", "1"], env=env, stdout=fo, stderr=subprocess.STDOUT
                )
                try:
                    wait_file(sync_dir / "started_Q01")
                    subprocess.run(
                        [str(RELAY), "proj", "queue-edit", "begin"],
                        env=env, check=True, capture_output=True, text=True,
                    )
                    self._insert_in_todo(
                        proj_dir / "queue.md.edit",
                        "- Q04 ",
                        "- Q99 [仕切り] 離れた行に足した項目B",
                        above=False,
                    )

                    (sync_dir / "release_Q01").write_text("1", encoding="utf-8")
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)

            self.assertEqual(rc, 0, out_path.read_text(encoding="utf-8", errors="replace"))

            r_end = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "end"],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(r_end.returncode, 0, r_end.stderr)
            self.assertIn("マージして queue.md を更新した", r_end.stdout)

            secs = parse_sections((proj_dir / "queue.md").read_text(encoding="utf-8"))
            self.assertEqual(
                secs["次にやる"],
                [
                    "- Q02 項目C",
                    "- Q03 項目D",
                    "- Q04 項目E",
                    "- Q99 [仕切り] 離れた行に足した項目B",
                ],
            )
            self.assertEqual(len(secs["済んだもの"]), 2)
            self.assertTrue(secs["済んだもの"][0].startswith("- Q01 資料だけ：Q01 の要約（"))


class FinishLaneExclusiveAllTest(unittest.TestCase):
    def test_new_md_legacy_barrier_warns_once_and_approval_gets_exclusive_all(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            (d / "queue.md").write_text(
                "次の番号：Q900\n\n"
                "## 次にやる\n"
                "- Q01 実行中の項目\n"
                "- Q02 [仕切り] 既存の仕切り項目\n\n"
                "## 済んだもの\n",
                encoding="utf-8",
            )
            lane = d / "lanes" / "1"
            lane.mkdir(parents=True)
            (lane / "item").write_text("Q01\n", encoding="utf-8")
            (lane / "phase").write_text("merged\n", encoding="utf-8")
            (lane / "state").write_text("CONTINUE\n", encoding="utf-8")
            (lane / "done.md").write_text("- Q01 完了\n", encoding="utf-8")
            (lane / "new.md").write_text(
                "- Q?1 [仕切り] 古い書き方の新項目\n"
                "- Q?2 [Opus] [要承認] 承認が必要な新項目\n",
                encoding="utf-8",
            )

            res = subprocess.run(
                ["python3", str(RELAY_OPS), "finish-lane", str(d), str(lane), "continue"],
                check=True,
                capture_output=True,
                text=True,
            )
            expected_warn = "Q900 に [仕切り] がある。今は [排他:All] と書く"
            warnings_text = (lane / "warnings").read_text(encoding="utf-8")
            self.assertEqual(warnings_text.count(expected_warn), 1, warnings_text)
            self.assertEqual(res.stderr.count(expected_warn), 1, res.stderr)
            # 既存 queue.md にあった Q02 については通知しない
            self.assertNotIn("Q02", warnings_text)

            secs = parse_sections((d / "queue.md").read_text(encoding="utf-8"))
            self.assertIn("- Q900 [仕切り] 古い書き方の新項目", secs["次にやる"])
            self.assertIn("- Q901 [Opus] [要承認] [排他:All] 承認が必要な新項目", secs["次にやる"])

    def test_memory_upkeep_inventory_item_has_exclusive_all(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            idx = d / "MEMORY.md"
            idx.write_text("# memory\n", encoding="utf-8")
            (d / "queue.md").write_text(
                "次の番号：Q50\n\n## 次にやる\n- Q01 既存\n\n## 済んだもの\n",
                encoding="utf-8",
            )
            (d / "usage.tsv").write_text("header\nrow1\nrow2\n", encoding="utf-8")
            (d / "memory-inventory.at").write_text("0\n", encoding="utf-8")

            upkeep = ROOT / "bin" / "memory-upkeep"
            res = subprocess.run(
                ["python3", str(upkeep), str(d), str(idx), "5", "2"],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("Q50", res.stdout)
            secs = parse_sections((d / "queue.md").read_text(encoding="utf-8"))
            top = secs["次にやる"][0]
            self.assertTrue(top.startswith("- Q50 "))
            self.assertIn("[要承認]", top)
            self.assertIn("[排他:All]", top)


class ApprovalPendingNewItemsTest(unittest.TestCase):
    def _run_finish(self, td, kind, new_md, *, item="Q1316", done_md="- Q1316 計画を書いた\n"):
        d = pathlib.Path(td)
        (d / "queue.md").write_text(
            "次の番号：Q1319\n\n"
            "## 次にやる\n"
            f"- {item} [要承認] [排他:All] 起動後の温めの計画を書く\n"
            "- Q1320 ほかの独立した項目\n\n"
            "## 済んだもの\n"
            "- Q1315 前の済み\n",
            encoding="utf-8",
        )
        lane = d / "lanes" / "1"
        lane.mkdir(parents=True)
        (lane / "item").write_text(f"{item}\n", encoding="utf-8")
        (lane / "phase").write_text("finished\n", encoding="utf-8")
        if kind in ("approve_skip", "approve_halt"):
            (lane / "state").write_text(f"STOP: 要承認 {item} 計画を見てほしい\n", encoding="utf-8")
        else:
            (lane / "state").write_text("CONTINUE\n", encoding="utf-8")
        if done_md:
            (lane / "done.md").write_text(done_md, encoding="utf-8")
        (lane / "new.md").write_text(new_md, encoding="utf-8")

        res = subprocess.run(
            ["python3", str(RELAY_OPS), "finish-lane", str(d), str(lane), kind],
            check=True,
            capture_output=True,
            text=True,
        )
        secs = parse_sections((d / "queue.md").read_text(encoding="utf-8"))
        warnings_path = lane / "warnings"
        warnings_text = warnings_path.read_text(encoding="utf-8") if warnings_path.is_file() else ""
        return secs, warnings_text, res

    def test_approve_skip_puts_new_items_in_stopped_with_pending_note_and_warning(self):
        with tempfile.TemporaryDirectory() as td:
            secs, warnings_text, res = self._run_finish(
                td,
                "approve_skip",
                "- Q1317 実装する\n- Q1318 測り直し（Q1317 のあと）\n",
            )
            self.assertEqual(secs["次にやる"], ["- Q1320 ほかの独立した項目"])
            self.assertEqual(
                secs["止めたもの（人が見る）"],
                [
                    "- Q1317 実装する 【承認待ち：Q1316が足した。人が了承したら「次にやる」へ移す】",
                    "- Q1318 測り直し（Q1317 のあと） 【承認待ち：Q1316が足した。人が了承したら「次にやる」へ移す】",
                ],
            )
            expected_notice = "要承認 Q1316 が足した Q1317・Q1318 を承認待ちにした"
            self.assertIn(expected_notice, warnings_text)
            self.assertIn(expected_notice, res.stderr)

    def test_approve_halt_puts_new_items_and_top_prefixed_line_in_stopped(self):
        with tempfile.TemporaryDirectory() as td:
            secs, warnings_text, res = self._run_finish(
                td,
                "approve_halt",
                "先頭: - Q1317 先頭に置こうとした実装\n- Q?1 測り直し（Q1317 のあと）\n",
            )
            self.assertEqual(secs["次にやる"], ["- Q1320 ほかの独立した項目"])
            self.assertEqual(
                secs["止めたもの（人が見る）"],
                [
                    "- Q1317 先頭に置こうとした実装 【承認待ち：Q1316が足した。人が了承したら「次にやる」へ移す】",
                    "- Q1319 測り直し（Q1317 のあと） 【承認待ち：Q1316が足した。人が了承したら「次にやる」へ移す】",
                ],
            )
            expected_notice = "要承認 Q1316 が足した Q1317・Q1319 を承認待ちにした"
            self.assertIn(expected_notice, warnings_text)
            self.assertIn(expected_notice, res.stderr)

    def test_approve_skip_top_prefixed_line_also_goes_to_stopped(self):
        with tempfile.TemporaryDirectory() as td:
            secs, warnings_text, _ = self._run_finish(
                td,
                "approve_skip",
                "先頭：- Q1317 全角コロンの先頭指定\n",
            )
            self.assertEqual(secs["次にやる"], ["- Q1320 ほかの独立した項目"])
            self.assertEqual(
                secs["止めたもの（人が見る）"],
                [
                    "- Q1317 全角コロンの先頭指定 【承認待ち：Q1316が足した。人が了承したら「次にやる」へ移す】",
                ],
            )
            self.assertIn("要承認 Q1316 が足した Q1317 を承認待ちにした", warnings_text)

    def test_continue_still_inserts_new_items_into_todo(self):
        with tempfile.TemporaryDirectory() as td:
            secs, warnings_text, _ = self._run_finish(
                td,
                "continue",
                "先頭: - Q1317 先頭の新項目\n- Q1318 末尾の新項目\n",
            )
            self.assertEqual(
                secs["次にやる"],
                [
                    "- Q1317 先頭の新項目",
                    "- Q1320 ほかの独立した項目",
                    "- Q1318 末尾の新項目",
                ],
            )
            self.assertNotIn("止めたもの（人が見る）", secs)
            self.assertEqual(warnings_text, "")


class ApprovalLoopAndStopHandlingTest(unittest.TestCase):
    def _make_project(self, base, queue_text, stub_src, extra_env=None):
        home = base / "relay-home"
        repo = base / "repo"
        init_repo(repo)
        proj = home / "proj"
        proj.mkdir(parents=True)
        (proj / "config").write_text(
            f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\n',
            encoding="utf-8",
        )
        (proj / "queue.md").write_text(queue_text, encoding="utf-8")
        stub = base / "fake-claude"
        stub.write_text(stub_src, encoding="utf-8")
        stub.chmod(0o755)
        env = dict(
            os.environ,
            AGENT_RELAY_HOME=str(home),
            CLAUDE_BIN=str(stub),
            POLL_INTERVAL="1",
            BACKOFF_SEC="60",
            MAX_FAILS="2",
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
        )
        if extra_env:
            env.update(extra_env)
        return proj, repo, env

    def test_skip_on_stop_approval_does_not_dispatch_added_new_item(self):
        """要承認（SKIP_ON_STOP=1）が new.md に1行足しても、止めたものに入り次の区切りで配られないこと。"""
        stub = """#!/usr/bin/env python3
import json, os, pathlib, re, sys
args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
lane_dir = pathlib.Path(re.search(r"レーンのフォルダ：([^（\\n]+)", prompt).group(1).strip())
item = re.search(r"^- 項目：(?:-\\s+)?([A-Z]+\\d+)", prompt, re.M).group(1)
ran_file = pathlib.Path(os.environ["TEST_RAN_FILE"])
with ran_file.open("a", encoding="utf-8") as f:
    f.write(item + "\\n")
(lane_dir / "done.md").write_text(f"- {item} 計画だけ書いた\\n", encoding="utf-8")
(lane_dir / "new.md").write_text("- Q1317 実装する\\n", encoding="utf-8")
(lane_dir / "state").write_text(f"STOP: 要承認 {item} 計画を確認してほしい\\n", encoding="utf-8")
print(json.dumps({"type": "system", "subtype": "init", "session_id": f"sess-{item}"}))
print(json.dumps({"type": "result", "subtype": "success", "duration_ms": 50, "total_cost_usd": 0.01, "usage": {"input_tokens": 10, "output_tokens": 5}, "num_turns": 1, "result": "ok"}))
"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            ran_file = base / "ran.txt"
            queue_text = (
                "次の番号：Q1318\n\n"
                "## 次にやる\n"
                "- Q1316 [要承認] [排他:All] 計画を書くだけ\n\n"
                "## 済んだもの\n"
            )
            proj, _, env = self._make_project(
                base,
                queue_text,
                stub,
                extra_env={"SKIP_ON_STOP": "1", "TEST_RAN_FILE": str(ran_file)},
            )
            res = subprocess.run(
                [str(RELAY), "proj", "3"],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertEqual(ran_file.read_text(encoding="utf-8").splitlines(), ["Q1316"])
            self.assertIn("要承認 Q1316 が足した Q1317 を承認待ちにした", res.stdout + res.stderr)
            secs = parse_sections((proj / "queue.md").read_text(encoding="utf-8"))
            self.assertEqual(secs["次にやる"], [])
            self.assertEqual(
                secs["止めたもの（人が見る）"],
                ["- Q1317 実装する 【承認待ち：Q1316が足した。人が了承したら「次にやる」へ移す】"],
            )

    def test_stop_flag_with_exit_143_does_not_write_backoff(self):
        """止めの印があるときに区切りが 143（SIGTERM）で止まっても backoff を書かず exit 4 で止まること。"""
        stub = """#!/usr/bin/env python3
import os, pathlib, signal, time
sync_dir = pathlib.Path(os.environ["TEST_SYNC_DIR"])
(sync_dir / "claude_pid").write_text(str(os.getpid()), encoding="utf-8")
signal.signal(signal.SIGTERM, signal.SIG_DFL)
time.sleep(30)
"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            sync_dir = base / "sync"
            sync_dir.mkdir()
            queue_text = "次の番号：Q10\n\n## 次にやる\n- Q01 実行中項目\n\n## 済んだもの\n"
            proj, _, env = self._make_project(
                base, queue_text, stub, extra_env={"TEST_SYNC_DIR": str(sync_dir)}
            )
            out_path = base / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen(
                    [str(RELAY), "proj", "2"], env=env, stdout=fo, stderr=subprocess.STDOUT
                )
                try:
                    pid_file = sync_dir / "claude_pid"
                    wait_file(pid_file)
                    cpid = int(pid_file.read_text(encoding="utf-8").strip())
                    (proj / "stop").write_text("", encoding="utf-8")
                    os.kill(cpid, 15)
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)

            out = out_path.read_text(encoding="utf-8", errors="replace")
            self.assertEqual(rc, 4, out)
            self.assertFalse((proj / "backoff").exists(), f"backoff should not be written:\n{out}")
            self.assertIn("backoff は書かない", out)

    def test_exit_143_without_stop_flag_still_writes_backoff(self):
        """止めの印がないときの 143 では従来どおり backoff を書くこと。"""
        stub = """#!/usr/bin/env python3
import os, pathlib, sys
sync_dir = pathlib.Path(os.environ["TEST_SYNC_DIR"])
(sync_dir / "exited").write_text("1", encoding="utf-8")
sys.exit(143)
"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            sync_dir = base / "sync"
            sync_dir.mkdir()
            queue_text = "次の番号：Q10\n\n## 次にやる\n- Q01 落ちる項目\n\n## 済んだもの\n"
            proj, _, env = self._make_project(
                base,
                queue_text,
                stub,
                extra_env={"TEST_SYNC_DIR": str(sync_dir), "BACKOFF_SEC": "600"},
            )
            out_path = base / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen(
                    [str(RELAY), "proj", "2"], env=env, stdout=fo, stderr=subprocess.STDOUT
                )
                try:
                    wait_file(proj / "backoff")
                    (proj / "stop").write_text("", encoding="utf-8")
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)
            self.assertEqual(rc, 4)
            self.assertTrue((proj / "backoff").is_file())

    def test_startup_discards_stopped_lane_item_and_saves_dirty_worktree(self):
        """人が queue.md で止めたものへ移した途中項目（phase=work）は引き継がず、作業ツリー変更を relay/stopped に退避して片付けること。"""
        stub = """#!/usr/bin/env python3
import json, os, pathlib, re, sys
args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
lane_dir = pathlib.Path(re.search(r"レーンのフォルダ：([^（\\n]+)", prompt).group(1).strip())
item = re.search(r"^- 項目：(?:-\\s+)?([A-Z]+\\d+)", prompt, re.M).group(1)
ran_file = pathlib.Path(os.environ["TEST_RAN_FILE"])
with ran_file.open("a", encoding="utf-8") as f:
    f.write(item + "\\n")
(lane_dir / "done.md").write_text(f"- {item} 済んだ\\n", encoding="utf-8")
(lane_dir / "state").write_text("CONTINUE\\n", encoding="utf-8")
print(json.dumps({"type": "system", "subtype": "init", "session_id": f"sess-{item}"}))
print(json.dumps({"type": "result", "subtype": "success", "duration_ms": 50, "total_cost_usd": 0.01, "usage": {"input_tokens": 10, "output_tokens": 5}, "num_turns": 1, "result": "ok"}))
"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            ran_file = base / "ran.txt"
            queue_text = (
                "次の番号：Q1320\n\n"
                "## 次にやる\n"
                "- Q1319 次の別項目\n\n"
                "## 止めたもの（人が見る）\n"
                "- Q1317 人が止めた項目\n\n"
                "## 済んだもの\n"
            )
            proj, repo, env = self._make_project(
                base, queue_text, stub, extra_env={"TEST_RAN_FILE": str(ran_file)}
            )
            wt = pathlib.Path(f"{repo}-lanes") / "1"
            run_git(repo, "worktree", "add", "-B", "relay/lane1", str(wt), "main")
            (wt / "wip.txt").write_text("unsaved work\n", encoding="utf-8")

            lane = proj / "lanes" / "1"
            lane.mkdir(parents=True)
            (lane / "item").write_text("Q1317\n", encoding="utf-8")
            (lane / "line").write_text("- Q1317 人が止めた項目\n", encoding="utf-8")
            (lane / "phase").write_text("work\n", encoding="utf-8")

            res = subprocess.run(
                [str(RELAY), "proj", "1"],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertEqual(ran_file.read_text(encoding="utf-8").splitlines(), ["Q1319"])
            branches = run_git(repo, "branch", "--list", "relay/stopped/Q1317-*").stdout.strip()
            self.assertTrue(branches, f"expected relay/stopped/Q1317-* branch, output:\n{res.stdout + res.stderr}")
            self.assertFalse((wt / "wip.txt").exists())

    def test_startup_discards_stopped_lane_item_clean_worktree_without_branch(self):
        """作業ツリーに変更がない途中項目が「次にやる」から消えていれば、退避ブランチを作らずに片付けること。"""
        stub = """#!/usr/bin/env python3
import sys
sys.exit(99)
"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            queue_text = (
                "次の番号：Q1320\n\n"
                "## 次にやる\n\n"
                "## 止めたもの（人が見る）\n"
                "- Q1317 人が止めた項目\n\n"
                "## 済んだもの\n"
            )
            proj, repo, env = self._make_project(base, queue_text, stub)
            wt = pathlib.Path(f"{repo}-lanes") / "1"
            run_git(repo, "worktree", "add", "-B", "relay/lane1", str(wt), "main")

            lane = proj / "lanes" / "1"
            lane.mkdir(parents=True)
            (lane / "item").write_text("Q1317\n", encoding="utf-8")
            (lane / "line").write_text("- Q1317 人が止めた項目\n", encoding="utf-8")
            (lane / "phase").write_text("work\n", encoding="utf-8")

            res = subprocess.run(
                [str(RELAY), "proj", "1"],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertFalse((lane / "item").exists())
            branches = run_git(repo, "branch", "--list", "relay/stopped/*").stdout.strip()
            self.assertEqual(branches, "")


if __name__ == "__main__":
    unittest.main()
