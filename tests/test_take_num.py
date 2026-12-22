#!/usr/bin/env python3
"""区切りの途中でカウンタ番号を追加払い出しする take-num のテスト。

python3 tests/test_take_num.py で流す。
"""
import concurrent.futures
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
RELAY = ROOT / "bin" / "agent-relay"
RELAY_OPS = ROOT / "bin" / "relay-ops"
COMMON_MD = ROOT / "common.md"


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
    (path / "questions.md").write_text("#100 最初の問い\n#105 既存の最大問い\n", encoding="utf-8")
    run_git(path, "add", "README.md", "questions.md")
    run_git(path, "commit", "-m", "init")


STUB_CLAUDE_CAPTURE_PROMPT = """#!/usr/bin/env python3
import json
import os
import pathlib
import re
import sys

args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
lane_dir = pathlib.Path(re.search(r"レーンのフォルダ：([^（\\n]+)", prompt).group(1).strip())
item = re.search(r"^- 項目：(?:-\\s+)?([A-Z]+\\d+)", prompt, re.M).group(1)

(lane_dir.parent.parent / "captured_prompt.txt").write_text(prompt, encoding="utf-8")
(lane_dir / "done.md").write_text(f"- {item} 完了\\n", encoding="utf-8")
(lane_dir / "state").write_text("CONTINUE\\n", encoding="utf-8")
print(json.dumps({
    "type": "result", "subtype": "success", "duration_ms": 100,
    "total_cost_usd": 0.01, "usage": {"input_tokens": 10, "output_tokens": 5},
    "num_turns": 1, "result": "ok",
}, separators=(",", ":")))
"""


class TakeNumTest(unittest.TestCase):
    def _setup(self, base, counter_max_cmd=None):
        home = base / "relay-home"
        repo = base / "repo"
        init_repo(repo)
        proj = home / "proj"
        proj.mkdir(parents=True)
        max_line = (
            f"COUNTER_hear_MAX='{counter_max_cmd}'\n"
            if counter_max_cmd
            else "COUNTER_hear_MAX=\"grep -oE '#[0-9]+' questions.md | tr -d '#' | sort -n | tail -1\"\n"
        )
        (proj / "config").write_text(
            f'REPO="{repo}"\n'
            f'MODEL=sonnet\n'
            f'LANES=2\n'
            f'LANE_ROOT="{base / "lanes"}"\n'
            f'COUNTERS="hear"\n'
            f'COUNTER_hear_PREFIX="#"\n'
            f'COUNTER_hear_TAKE=3\n'
            + max_line,
            encoding="utf-8",
        )
        (proj / "queue.md").write_text(
            "次の番号：Q10\n\n## 次にやる\n- Q01 項目A\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        for n in (1, 2):
            ld = proj / "lanes" / str(n)
            ld.mkdir(parents=True)
            (ld / "newnums").write_text(f"Q0{n}\n", encoding="utf-8")
        env = dict(
            os.environ,
            AGENT_RELAY_HOME=str(home),
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
        )
        return proj, repo, env

    def test_two_lanes_take_num_sequential_and_concurrent_never_collide_and_append_newnums(self):
        with tempfile.TemporaryDirectory() as td:
            proj, _, env = self._setup(pathlib.Path(td))

            # 2本のレーンが続けて take-num を呼ぶ（既存の最大 #105 → #106 から払い出される）
            r1 = subprocess.run(
                [str(RELAY), "proj", "take-num", "hear", "2"],
                env=dict(env, RELAY_LANE="1"),
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertEqual(r1.stdout.strip(), "#106 #107")

            r2 = subprocess.run(
                [str(RELAY), "proj", "take-num", "hear"],
                env=dict(env, RELAY_LANE="2"),
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertEqual(r2.stdout.strip(), "#108")

            # 各レーンの newnums に足されていること
            self.assertEqual((proj / "lanes" / "1" / "newnums").read_text(encoding="utf-8").strip(), "Q01 #106 #107")
            self.assertEqual((proj / "lanes" / "2" / "newnums").read_text(encoding="utf-8").strip(), "Q02 #108")

            # 並べて同時に呼んでも lock により一切重ならないこと
            def call_take(lane, count):
                res = subprocess.run(
                    [str(RELAY), "proj", "take-num", "hear", str(count)],
                    env=dict(env, RELAY_LANE=str(lane)),
                    capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                return res.stdout.strip().split()

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                futs = [ex.submit(call_take, (i % 2) + 1, 2) for i in range(6)]
                got = [tok for f in futs for tok in f.result()]

            self.assertEqual(len(got), 12)
            self.assertEqual(len(set(got)), 12, f"duplicate numbers allocated: {got}")
            self.assertEqual(sorted(int(x[1:]) for x in got), list(range(109, 121)))

            # レーン 1・2 の newnums を合わせると追加分すべてが重複なく記録されていること
            nn1 = (proj / "lanes" / "1" / "newnums").read_text(encoding="utf-8").split()
            nn2 = (proj / "lanes" / "2" / "newnums").read_text(encoding="utf-8").split()
            all_hear = [x for x in nn1 + nn2 if x.startswith("#")]
            self.assertEqual(sorted(int(x[1:]) for x in all_hear), list(range(106, 121)))

    def test_interleaving_allocate_nums_and_take_num_never_collides(self):
        with tempfile.TemporaryDirectory() as td:
            proj, _, env = self._setup(pathlib.Path(td))

            def do_alloc():
                res = subprocess.run(
                    [
                        str(RELAY), "proj", "lock", "--",
                        "python3", str(RELAY_OPS), "allocate-nums", str(proj), "2", "hear:#:3:105",
                    ],
                    env=env, capture_output=True, text=True,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                return [x for x in res.stdout.strip().split() if x.startswith("#")]

            def do_take():
                res = subprocess.run(
                    [str(RELAY), "proj", "take-num", "hear", "2"],
                    env=dict(env, RELAY_LANE="1"),
                    capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                return res.stdout.strip().split()

            # 交互に呼ぶ
            seq = do_alloc() + do_take() + do_alloc() + do_take()
            self.assertEqual(len(seq), 10)
            self.assertEqual(len(set(seq)), 10, seq)
            self.assertEqual(sorted(int(x[1:]) for x in seq), list(range(106, 116)))

            # 並行に混ぜて呼ぶ
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                futs = [ex.submit(do_alloc) for _ in range(3)] + [ex.submit(do_take) for _ in range(3)]
                par = [tok for f in futs for tok in f.result()]
            self.assertEqual(len(par), 15)
            self.assertEqual(len(set(par)), 15, par)
            self.assertEqual(sorted(int(x[1:]) for x in par), list(range(116, 131)))

    def test_unknown_counter_name_and_invalid_count_fail_without_writing(self):
        with tempfile.TemporaryDirectory() as td:
            proj, _, env = self._setup(pathlib.Path(td))
            res = subprocess.run(
                [str(RELAY), "proj", "take-num", "unknown_name", "2"],
                env=dict(env, RELAY_LANE="1"),
                capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertFalse((proj / "counters" / "unknown_name").exists())
            self.assertEqual((proj / "lanes" / "1" / "newnums").read_text(encoding="utf-8").strip(), "Q01")

            res_bad_n = subprocess.run(
                [str(RELAY), "proj", "take-num", "hear", "0"],
                env=dict(env, RELAY_LANE="1"),
                capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(res_bad_n.returncode, 0)
            self.assertFalse((proj / "counters" / "hear").exists())

    def test_prompt_and_common_md_instruct_using_take_num(self):
        text = COMMON_MD.read_text(encoding="utf-8")
        self.assertIn("take-num", text)
        self.assertIn("自分で続きの番号を使わない", text)

        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            proj, _, env = self._setup(base)
            # 初期テスト用に lanes を空にして新規ディスパッチさせる
            for n in (1, 2):
                (proj / "lanes" / str(n) / "newnums").unlink()

            stub = base / "fake-claude"
            stub.write_text(STUB_CLAUDE_CAPTURE_PROMPT, encoding="utf-8")
            stub.chmod(stub.stat().st_mode | stat.S_IEXEC)

            run_env = dict(
                env,
                CLAUDE_BIN=str(stub),
                POLL_INTERVAL="1",
                BACKOFF_SEC="1",
                MAX_FAILS="1",
            )
            out_path = base / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen([str(RELAY), "proj", "1"], env=run_env, stdout=fo, stderr=subprocess.STDOUT)
                try:
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)
            out = out_path.read_text(encoding="utf-8", errors="replace")
            self.assertEqual(rc, 0, out)
            captured = (proj / "captured_prompt.txt").read_text(encoding="utf-8")
            self.assertIn("take-num", captured)
            self.assertIn("agent-relay proj take-num", captured)
            self.assertIn("自分で続きの番号を使わない", captured)


if __name__ == "__main__":
    unittest.main()
