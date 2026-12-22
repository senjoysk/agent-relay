#!/usr/bin/env python3
"""独立 Codex レビューゲート（案B）の結合テスト。

python3 tests/test_codex_review.py で流す。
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
    (path / "src").mkdir()
    (path / "docs").mkdir()
    (path / "src" / "app.py").write_text("v = 1\n", encoding="utf-8")
    (path / "docs" / "note.md").write_text("init\n", encoding="utf-8")
    run_git(path, "add", ".")
    run_git(path, "commit", "-m", "init")


STUB_CLAUDE = r"""#!/usr/bin/env python3
import json
import os
import pathlib
import re
import subprocess
import sys

args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
model = args[args.index("--model") + 1] if "--model" in args else ""
is_resume = "--resume" in args
trace_dir = pathlib.Path(os.environ["TEST_TRACE_DIR"])
trace_file = trace_dir / "claude_calls.jsonl"

env_git = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
def git(*gargs):
    return subprocess.run(["git", *gargs], env=env_git, check=True, capture_output=True, text=True)

if is_resume:
    m_lane = re.search(r"レーンのフォルダ（([^）\n]+)）", prompt)
    if not m_lane:
        m_lane = re.search(r"`([^`\n]+)/state`", prompt)
    lane_dir = pathlib.Path(m_lane.group(1).strip())
    item = (lane_dir / "item").read_text(encoding="utf-8").strip()
    item_line = (lane_dir / "line").read_text(encoding="utf-8").strip()
else:
    lane_dir = pathlib.Path(re.search(r"レーンのフォルダ：([^（\n]+)", prompt).group(1).strip())
    item_line = re.search(r"^- 項目：(.+)$", prompt, re.M).group(1).strip()
    item = re.search(r"^(?:-\s+)?([A-Z]+\d+)", item_line).group(1)

with trace_file.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({
        "item": item,
        "model": model,
        "is_resume": is_resume,
        "ext_rev": os.environ.get("RELAY_REVIEW_EXTERNAL", ""),
        "has_codex_notice": "Codex で自動レビュー" in prompt,
        "prompt_head": prompt[:160],
    }, ensure_ascii=False) + "\n")

mode = os.environ.get("TEST_CLAUDE_MODE", "code")
call_n = len(trace_file.read_text(encoding="utf-8").splitlines())

if is_resume and "git rebase main" in prompt:
    # rebase conflict fix: resolve conflict and commit changed code
    res = subprocess.run(["git", "rebase", "main"], env=env_git, capture_output=True, text=True)
    if res.returncode != 0:
        (pathlib.Path.cwd() / "src" / "app.py").write_text("v = 'resolved'\n", encoding="utf-8")
        git("add", "src/app.py")
        env_c = dict(env_git, GIT_EDITOR="true")
        subprocess.run(["git", "rebase", "--continue"], env=env_c, check=True, capture_output=True, text=True)
    (lane_dir / "state").write_text("CONTINUE\n", encoding="utf-8")
elif is_resume:
    # Codex review fix commit
    p = pathlib.Path.cwd() / "src" / f"{item}.py"
    p.write_text(f"# fixed {call_n}\n", encoding="utf-8")
    git("add", str(p))
    git("commit", "-m", f"fix {item} #{call_n}")
    (lane_dir / "state").write_text("CONTINUE\n", encoding="utf-8")
else:
    if mode == "docs_only":
        p = pathlib.Path.cwd() / "docs" / f"{item}.md"
        p.write_text(f"doc {item}\n", encoding="utf-8")
    elif mode == "conflict_then_rebase":
        p = pathlib.Path.cwd() / "src" / "app.py"
        p.write_text("v = 'lane_change'\n", encoding="utf-8")
        # Also advance main in REPO to cause conflict during merge_lane_once
        repo = pathlib.Path(os.environ["TEST_MAIN_REPO"])
        (repo / "src" / "app.py").write_text("v = 'main_change'\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "src/app.py"], env=env_git, check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "main advance"], env=env_git, check=True, capture_output=True)
    else:
        p = pathlib.Path.cwd() / "src" / f"{item}.py"
        p.write_text(f"val = '{item}'\n", encoding="utf-8")
    git("add", str(p))
    git("commit", "-m", f"impl {item}")
    (lane_dir / "done.md").write_text(f"- {item} done\n", encoding="utf-8")
    if "[要承認]" in item_line:
        (lane_dir / "state").write_text(f"STOP: 要承認 {item} 確認して\n", encoding="utf-8")
    else:
        (lane_dir / "state").write_text("CONTINUE\n", encoding="utf-8")

print(json.dumps({"type": "system", "subtype": "init", "session_id": f"sess-{item}"}, separators=(",", ":")))
# For mixed test: if RELAY_REVIEW_EXTERNAL != 1, emit an Agent tool_use so Claude-mode review succeeds
if os.environ.get("RELAY_REVIEW_EXTERNAL", "") != "1" and mode != "docs_only":
    print(json.dumps({
        "type": "assistant", "parent_tool_use_id": None,
        "message": {"id": f"m-{item}-{call_n}", "content": [{"type": "tool_use", "name": "Agent", "input": {"model": "opus"}}]},
    }, separators=(",", ":")))
print(json.dumps({
    "type": "result",
    "subtype": "success",
    "duration_ms": 100,
    "total_cost_usd": 0.02,
    "usage": {"input_tokens": 50, "output_tokens": 10},
    "num_turns": 1,
    "result": f"ok {item}",
}, separators=(",", ":")))
"""


STUB_CODEX = """#!/usr/bin/env python3
import json
import os
import pathlib
import sys

args = sys.argv[1:]
prompt = sys.stdin.read()
out_path = pathlib.Path(args[args.index("--output-last-message") + 1])
trace_dir = pathlib.Path(os.environ["TEST_TRACE_DIR"])
trace_file = trace_dir / "codex_calls.jsonl"
n = len(trace_file.read_text(encoding="utf-8").splitlines()) + 1 if trace_file.exists() else 1

model_arg = args[args.index("--model") + 1] if "--model" in args else ""
cfg_arg = args[args.index("--config") + 1] if "--config" in args else ""
with trace_file.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({
        "call": n,
        "model": model_arg,
        "config": cfg_arg,
        "has_fix_diff": "scope=fix_diff" in prompt,
        "prompt_head": prompt[:240],
    }, ensure_ascii=False) + "\\n")

# TEST_CODEX_SCRIPT: comma-separated actions per call: pass, fix, fix_sep, transient
actions = [a.strip() for a in os.environ.get("TEST_CODEX_SCRIPT", "pass").split(",") if a.strip()]
act = actions[n - 1] if n - 1 < len(actions) else actions[-1]

if act == "transient":
    print("Error: 429 rate limit exceeded", file=sys.stderr)
    sys.exit(1)

print(json.dumps({"type": "thread.started", "thread_id": f"th-{n}"}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 200, "cached_input_tokens": 50, "output_tokens": 30}}), flush=True)

if act == "fix":
    payload = {
        "schema_version": 1,
        "verdict": "request_changes",
        "blocking": [{
            "id": "B1",
            "file": "src/Q01.py",
            "line": "1",
            "summary": "bug found",
            "repro": "call with empty",
            "fix_hint": "guard it",
        }],
        "previous_blocking_status": ([{"id": "B1", "status": "unresolved", "note": "still broken"}] if n >= 2 else []),
        "separate_bugs": [],
        "notes": ["note"],
        "summary": "needs fix",
    }
elif act == "pass_sep":
    payload = {
        "schema_version": 1,
        "verdict": "pass",
        "blocking": [],
        "previous_blocking_status": [],
        "separate_bugs": [
            {"priority": "high", "title": "別件高優先バグ", "locator": "src/x.py:L10", "repro": "x=0でクラッシュ"},
            {"priority": "normal", "title": "別件通常バグ", "locator": "src/y.py:L20", "repro": "空文字で失敗"},
            {"priority": "normal", "title": "別件3件目", "locator": "src/z.py:L30", "repro": "上限超過テスト"},
        ],
        "notes": ["minor"],
        "summary": "pass with separate bugs",
    }
else:
    prev_status = [{"id": "B1", "status": "resolved", "note": "ok"}] if "前回の blocking 一覧" in prompt else []
    payload = {
        "schema_version": 1,
        "verdict": "pass",
        "blocking": [],
        "previous_blocking_status": prev_status,
        "separate_bugs": [],
        "notes": ["ok note"],
        "summary": "all good",
    }

out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
"""


class CodexReviewIntegrationTest(unittest.TestCase):
    def _run_relay(
        self,
        queue_text,
        cfg_extra="",
        codex_script="pass",
        claude_mode="code",
        max_items="1",
        extra_env=None,
    ):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        base = pathlib.Path(td.name)
        home = base / "relay-home"
        repo = base / "repo"
        trace_dir = base / "trace"
        trace_dir.mkdir()
        init_repo(repo)
        proj = home / "proj"
        proj.mkdir(parents=True)
        cfg = (
            f'REPO="{repo}"\n'
            f'MODEL=sonnet\n'
            f'LANES=1\n'
            f'CODE_PATHS="src"\n'
            f'REVIEW_MODEL=opus\n'
            f'REVIEW_BACKEND=codex\n'
            f'{cfg_extra}\n'
        )
        (proj / "config").write_text(cfg, encoding="utf-8")
        (proj / "queue.md").write_text(queue_text, encoding="utf-8")

        fake_claude = base / "fake-claude"
        fake_claude.write_text(STUB_CLAUDE, encoding="utf-8")
        fake_claude.chmod(0o755)
        fake_codex = base / "fake-codex"
        fake_codex.write_text(STUB_CODEX, encoding="utf-8")
        fake_codex.chmod(0o755)

        env = dict(
            os.environ,
            AGENT_RELAY_HOME=str(home),
            CLAUDE_BIN=str(fake_claude),
            CODEX_BIN=str(fake_codex),
            TEST_TRACE_DIR=str(trace_dir),
            TEST_CODEX_SCRIPT=codex_script,
            TEST_CLAUDE_MODE=claude_mode,
            TEST_MAIN_REPO=str(repo),
            POLL_INTERVAL="1",
            BACKOFF_SEC="1",
            MAX_FAILS="3",
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
        )
        if extra_env:
            env.update(extra_env)

        out_path = base / "relay.out"
        with out_path.open("w+", encoding="utf-8") as fo:
            p = subprocess.Popen(
                [str(RELAY), "proj", str(max_items)],
                env=env,
                stdout=fo,
                stderr=subprocess.STDOUT,
            )
            try:
                rc = p.wait(timeout=45)
            finally:
                if p.poll() is None:
                    p.terminate()
                    p.wait(timeout=5)
        out = out_path.read_text(encoding="utf-8", errors="replace")
        claude_calls = [
            json.loads(l) for l in (trace_dir / "claude_calls.jsonl").read_text(encoding="utf-8").splitlines()
        ] if (trace_dir / "claude_calls.jsonl").exists() else []
        codex_calls = [
            json.loads(l) for l in (trace_dir / "codex_calls.jsonl").read_text(encoding="utf-8").splitlines()
        ] if (trace_dir / "codex_calls.jsonl").exists() else []
        return rc, out, proj, repo, claude_calls, codex_calls

    def test_first_round_pass_merges_and_records_usage(self):
        q = "次の番号：Q10\n\n## 次にやる\n- Q01 機能追加\n\n## 済んだもの\n"
        rc, out, proj, repo, c_calls, x_calls = self._run_relay(q, codex_script="pass")
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(c_calls), 1)
        self.assertEqual(c_calls[0]["ext_rev"], "1")
        self.assertTrue(c_calls[0]["has_codex_notice"])
        self.assertEqual(len(x_calls), 1)
        self.assertEqual(x_calls[0]["model"], "gpt-6.2-sol")
        self.assertEqual(x_calls[0]["config"], 'model_reasoning_effort="medium"')
        self.assertTrue((repo / "src" / "Q01.py").is_file())
        self.assertIn("- Q01 done", (proj / "queue.md").read_text(encoding="utf-8"))
        self.assertTrue((proj / "review-usage.tsv").is_file())
        self.assertIn("REV:PASS", (proj / "review-usage.tsv").read_text(encoding="utf-8"))

    def test_codex_model_and_effort_env_override(self):
        q = "次の番号：Q10\n\n## 次にやる\n- Q01 環境変数上書き\n\n## 済んだもの\n"
        rc, out, _proj, _repo, _c, x_calls = self._run_relay(
            q,
            cfg_extra='CODEX_MODEL="gpt-6-sol"\nCODEX_EFFORT="low"',
            codex_script="pass",
            extra_env={"CODEX_MODEL": "gpt-6.2-sol", "CODEX_EFFORT": "high"},
        )
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(x_calls), 1)
        self.assertEqual(x_calls[0]["model"], "gpt-6.2-sol")
        self.assertEqual(x_calls[0]["config"], 'model_reasoning_effort="high"')

    def test_fix_cycle_and_model_escalation_then_pass(self):
        q = "次の番号：Q10\n\n## 次にやる\n- Q01 バグ修正付き\n\n## 済んだもの\n"
        rc, out, proj, repo, c_calls, x_calls = self._run_relay(
            q,
            cfg_extra="REVIEW_MAX_FIX_CYCLES=2\nREVIEW_FIX_MODEL=opus",
            codex_script="fix,fix,pass",
        )
        self.assertEqual(rc, 0, out)
        # 1 initial + 2 fix resumes
        self.assertEqual(len(c_calls), 3)
        self.assertEqual(c_calls[0]["model"], "sonnet")
        self.assertEqual(c_calls[1]["model"], "sonnet")
        self.assertEqual(c_calls[2]["model"], "opus")
        self.assertEqual(len(x_calls), 3)
        self.assertTrue((repo / "src" / "Q01.py").is_file())
        usage_tsv = (proj / "usage.tsv").read_text(encoding="utf-8")
        self.assertIn("RFIX:CONTINUE", usage_tsv)

    def test_max_cycles_exceeded_stops_and_saves_to_stopped_branch(self):
        q = "次の番号：Q10\n\n## 次にやる\n- Q01 直らない項目\n\n## 済んだもの\n"
        rc, out, proj, repo, c_calls, x_calls = self._run_relay(
            q,
            cfg_extra="REVIEW_MAX_FIX_CYCLES=1",
            codex_script="fix,fix",
        )
        self.assertEqual(rc, 2, out)
        self.assertIn("blocking 指摘が 1 回の修正でも残った", out)
        self.assertFalse((repo / "src" / "Q01.py").exists())
        branches = run_git(repo, "branch", "--list", "relay/stopped/*").stdout
        self.assertIn("relay/stopped/", branches)

    def test_skips_codex_when_only_non_code_paths_changed(self):
        q = "次の番号：Q10\n\n## 次にやる\n- Q01 ドキュメント更新\n\n## 済んだもの\n"
        rc, out, proj, repo, c_calls, x_calls = self._run_relay(
            q, codex_script="fix", claude_mode="docs_only"
        )
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(x_calls), 0)
        self.assertTrue((repo / "docs" / "Q01.md").is_file())

    def test_preserves_approval_stop_after_codex_review_fix(self):
        q = "次の番号：Q10\n\n## 次にやる\n- Q01 [要承認] [排他:All] 承認が必要な変更\n\n## 済んだもの\n"
        rc, out, proj, repo, c_calls, x_calls = self._run_relay(
            q, codex_script="fix,pass"
        )
        self.assertEqual(rc, 2, out)
        self.assertIn("要承認で止まった", out)
        self.assertIn("- Q01 done", (proj / "queue.md").read_text(encoding="utf-8"))
        self.assertTrue((repo / "src" / "Q01.py").is_file())

    def test_separate_bugs_handover_and_new_md(self):
        q = "次の番号：Q10\n\n## 次にやる\n- Q01 別件バグテスト\n\n## 済んだもの\n"
        rc, out, proj, _repo, _c, _x = self._run_relay(
            q,
            cfg_extra="REVIEW_SEPARATE_BUGS=handover\nREVIEW_SEPARATE_BUGS_MAX=2",
            codex_script="pass_sep",
        )
        self.assertEqual(rc, 0, out)
        ho = (proj / "handover").read_text(encoding="utf-8")
        self.assertIn("REVIEW_BUG(Q01/優先:高): 別件高優先バグ", ho)
        self.assertIn("REVIEW_BUG(Q01/優先:通常): 別件通常バグ", ho)
        self.assertNotIn("別件3件目", ho)

        rc2, out2, proj2, _repo2, _c2, _x2 = self._run_relay(
            q,
            cfg_extra="REVIEW_SEPARATE_BUGS=new_md\nREVIEW_SEPARATE_BUGS_MAX=2",
            codex_script="pass_sep",
        )
        self.assertEqual(rc2, 0, out2)
        q2 = (proj2 / "queue.md").read_text(encoding="utf-8")
        # Q_TAKE=3 (Q10..Q12) is pre-allocated, so Q?901/Q?902 become Q13/Q14 with high priority first
        self.assertIn("- Q13 （Codex指摘・Q01由来）別件高優先バグ", q2)
        self.assertIn("- Q14 （Codex指摘・Q01由来）別件通常バグ", q2)
        self.assertLess(q2.index("別件高優先バグ"), q2.index("別件通常バグ"))
        self.assertNotIn("別件3件目", q2)

    def test_rebase_conflict_fix_triggers_codex_fix_diff_review(self):
        q = "次の番号：Q10\n\n## 次にやる\n- Q01 衝突する項目\n\n## 済んだもの\n"
        rc, out, proj, repo, c_calls, x_calls = self._run_relay(
            q,
            codex_script="pass,pass",
            claude_mode="conflict_then_rebase",
        )
        self.assertEqual(rc, 0, out)
        # 1st codex review (full), then merge conflict -> claude resume -> 2nd codex review (fix_diff)
        self.assertEqual(len(x_calls), 2)
        self.assertFalse(x_calls[0]["has_fix_diff"])
        self.assertTrue(x_calls[1]["has_fix_diff"])
        self.assertEqual((repo / "src" / "app.py").read_text(encoding="utf-8").strip(), "v = 'resolved'")

    def test_transient_codex_error_retries_without_rerunning_claude(self):
        q = "次の番号：Q10\n\n## 次にやる\n- Q01 一時障害リトライ\n\n## 済んだもの\n"
        rc, out, proj, repo, c_calls, x_calls = self._run_relay(
            q,
            codex_script="transient,transient,pass",
        )
        self.assertEqual(rc, 0, out)
        # Claude ran only once; after transient error + backoff, lane resumed at merge_only (review)
        self.assertEqual(len(c_calls), 1)
        self.assertGreaterEqual(len(x_calls), 2)
        self.assertTrue((repo / "src" / "Q01.py").is_file())
        self.assertIn("- Q01 done", (proj / "queue.md").read_text(encoding="utf-8"))

    def test_backend_priority_and_mixed_items(self):
        # config=claude, env=codex, Q01 has [レビュー:claude] (wins over env), Q02 inherits env=codex
        q = (
            "次の番号：Q10\n\n## 次にやる\n"
            "- Q01 [レビュー:claude] Claude側レビュー\n"
            "- Q02 Codex側レビュー\n"
            "\n## 済んだもの\n"
        )
        rc, out, proj, repo, c_calls, x_calls = self._run_relay(
            q,
            cfg_extra="REVIEW_BACKEND=claude",
            codex_script="pass",
            max_items="2",
            extra_env={"REVIEW_BACKEND": "codex"},
        )
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(c_calls), 2)
        self.assertEqual(c_calls[0]["item"], "Q01")
        self.assertEqual(c_calls[0]["ext_rev"], "0")
        self.assertFalse(c_calls[0]["has_codex_notice"])
        self.assertEqual(c_calls[1]["item"], "Q02")
        self.assertEqual(c_calls[1]["ext_rev"], "1")
        self.assertTrue(c_calls[1]["has_codex_notice"])
        self.assertEqual(len(x_calls), 1)
        self.assertTrue((repo / "src" / "Q01.py").is_file())
        self.assertTrue((repo / "src" / "Q02.py").is_file())

    def test_empty_code_paths_skips_codex_review(self):
        # CRA-004: CODE_PATHS="" skips review per design
        q = "次の番号：Q10\n\n## 次にやる\n- Q01 空CODE_PATHS\n\n## 済んだもの\n"
        rc, out, proj, repo, _c, x_calls = self._run_relay(
            q, cfg_extra='CODE_PATHS=""', codex_script="fix"
        )
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(x_calls), 0)
        self.assertTrue((repo / "src" / "Q01.py").is_file())

    def test_invalid_code_paths_fails_closed_instead_of_skipping(self):
        # CRA-003: git diff nonzero must STOP, never mark review_passed_head
        q = "次の番号：Q10\n\n## 次にやる\n- Q01 不正pathspec\n\n## 済んだもの\n"
        rc, out, proj, repo, _c, x_calls = self._run_relay(
            q, cfg_extra='CODE_PATHS=":(glob"', codex_script="pass"
        )
        self.assertEqual(rc, 2, out)
        self.assertIn("CODE_PATHS の差分取得に失敗した", out)
        self.assertEqual(len(x_calls), 0)
        self.assertFalse((repo / "src" / "Q01.py").exists())

    def test_crash_recovery_from_review_stopped_and_review_fixing(self):
        # CRA-001: phase=review_stopped with STOP state must not re-review or merge on restart
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            repo = base / "repo"
            trace_dir = base / "trace"
            trace_dir.mkdir()
            init_repo(repo)
            proj = home / "proj"
            proj.mkdir(parents=True)
            wt = pathlib.Path(f"{repo}-lanes") / "1"
            run_git(repo, "worktree", "add", "-B", "relay/lane1", str(wt), "main")
            (wt / "src" / "Q01.py").write_text("bad = True\n", encoding="utf-8")
            run_git(wt, "add", "src/Q01.py")
            run_git(wt, "commit", "-m", "bad impl")

            lane_dir = proj / "lanes" / "1"
            lane_dir.mkdir(parents=True)
            (lane_dir / "item").write_text("Q01\n", encoding="utf-8")
            (lane_dir / "line").write_text("- Q01 クラッシュ復旧\n", encoding="utf-8")
            (lane_dir / "model").write_text("sonnet\n", encoding="utf-8")
            (lane_dir / "review_backend").write_text("codex\n", encoding="utf-8")
            (lane_dir / "phase").write_text("review_stopped\n", encoding="utf-8")
            (lane_dir / "state").write_text("STOP: Q01 上限到達済み\n", encoding="utf-8")
            (lane_dir / "start").write_text("12/18 11:00\n", encoding="utf-8")

            (proj / "config").write_text(
                f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\nCODE_PATHS="src"\nREVIEW_BACKEND=codex\n',
                encoding="utf-8",
            )
            (proj / "queue.md").write_text(
                "次の番号：Q10\n\n## 次にやる\n- Q01 クラッシュ復旧\n\n## 済んだもの\n",
                encoding="utf-8",
            )
            fake_claude = base / "fake-claude"
            fake_claude.write_text(STUB_CLAUDE, encoding="utf-8")
            fake_claude.chmod(0o755)
            fake_codex = base / "fake-codex"
            fake_codex.write_text(STUB_CODEX, encoding="utf-8")
            fake_codex.chmod(0o755)
            env = dict(
                os.environ,
                AGENT_RELAY_HOME=str(home),
                CLAUDE_BIN=str(fake_claude),
                CODEX_BIN=str(fake_codex),
                TEST_TRACE_DIR=str(trace_dir),
                TEST_CODEX_SCRIPT="pass",
                POLL_INTERVAL="1",
                BACKOFF_SEC="1",
                MAX_FAILS="2",
                GIT_CONFIG_GLOBAL="/dev/null",
                GIT_CONFIG_NOSYSTEM="1",
            )
            res = subprocess.run([str(RELAY), "proj", "1"], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertFalse((repo / "src" / "Q01.py").exists())
            self.assertFalse((trace_dir / "codex_calls.jsonl").exists())
            self.assertIn("relay/stopped/", run_git(repo, "branch", "--list", "relay/stopped/*").stdout)

        # CRA-005: phase=review_fixing with empty state resumes dedicated fix prompt using checkpoint
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            repo = base / "repo"
            trace_dir = base / "trace"
            trace_dir.mkdir()
            init_repo(repo)
            proj = home / "proj"
            proj.mkdir(parents=True)
            wt = pathlib.Path(f"{repo}-lanes") / "1"
            run_git(repo, "worktree", "add", "-B", "relay/lane1", str(wt), "main")
            (wt / "src" / "Q01.py").write_text("v = 0\n", encoding="utf-8")
            run_git(wt, "add", "src/Q01.py")
            run_git(wt, "commit", "-m", "impl Q01")
            head1 = run_git(wt, "rev-parse", "HEAD").stdout.strip()

            rev_dir = proj / "review"
            rev_dir.mkdir(parents=True)
            r1_json = rev_dir / "r1.json"
            r1_json.write_text(json.dumps({
                "schema_version": 1,
                "verdict": "request_changes",
                "blocking": [{
                    "id": "B1", "file": "src/Q01.py", "line": "1",
                    "summary": "fix this bug", "repro": "zero div", "fix_hint": "check",
                }],
                "previous_blocking_status": [],
                "separate_bugs": [],
                "notes": [],
                "summary": "1 blocking",
            }, ensure_ascii=False), encoding="utf-8")

            lane_dir = proj / "lanes" / "1"
            lane_dir.mkdir(parents=True)
            (lane_dir / "item").write_text("Q01\n", encoding="utf-8")
            (lane_dir / "line").write_text("- Q01 修正途中復旧\n", encoding="utf-8")
            (lane_dir / "model").write_text("sonnet\n", encoding="utf-8")
            (lane_dir / "session").write_text("sess-Q01\n", encoding="utf-8")
            (lane_dir / "done.md").write_text("- Q01 done\n", encoding="utf-8")
            (lane_dir / "review_backend").write_text("codex\n", encoding="utf-8")
            (lane_dir / "phase").write_text("review_fixing\n", encoding="utf-8")
            (lane_dir / "review_checkpoint.json").write_text(json.dumps({
                "schema_version": 1, "round": 1, "total_rounds": 1,
                "last_json": str(r1_json), "last_head": head1, "verdict": "request_changes",
            }), encoding="utf-8")
            (lane_dir / "start").write_text("12/18 11:00\n", encoding="utf-8")

            (proj / "config").write_text(
                f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\nCODE_PATHS="src"\nREVIEW_BACKEND=codex\n',
                encoding="utf-8",
            )
            (proj / "queue.md").write_text(
                "次の番号：Q10\n\n## 次にやる\n- Q01 修正途中復旧\n\n## 済んだもの\n",
                encoding="utf-8",
            )
            fake_claude = base / "fake-claude"
            fake_claude.write_text(STUB_CLAUDE, encoding="utf-8")
            fake_claude.chmod(0o755)
            fake_codex = base / "fake-codex"
            fake_codex.write_text(STUB_CODEX, encoding="utf-8")
            fake_codex.chmod(0o755)
            env = dict(
                os.environ,
                AGENT_RELAY_HOME=str(home),
                CLAUDE_BIN=str(fake_claude),
                CODEX_BIN=str(fake_codex),
                TEST_TRACE_DIR=str(trace_dir),
                TEST_CODEX_SCRIPT="pass",
                POLL_INTERVAL="1",
                BACKOFF_SEC="1",
                MAX_FAILS="2",
                GIT_CONFIG_GLOBAL="/dev/null",
                GIT_CONFIG_NOSYSTEM="1",
            )
            res = subprocess.run([str(RELAY), "proj", "1"], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            c_calls = [json.loads(l) for l in (trace_dir / "claude_calls.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(c_calls), 1)
            self.assertTrue(c_calls[0]["is_resume"])
            self.assertIn("blocking", c_calls[0]["prompt_head"])
            self.assertTrue((repo / "src" / "Q01.py").is_file())


if __name__ == "__main__":
    unittest.main()
