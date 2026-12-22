#!/usr/bin/env python3
"""REVIEW_MODEL のレビュー回数カウントと上限超過警告のテスト。

python3 tests/test_review_rounds.py で流す。
"""
import json
import os
import pathlib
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
RELAY = ROOT / "bin" / "agent-relay"
RELAY_OPS = ROOT / "bin" / "relay-ops"


def run_git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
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


def make_assistant_event(msg_id, tool_calls, parent_id=None):
    return json.dumps({
        "type": "assistant",
        "parent_tool_use_id": parent_id,
        "message": {
            "id": msg_id,
            "content": [
                {"type": "tool_use", "name": name, "input": inp}
                for name, inp in tool_calls
            ],
        },
    })


class CountReviewRoundsUnitTest(unittest.TestCase):
    def test_counts_parallel_same_message_as_one_round(self):
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "sample.jsonl"
            lines = [
                # Round 1: two parallel opus calls split across two stream-json lines with same message.id
                make_assistant_event("msg_r1", [("Agent", {"model": "opus", "description": "req review"})]),
                make_assistant_event("msg_r1", [("Agent", {"model": "opus", "description": "sec review"})]),
                # Non-matching model and subagent internal call should be ignored
                make_assistant_event("msg_other", [("Agent", {"model": "sonnet", "description": "helper"})]),
                make_assistant_event("msg_sub", [("Agent", {"model": "opus", "description": "nested"})], parent_id="toolu_1"),
                # Round 2: two parallel opus calls inside a single content array
                make_assistant_event("msg_r2", [
                    ("Agent", {"model": "opus", "description": "fix review a"}),
                    ("Agent", {"model": "opus", "description": "fix review b"}),
                ]),
                # Round 3: single opus call
                make_assistant_event("msg_r3", [("Agent", {"model": "opus", "description": "3rd review"})]),
                "not json stderr line",
            ]
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")
            res = subprocess.run(
                ["python3", str(RELAY_OPS), "count-review-rounds", "opus", str(log)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "3")

    def test_counts_task_tool_use_as_well_as_agent(self):
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "task.jsonl"
            lines = [
                make_assistant_event("msg_t1", [("Task", {"model": "opus", "description": "req review"})]),
                make_assistant_event("msg_t1", [("Task", {"model": "opus", "description": "sec review"})]),
                make_assistant_event("msg_t2", [("Agent", {"model": "opus", "description": "fix review"})]),
                make_assistant_event("msg_t3", [("Task", {"model": "sonnet", "description": "non-review"})]),
            ]
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")
            res = subprocess.run(
                ["python3", str(RELAY_OPS), "count-review-rounds", "opus", str(log)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "2")


STUB_CLAUDE = """#!/usr/bin/env python3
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
rounds = int(os.environ.get("TEST_REVIEW_ROUNDS", "0"))

f = pathlib.Path.cwd() / f"{item}.txt"
f.write_text(item + "\\n", encoding="utf-8")
env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
subprocess.run(["git", "add", f.name], env=env, check=True)
subprocess.run(["git", "commit", "-m", f"commit {item}"], env=env, check=True)

(lane_dir / "done.md").write_text(f"- {item} done\\n", encoding="utf-8")
(lane_dir / "state").write_text("CONTINUE\\n", encoding="utf-8")

print(json.dumps({"type": "system", "subtype": "init", "session_id": f"sess-{item}"}))
for r in range(1, rounds + 1):
    # First round calls two Agents in parallel under the same message.id (counts as 1 round)
    if r == 1:
        print(json.dumps({
            "type": "assistant", "parent_tool_use_id": None,
            "message": {"id": f"m-{item}-1", "content": [{"type": "tool_use", "name": "Agent", "input": {"model": "opus"}}]},
        }))
        print(json.dumps({
            "type": "assistant", "parent_tool_use_id": None,
            "message": {"id": f"m-{item}-1", "content": [{"type": "tool_use", "name": "Agent", "input": {"model": "opus"}}]},
        }))
    else:
        print(json.dumps({
            "type": "assistant", "parent_tool_use_id": None,
            "message": {"id": f"m-{item}-{r}", "content": [{"type": "tool_use", "name": "Agent", "input": {"model": "opus"}}]},
        }))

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


class ReviewRoundsIntegrationTest(unittest.TestCase):
    def _run_case(self, review_max_rounds, actual_rounds):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            repo = base / "repo"
            init_repo(repo)
            proj = home / "proj"
            proj.mkdir(parents=True)
            cfg = f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\nREVIEW_MODEL=opus\n'
            if review_max_rounds is not None:
                cfg += f'REVIEW_MAX_ROUNDS={review_max_rounds}\n'
            (proj / "config").write_text(cfg, encoding="utf-8")
            (proj / "queue.md").write_text(
                "次の番号：Q10\n\n## 次にやる\n- Q01 テスト項目\n\n## 済んだもの\n",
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
                TEST_REVIEW_ROUNDS=str(actual_rounds),
                GIT_CONFIG_GLOBAL="/dev/null",
                GIT_CONFIG_NOSYSTEM="1",
            )
            out_path = base / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen(
                    [str(RELAY), "proj", "1"],
                    env=env,
                    stdout=fo,
                    stderr=subprocess.STDOUT,
                )
                try:
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)
            out = out_path.read_text(encoding="utf-8", errors="replace")
            q_text = (proj / "queue.md").read_text(encoding="utf-8")
            return rc, out, q_text

    def test_warns_without_stopping_when_rounds_exceed_limit(self):
        rc, out, q_text = self._run_case(review_max_rounds=2, actual_rounds=3)
        self.assertEqual(rc, 0, out)
        self.assertIn("⚠ レビューを 3 回行った（2回目で止まらなかった。監督が見る）", out)
        self.assertIn("- Q01 done", q_text)

    def test_no_warning_when_rounds_within_limit(self):
        rc, out, q_text = self._run_case(review_max_rounds=2, actual_rounds=2)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("レビューを", out)
        self.assertIn("- Q01 done", q_text)

    def test_no_warning_when_review_max_rounds_is_unset(self):
        rc, out, q_text = self._run_case(review_max_rounds=None, actual_rounds=4)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("レビューを", out)
        self.assertIn("- Q01 done", q_text)


if __name__ == "__main__":
    unittest.main()
