#!/usr/bin/env python3
"""bin/relay-review の単体テスト。

python3 tests/test_relay_review.py で流す。
"""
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
RELAY_REVIEW = ROOT / "bin" / "relay-review"


def run_git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


def init_repo_with_commit(path):
    path.mkdir(parents=True)
    run_git(path, "init", "-b", "main")
    run_git(path, "config", "user.name", "Test User")
    run_git(path, "config", "user.email", "test@example.com")
    (path / "src").mkdir()
    (path / "src" / "app.py").write_text("print('init')\n", encoding="utf-8")
    run_git(path, "add", ".")
    run_git(path, "commit", "-m", "init")
    base = run_git(path, "rev-parse", "HEAD").stdout.strip()
    (path / "src" / "app.py").write_text("print('changed')\n", encoding="utf-8")
    run_git(path, "add", ".")
    run_git(path, "commit", "-m", "change app")
    head = run_git(path, "rev-parse", "HEAD").stdout.strip()
    return base, head


FAKE_CODEX = """#!/usr/bin/env python3
import json
import os
import pathlib
import sys
import time

args = sys.argv[1:]
prompt = sys.stdin.read()
state_dir = pathlib.Path(os.environ["FAKE_STATE_DIR"])
count_file = state_dir / "count"
n = int(count_file.read_text()) + 1 if count_file.exists() else 1
count_file.write_text(str(n))
(state_dir / f"args-{n}.json").write_text(json.dumps(args, ensure_ascii=False))
(state_dir / f"prompt-{n}.txt").write_text(prompt, encoding="utf-8")

out_path = pathlib.Path(args[args.index("--output-last-message") + 1])
mode = os.environ.get("FAKE_MODE", "pass")

if mode == "stall":
    time.sleep(5)
    sys.exit(0)
if mode == "fatal_auth":
    print("Error: unauthorized - login required", file=sys.stderr)
    sys.exit(1)
if mode == "fatal_cli_arg":
    print("error: invalid value 'bogus' for '--sandbox'", file=sys.stderr)
    sys.exit(2)
if mode == "rate_limit":
    print("Error: 429 rate limit exceeded", file=sys.stderr)
    sys.exit(1)
if mode == "dirty":
    (pathlib.Path.cwd() / "dirty.txt").write_text("oops\\n", encoding="utf-8")
    print(json.dumps({"type": "thread.started", "thread_id": "t-1"}))
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 5}}))
    out_path.write_text(json.dumps({
        "schema_version": 1, "verdict": "pass", "blocking": [],
        "previous_blocking_status": [], "separate_bugs": [], "notes": [], "summary": "ok"
    }))
    sys.exit(0)
if mode == "retry_then_pass" and n == 1:
    print(json.dumps({"type": "thread.started", "thread_id": "t-1"}))
    print(json.dumps({
        "type": "turn.completed",
        "usage": {"input_tokens": 70, "cached_input_tokens": 10, "output_tokens": 15},
    }), flush=True)
    out_path.write_text("not valid json{{{")
    sys.exit(0)

print(json.dumps({"type": "thread.started", "thread_id": f"t-{n}"}), flush=True)
print(json.dumps({"type": "item.started", "id": "i1"}), flush=True)
print(json.dumps({
    "type": "turn.completed",
    "usage": {"input_tokens": 100, "cached_input_tokens": 40, "output_tokens": 20},
}), flush=True)

if mode == "fix":
    payload = {
        "schema_version": 1,
        "verdict": "request_changes",
        "blocking": [{
            "id": "B1",
            "file": "src/app.py",
            "line": "1",
            "summary": "null deref",
            "repro": "empty input",
            "fix_hint": "check None",
        }],
        "previous_blocking_status": [],
        "separate_bugs": [{
            "priority": "high",
            "title": "別件の [排他:不正] バグ",
            "locator": "src/other.py:foo:L10",
            "repro": "入力0で落ちる",
        }],
        "notes": ["memo 1"],
        "summary": "1 blocking",
    }
elif mode == "pass_missing_prev":
    payload = {
        "schema_version": 1,
        "verdict": "pass",
        "blocking": [],
        "previous_blocking_status": [],
        "separate_bugs": [],
        "notes": [],
        "summary": "forgot to check B1",
    }
elif mode == "pass_dup_conflict":
    payload = {
        "schema_version": 1,
        "verdict": "pass",
        "blocking": [],
        "previous_blocking_status": [
            {"id": "B1", "status": "unresolved", "note": "still broken"},
            {"id": "B1", "status": "resolved", "note": "contradictory"},
        ],
        "separate_bugs": [],
        "notes": [],
        "summary": "duplicate status for B1",
    }
elif mode == "pass_resolved_prev":
    payload = {
        "schema_version": 1,
        "verdict": "pass",
        "blocking": [],
        "previous_blocking_status": [{"id": "B1", "status": "resolved", "note": "fixed"}],
        "separate_bugs": [],
        "notes": [],
        "summary": "all resolved",
    }
else:
    payload = {
        "schema_version": 1,
        "verdict": "pass",
        "blocking": [],
        "previous_blocking_status": [],
        "separate_bugs": [],
        "notes": ["minor note"],
        "summary": "looks good",
    }
out_path.write_text(json.dumps(payload, ensure_ascii=False))
"""


class RelayReviewUnitTest(unittest.TestCase):
    def _setup_env(self, td, mode="pass"):
        base_dir = pathlib.Path(td)
        wt = base_dir / "wt"
        base_sha, head_sha = init_repo_with_commit(wt)
        state_dir = base_dir / "fake_state"
        state_dir.mkdir()
        fake = base_dir / "fake-codex"
        fake.write_text(FAKE_CODEX, encoding="utf-8")
        fake.chmod(0o755)
        env = dict(
            os.environ,
            CODEX_BIN=str(fake),
            FAKE_STATE_DIR=str(state_dir),
            FAKE_MODE=mode,
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
        )
        return base_dir, wt, base_sha, head_sha, state_dir, env

    def test_pass_and_cli_flags_and_usage(self):
        with tempfile.TemporaryDirectory() as td:
            base_dir, wt, base_sha, head_sha, state_dir, env = self._setup_env(td, "pass")
            out_json = base_dir / "rev.json"
            out_jsonl = base_dir / "rev.jsonl"
            usage_tsv = base_dir / "review-usage.tsv"
            res = subprocess.run(
                [
                    str(RELAY_REVIEW), "run",
                    "--wt", str(wt), "--base", base_sha, "--head", head_sha,
                    "--item", "Q01", "--line", "- Q01 test", "--round", "1",
                    "--out-json", str(out_json), "--out-jsonl", str(out_jsonl),
                    "--code-paths", "src", "--model", "gpt-test", "--effort", "high",
                    "--usage-tsv", str(usage_tsv), "--lane", "1",
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            args = json.loads((state_dir / "args-1.json").read_text())
            self.assertEqual(args[0], "exec")
            self.assertIn("--ephemeral", args)
            self.assertIn("--ignore-rules", args)
            self.assertIn("read-only", args)
            self.assertIn("--model", args)
            self.assertIn("gpt-test", args)
            self.assertEqual(args[-1], "-")
            tsv = usage_tsv.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(tsv), 2)
            self.assertIn("REV:PASS", tsv[1])
            self.assertIn("\t100\t40\t20\t", tsv[1])

    def test_round2_missing_prev_status_is_forced_to_fix(self):
        with tempfile.TemporaryDirectory() as td:
            base_dir, wt, base_sha, head_sha, state_dir, env = self._setup_env(td, "fix")
            r1_json = base_dir / "r1.json"
            r1_jsonl = base_dir / "r1.jsonl"
            res1 = subprocess.run(
                [
                    str(RELAY_REVIEW), "run",
                    "--wt", str(wt), "--base", base_sha, "--head", head_sha,
                    "--item", "Q01", "--line", "- Q01 test", "--round", "1",
                    "--out-json", str(r1_json), "--out-jsonl", str(r1_jsonl),
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res1.returncode, 10, res1.stderr)

            # Round 2 omits B1 from previous_blocking_status even though verdict=="pass"
            env["FAKE_MODE"] = "pass_missing_prev"
            r2_json = base_dir / "r2.json"
            r2_jsonl = base_dir / "r2.jsonl"
            rebuttal = base_dir / "rebuttal.md"
            rebuttal.write_text("B1 は実は呼ばれない\n", encoding="utf-8")
            res2 = subprocess.run(
                [
                    str(RELAY_REVIEW), "run",
                    "--wt", str(wt), "--base", base_sha, "--head", head_sha,
                    "--item", "Q01", "--line", "- Q01 test", "--round", "2",
                    "--prev-json", str(r1_json), "--prev-head", head_sha,
                    "--rebuttal-file", str(rebuttal),
                    "--out-json", str(r2_json), "--out-jsonl", str(r2_jsonl),
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res2.returncode, 10, res2.stderr)
            d2 = json.loads(r2_json.read_text(encoding="utf-8"))
            self.assertEqual(d2["verdict"], "request_changes")
            self.assertEqual([b["id"] for b in d2["blocking"]], ["B1"])
            prompt2 = (state_dir / "prompt-2.txt").read_text(encoding="utf-8")
            self.assertIn("2回目以降の厳格ルール", prompt2)
            self.assertIn("B1 は実は呼ばれない", prompt2)

            # Round 2 with duplicate conflicting B1 statuses (unresolved + resolved) must still be FIX (CRA-006)
            env["FAKE_MODE"] = "pass_dup_conflict"
            res_dup = subprocess.run(
                [
                    str(RELAY_REVIEW), "run",
                    "--wt", str(wt), "--base", base_sha, "--head", head_sha,
                    "--item", "Q01", "--line", "- Q01 test", "--round", "2",
                    "--prev-json", str(r1_json), "--prev-head", head_sha,
                    "--out-json", str(base_dir / "r_dup.json"), "--out-jsonl", str(base_dir / "r_dup.jsonl"),
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res_dup.returncode, 10, res_dup.stderr)

            # Round 2 without valid --prev-json must fail closed with rc=12 (CRA-002)
            env["FAKE_MODE"] = "pass"
            res_missing = subprocess.run(
                [
                    str(RELAY_REVIEW), "run",
                    "--wt", str(wt), "--base", base_sha, "--head", head_sha,
                    "--item", "Q01", "--line", "- Q01 test", "--round", "2",
                    "--out-json", str(base_dir / "r_miss.json"), "--out-jsonl", str(base_dir / "r_miss.jsonl"),
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res_missing.returncode, 12, res_missing.stderr)

            # Round 2 with B1 resolved passes
            env["FAKE_MODE"] = "pass_resolved_prev"
            res3 = subprocess.run(
                [
                    str(RELAY_REVIEW), "run",
                    "--wt", str(wt), "--base", base_sha, "--head", head_sha,
                    "--item", "Q01", "--line", "- Q01 test", "--round", "2",
                    "--prev-json", str(r1_json), "--prev-head", head_sha,
                    "--out-json", str(base_dir / "r3.json"), "--out-jsonl", str(base_dir / "r3.jsonl"),
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res3.returncode, 0, res3.stderr)

    def test_retry_then_pass(self):
        with tempfile.TemporaryDirectory() as td:
            base_dir, wt, base_sha, head_sha, state_dir, env = self._setup_env(td, "retry_then_pass")
            usage_tsv = base_dir / "review-usage.tsv"
            out_jsonl = base_dir / "rev.jsonl"
            res = subprocess.run(
                [
                    str(RELAY_REVIEW), "run",
                    "--wt", str(wt), "--base", base_sha, "--head", head_sha,
                    "--item", "Q01", "--line", "- Q01 test", "--round", "1",
                    "--out-json", str(base_dir / "rev.json"), "--out-jsonl", str(out_jsonl),
                    "--usage-tsv", str(usage_tsv), "--lane", "1",
                    "--retries", "1",
                ],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((state_dir / "count").read_text().strip(), "2")
            # CRA-008: both attempt logs preserved and usage summed (70+100=170, 10+40=50, 15+20=35)
            self.assertTrue((base_dir / "rev.attempt1.jsonl").is_file())
            self.assertTrue((base_dir / "rev.attempt2.jsonl").is_file())
            tsv = usage_tsv.read_text(encoding="utf-8").splitlines()
            self.assertIn("\t170\t50\t35\t", tsv[1])

    def test_error_classifications_and_dirty(self):
        for mode, expected_rc, timeout in [
            ("stall", 11, "0.5"),
            ("rate_limit", 11, "10"),
            ("fatal_auth", 12, "10"),
            ("fatal_cli_arg", 12, "10"),
            ("dirty", 20, "10"),
        ]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as td:
                base_dir, wt, base_sha, head_sha, _state_dir, env = self._setup_env(td, mode)
                res = subprocess.run(
                    [
                        str(RELAY_REVIEW), "run",
                        "--wt", str(wt), "--base", base_sha, "--head", head_sha,
                        "--item", "Q01", "--line", "- Q01 test", "--round", "1",
                        "--out-json", str(base_dir / "rev.json"), "--out-jsonl", str(base_dir / "rev.jsonl"),
                        "--timeout", timeout, "--retries", "0",
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, expected_rc, res.stderr)

    def test_separate_bugs_collect_and_apply(self):
        with tempfile.TemporaryDirectory() as td:
            base_dir = pathlib.Path(td)
            lane_dir = base_dir / "lane1"
            lane_dir.mkdir()
            (lane_dir / "new.md").write_text("- Q?1 既存の新規項目\n", encoding="utf-8")
            (lane_dir / "state").write_text("CONTINUE\n", encoding="utf-8")

            r1 = base_dir / "r1.json"
            r1.write_text(json.dumps({
                "separate_bugs": [
                    {"priority": "normal", "title": "通常バグ1", "locator": "a.py:L1", "repro": "x"},
                    {"priority": "high", "title": "深刻 [排他:All] バグ", "locator": "b.py:L2", "repro": "y"},
                    {"priority": "normal", "title": "通常バグ2", "locator": "c.py:L3", "repro": "z"},
                ]
            }, ensure_ascii=False), encoding="utf-8")
            r2 = base_dir / "r2.json"
            r2.write_text(json.dumps({
                "separate_bugs": [
                    {"priority": "high", "title": "深刻 [排他:All] バグ", "locator": "b.py:L2", "repro": "y"},
                ]
            }, ensure_ascii=False), encoding="utf-8")

            acc = base_dir / "acc.json"
            subprocess.run([str(RELAY_REVIEW), "collect-separate-bugs", "--acc", str(acc), "--from-json", str(r1)], check=True)
            subprocess.run([str(RELAY_REVIEW), "collect-separate-bugs", "--acc", str(acc), "--from-json", str(r2)], check=True)
            self.assertEqual(len(json.loads(acc.read_text(encoding="utf-8"))), 3)

            # new_md mode: max=2, high prioritized with 先頭:, brackets sanitized, Q?901+
            out_nm = subprocess.run(
                [
                    str(RELAY_REVIEW), "apply-separate-bugs",
                    "--acc", str(acc), "--mode", "new_md", "--max", "2",
                    "--lane-dir", str(lane_dir), "--item", "Q01",
                ],
                check=True, capture_output=True, text=True,
            ).stdout
            self.assertIn("2件を new.md へ起票（他 1件はログのみ）", out_nm)
            new_md_lines = (lane_dir / "new.md").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(new_md_lines), 3)
            self.assertTrue(new_md_lines[1].startswith("先頭: - Q?901 "))
            self.assertNotIn("[排他:All]", new_md_lines[1])
            self.assertIn("［排他:All］", new_md_lines[1])
            self.assertTrue(new_md_lines[2].startswith("- Q?902 "))

            # handover mode
            out_ho = subprocess.run(
                [
                    str(RELAY_REVIEW), "apply-separate-bugs",
                    "--acc", str(acc), "--mode", "handover", "--max", "2",
                    "--lane-dir", str(lane_dir), "--item", "Q01",
                ],
                check=True, capture_output=True, text=True,
            ).stdout
            self.assertIn("2件を handover へ記録", out_ho)
            st_text = (lane_dir / "state").read_text(encoding="utf-8")
            self.assertIn("REVIEW_BUG(Q01/優先:高)", st_text)


if __name__ == "__main__":
    unittest.main()
