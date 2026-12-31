#!/usr/bin/env python3
"""MERGE_BRANCH（レーンの作成元・マージ先ブランチ指定）のテスト。

python3 tests/test_merge_branch.py で流す。
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401
import quiet_notify  # noqa: E402,F401
from test_barrier_notice import RELAY, RELAY_OPS, STUB_CLAUDE, init_repo, run_git  # noqa: E402


def wait_for(cond, sec=20):
    deadline = time.time() + sec
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.05)
    return False


class MergeBranchTest(unittest.TestCase):
    def setUp(self):
        self.base = pathlib.Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: shutil.rmtree(self.base, ignore_errors=True))
        self.repo = self.base / "repo"
        self.sync = self.base / "sync"
        self.home = self.base / "home"
        self.d = self.home / "demo"
        for p in (self.sync, self.d):
            p.mkdir(parents=True)
        init_repo(self.repo)
        self.main_sha = run_git(self.repo, "rev-parse", "refs/heads/main").stdout.strip()

        self.stub = self.base / "stub-claude"
        self.stub.write_text(STUB_CLAUDE, encoding="utf-8")
        self.stub.chmod(0o755)

        self.env = dict(
            os.environ,
            AGENT_RELAY_HOME=str(self.home),
            CLAUDE_BIN=str(self.stub),
            TEST_SYNC_DIR=str(self.sync),
            POLL_INTERVAL="1",
            MERGE_RETRY_SEC="1",
            BACKOFF_SEC="1",
            MAX_FAILS="1",
            INTENT_REVIEW="0",
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
        )
        self.env.pop("MERGE_BRANCH", None)

    def make_branch(self, name, filename="branch.txt"):
        run_git(self.repo, "checkout", "-b", name, "main")
        (self.repo / filename).write_text(name + "\n", encoding="utf-8")
        run_git(self.repo, "add", filename)
        run_git(self.repo, "commit", "-m", f"init {name}")
        return run_git(self.repo, "rev-parse", f"refs/heads/{name}").stdout.strip()

    def write_project(self, extra_config="", todo=("Q01 甲",)):
        (self.d / "config").write_text(
            f'REPO="{self.repo}"\nMODEL=sonnet\nLANES=2\n{extra_config}',
            encoding="utf-8",
        )
        (self.d / "queue.md").write_text(
            "次の番号：Q100\n\n## 次にやる\n"
            + "".join(f"- {x}\n" for x in todo)
            + "\n## 止めたもの\n\n## 済んだもの\n",
            encoding="utf-8",
        )

    def test_missing_declaration_does_not_merge(self):
        self.write_project('LANES=1\nREQUIRE_DECISION_DECLARATION=1\n')
        self.stub.write_text(STUB_CLAUDE.replace("lane_dir =", 'if "--resume" in args: sys.exit(0)\nlane_dir =')
                             .replace('"commit", "-m"', '"commit", "-q", "-m"'))
        r = subprocess.run([str(RELAY), "demo", "1"], env=self.env, capture_output=True,
                           text=True, timeout=45)
        self.assertFalse((self.repo / "Q01.txt").exists(), r.stdout + r.stderr)
        self.assertTrue((self.d / "lanes" / "1" / "HOLD").exists(), r.stdout + r.stderr)
        self.assertNotIn("Q01", (self.d / "queue.md").read_text().split("## 済んだもの")[1])

    def test_declaration_resume_before_merge(self):
        self.write_project('LANES=1\nREQUIRE_DECISION_DECLARATION=1\nPRINCIPLES_FILE=README.md\n',
                           todo=("Q01 甲", "Q02 乙"))
        resume = """
if "--resume" in args:
    sync = pathlib.Path(os.environ["TEST_SYNC_DIR"])
    item = args[args.index("--resume")+1].split("-")[1]
    assert not (sync.parent / "repo" / (item + ".txt")).exists()
    lane = pathlib.Path((sync / ("started_" + item)).read_text())
    p_text = args[args.index("-p") + 1]
    (sync / f"resume_prompt_{item}.txt").write_text(p_text, encoding="utf-8")
    if item == "Q01":
        (lane / "decisions.md").write_text(
            "- Q01 画面：管理 → 取り込み ／ きっかけ：管理者がCSVを選んで取り込むを押したとき"
            " ／ 起きる条件：未入力の行があるとき ／ 決めたこと：未入力はゼロで入れる"
            " ／ 例：空欄の行 → 0.00 ／ ほかの案：エラーにする／空のままにする ／ よりどころ：なし ／ 違ったら直す所：Import.py\\n",
            encoding="utf-8",
        )
    else:
        (lane / "done.md").write_text("- Q02 完了 届け出：なし（計算・権限・データ・業務を見た）", encoding="utf-8")
    sys.exit(0)
"""
        self.stub.write_text(STUB_CLAUDE.replace("lane_dir =", resume + "lane_dir =")
                             .replace('"commit", "-m"', '"commit", "-q", "-m"'))
        r = subprocess.run([str(RELAY), "demo", "2"], env=self.env, capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("業務の前提\ninit", (self.sync / "prompt_Q01.txt").read_text())
        items = json.loads((self.d / "done-status.json").read_text())["items"]
        c0 = items["Q01"]["checks"][0]
        self.assertEqual(c0["kind"], "provisional_decision")
        self.assertEqual(c0["decision_fields"]["screen"], "管理 → 取り込み")
        self.assertEqual(c0["decision_fields"]["alternatives"], "エラーにする／空のままにする")
        self.assertEqual(c0["decision_fields"]["basis"], "なし")
        self.assertEqual(items["Q02"]["checks"], [])
        self.assertIn("届け出：なし", items["Q02"]["summary"])

    def test_incomplete_decision_fields_returns_missing_names_and_holds(self):
        self.write_project('LANES=1\nREQUIRE_DECISION_DECLARATION=1\n', todo=("Q01 甲",))
        stub_patch = """
if "--resume" in args:
    sync = pathlib.Path(os.environ["TEST_SYNC_DIR"])
    p_text = args[args.index("-p") + 1]
    (sync / "resume_missing.txt").write_text(p_text, encoding="utf-8")
    sys.exit(0)
"""
        first_write = (
            '(lane_dir / "decisions.md").write_text('
            '"- Q01 決めたこと：未入力はゼロ ／ 例：… ／ よりどころ：なし\\n", encoding="utf-8")\n'
            '(lane_dir / "done.md").write_text'
        )
        self.stub.write_text(
            STUB_CLAUDE.replace("lane_dir =", stub_patch + "lane_dir =")
            .replace('(lane_dir / "done.md").write_text', first_write)
            .replace('"commit", "-m"', '"commit", "-q", "-m"')
        )
        r = subprocess.run([str(RELAY), "demo", "1"], env=self.env, capture_output=True,
                           text=True, timeout=45)
        self.assertFalse((self.repo / "Q01.txt").exists(), r.stdout + r.stderr)
        self.assertTrue((self.d / "lanes" / "1" / "HOLD").exists(), r.stdout + r.stderr)
        prompt = (self.sync / "resume_missing.txt").read_text(encoding="utf-8")
        for missing_lbl in ("画面", "きっかけ", "起きる条件", "例"):
            self.assertIn(missing_lbl, prompt)

    def test_merges_into_custom_branch_and_leaves_main_untouched(self):
        self.make_branch("feature/work", "feature.txt")
        self.write_project('MERGE_BRANCH="feature/work"\n', todo=("Q01 甲", "Q02 乙"))
        r = subprocess.run(
            [str(RELAY), "demo", "2"],
            env=self.env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(run_git(self.repo, "rev-parse", "refs/heads/main").stdout.strip(), self.main_sha)
        self.assertTrue((self.repo / "feature.txt").exists())
        self.assertTrue((self.repo / "Q01.txt").exists())
        self.assertTrue((self.repo / "Q02.txt").exists())
        self.assertIn("マージ先ブランチ：feature/work", (self.sync / "prompt_Q01.txt").read_text(encoding="utf-8"))
        q = (self.d / "queue.md").read_text(encoding="utf-8")
        done_part = q.split("## 済んだもの", 1)[1]
        self.assertIn("Q01", done_part)
        self.assertIn("Q02", done_part)

    def test_env_override_merge_branch(self):
        self.make_branch("feature/env", "env.txt")
        self.write_project('MERGE_BRANCH="main"\n', todo=("Q01 甲",))
        env = dict(self.env, MERGE_BRANCH="feature/env")
        r = subprocess.run(
            [str(RELAY), "demo", "1"],
            env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(run_git(self.repo, "rev-parse", "refs/heads/main").stdout.strip(), self.main_sha)
        self.assertTrue((self.repo / "env.txt").exists())
        self.assertTrue((self.repo / "Q01.txt").exists())

    def test_waits_until_repo_is_on_merge_branch(self):
        self.make_branch("feature/target", "target.txt")
        run_git(self.repo, "checkout", "main")
        self.write_project('LANES=1\nMERGE_BRANCH="feature/target"\n', todo=("Q01 甲",))
        log = (self.base / "out.log").open("w+", encoding="utf-8")
        self.addCleanup(log.close)
        proc = subprocess.Popen([str(RELAY), "demo", "1"], env=self.env, stdout=log, stderr=subprocess.STDOUT)
        try:
            self.assertTrue(
                wait_for(
                    lambda: (self.d / "lanes" / "1" / "waiting_merge").exists()
                    and "REPO が feature/target でない" in (self.base / "out.log").read_text(encoding="utf-8", errors="replace"),
                    20,
                ),
                (self.base / "out.log").read_text(encoding="utf-8", errors="replace"),
            )
            run_git(self.repo, "checkout", "feature/target")
            self.assertEqual(proc.wait(timeout=30), 0, (self.base / "out.log").read_text(encoding="utf-8", errors="replace"))
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=15)
        self.assertEqual(run_git(self.repo, "rev-parse", "refs/heads/main").stdout.strip(), self.main_sha)
        self.assertTrue((self.repo / "Q01.txt").exists())

    def test_invalid_or_missing_merge_branch_fails_fast(self):
        cases = [
            ("no-such-branch", "REPO にない"),
            ("relay/lane1", "指定できないブランチ名"),
            ("refs/heads/main", "指定できないブランチ名"),
            ("bad branch", "ブランチ名が不正"),
        ]
        for branch, want in cases:
            with self.subTest(branch=branch):
                self.write_project(f'MERGE_BRANCH="{branch}"\n', todo=("Q01 甲",))
                r = subprocess.run(
                    [str(RELAY), "demo", "1"],
                    env=self.env, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(want, r.stderr)
                # status は設定ミスがあっても動く
                st = subprocess.run(
                    [str(RELAY), "demo", "status"],
                    env=self.env, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(st.returncode, 0, st.stdout + st.stderr)

    def test_noop_merge_receipt_uses_specified_branch(self):
        feat_sha = self.make_branch("feature/work", "feature.txt")
        lane = self.d / "lanes" / "1"
        lane.mkdir(parents=True)
        r = subprocess.run(
            [sys.executable, str(RELAY_OPS), "merge-receipt", "noop", str(lane), str(self.repo), "feature/work"],
            env=self.env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = json.loads((lane / "merge-receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(rec["base_oid"], feat_sha)
        self.assertEqual(rec["head_oid"], feat_sha)
        self.assertNotEqual(feat_sha, self.main_sha)


if __name__ == "__main__":
    unittest.main()
