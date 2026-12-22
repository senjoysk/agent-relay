#!/usr/bin/env python3
"""取り込みでぶつかったときの起こし直しの指示文が、VERIFY_CMD の有無で全テストの流し方を書き分けることを確かめる。

VERIFY_CMD がある案件では、起こし直しのあと取り込む前に VERIFY_CMD が全テストを流す。
起こし直しの会話にも全テストを流させると、同じ全テストを2回流すことになる（重い全テストを2回流さないため）。

python3 tests/test_fix_prompt.py で流す。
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


def run_git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-C", str(repo), *args], env=env, check=True, capture_output=True, text=True)


def init_repo(path):
    path.mkdir(parents=True)
    run_git(path, "init", "-b", "main")
    run_git(path, "config", "user.name", "Test User")
    run_git(path, "config", "user.email", "test@example.com")
    (path / "shared.txt").write_text("base\n", encoding="utf-8")
    run_git(path, "add", "shared.txt")
    run_git(path, "commit", "-m", "init")


def wait_file(path, timeout=30):
    deadline = time.time() + timeout
    while not path.exists():
        if time.time() > deadline:
            raise AssertionError(f"timed out waiting for {path}")
        time.sleep(0.05)


# 2本のレーンが同じ shared.txt を書き換えるので、あとから取り込む側の rebase がぶつかる。
# 起こし直し（--resume）では、渡された指示文を書き残し、自分の側（rebase では --theirs）を取ってぶつかりを解く。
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
sync_dir = pathlib.Path(os.environ["TEST_SYNC_DIR"])
env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_EDITOR="true")
# git の出力を標準出力に出すとログ（stream-json）が壊れ、session_id が読めなくなる
Q = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def result(sid, text):
    print(json.dumps({"type": "system", "subtype": "init", "session_id": sid}))
    print(json.dumps({"type": "result", "subtype": "success", "duration_ms": 100, "total_cost_usd": 0.01,
                      "usage": {"input_tokens": 10, "output_tokens": 5}, "num_turns": 1, "result": text}))

if "--resume" in args:
    sid = args[args.index("--resume") + 1]
    item = sid.split("-", 1)[1]
    lane_dir = pathlib.Path(re.search(r"レーンのフォルダ（([^）]+)）", prompt).group(1))
    (sync_dir / f"fix_prompt_{item}.txt").write_text(prompt, encoding="utf-8")
    main = subprocess.run(["git", "rev-parse", "main"], env=env, capture_output=True, text=True).stdout.strip()
    # VERIFY_CMD が落ちる場合の試し：起こし直しで「直した」印を置くと、次の VERIFY_CMD が通る
    if os.environ.get("TEST_VERIFY_FIXED"):
        pathlib.Path(os.environ["TEST_VERIFY_FIXED"]).write_text("1", encoding="utf-8")
    r = subprocess.run(["git", "rebase", main], env=env, capture_output=True, text=True)
    if r.returncode != 0:
        subprocess.run(["git", "checkout", "--theirs", "shared.txt"], env=env, check=True, **Q)
        subprocess.run(["git", "add", "shared.txt"], env=env, check=True, **Q)
        subprocess.run(["git", "rebase", "--continue"], env=env, check=True, **Q)
    (lane_dir / "state").write_text("CONTINUE\\n", encoding="utf-8")
    result(sid, f"fixed {item}")
    sys.exit(0)

lane_dir = pathlib.Path(re.search(r"レーンのフォルダ：([^（\\n]+)", prompt).group(1).strip())
item = re.search(r"^- 項目：(?:-\\s+)?([A-Z]+\\d+)", prompt, re.M).group(1)
(sync_dir / f"started_{item}").write_text("1", encoding="utf-8")
release = sync_dir / f"release_{item}"
deadline = time.time() + 30
while not release.exists():
    if time.time() > deadline:
        raise RuntimeError(f"timed out waiting release for {item}")
    time.sleep(0.05)

# TEST_SEPARATE_FILES があればぶつからないように別のファイルを書く（VERIFY_CMD が落ちる場合の試し）
target = f"{item}.txt" if os.environ.get("TEST_SEPARATE_FILES") else "shared.txt"
pathlib.Path(target).write_text(f"{item}\\n", encoding="utf-8")
subprocess.run(["git", "add", target], env=env, check=True, **Q)
subprocess.run(["git", "commit", "-m", f"commit {item}"], env=env, check=True, **Q)
(lane_dir / "done.md").write_text(f"- {item} 済んだ\\n", encoding="utf-8")
(lane_dir / "state").write_text("CONTINUE\\n", encoding="utf-8")
result(f"sess-{item}", f"done {item}")
"""


class FixPromptTest(unittest.TestCase):
    def _run_conflict(self, base, verify_cmd, extra_env=None, config_extra="", fix_item="Q02"):
        home = base / "relay-home"
        repo = base / "repo"
        sync_dir = base / "sync"
        sync_dir.mkdir()
        init_repo(repo)
        proj = home / "proj"
        proj.mkdir(parents=True)
        config = f'REPO="{repo}"\nMODEL=sonnet\nLANES=2\nLANE_ROOT="{base / "lanes"}"\n'
        if verify_cmd:
            config += f"VERIFY_CMD='{verify_cmd}'\n"
        config += config_extra
        (proj / "config").write_text(config, encoding="utf-8")
        (proj / "queue.md").write_text(
            "次の番号：Q90\n\n## 次にやる\n- Q01 項目A\n- Q02 項目B\n\n## 済んだもの\n", encoding="utf-8"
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
        env.update(extra_env or {})
        out_path = base / "relay.out"
        with out_path.open("w+", encoding="utf-8") as fo:
            p = subprocess.Popen([str(RELAY), "proj", "2"], env=env, stdout=fo, stderr=subprocess.STDOUT)
            try:
                wait_file(sync_dir / "started_Q01")
                wait_file(sync_dir / "started_Q02")
                (sync_dir / "release_Q01").write_text("1", encoding="utf-8")
                # Q01 が main に入ってから Q02 を終えさせ、Q02 の取り込みでぶつからせる
                deadline = time.time() + 30
                while "commit Q01" not in run_git(repo, "log", "--format=%s", "main").stdout:
                    if time.time() > deadline:
                        raise AssertionError("Q01 was not merged:\n" + out_path.read_text(encoding="utf-8"))
                    time.sleep(0.1)
                (sync_dir / "release_Q02").write_text("1", encoding="utf-8")
                rc = p.wait(timeout=60)
            finally:
                if p.poll() is None:
                    p.terminate()
                    p.wait(timeout=5)
        out = out_path.read_text(encoding="utf-8", errors="replace")
        self.assertEqual(rc, 0, out)
        prompt_path = sync_dir / f"fix_prompt_{fix_item}.txt"
        self.assertTrue(prompt_path.exists(), "起こし直しが行われなかった:\n" + out)
        self.assertIn("commit Q02", run_git(repo, "log", "--format=%s", "main").stdout, out)
        return prompt_path.read_text(encoding="utf-8"), sync_dir

    def test_conflict_with_verify_cmd_leaves_full_tests_to_verify(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            marker = base / "sync" / "verify_ran"
            prompt, _ = self._run_conflict(base, f"echo ran >> {marker}")
            self.assertIn("衝突", prompt)
            self.assertIn("全テストは流さない", prompt)
            self.assertNotIn("テストを流し直す", prompt)
            # レビューの決まりは残す
            self.assertIn("レビューにかける", prompt)
            # 指示文の言うとおり、起こし直しのあと取り込む前に VERIFY_CMD が流れている
            self.assertTrue(marker.exists(), "VERIFY_CMD が流れていない")

    def test_conflict_without_verify_cmd_still_runs_tests(self):
        with tempfile.TemporaryDirectory() as td:
            prompt, _ = self._run_conflict(pathlib.Path(td), None)
            self.assertIn("衝突", prompt)
            self.assertIn("テストを流し直す", prompt)
            self.assertNotIn("全テストは流さない", prompt)
            self.assertIn("レビューにかける", prompt)

    def test_verify_failure_asks_to_fix_and_run_failed_tests(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            fixed = base / "sync" / "verify_fixed"
            ran = base / "sync" / "verify_ran"
            # 起こし直しが「直した」印を置くまで落ちる VERIFY_CMD
            verify = f"echo ran >> {ran}; test -f {fixed}"
            prompt, _ = self._run_conflict(
                base, verify, {"TEST_SEPARATE_FILES": "1", "TEST_VERIFY_FIXED": str(fixed)}
            )
            self.assertIn("VERIFY_CMD が落ちた", prompt)
            self.assertIn("落ちたテストを流して", prompt)
            self.assertNotIn("全テストは流さない", prompt)
            self.assertIn("レビューにかける", prompt)
            # 落ちた2回（流し直しを含む）のあと、起こし直しのあとにもう一度流れて通っている
            self.assertGreaterEqual(len(ran.read_text(encoding="utf-8").splitlines()), 3)

    def test_verify_always_checks_item_without_rebase(self):
        """VERIFY_ALWAYS=1：先に終わって rebase しない Q01 も検証し、落ちたら main に入れずに起こし直す。"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            fixed = base / "sync" / "verify_fixed"
            ran = base / "sync" / "verify_ran"
            verify = f"git log -1 --format=%s main >> {ran}; test -f {fixed}"
            prompt, _ = self._run_conflict(
                base, verify, {"TEST_SEPARATE_FILES": "1", "TEST_VERIFY_FIXED": str(fixed)},
                config_extra="VERIFY_ALWAYS=1\n", fix_item="Q01",
            )
            self.assertIn("VERIFY_CMD が落ちた", prompt)
            # Q01：落ちた2回（流し直しを含む）＋起こし直しのあと1回。その間 main は動かない。Q02：rebase のあと1回だけ
            self.assertEqual(ran.read_text(encoding="utf-8").splitlines(), ["init"] * 3 + ["commit Q01"])


if __name__ == "__main__":
    unittest.main()
