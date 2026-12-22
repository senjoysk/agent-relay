#!/usr/bin/env python3
"""読み方をまとめる common.md の指示と、ログ内訳スクリプト dashboard/turns.py のテスト。

python3 tests/test_turns.py で流す。
"""
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

# レーン内（agent-relay 配下）で流すと親の AGENT_RELAY_*・RELAY_NAME/LANE/TMP/REVIEW_EXTERNAL が子の agent-relay に漏れる（Q32・Q44）。
# テストは必要な値を自分で与えるので、読み込み時に取り除く。
for _k in [k for k in os.environ if k.startswith("AGENT_RELAY_") or k in ("RELAY_NAME", "RELAY_LANE", "RELAY_TMP", "RELAY_REVIEW_EXTERNAL")]:
    del os.environ[_k]
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # python3 -I でも読めるように
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMMON_MD = ROOT / "common.md"
TURNS_PY = ROOT / "dashboard" / "turns.py"
RELAY = ROOT / "bin" / "agent-relay"
sys.path.insert(0, str(ROOT / "dashboard"))
import build as dashboard_build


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


class TurnsAnalysisTest(unittest.TestCase):
    def test_breaks_down_elapsed_tool_bg_wait_model_and_tool_categories(self):
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "20261216-100000-L1.jsonl"
            # Timeline (total 100.0s: 10:00:00 -> 10:01:40):
            # 00:00 -> 00:05 (5s): model thinking before first tool
            # 00:05 -> 00:07 (2s): Bash read (grep/sed)
            # 00:07 -> 00:10 (3s): model
            # 00:10 -> 00:13 (3s): parallel Read + Write (3s wall, not 6s)
            # 00:13 -> 00:15 (2s): model
            # 00:15 -> 00:25 (10s): Bash build (dotnet build)
            # 00:25 -> 00:27 (2s): model
            # 00:27 -> 00:39 (12s): Bash test (dotnet test)
            # 00:39 -> 00:40 (1s): model
            # 00:40 -> 00:42 (2s): Bash git (VAR=1 git commit)
            # 00:42 -> 00:44 (2s): model
            # 00:44 -> 00:44.5 (0.5s): Agent launched in background (counted in bg_wait_agent)
            # 00:44.5 -> 00:46 (1.5s): model says "待ちます" (turn ends)
            # 00:46 -> 01:16 (30s): waiting for background Agent task_notification
            # 01:16 -> 01:20 (4s): model processes review result & launches bg bash test
            # 01:20 -> 01:20.5 (0.5s): Bash (run_in_background=True, test)
            # 01:20.5 -> 01:22 (1.5s): model ends turn -> result
            # 01:22 -> 01:37 (15s): waiting for background Bash task_notification
            # 01:37 -> 01:40 (3s): model finishes -> final result
            #
            # Expected durations:
            #   elapsed_sec = 100.0
            #   tool_sec = 2 + 3 + 10 + 12 + 2 + 0.5 = 29.5
            #   bg_wait_agent_sec = 0.5 + 30.0 = 30.5
            #   bg_wait_bash_sec = 15.0
            #   bg_wait_sec = 45.5
            #   model_sec = 100.0 - 29.5 - 45.5 = 25.0
            events = [
                {"type": "system", "subtype": "init", "written_at": "2026-12-16T10:00:00.000Z"},
                # 1. Bash read
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:05.000Z",
                    "message": {"id": "m1", "content": [
                        {"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command": 'cd /repo; echo "== a"; grep -n foo bar.py; sed -n 1,20p bar.py'}},
                    ]},
                },
                {
                    "type": "user", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:07.000Z",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "tu1"}]},
                },
                # 2. Parallel Read + Write (overlap should not double-count tool_sec)
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:10.000Z",
                    "message": {"id": "m2", "content": [
                        {"type": "tool_use", "id": "tu2", "name": "Read", "input": {"file_path": "/repo/a.py"}},
                        {"type": "tool_use", "id": "tu3", "name": "Write", "input": {"file_path": "/repo/b.py", "content": "x"}},
                    ]},
                },
                {
                    "type": "user", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:12.000Z",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "tu2"}]},
                },
                {
                    "type": "user", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:13.000Z",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "tu3"}]},
                },
                # 3. Build
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:15.000Z",
                    "message": {"id": "m3", "content": [
                        {"type": "tool_use", "id": "tu4", "name": "Bash", "input": {"command": "cd /repo; dotnet build"}},
                    ]},
                },
                {
                    "type": "user", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:25.000Z",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "tu4"}]},
                },
                # 4. Test
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:27.000Z",
                    "message": {"id": "m4", "content": [
                        {"type": "tool_use", "id": "tu5", "name": "Bash", "input": {"command": "cd /repo; dotnet test --filter Foo"}},
                    ]},
                },
                {
                    "type": "user", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:39.000Z",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "tu5"}]},
                },
                # 5. Git with env var prefix containing digits
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:40.000Z",
                    "message": {"id": "m5", "content": [
                        {"type": "tool_use", "id": "tu6", "name": "Bash", "input": {"command": "STALE_CHECKED=1 I18N_CHECKED=1 git -C /repo commit -m test"}},
                    ]},
                },
                {
                    "type": "user", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:42.000Z",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "tu6"}]},
                },
                # 6. Background Agent
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:44.000Z",
                    "message": {"id": "m6", "content": [
                        {"type": "tool_use", "id": "tu7", "name": "Agent", "input": {"description": "レビュー", "run_in_background": True}},
                    ]},
                },
                {
                    "type": "system", "subtype": "task_started", "task_id": "ag1", "tool_use_id": "tu7",
                    "is_backgrounded": True, "task_type": "local_agent", "written_at": "2026-12-16T10:00:44.200Z",
                },
                {
                    "type": "user", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:44.500Z",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "tu7"}]},
                },
                # Subagent activity must NOT be counted as main-thread tool calls
                {
                    "type": "assistant", "parent_tool_use_id": "tu7", "timestamp": "2026-12-16T10:00:50.000Z",
                    "message": {"id": "sub1", "content": [
                        {"type": "tool_use", "id": "sub_tu1", "name": "Read", "input": {"file_path": "/repo/x.py"}},
                    ]},
                },
                # Main ends turn to wait for agent
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:46.000Z",
                    "message": {"id": "m7", "content": [{"type": "text", "text": "レビュー待ちます"}]},
                },
                {
                    "type": "system", "subtype": "task_notification", "task_id": "ag1", "tool_use_id": "tu7",
                    "status": "completed", "written_at": "2026-12-16T10:01:16.000Z",
                },
                {"type": "system", "subtype": "init", "written_at": "2026-12-16T10:01:16.050Z"},
                # 7. Background Bash test
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:01:20.000Z",
                    "message": {"id": "m8", "content": [
                        {"type": "tool_use", "id": "tu8", "name": "Bash", "input": {"command": "pytest tests/", "run_in_background": True}},
                    ]},
                },
                {
                    "type": "system", "subtype": "task_started", "task_id": "b1", "tool_use_id": "tu8",
                    "is_backgrounded": True, "task_type": "local_bash", "written_at": "2026-12-16T10:01:20.200Z",
                },
                {
                    "type": "user", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:01:20.500Z",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "tu8"}]},
                },
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:01:22.000Z",
                    "message": {"id": "m9", "content": [{"type": "text", "text": "テスト待ちます"}]},
                },
                {"type": "result", "subtype": "success", "num_turns": 8, "written_at": "2026-12-16T10:01:22.000Z"},
                {
                    "type": "system", "subtype": "task_notification", "task_id": "b1", "tool_use_id": "tu8",
                    "status": "completed", "written_at": "2026-12-16T10:01:37.000Z",
                },
                {"type": "system", "subtype": "init", "written_at": "2026-12-16T10:01:37.050Z"},
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:01:39.500Z",
                    "message": {"id": "m10", "content": [{"type": "text", "text": "完了"}]},
                },
                {"type": "result", "subtype": "success", "num_turns": 2, "written_at": "2026-12-16T10:01:40.000Z"},
            ]
            log.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8")

            res = subprocess.run(
                ["python3", str(TURNS_PY), "--json", str(log)],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            rows = json.loads(res.stdout)
            self.assertEqual(len(rows), 1)
            r = rows[0]

            self.assertEqual(r["turns"], 10)
            self.assertAlmostEqual(r["elapsed_sec"], 100.0, places=2)
            self.assertAlmostEqual(r["tool_sec"], 29.5, places=2)
            self.assertAlmostEqual(r["bg_wait_agent_sec"], 30.5, places=2)
            self.assertAlmostEqual(r["bg_wait_bash_sec"], 15.0, places=2)
            self.assertAlmostEqual(r["bg_wait_sec"], 45.5, places=2)
            self.assertAlmostEqual(r["model_sec"], 25.0, places=2)
            # 合計が経過時間に一致する
            self.assertAlmostEqual(r["tool_sec"] + r["bg_wait_sec"] + r["model_sec"], r["elapsed_sec"], places=2)

            cats = r["categories"]
            self.assertEqual(cats["読む"], 2)   # Bash read + Read (subagent Read excluded)
            self.assertEqual(cats["書く"], 1)   # Write
            self.assertEqual(cats["ビルド"], 1) # dotnet build
            self.assertEqual(cats["テスト"], 2) # dotnet test + pytest
            self.assertEqual(cats["git"], 1)    # git commit
            self.assertEqual(cats["裏エージェント"], 1)
            self.assertEqual(cats["その他"], 0)
            self.assertEqual(r["tool_calls"], 8)

            # 人間向け出力も落ちずに主要語を含むこと
            res_txt = subprocess.run(
                ["python3", str(TURNS_PY), str(log)],
                capture_output=True, text=True,
            )
            self.assertEqual(res_txt.returncode, 0, res_txt.stderr)
            self.assertIn("経過", res_txt.stdout)
            self.assertIn("道具", res_txt.stdout)
            self.assertIn("裏待ち", res_txt.stdout)
            self.assertIn("モデル", res_txt.stdout)
            self.assertIn("読む", res_txt.stdout)

    def test_heredoc_comment_does_not_misclassify_as_build_or_test(self):
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "heredoc.jsonl"
            events = [
                {"type": "system", "subtype": "init", "written_at": "2026-12-16T10:00:00.000Z"},
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:01.000Z",
                    "message": {"id": "m1", "content": [
                        {
                            "type": "tool_use", "id": "tu1", "name": "Bash",
                            "input": {
                                "command": "cd /repo; python3 - <<'EOF'\n# make sure dotnet test string in data does not trigger\nopen('a.txt', 'w').write('ok')\nEOF"
                            },
                        },
                    ]},
                },
                {
                    "type": "user", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:02.000Z",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "tu1"}]},
                },
                {"type": "result", "subtype": "success", "num_turns": 1, "written_at": "2026-12-16T10:00:03.000Z"},
            ]
            log.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8")
            res = subprocess.run(["python3", str(TURNS_PY), "--json", str(log)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            r = json.loads(res.stdout)[0]
            self.assertEqual(r["categories"]["書く"], 1)
            self.assertEqual(r["categories"]["ビルド"], 0)
            self.assertEqual(r["categories"]["テスト"], 0)

    def test_synchronous_agent_and_in_progress_post_result_turns(self):
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "sync_agent.jsonl"
            events = [
                {"type": "system", "subtype": "init", "written_at": "2026-12-16T10:00:00.000Z"},
                # 同期 Agent 呼び出し（tool_use -> tool_result が 20 秒）は裏エージェント待ちに分類される
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:05.000Z",
                    "message": {"id": "m1", "content": [
                        {"type": "tool_use", "id": "tu_ag", "name": "Agent", "input": {"description": "同期レビュー"}},
                    ]},
                },
                {
                    "type": "user", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:25.000Z",
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "tu_ag"}]},
                },
                {"type": "result", "subtype": "success", "num_turns": 2, "written_at": "2026-12-16T10:00:30.000Z"},
                # result 以降も進行中で 1 手番進んでいるログ
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:40.000Z",
                    "message": {"id": "m2", "content": [{"type": "text", "text": "続き"}]},
                },
            ]
            log.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8")
            res = subprocess.run(["python3", str(TURNS_PY), "--json", str(log)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            r = json.loads(res.stdout)[0]
            self.assertEqual(r["turns"], 3)
            self.assertAlmostEqual(r["elapsed_sec"], 40.0, places=2)
            self.assertAlmostEqual(r["tool_sec"], 0.0, places=2)
            self.assertAlmostEqual(r["bg_wait_agent_sec"], 20.0, places=2)
            self.assertAlmostEqual(r["bg_wait_sec"], 20.0, places=2)
            self.assertAlmostEqual(r["model_sec"], 20.0, places=2)
            self.assertEqual(r["categories"]["裏エージェント"], 1)

    def test_read_count_cli_flag(self):
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "reads.jsonl"
            events = [
                {
                    "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:01.000Z",
                    "message": {"id": "m1", "content": [
                        {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.py"}},
                        {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "grep -n foo a.py"}},
                        {"type": "tool_use", "id": "t3", "name": "Write", "input": {"file_path": "b.py", "content": "x"}},
                    ]},
                },
                {"type": "result", "subtype": "success", "num_turns": 2, "written_at": "2026-12-16T10:00:02.000Z"},
            ]
            log.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8")
            res = subprocess.run(["python3", str(TURNS_PY), "--read-count", str(log)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "2")


STUB_CLAUDE_USAGE = """#!/usr/bin/env python3
import json
import os
import pathlib
import re
import subprocess
import sys

args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
lane_dir = pathlib.Path(re.search(r"レーンのフォルダ：([^（\\n]+)", prompt).group(1).strip())
item = re.search(r"^- 項目：(?:-\\s+)?([A-Z]+\\d+)", prompt, re.M).group(1)

f = pathlib.Path.cwd() / f"{item}.txt"
f.write_text(item + "\\n", encoding="utf-8")
env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
subprocess.run(["git", "add", f.name], env=env, check=True)
subprocess.run(["git", "commit", "-m", f"commit {item}"], env=env, check=True)

(lane_dir / "done.md").write_text(f"- {item} 完了\\n", encoding="utf-8")
(lane_dir / "state").write_text("CONTINUE\\n", encoding="utf-8")

events = [
    {"type": "system", "subtype": "init", "written_at": "2026-12-16T10:00:00.000Z"},
    {
        "type": "assistant", "parent_tool_use_id": None, "timestamp": "2026-12-16T10:00:01.000Z",
        "message": {"id": "m1", "content": [
            {"type": "tool_use", "id": "r1", "name": "Read", "input": {"file_path": "README.md"}},
            {"type": "tool_use", "id": "r2", "name": "Bash", "input": {"command": "grep -n init README.md"}},
            {"type": "tool_use", "id": "r3", "name": "Bash", "input": {"command": "sed -n 1,5p README.md"}},
            {"type": "tool_use", "id": "w1", "name": "Write", "input": {"file_path": f"{item}.txt", "content": "ok"}},
        ]},
    },
    {
        "type": "result", "subtype": "success", "duration_ms": 60000, "num_turns": 7,
        "total_cost_usd": 1.25, "usage": {"input_tokens": 1000, "output_tokens": 200},
        "written_at": "2026-12-16T10:01:00.000Z",
    },
]
for ev in events:
    print(json.dumps(ev, ensure_ascii=False, separators=(",", ":")))
"""


def _run_git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-C", str(repo), *args], env=env, check=True, capture_output=True, text=True)


class UsageReadCountTest(unittest.TestCase):
    def test_usage_tsv_and_notify_include_turns_and_reads_with_legacy_compat(self):
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            repo = td / "repo"
            repo.mkdir()
            _run_git(repo, "init", "-b", "main")
            _run_git(repo, "config", "user.name", "Test User")
            _run_git(repo, "config", "user.email", "test@example.com")
            (repo / "README.md").write_text("init\n", encoding="utf-8")
            _run_git(repo, "add", "README.md")
            _run_git(repo, "commit", "-m", "init")

            home = td / "relay-home"
            proj = home / "proj"
            proj.mkdir(parents=True)
            (proj / "config").write_text(
                f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\nLANE_ROOT="{td / "lanes"}"\n',
                encoding="utf-8",
            )
            (proj / "prompt.md").write_text("test prompt\n", encoding="utf-8")
            (proj / "queue.md").write_text(
                "次の番号：Q11\n\n## 次にやる\n- Q10 テスト項目\n\n## 済んだもの\n\n## 止めたもの\n",
                encoding="utf-8",
            )
            # 事前に 9 列（最古）と 10 列（旧形式）の行が入った usage.tsv を用意して後方互換を確かめる
            (proj / "usage.tsv").write_text(
                "開始\t項目\tモデル\t分\t費用(USD)\t入力トークン\t出力トークン\tターン\t結果\tレーン\n"
                "12/10 10:00\tQ01\tsonnet\t3\t0.50\t1000\t100\t5\tCONTINUE\n"
                "12/15 11:00\tQ02\topus\t5\t1.00\t2000\t200\t9\tCONTINUE\t1\n"
                "⚠ テストの警告行\n",
                encoding="utf-8",
            )

            stub_bin = td / "bin"
            stub_bin.mkdir()
            claude = stub_bin / "fake-claude"
            claude.write_text(STUB_CLAUDE_USAGE, encoding="utf-8")
            claude.chmod(claude.stat().st_mode | stat.S_IEXEC)

            env = dict(
                os.environ,
                AGENT_RELAY_HOME=str(home),
                CLAUDE_BIN=str(claude),
                POLL_INTERVAL="1",
                BACKOFF_SEC="1",
                MAX_FAILS="1",
                GIT_CONFIG_GLOBAL="/dev/null",
                GIT_CONFIG_NOSYSTEM="1",
            )
            out_path = td / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen([str(RELAY), "proj", "1"], env=env, stdout=fo, stderr=subprocess.STDOUT)
                try:
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)
            out = out_path.read_text(encoding="utf-8", errors="replace")
            self.assertEqual(rc, 0, out)

            # 終了通知の1行に手番数と読む回数が出ること
            self.assertIn("7手番/読む3", out)

            # usage.tsv に11列目=3（読む回数）が足されていること
            lines = (proj / "usage.tsv").read_text(encoding="utf-8").splitlines()
            q10_rows = [l.split("\t") for l in lines if "\tQ10\t" in l]
            self.assertEqual(len(q10_rows), 1, lines)
            row = q10_rows[0]
            self.assertEqual(len(row), 11, row)
            self.assertEqual(row[7], "7")   # ターン
            self.assertEqual(row[10], "3")  # 読む

            # 列数が混在（9列・10列・11列・警告行）していても dashboard/build.py の relay_usage が正しく読めること
            n_runs, total_usd, busy_min, by_item = dashboard_build.relay_usage(str(proj))
            self.assertEqual(n_runs, 3)
            self.assertAlmostEqual(total_usd, 2.75, places=2)
            self.assertIn("Q01", by_item)
            self.assertIn("Q02", by_item)
            self.assertIn("Q10", by_item)

            # agent-relay proj usage もエラーなく表示できること
            u_res = subprocess.run([str(RELAY), "proj", "usage"], env=env, capture_output=True, text=True)
            self.assertEqual(u_res.returncode, 0, u_res.stderr)
            self.assertIn("Q01", u_res.stdout)
            self.assertIn("Q10", u_res.stdout)

    def test_new_usage_tsv_header_has_read_column(self):
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            repo = td / "repo"
            repo.mkdir()
            _run_git(repo, "init", "-b", "main")
            _run_git(repo, "config", "user.name", "Test User")
            _run_git(repo, "config", "user.email", "test@example.com")
            (repo / "README.md").write_text("init\n", encoding="utf-8")
            _run_git(repo, "add", "README.md")
            _run_git(repo, "commit", "-m", "init")

            home = td / "relay-home"
            proj = home / "proj2"
            proj.mkdir(parents=True)
            (proj / "config").write_text(
                f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\nLANE_ROOT="{td / "lanes"}"\n',
                encoding="utf-8",
            )
            (proj / "prompt.md").write_text("test prompt\n", encoding="utf-8")
            (proj / "queue.md").write_text(
                "次の番号：Q11\n\n## 次にやる\n- Q10 テスト項目\n\n## 済んだもの\n\n## 止めたもの\n",
                encoding="utf-8",
            )

            stub_bin = td / "bin"
            stub_bin.mkdir()
            claude = stub_bin / "fake-claude"
            claude.write_text(STUB_CLAUDE_USAGE, encoding="utf-8")
            claude.chmod(claude.stat().st_mode | stat.S_IEXEC)

            env = dict(
                os.environ,
                AGENT_RELAY_HOME=str(home),
                CLAUDE_BIN=str(claude),
                POLL_INTERVAL="1",
                BACKOFF_SEC="1",
                MAX_FAILS="1",
                GIT_CONFIG_GLOBAL="/dev/null",
                GIT_CONFIG_NOSYSTEM="1",
            )
            out_path = td / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen([str(RELAY), "proj2", "1"], env=env, stdout=fo, stderr=subprocess.STDOUT)
                try:
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)
            out = out_path.read_text(encoding="utf-8", errors="replace")
            self.assertEqual(rc, 0, out)

            header = (proj / "usage.tsv").read_text(encoding="utf-8").splitlines()[0].split("\t")
            self.assertEqual(header, ["開始", "項目", "モデル", "分", "費用(USD)", "入力トークン", "出力トークン", "ターン", "結果", "レーン", "読む"])


if __name__ == "__main__":
    unittest.main()
