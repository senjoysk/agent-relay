#!/usr/bin/env python3
"""読み方をまとめる common.md の指示と、ログ内訳スクリプト dashboard/turns.py のテスト。

python3 tests/test_turns.py で流す。
"""
import json
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMMON_MD = ROOT / "common.md"
TURNS_PY = ROOT / "dashboard" / "turns.py"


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


if __name__ == "__main__":
    unittest.main()
