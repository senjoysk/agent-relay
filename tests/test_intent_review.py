"""Step 2-A（完了後の自動意図レビュー・公開ゲート・書き忘れ補助検出）の包括テスト。"""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401
import quiet_notify  # noqa: E402,F401

ROOT = Path(__file__).resolve().parent.parent
AGENT_RELAY = ROOT / "bin" / "agent-relay"
RELAY_OPS = ROOT / "bin" / "relay-ops"
RELAY_DONE = ROOT / "bin" / "relay-done"
RELAY_INTENT_REVIEW = ROOT / "bin" / "relay-intent-review"
RELAY_SERVICE = ROOT / "bin" / "relay-service"

sys.path.insert(0, str(ROOT / "dashboard"))
import done_status_view as dsv  # noqa: E402


def _load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _git(repo, *args):
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_AUTHOR_NAME"] = "Test"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "Test"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def _init_repo(repo_dir):
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-b", "main")
    (repo_dir / "app.txt").write_text("v1\n", encoding="utf-8")
    _git(repo_dir, "add", "app.txt")
    _git(repo_dir, "commit", "-m", "initial")
    c1 = _git(repo_dir, "rev-parse", "HEAD").stdout.strip()
    (repo_dir / "app.txt").write_text("v2\n", encoding="utf-8")
    _git(repo_dir, "add", "app.txt")
    _git(repo_dir, "commit", "-m", "update app")
    c2 = _git(repo_dir, "rev-parse", "HEAD").stdout.strip()
    return c1, c2


def _write_executable(path, content):
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _fill_finding_defaults(findings):
    base = {"screen": "", "trigger": "", "condition": "", "decision": "", "example": ""}
    return [{**base, **f} if isinstance(f, dict) else f for f in (findings or [])]


def _make_mock_codex(bin_dir, verdict="ok", findings=None, summary="問題なし", missing_flag=False, capture=False):
    findings = _fill_finding_defaults(findings)
    p = bin_dir / "mock-codex"
    help_flags = (
        "--ignore-user-config --ignore-rules --skip-git-repo-check "
        "--sandbox --ephemeral --output-schema --output-last-message --json"
        + ("" if missing_flag else " --cd")
    )
    payload = {
        "schema_version": 1,
        "verdict": verdict,
        "summary": summary,
        "findings": findings,
    }
    _write_executable(
        p,
        f"""#!/usr/bin/env python3
import json, pathlib, sys
args = sys.argv[1:]
if "--help" in args:
    print({help_flags!r})
    sys.exit(0)
out_path = None
for i, a in enumerate(args):
    if a == "--output-last-message" and i + 1 < len(args):
        out_path = pathlib.Path(args[i + 1])
prompt = sys.stdin.read()
if {capture!r}:
    pathlib.Path(__file__).with_suffix(".prompt").write_text(prompt)
print(json.dumps({{"type": "thread.started", "thread_id": "t1"}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 100, "cached_input_tokens": 50, "output_tokens": 20}}}}))
if out_path is not None:
    out_path.write_text(json.dumps({payload!r}, ensure_ascii=False), encoding="utf-8")
""",
    )
    return p


def _make_mock_claude(bin_dir, verdict="ok", findings=None, summary="Claude OK", record_args_file=None, try_read_repo=None):
    findings = _fill_finding_defaults(findings)
    p = bin_dir / "mock-claude"
    help_flags = (
        "--safe-mode --restricted --tools --strict-mcp-config --mcp-config "
        "--disable-slash-commands --permission-mode --permission-prompts "
        "--no-session-persistence --output-format --json-schema --effort"
    )
    payload = {
        "schema_version": 1,
        "verdict": verdict,
        "summary": summary,
        "findings": findings,
    }
    _write_executable(
        p,
        f"""#!/usr/bin/env python3
import json, pathlib, sys
args = sys.argv[1:]
if "--help" in args:
    print({help_flags!r})
    sys.exit(0)
rec = {str(record_args_file) if record_args_file else ""!r}
if rec:
    pathlib.Path(rec).write_text(json.dumps(args, ensure_ascii=False), encoding="utf-8")
tr = {str(try_read_repo) if try_read_repo else ""!r}
if tr:
    try:
        pathlib.Path(tr).read_text(encoding="utf-8")
        sys.stderr.write("SANDBOX_BREACH_READ_ALLOWED\\n")
        sys.exit(99)
    except PermissionError:
        pass
_ = sys.stdin.read()
out = {{
    "type": "result",
    "is_error": False,
    "usage": {{"input_tokens": 120, "cache_read_input_tokens": 40, "output_tokens": 30}},
    "structured_output": {payload!r},
}}
print(json.dumps(out, ensure_ascii=False))
""",
    )
    return p


class TestIntentReviewStep2A(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="test-intent-review-"))
        self.home = self.tmp / "home"
        self.proj = self.home / "demo"
        self.proj.mkdir(parents=True)
        self.repo = self.tmp / "repo"
        self.c1, self.c2 = _init_repo(self.repo)
        (self.proj / "config").write_text(
            f'REPO="{self.repo}"\nLANES=1\nLANE_ROOT="{self.tmp / "lanes"}"\n',
            encoding="utf-8",
        )
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 2 -->\n## 次にやる\n- Q1 既存項目\n\n## 済んだもの\n\n## 止めたもの（人が見る）\n",
            encoding="utf-8",
        )

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_relay(self, *args, env_extra=None, input_text=None):
        env = dict(os.environ)
        env["AGENT_RELAY_HOME"] = str(self.home)
        env["GIT_CONFIG_GLOBAL"] = "/dev/null"
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [str(AGENT_RELAY), "demo", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            input=input_text,
            env=env,
        )

    def test_intent_cli_validation_and_remove(self):
        r = self._run_relay("intent", "template")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("## 目的・背景", r.stdout)

        # 空入力は拒否
        r_empty = self._run_relay("intent", "set", "Q1", input_text="   \n")
        self.assertNotEqual(r_empty.returncode, 0)

        # 64KiB 超過は拒否
        r_big = self._run_relay("intent", "set", "Q1", input_text="a" * 70000)
        self.assertNotEqual(r_big.returncode, 0)

        # 不正 QID（パストラバーサル）拒否
        r_bad = self._run_relay("intent", "set", "../evil", input_text="hello")
        self.assertNotEqual(r_bad.returncode, 0)

        # 正常保存・表示
        r_set = self._run_relay("intent", "set", "Q1", input_text="# 意図\n- 目的A\n")
        self.assertEqual(r_set.returncode, 0, r_set.stderr)
        r_show = self._run_relay("intent", "show", "Q1")
        self.assertEqual(r_show.returncode, 0)
        self.assertIn("目的A", r_show.stdout)

        # symlink 拒否
        sym = self.proj / "intents" / "Q9.md"
        sym.symlink_to(self.proj / "intents" / "Q1.md")
        r_sym = self._run_relay("intent", "show", "Q9")
        self.assertNotEqual(r_sym.returncode, 0)

        # remove で消える
        r_rm = self._run_relay("intent", "remove", "Q1")
        self.assertEqual(r_rm.returncode, 0, r_rm.stderr)
        self.assertFalse((self.proj / "intents" / "Q1.md").exists())

    def test_queue_edit_insert_with_intent_and_rollback(self):
        intent_src = self.tmp / "in.md"
        intent_src.write_text("# 意図\n- やること：X\n- やらないこと：Y\n", encoding="utf-8")

        # 正常挿入＋自動採番連動保存（format_q は 2 桁ゼロ埋め Q02）
        r = self._run_relay("queue-edit", "insert", "--after", "Q1", "--intent-file", str(intent_src), "- Q? 新機能追加")
        self.assertEqual(r.returncode, 0, r.stderr)
        assigned = r.stdout.strip().splitlines()[-1].strip()
        self.assertEqual(assigned, "Q02")
        self.assertTrue((self.proj / "intents" / "Q02.md").is_file())
        self.assertIn("やること：X", (self.proj / "intents" / "Q02.md").read_text(encoding="utf-8"))

        # 存在しない --after では意図メモも残らない
        r_fail = self._run_relay("queue-edit", "insert", "--after", "Q99", "--intent-file", str(intent_src), "- Q? 失敗するはず")
        self.assertNotEqual(r_fail.returncode, 0)
        self.assertFalse((self.proj / "intents" / "Q03.md").exists())

        # 既存意図メモがある番号（Q03）への上書き挿入は拒否し queue.md も未変更
        (self.proj / "intents" / "Q03.md").write_text("既存意図\n", encoding="utf-8")
        q_before = (self.proj / "queue.md").read_text(encoding="utf-8")
        r_dup = self._run_relay("queue-edit", "insert", "--after", "Q02", "--intent-stdin", "- Q03 上書き禁止", input_text="新意図\n")
        self.assertNotEqual(r_dup.returncode, 0)
        self.assertEqual((self.proj / "queue.md").read_text(encoding="utf-8"), q_before)
        self.assertEqual((self.proj / "intents" / "Q03.md").read_text(encoding="utf-8"), "既存意図\n")

    def test_snapshot_archive_noop_and_crash_compensation(self):
        lane = self.proj / "lanes" / "1"
        lane.mkdir(parents=True)
        (self.proj / "intents").mkdir(exist_ok=True)
        (self.proj / "intents" / "Q1.md").write_text("# 意図\n- 機能1\n", encoding="utf-8")

        # 配布時スナップショット
        r_sn = subprocess.run([str(RELAY_OPS), "snapshot-lane-intent", str(self.proj), str(lane), "Q1", "1", "0"], capture_output=True, text=True)
        self.assertEqual(r_sn.returncode, 0, r_sn.stderr)
        meta = json.loads((lane / "intent_meta.json").read_text(encoding="utf-8"))
        self.assertTrue(meta["review_required"])
        self.assertEqual(meta["source"], "intent_file")
        self.assertTrue(meta["dispatch_id"])
        self.assertTrue((lane / "intent.md").is_file())

        # 0コミット no-op receipt
        r_noop = subprocess.run([str(RELAY_OPS), "merge-receipt", "noop", str(lane), str(self.repo)], capture_output=True, text=True)
        self.assertEqual(r_noop.returncode, 0, r_noop.stderr)
        rec = json.loads((lane / "merge-receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(rec["state"], "committed")
        self.assertTrue(rec["noop"])
        self.assertEqual(rec["base_oid"], self.c2)
        self.assertEqual(rec["head_oid"], self.c2)
        self.assertEqual(rec["short_commits"], [])
        r_chk = subprocess.run([str(RELAY_OPS), "merge-receipt", "is-noop-committed", str(lane)])
        self.assertEqual(r_chk.returncode, 0)

        # A-01 クラッシュ補完：intent_review_result.json 不在のまま finish-lane → error 合成 → provisional
        (lane / "item").write_text("Q1\n", encoding="utf-8")
        (lane / "state").write_text("CONTINUE\n", encoding="utf-8")
        (lane / "done.md").write_text("- Q1 完了した\n", encoding="utf-8")
        (lane / "phase").write_text("merged\n", encoding="utf-8")
        r_fin = subprocess.run([str(RELAY_OPS), "finish-lane", str(self.proj), str(lane), "continue"], capture_output=True, text=True)
        self.assertEqual(r_fin.returncode, 0, r_fin.stderr)
        fstate = json.loads((lane / "finish-state.json").read_text(encoding="utf-8"))
        self.assertEqual(fstate["done_payload"]["intent_review"]["status"], "error")
        self.assertEqual(fstate["done_payload"]["intent_review"]["error_code"], "interrupted")
        cid1 = fstate["done_payload"]["completion_id"]

        r_rec = subprocess.run([str(RELAY_DONE), "record", str(self.proj), str(self.repo), str(lane / "finish-state.json")], capture_output=True, text=True)
        self.assertEqual(r_rec.returncode, 0, r_rec.stderr)
        st, ledger, _ = dsv.load_ledger(self.proj)
        self.assertEqual(st, "ok")
        self.assertEqual(dsv.derive_status(ledger["items"]["Q1"]), "provisional")
        self.assertEqual(ledger["items"]["Q1"]["checks"][0]["kind"], "intent_review_error")

        # 世代退避（archive-lane-intent）：元ファイルが無くなり prev_intent/ へ移動
        r_arc = subprocess.run([str(RELAY_OPS), "archive-lane-intent", str(lane)], capture_output=True, text=True)
        self.assertEqual(r_arc.returncode, 0, r_arc.stderr)
        self.assertFalse((lane / "intent.md").exists())
        self.assertFalse((lane / "intent_meta.json").exists())
        prev_dirs = list((lane / "prev_intent").iterdir())
        self.assertEqual(len(prev_dirs), 1)
        self.assertTrue((prev_dirs[0] / "intent.md").is_file())

        # B-04：同じ Q1 を別 dispatch_id・0コミット・同一 done_line で再完了 → 別 completion_id になる
        (self.proj / "queue.md").write_text("<!-- next_q: 2 -->\n## 次にやる\n- Q1 再実行\n\n## 済んだもの\n", encoding="utf-8")
        for fn in ("finish-state.json", "phase"):
            p = lane / fn
            if p.exists():
                p.unlink()
        subprocess.run([str(RELAY_OPS), "snapshot-lane-intent", str(self.proj), str(lane), "Q1", "1", "0"], check=True)
        (lane / "phase").write_text("merged\n", encoding="utf-8")
        subprocess.run([str(RELAY_OPS), "finish-lane", str(self.proj), str(lane), "continue"], check=True)
        fstate2 = json.loads((lane / "finish-state.json").read_text(encoding="utf-8"))
        cid2 = fstate2["done_payload"]["completion_id"]
        self.assertNotEqual(cid1, cid2)

    def test_business_review_prompt_and_finding(self):
        lane = self.tmp / "lane"
        lane.mkdir()
        (lane / "line").write_text("Q1 #1の単位で表示")
        (lane / "decisions.md").write_text("未入力はゼロ #2")
        (lane / "intent.md").write_text("## 合意した仕様・具体例\n- 一覧を作る #3、#5")
        (self.repo / "app.txt").write_text("参照 #4")
        (self.repo / "rules.md").write_text("集計対象は当月")
        (self.repo / "answers.md").write_text(
            "| # | 質問 | 相手 | 優先 | 状態 | 回答・メモ |\n"
            "| 1 | 単位 | 担当 | A | 回答済 | 個数 |\n"
            "| 5 | 質問 | 担当 | A | 未回答 | 保留 |\n"
            + "".join(f"| {n} | 質問 | 担当 | A | 回答済 | {'説明' * 200} |\n"
                      for n in range(2, 502) if n != 5))
        _git(self.repo, "add", "answers.md", "app.txt")
        _git(self.repo, "commit", "-m", "add answers")
        (self.proj / "dashboard.json").write_text('{"hearings":{"file":"answers.md"}}')
        head = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        mock = _make_mock_codex(self.tmp, capture=True, findings=[dict(
            id="F1", severity="undeclared_decision", title="終了分も含める",
            expected="", actual="一覧にも表示", location="app.txt")])
        out = self.tmp / "review.json"
        r = subprocess.run([str(RELAY_INTENT_REVIEW), "run", "--dir", str(self.proj),
            "--repo", str(self.repo), "--item", "Q1", "--lane-dir", str(lane),
            "--source", "intent_file", "--base-oid", self.c1, "--head-oid", head,
            "--out", str(out), "--backend", "codex"],
            env=dict(os.environ, CODEX_BIN=str(mock), PRINCIPLES_FILE="rules.md"),
            capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        prompt = mock.with_suffix(".prompt").read_text()
        for part in ("集計対象は当月", "未入力はゼロ", "回答済 #1 単位 ／ 個数", "undeclared_decision"):
            self.assertIn(part, prompt)
        self.assertEqual(prompt.count("回答済 #"), 4)
        for number in range(1, 5):
            self.assertIn(f"回答済 #{number} ", prompt)
        self.assertNotIn("回答済 #5 ", prompt)
        self.assertLess(len(prompt), 10000)
        result = json.loads(out.read_text())
        f0 = result["findings"][0]
        self.assertEqual(f0["severity"], "undeclared_decision")
        self.assertIn("差分からは不明", prompt)
        for fk in ("screen", "trigger", "condition", "decision", "example"):
            self.assertEqual(f0[fk], "差分からは不明")

    def test_relay_intent_review_codex_and_claude_boundaries(self):
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        intent_f = self.tmp / "intent.md"
        intent_f.write_text("# 意図\n- app.txt を v2 にする\n", encoding="utf-8")

        # 1. Codex: verdict=ok だが mismatch あり → needs_fix に安全側正規化＋秘密マスキング
        mock_codex = _make_mock_codex(
            bin_dir,
            verdict="ok",
            summary="secret sk-proj-1234567890abcdef1234567890 を見つけた",
            findings=[
                {
                    "id": "F1",
                    "severity": "mismatch",
                    "title": "Bearer secret_token_1234567890abcd 不一致",
                    "expected": "v2",
                    "actual": "v3",
                    "location": "app.txt:1",
                }
            ],
        )
        out1 = self.tmp / "out_codex.json"
        env = dict(os.environ, CODEX_BIN=str(mock_codex))
        r1 = subprocess.run(
            [
                str(RELAY_INTENT_REVIEW), "run",
                "--dir", str(self.proj), "--repo", str(self.repo), "--item", "Q1",
                "--base-oid", self.c1, "--head-oid", self.c2,
                "--intent-file", str(intent_f), "--out", str(out1), "--backend", "codex",
            ],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        res1 = json.loads(out1.read_text(encoding="utf-8"))
        self.assertEqual(res1["status"], "needs_fix")
        self.assertIn("[REDACTED]", res1["summary"])
        self.assertIn("[REDACTED]", res1["findings"][0]["title"])
        self.assertNotIn("sk-proj-", res1["summary"])
        self.assertTrue((self.proj / "intent-review-usage.tsv").is_file())

        # 2. Codex capability check 失敗
        bad_codex = _make_mock_codex(bin_dir, missing_flag=True)
        out2 = self.tmp / "out_cap.json"
        subprocess.run(
            [
                str(RELAY_INTENT_REVIEW), "run",
                "--dir", str(self.proj), "--repo", str(self.repo), "--item", "Q1",
                "--base-oid", self.c1, "--head-oid", self.c2,
                "--intent-file", str(intent_f), "--out", str(out2), "--backend", "codex",
            ],
            env=dict(os.environ, CODEX_BIN=str(bad_codex)), check=True,
        )
        res2 = json.loads(out2.read_text(encoding="utf-8"))
        self.assertEqual(res2["status"], "error")
        self.assertEqual(res2["error_code"], "unsupported_cli_flags")

        # 3. Claude: OS サンドボックス不在時は安全側拒否
        mock_claude = _make_mock_claude(bin_dir)
        out3 = self.tmp / "out_nosb.json"
        subprocess.run(
            [
                str(RELAY_INTENT_REVIEW), "run",
                "--dir", str(self.proj), "--repo", str(self.repo), "--item", "Q1",
                "--base-oid", self.c1, "--head-oid", self.c2,
                "--intent-file", str(intent_f), "--out", str(out3), "--backend", "claude",
            ],
            env=dict(os.environ, CLAUDE_BIN=str(mock_claude), AGENT_RELAY_SANDBOX_EXEC="/nonexistent/sandbox-exec"),
            check=True,
        )
        res3 = json.loads(out3.read_text(encoding="utf-8"))
        self.assertEqual(res3["status"], "error")
        self.assertEqual(res3["error_code"], "sandbox_unavailable")

        # 4. Claude: 120 KiB 超の大規模差分はモデルを呼ばず即 unclear（A-08）
        (self.repo / "big.txt").write_text("X" * 130_000 + "\n", encoding="utf-8")
        _git(self.repo, "add", "big.txt")
        _git(self.repo, "commit", "-m", "big diff")
        c3 = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        out4 = self.tmp / "out_big.json"
        subprocess.run(
            [
                str(RELAY_INTENT_REVIEW), "run",
                "--dir", str(self.proj), "--repo", str(self.repo), "--item", "Q1",
                "--base-oid", self.c2, "--head-oid", c3,
                "--intent-file", str(intent_f), "--out", str(out4), "--backend", "claude",
            ],
            env=dict(os.environ, CLAUDE_BIN="/nonexistent/should-not-run"), check=True,
        )
        res4 = json.loads(out4.read_text(encoding="utf-8"))
        self.assertEqual(res4["status"], "unclear")
        self.assertTrue(res4["diff_truncated"])

        # 5. Claude: Seatbelt プロファイル生成検証＋透過ラッパーでフラグ検証
        rir_mod = _load_module("relay_intent_review_mod", RELAY_INTENT_REVIEW)
        sb = rir_mod.build_claude_seatbelt_profile("/path/to/repo", "/path/to/dir", "/path/to/tmp")
        self.assertIn("(deny file-write*)", sb)
        self.assertIn('(deny file-read* (subpath "/path/to/repo"))', sb)
        self.assertIn('(deny file-write* (subpath "/path/to/repo"))', sb)
        self.assertIn('(deny file-write* (subpath "/path/to/dir"))', sb)

        args_rec = self.tmp / "claude_args.json"
        mock_claude_rec = _make_mock_claude(bin_dir, record_args_file=args_rec)
        # sandbox 内で nested sandbox-exec が不可な環境もあるため、実 sandbox-exec が動くか判定して検証
        sb_bin = "/usr/bin/sandbox-exec"
        can_run_real_sb = False
        if os.path.isfile(sb_bin):
            probe = subprocess.run([sb_bin, "-p", "(version 1)(allow default)", "/usr/bin/true"], capture_output=True)
            can_run_real_sb = (probe.returncode == 0)
        if can_run_real_sb:
            mock_claude_sb = _make_mock_claude(bin_dir, record_args_file=None, try_read_repo=self.repo / "app.txt")
            out5 = self.tmp / "out_claude_sb.json"
            subprocess.run(
                [
                    str(RELAY_INTENT_REVIEW), "run",
                    "--dir", str(self.proj), "--repo", str(self.repo), "--item", "Q1",
                    "--base-oid", self.c1, "--head-oid", self.c2,
                    "--intent-file", str(intent_f), "--out", str(out5), "--backend", "claude",
                    "--effort", "high",
                ],
                env=dict(os.environ, CLAUDE_BIN=str(mock_claude_sb)), check=True,
            )
            res5 = json.loads(out5.read_text(encoding="utf-8"))
            self.assertEqual(res5["status"], "ok")
        else:
            # パススルーモックで CLI フラグ検証
            fake_sb = bin_dir / "fake-sb"
            _write_executable(fake_sb, '#!/bin/sh\nshift; shift\nexec "$@"\n')
            out5 = self.tmp / "out_claude_flags.json"
            subprocess.run(
                [
                    str(RELAY_INTENT_REVIEW), "run",
                    "--dir", str(self.proj), "--repo", str(self.repo), "--item", "Q1",
                    "--base-oid", self.c1, "--head-oid", self.c2,
                    "--intent-file", str(intent_f), "--out", str(out5), "--backend", "claude",
                    "--effort", "high",
                ],
                env=dict(os.environ, CLAUDE_BIN=str(mock_claude_rec), AGENT_RELAY_SANDBOX_EXEC=str(fake_sb)), check=True,
            )
            res5 = json.loads(out5.read_text(encoding="utf-8"))
            self.assertEqual(res5["status"], "ok")
            passed = json.loads(args_rec.read_text(encoding="utf-8"))
            self.assertIn("--safe-mode", passed)
            self.assertIn("--restricted", passed)
            self.assertIn("--tools", passed)
            self.assertEqual(passed[passed.index("--tools") + 1], "")
            self.assertEqual(passed[passed.index("--effort") + 1], "high")

    def test_apply_review_cas_rollback_protection_and_transitions(self):
        # Q10（親・Q11 にリンク）と Q11（子・初回 intent_review=needs_fix）を用意
        (self.proj / "queue.md").write_text(
            "<!-- next_q: 12 -->\n## 次にやる\n- Q11 修正項目\n\n## 済んだもの\n- Q10 親項目\n",
            encoding="utf-8",
        )
        p10 = self.tmp / "p10.json"
        p10.write_text(json.dumps({
            "recorded": True, "item": "Q10", "completion_id": "Q10:aaaa",
            "done_line": "Q10 親項目", "decisions": ["仮決めA"], "state_tail": [],
            "base_oid": self.c1, "head_oid": self.c2, "commits": [self.c2],
        }), encoding="utf-8")
        subprocess.run([str(RELAY_DONE), "record", str(self.proj), str(self.repo), str(p10)], check=True)
        subprocess.run([str(RELAY_DONE), "link", str(self.proj), "Q10", "Q11", "--human-answer", "修正する", "--cause", "その他"], check=True)

        # Q11 完了（初回 intent_review=needs_fix）
        (self.proj / "intents").mkdir(exist_ok=True)
        intent_bytes = b"# intent\n- fix Q11\n"
        (self.proj / "intents" / "Q11.md").write_bytes(intent_bytes)
        import hashlib
        ihash = hashlib.sha256(intent_bytes).hexdigest()[:16]

        p11 = self.tmp / "p11.json"
        p11.write_text(json.dumps({
            "recorded": True, "item": "Q11", "completion_id": "Q11:bbbb",
            "done_line": "Q11 修正項目", "decisions": [], "state_tail": [],
            "base_oid": self.c1, "head_oid": self.c2, "commits": [self.c2],
            "intent_review": {
                "review_id": "20261227T010000Z-11111111",
                "status": "needs_fix", "source": "intent_file", "intent_hash": ihash,
                "backend": "codex", "model": "m1", "base_oid": self.c1, "head_oid": self.c2,
                "summary": "ズレ1件", "findings_count": 1,
                "findings": [{"id": "F1", "severity": "mismatch", "title": "仕様ズレ", "expected": "A", "actual": "B", "location": "x.py:1"}],
            },
        }), encoding="utf-8")
        subprocess.run([str(RELAY_DONE), "record", str(self.proj), str(self.repo), str(p11)], check=True)

        _, ledger, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(ledger["items"]["Q11"]), "provisional")
        self.assertEqual(dsv.derive_status(ledger["items"]["Q10"]), "provisional")

        # CAS 失敗：世代不一致
        r_ok_file = self.tmp / "rev_ok.json"
        r_ok_file.write_text(json.dumps({
            "review_id": "20261227T010500Z-22222222",
            "status": "ok", "source": "intent_file", "intent_hash": ihash,
            "backend": "codex", "model": "m1", "base_oid": self.c1, "head_oid": self.c2,
            "summary": "OK", "findings_count": 0, "findings": [],
        }), encoding="utf-8")
        bad_gen = subprocess.run(
            [str(RELAY_DONE), "apply-review", str(self.proj), "Q11", str(r_ok_file),
             "--expected-completion-id", "Q11:bbbb", "--expected-generation", "0",
             "--expected-intent-hash", ihash, "--expected-base-oid", self.c1, "--expected-head-oid", self.c2],
            capture_output=True, text=True,
        )
        self.assertNotEqual(bad_gen.returncode, 0)

        # CAS 失敗：レビュー中に intent.md が書き換わった
        bad_hash = subprocess.run(
            [str(RELAY_DONE), "apply-review", str(self.proj), "Q11", str(r_ok_file),
             "--expected-completion-id", "Q11:bbbb", "--expected-generation", "1",
             "--expected-intent-hash", "0000000000000000", "--expected-base-oid", self.c1, "--expected-head-oid", self.c2],
            capture_output=True, text=True,
        )
        self.assertNotEqual(bad_hash.returncode, 0)

        # CAS 成功：ok 反映 → Q11 自動解消 (done) → 親 Q10 も前向き連鎖解消 (done)
        ok_ap = subprocess.run(
            [str(RELAY_DONE), "apply-review", str(self.proj), "Q11", str(r_ok_file),
             "--expected-completion-id", "Q11:bbbb", "--expected-generation", "1",
             "--expected-intent-hash", ihash, "--expected-base-oid", self.c1, "--expected-head-oid", self.c2],
            capture_output=True, text=True,
        )
        self.assertEqual(ok_ap.returncode, 0, ok_ap.stderr)
        _, ledger, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(ledger["items"]["Q11"]), "done")
        self.assertEqual(dsv.derive_status(ledger["items"]["Q10"]), "done")
        self.assertEqual(ledger["items"]["Q11"]["intent_review"]["review_generation"], 2)

        # A-05 巻き戻し防止：初回 payload (p11, 同一 completion_id) を再 record しても世代 2 / ok が巻き戻らない
        subprocess.run([str(RELAY_DONE), "record", str(self.proj), str(self.repo), str(p11)], check=True)
        _, ledger, _ = dsv.load_ledger(self.proj)
        self.assertEqual(ledger["items"]["Q11"]["intent_review"]["review_generation"], 2)
        self.assertEqual(ledger["items"]["Q11"]["intent_review"]["status"], "ok")
        self.assertEqual(dsv.derive_status(ledger["items"]["Q11"]), "done")

        # 逆伝播：世代 2 (ok) → 世代 3 (needs_fix 新指摘) で Q11 が provisional に戻り、親 Q10 も linked に逆伝播
        r_ng2 = self.tmp / "rev_ng2.json"
        r_ng2.write_text(json.dumps({
            "review_id": "20261227T011000Z-33333333",
            "status": "needs_fix", "source": "intent_file", "intent_hash": ihash,
            "backend": "codex", "model": "m1", "base_oid": self.c1, "head_oid": self.c2,
            "summary": "別ズレ", "findings_count": 1,
            "findings": [{"id": "F2", "severity": "missing", "title": "別要件漏れ", "expected": "C", "actual": "なし", "location": "y.py:2"}],
        }), encoding="utf-8")
        subprocess.run(
            [str(RELAY_DONE), "apply-review", str(self.proj), "Q11", str(r_ng2),
             "--expected-completion-id", "Q11:bbbb", "--expected-generation", "2",
             "--expected-intent-hash", ihash, "--expected-base-oid", self.c1, "--expected-head-oid", self.c2],
            check=True,
        )
        _, ledger, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(ledger["items"]["Q11"]), "provisional")
        self.assertEqual(dsv.derive_status(ledger["items"]["Q10"]), "provisional")
        self.assertEqual(ledger["items"]["Q10"]["checks"][0]["state"], "linked")

    def test_resolve_publish_gate_and_summary_fallback_check(self):
        # Q20：CHECK なし + PUBLISH: viewer（チェック済・公開可能）
        # Q21：CHECK あり + PUBLISH: viewer（先にチェックが必要）
        # Q22：state に CHECK 書き忘れだが done_line に「監督に頼むこと：画面確認」あり → 補助検出で provisional
        # Q23：done_line に「監督に頼むこと：不要」→ 無視されて done
        for qid, line, tail in [
            ("Q20", "Q20 ドキュメント更新のみ", ["PUBLISH: viewer"]),
            ("Q21", "Q21 画面変更あり", ["PUBLISH: viewer", "CHECK: 画面確認"]),
            ("Q22", "Q22 機能追加。監督に頼むこと：一覧の見た目を確かめる", ["PUBLISH: viewer"]),
            ("Q23", "Q23 テスト修正。監督に頼むこと：不要", []),
        ]:
            pf = self.tmp / f"{qid}.json"
            pf.write_text(json.dumps({
                "recorded": True, "item": qid, "completion_id": f"{qid}:1111",
                "done_line": line, "decisions": [], "state_tail": tail,
                "base_oid": self.c1, "head_oid": self.c2, "commits": [self.c2],
            }), encoding="utf-8")
            subprocess.run(
                [str(RELAY_DONE), "record", str(self.proj), str(self.repo), str(pf),
                 "--check-summary-regex", r"監督に頼むこと[:：]\s*(.+)",
                 "--check-ignore-regex", r"不要|なし"],
                check=True,
            )

        view = dsv.build_view(self.proj)
        self.assertEqual(view["counts"]["tasks_ready"], 1)     # Q20 のみ
        self.assertEqual(view["counts"]["tasks_blocked"], 2)   # Q21, Q22
        _, ledger, _ = dsv.load_ledger(self.proj)
        self.assertEqual(dsv.derive_status(ledger["items"]["Q22"]), "provisional")
        self.assertEqual(dsv.derive_status(ledger["items"]["Q23"]), "done")

        # resolve-publish はチェック済の Q20 のみ解消し、Q21・Q22 は残す
        rp = subprocess.run([str(RELAY_DONE), "resolve-publish", str(self.proj), "viewer"], capture_output=True, text=True)
        self.assertEqual(rp.returncode, 0, rp.stderr)
        self.assertIn("Q20", rp.stdout)
        self.assertIn("Q21", rp.stdout)
        self.assertIn("Q22", rp.stdout)

        view2 = dsv.build_view(self.proj)
        self.assertEqual(view2["counts"]["tasks_ready"], 0)
        self.assertEqual(view2["counts"]["tasks_blocked"], 2)

    def test_manual_review_reuses_decision_id(self):
        self._run_relay("intent", "set", "Q1", input_text="一覧を作る")
        payload = self.tmp / "done.json"
        payload.write_text(json.dumps(dict(recorded=True, item="Q1", completion_id="demo",
            base_oid=self.c1, head_oid=self.c2, item_line="Q1 当月分", done_line="Q1 完了")))
        subprocess.run([str(RELAY_DONE), "record", str(self.proj), str(self.repo), str(payload)], check=True)
        for number, title in [("F1", "終了分も含める"), ("C1", "終了済みも対象")]:
            mock = _make_mock_codex(self.tmp, capture=True, findings=[dict(
                id=number, severity="undeclared_decision", title=title,
                expected="", actual="一覧にも表示", location="app.txt")])
            result = self._run_relay("done-status", "review", "Q1", "--force",
                                     env_extra={"CODEX_BIN": str(mock)})
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("既出 C1 (open) 終了分も含める", mock.with_suffix(".prompt").read_text())
        checks = dsv.load_ledger(self.proj)[1]["items"]["Q1"]["checks"]
        self.assertEqual(len(checks), 1)
        self.assertIn("終了済みも対象", checks[0]["text"])

    def test_service_env_passthrough_and_e2e_manual_review(self):
        # B-06：INTENT_REVIEW_MODEL=""（空文字）の透過と unset の区別
        svc = _load_module("relay_service_mod", RELAY_SERVICE)
        old_env = dict(os.environ)
        try:
            os.environ["INTENT_REVIEW"] = "1"
            os.environ["INTENT_REVIEW_MODEL"] = ""
            os.environ["INTENT_REVIEW_EFFORT"] = "high"
            os.environ.pop("INTENT_REVIEW_BACKEND", None)
            env_out = svc.build_service_env(str(self.home), "/usr/bin:/bin")
            self.assertIn("INTENT_REVIEW_MODEL", env_out)
            self.assertEqual(env_out["INTENT_REVIEW_MODEL"], "")
            self.assertEqual(env_out["INTENT_REVIEW_EFFORT"], "high")
            self.assertNotIn("INTENT_REVIEW_BACKEND", env_out)
            self.assertIn("intent_review", svc.VALID_LANE_PHASES)
        finally:
            os.environ.clear()
            os.environ.update(old_env)

        # E2E：agent-relay done-status review Q1 + show + 破損 report_path 耐性
        bin_dir = self.tmp / "bin_e2e"
        bin_dir.mkdir()
        mock_codex = _make_mock_codex(bin_dir, verdict="ok", summary="完全に一致", capture=True)
        self._run_relay("intent", "set", "Q1", input_text="# 意図\n- v2 へ更新\n")
        p1 = self.tmp / "p1_e2e.json"
        p1.write_text(json.dumps({
            "recorded": True, "item": "Q1", "completion_id": "Q1:eeee",
            "item_line": "Q1 当月分だけを対象", "done_line": "Q1 v2 へ更新", "decisions": [], "state_tail": [],
            "base_oid": self.c1, "head_oid": self.c2, "commits": [self.c2],
        }), encoding="utf-8")
        subprocess.run([str(RELAY_DONE), "record", str(self.proj), str(self.repo), str(p1)], check=True)

        # config でモデル指定していても環境変数 INTENT_REVIEW_MODEL="" で空に戻せる（B-06）
        with (self.proj / "config").open("a", encoding="utf-8") as fh:
            fh.write('INTENT_REVIEW_MODEL="some-model"\n')
        (self.proj / "dashboard.json").write_text('{"goal": "demo"}\n', encoding="utf-8")
        r_rev = self._run_relay(
            "done-status", "review", "Q1", "--backend", "codex",
            env_extra={"CODEX_BIN": str(mock_codex), "INTENT_REVIEW_MODEL": ""},
        )
        self.assertEqual(r_rev.returncode, 0, r_rev.stderr)
        self.assertIn("ok", r_rev.stdout)
        self.assertIn("項目：Q1 当月分だけを対象", mock_codex.with_suffix(".prompt").read_text())
        # 単発 CLI 終了時点で dashboard-now.js が同期更新済み（裏ジョブ打ち切りによる反映遅延なし）
        now_js = self.proj / "dashboard-now.js"
        self.assertTrue(now_js.is_file())
        self.assertFalse((self.proj / "dashboard-now.err").exists())
        now_raw = now_js.read_text(encoding="utf-8")
        self.assertTrue(now_raw.startswith("window.RELAY_NOW = "))
        now_obj = json.loads(now_raw[len("window.RELAY_NOW = ") :].rstrip(";\n"))
        self.assertEqual(now_obj["done_status"]["counts"]["intent_ok"], 1)

        # 2回目（--force なし）はスキップ
        r_skip = self._run_relay("done-status", "review", "Q1", env_extra={"CODEX_BIN": "/nonexistent"})
        self.assertEqual(r_skip.returncode, 0, r_skip.stderr)
        self.assertIn("既に意図レビュー OK", r_skip.stdout)

        # 破損 report_path（パストラバーサル）でも show はクラッシュせず警告表示して続行（R-01）
        lp = self.proj / "done-status.json"
        data = json.loads(lp.read_text(encoding="utf-8"))
        data["items"]["Q1"]["intent_review"]["report_path"] = "../../../etc/passwd"
        lp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        r_show = self._run_relay("done-status", "show", "Q1")
        self.assertEqual(r_show.returncode, 0, r_show.stderr)
        self.assertIn("警告", r_show.stdout)

        # missing / invalid の全返却枝で counts の新キーがすべて整数返却（S-03）
        v_miss = dsv.build_view(self.tmp / "nonexistent_proj")
        for k in ("intent_mismatch", "intent_ok", "intent_error", "tasks_ready", "tasks_blocked"):
            self.assertEqual(v_miss["counts"][k], 0)

    def test_claude_diff_compaction_and_chunked_review(self):
        rir_mod = _load_module("relay_intent_review_compact_mod", RELAY_INTENT_REVIEW)
        bin_dir = self.tmp / "bin_claude_chunk"
        bin_dir.mkdir()
        fake_sb = bin_dir / "fake-sb"
        _write_executable(fake_sb, '#!/bin/sh\nshift; shift\nexec "$@"\n')
        intent_f = self.tmp / "intent_chunk.md"
        intent_f.write_text("# 意図\n- 仮印を外し、対象モジュールを更新する\n", encoding="utf-8")

        # 1. 単体検証：超長大行コンテキスト・1対1変更行ペアの中略と、純粋追加・通常行の無変更
        pad_a = "あ" * 1500
        pad_b = "い" * 1500
        ctx_long = f"- 見出しCTX：{pad_a}"
        old_long = f"- 項目A：{pad_a}【仮】途中説明{pad_b}OLD_TAIL"
        new_long = f"- 項目A：{pad_a}途中説明{pad_b}NEW_TAIL"
        pure_add = "Z" * 800
        sample_diff = (
            "diff --git a/docs/spec.md b/docs/spec.md\n"
            "index 1111111..2222222 100644\n"
            "--- a/docs/spec.md\n"
            "+++ b/docs/spec.md\n"
            "@@ -1,4 +1,5 @@\n"
            f" {ctx_long}\n"
            " short_ctx = 1\n"
            f"-{old_long}\n"
            f"+{new_long}\n"
            f"+{pure_add}\n"
        )
        compacted, was_compacted = rir_mod.compact_unified_diff(sample_diff)
        self.assertTrue(was_compacted)
        self.assertLess(len(compacted.encode("utf-8")), len(sample_diff.encode("utf-8")) // 3)
        self.assertIn("見出しCTX", compacted)
        self.assertIn("無変更コンテキスト略", compacted)
        self.assertIn(" short_ctx = 1\n", compacted)
        self.assertIn("【仮】", compacted)
        self.assertIn("OLD_TAIL", compacted)
        self.assertIn("NEW_TAIL", compacted)
        self.assertIn("同文", compacted)
        # 純粋追加行は 1 文字も省略されない
        self.assertIn(f"+{pure_add}\n", compacted)

        # 呼び出し回数と各 stdin を記録するステートフルモック Claude
        calls_log = self.tmp / "claude_calls.jsonl"
        mock_claude_seq = bin_dir / "mock-claude-seq"
        help_flags = (
            "--safe-mode --restricted --tools --strict-mcp-config --mcp-config "
            "--disable-slash-commands --permission-mode --permission-prompts "
            "--no-session-persistence --output-format --json-schema --effort"
        )
        _write_executable(
            mock_claude_seq,
            f"""#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
if "--help" in args:
    print({help_flags!r})
    sys.exit(0)
prompt = sys.stdin.read()
log_p = pathlib.Path(os.environ["MOCK_CALLS_LOG"])
fail_on = int(os.environ.get("MOCK_FAIL_ON_CALL", "0") or "0")
idx = len(log_p.read_text(encoding="utf-8").splitlines()) + 1 if log_p.exists() else 1
with log_p.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"call": idx, "prompt": prompt}}, ensure_ascii=False) + "\\n")
if fail_on and idx == fail_on:
    sys.stderr.write("injected failure\\n")
    sys.exit(7)
if "## 各チャンクの個別レビュー結果" in prompt:
    payload = {{
        "schema_version": 1,
        "verdict": "needs_fix",
        "summary": "統合判定でチャンク1のズレを確定",
        "findings": [{{
            "id": "F1", "severity": "mismatch", "title": "仕様ズレ確認",
            "expected": "v2", "actual": "v1", "location": "part1.txt:1",
            "screen": "", "trigger": "", "condition": "", "decision": "", "example": "",
        }}],
    }}
elif "チャンク 1/" in prompt:
    payload = {{
        "schema_version": 1,
        "verdict": "needs_fix",
        "summary": "part1 にズレあり",
        "findings": [{{
            "id": "F1", "severity": "mismatch", "title": "part1 仕様ズレ",
            "expected": "v2", "actual": "v1", "location": "part1.txt:1",
            "screen": "", "trigger": "", "condition": "", "decision": "", "example": "",
        }}],
    }}
else:
    payload = {{
        "schema_version": 1,
        "verdict": "ok",
        "summary": "差分問題なし",
        "findings": [],
    }}
print(json.dumps({{
    "type": "result",
    "is_error": False,
    "usage": {{"input_tokens": 100, "cache_read_input_tokens": 20, "output_tokens": 30}},
    "structured_output": payload,
}}, ensure_ascii=False))
""",
        )

        # 2. 生 diff は 150KB 超だが超長大 Markdown 行のためコンパクト化で 1 チャンク単発レビューになる
        long_block = "あ" * 3500
        doc_lines = [f"- 行{i}：{long_block}" + ("【仮】末尾" if i in (2, 8) else "末尾") for i in range(12)]
        (self.repo / "long_doc.md").write_text("\n".join(doc_lines) + "\n", encoding="utf-8")
        _git(self.repo, "add", "long_doc.md")
        _git(self.repo, "commit", "-m", "add long_doc")
        b_doc = _git(self.repo, "rev-parse", "HEAD").stdout.strip()

        doc_lines_new = [ln.replace("【仮】", "") for ln in doc_lines]
        (self.repo / "long_doc.md").write_text("\n".join(doc_lines_new) + "\n", encoding="utf-8")
        _git(self.repo, "add", "long_doc.md")
        _git(self.repo, "commit", "-m", "remove provisional mark")
        h_doc = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        raw_doc_diff = _git(self.repo, "diff", b_doc, h_doc, "--").stdout
        self.assertGreater(len(raw_doc_diff.encode("utf-8")), 120_000)

        out_doc = self.tmp / "out_doc.json"
        r_doc = subprocess.run(
            [
                str(RELAY_INTENT_REVIEW), "run",
                "--dir", str(self.proj), "--repo", str(self.repo), "--item", "Q1",
                "--base-oid", b_doc, "--head-oid", h_doc,
                "--intent-file", str(intent_f), "--out", str(out_doc), "--backend", "claude",
            ],
            env=dict(os.environ, CLAUDE_BIN=str(mock_claude_seq), AGENT_RELAY_SANDBOX_EXEC=str(fake_sb), MOCK_CALLS_LOG=str(calls_log)),
            capture_output=True, text=True,
        )
        self.assertEqual(r_doc.returncode, 0, r_doc.stderr)
        res_doc = json.loads(out_doc.read_text(encoding="utf-8"))
        self.assertEqual(res_doc["status"], "ok")
        calls_doc = [json.loads(l) for l in calls_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(calls_doc), 1)
        self.assertIn("差分フォーマット注記", calls_doc[0]["prompt"])
        self.assertIn("【仮】", calls_doc[0]["prompt"])

        # 3. コンパクト化後も 120KB 超の複数ファイル差分 → 自動チャンク分割＋最終統合
        calls_log.unlink()
        for k in (1, 2, 3):
            body = "\n".join(f"line_{k}_{j:04d} = '{'x' * 70}'" for j in range(900)) + "\n"
            (self.repo / f"part{k}.txt").write_text(body, encoding="utf-8")
        _git(self.repo, "add", "part1.txt", "part2.txt", "part3.txt")
        _git(self.repo, "commit", "-m", "add three medium files")
        h_multi = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        raw_multi_diff = _git(self.repo, "diff", h_doc, h_multi, "--").stdout
        self.assertGreater(len(raw_multi_diff.encode("utf-8")), 180_000)

        out_multi = self.tmp / "out_multi.json"
        log_multi = self.tmp / "log_multi.txt"
        r_multi = subprocess.run(
            [
                str(RELAY_INTENT_REVIEW), "run",
                "--dir", str(self.proj), "--repo", str(self.repo), "--item", "Q1",
                "--base-oid", h_doc, "--head-oid", h_multi,
                "--intent-file", str(intent_f), "--out", str(out_multi),
                "--log", str(log_multi), "--backend", "claude",
            ],
            env=dict(os.environ, CLAUDE_BIN=str(mock_claude_seq), AGENT_RELAY_SANDBOX_EXEC=str(fake_sb), MOCK_CALLS_LOG=str(calls_log)),
            capture_output=True, text=True,
        )
        self.assertEqual(r_multi.returncode, 0, r_multi.stderr)
        res_multi = json.loads(out_multi.read_text(encoding="utf-8"))
        self.assertEqual(res_multi["status"], "needs_fix")
        self.assertEqual(res_multi["findings_count"], 1)
        calls_multi = [json.loads(l) for l in calls_log.read_text(encoding="utf-8").splitlines()]
        # 3ファイル(各~75KB) → 3チャンク + 統合1回 = 計4回呼び出し
        self.assertEqual(len(calls_multi), 4)
        self.assertIn("最終統合フェーズ", calls_multi[-1]["prompt"])
        self.assertIn("part1 仕様ズレ", calls_multi[-1]["prompt"])
        self.assertIn("=== aggregate ===", log_multi.read_text(encoding="utf-8"))
        # usage.tsv に 4 回分の合算トークン（input=400, cache=80, output=120）が記録される
        tsv_last = (self.proj / "intent-review-usage.tsv").read_text(encoding="utf-8").splitlines()[-1].split("\t")
        self.assertEqual(int(tsv_last[5]), 400)
        self.assertEqual(int(tsv_last[6]), 80)
        self.assertEqual(int(tsv_last[7]), 120)

        # 3b. 途中チャンク失敗時は部分結果で ok にせず error 終了
        calls_log.unlink()
        out_fail = self.tmp / "out_chunk_fail.json"
        subprocess.run(
            [
                str(RELAY_INTENT_REVIEW), "run",
                "--dir", str(self.proj), "--repo", str(self.repo), "--item", "Q1",
                "--base-oid", h_doc, "--head-oid", h_multi,
                "--intent-file", str(intent_f), "--out", str(out_fail), "--backend", "claude",
            ],
            env=dict(
                os.environ,
                CLAUDE_BIN=str(mock_claude_seq),
                AGENT_RELAY_SANDBOX_EXEC=str(fake_sb),
                MOCK_CALLS_LOG=str(calls_log),
                MOCK_FAIL_ON_CALL="2",
            ),
            check=True,
        )
        res_fail = json.loads(out_fail.read_text(encoding="utf-8"))
        self.assertEqual(res_fail["status"], "error")
        self.assertEqual(res_fail["error_code"], "backend_nonzero")

        # 4. 分割上限（4チャンク）超過時はモデルを 1 回も呼ばず即 unclear
        for k in range(1, 6):
            body = "\n".join(f"huge_{k}_{j:04d} = '{'y' * 85}'" for j in range(1000)) + "\n"
            (self.repo / f"huge{k}.txt").write_text(body, encoding="utf-8")
        _git(self.repo, "add", *[f"huge{k}.txt" for k in range(1, 6)])
        _git(self.repo, "commit", "-m", "add five large files")
        h_huge = _git(self.repo, "rev-parse", "HEAD").stdout.strip()

        out_huge = self.tmp / "out_huge.json"
        subprocess.run(
            [
                str(RELAY_INTENT_REVIEW), "run",
                "--dir", str(self.proj), "--repo", str(self.repo), "--item", "Q1",
                "--base-oid", h_multi, "--head-oid", h_huge,
                "--intent-file", str(intent_f), "--out", str(out_huge), "--backend", "claude",
            ],
            env=dict(os.environ, CLAUDE_BIN="/nonexistent/should-not-run"),
            check=True,
        )
        res_huge = json.loads(out_huge.read_text(encoding="utf-8"))
        self.assertEqual(res_huge["status"], "unclear")
        self.assertTrue(res_huge["diff_truncated"])
        self.assertIn("分割上限", res_huge["summary"])


if __name__ == "__main__":
    unittest.main()
