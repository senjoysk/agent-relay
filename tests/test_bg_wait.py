#!/usr/bin/env python3
"""裏のエージェントが終わってから会話が受け取るまでの待ち時間計測と common.md 指示のテスト。

python3 tests/test_bg_wait.py で流す。
"""
import json
import pathlib
import subprocess
import tempfile
import unittest
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
BG_WAIT = ROOT / "dashboard" / "bg_wait.py"
COMMON_MD = ROOT / "common.md"


class BgWaitTest(unittest.TestCase):
    def test_measures_oversleep_and_immediate_wakeup(self):
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "sample.jsonl"
            events = [
                # Agent 1 launched, main thread sleeps too long
                {
                    "type": "assistant",
                    "parent_tool_use_id": None,
                    "message": {"content": [{"type": "tool_use", "id": "tu_agent1", "name": "Agent", "input": {"description": "レビュー1回目"}}]},
                },
                {
                    "type": "system", "subtype": "task_started", "task_id": "ag1", "tool_use_id": "tu_agent1",
                    "description": "レビュー1回目", "written_at": "2026-12-16T13:05:00.000Z",
                },
                {
                    "type": "assistant",
                    "parent_tool_use_id": None,
                    "message": {"content": [{"type": "tool_use", "id": "tu_sleep1", "name": "Bash", "input": {"command": "sleep 150"}}]},
                },
                {
                    "type": "system", "subtype": "task_started", "task_id": "sh1", "tool_use_id": "tu_sleep1",
                    "description": "sleep 150", "written_at": "2026-12-16T13:08:02.000Z",
                },
                {
                    "type": "system", "subtype": "task_notification", "task_id": "ag1", "tool_use_id": "tu_agent1",
                    "status": "completed", "description": "レビュー1回目", "written_at": "2026-12-16T13:08:49.985Z",
                },
                {
                    "type": "system", "subtype": "task_notification", "task_id": "sh1", "tool_use_id": "tu_sleep1",
                    "status": "completed", "summary": "sleep 150", "written_at": "2026-12-16T13:10:32.277Z",
                },
                {"type": "user", "parent_tool_use_id": None, "message": {"content": [{"type": "tool_result", "tool_use_id": "tu_sleep1"}]}},
                {"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "text", "text": "直します"}]}},

                # Agent 2 launched, main thread ends turn without sleep -> immediate wakeup
                {
                    "type": "assistant",
                    "parent_tool_use_id": None,
                    "message": {"content": [{"type": "tool_use", "id": "tu_agent2", "name": "Agent", "input": {"description": "レビュー2回目"}}]},
                },
                {
                    "type": "system", "subtype": "task_started", "task_id": "ag2", "tool_use_id": "tu_agent2",
                    "description": "レビュー2回目", "written_at": "2026-12-16T13:11:00.000Z",
                },
                {"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "text", "text": "待ちます"}]}},
                {
                    "type": "system", "subtype": "task_notification", "task_id": "ag2", "tool_use_id": "tu_agent2",
                    "status": "completed", "description": "レビュー2回目", "written_at": "2026-12-16T13:12:08.371Z",
                },
                {"type": "system", "subtype": "init", "written_at": "2026-12-16T13:12:08.411Z"},
                {"type": "assistant", "parent_tool_use_id": None, "message": {"content": [{"type": "text", "text": "受け取りました"}]}},
            ]
            log.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8")

            res = subprocess.run(
                ["python3", str(BG_WAIT), "--json", str(log)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            rows = json.loads(res.stdout)
            # Only the 2 Agent tasks should be reported (not the Bash sleep task)
            self.assertEqual(len(rows), 2, rows)
            self.assertEqual(rows[0]["task_id"], "ag1")
            self.assertAlmostEqual(rows[0]["wait_sec"], 102.292, places=2)
            self.assertEqual(rows[1]["task_id"], "ag2")
            self.assertAlmostEqual(rows[1]["wait_sec"], 0.040, places=2)

    def test_common_md_instructs_ending_turn_without_sleep(self):
        text = COMMON_MD.read_text(encoding="utf-8")
        self.assertIn("sleep", text)
        self.assertIn("手番を終える", text)


if __name__ == "__main__":
    unittest.main()
