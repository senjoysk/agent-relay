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
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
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


def setup_project(home, name, repo, items):
    d = home / name
    d.mkdir(parents=True)
    (d / "config").write_text(
        f'REPO="{repo}"\n'
        f'MODEL=sonnet\n'
        f'LANES=1\n',
        encoding="utf-8",
    )
    todo = "\n".join(f"- {it}" for it in items)
    (d / "queue.md").write_text(
        f"次の番号：Q10\n\n## 次にやる\n{todo}\n\n## 済んだもの\n",
        encoding="utf-8",
    )
    return d


STUB_CLAUDE = """#!/usr/bin/env python3
import json
import os
import pathlib
import re
import subprocess
import sys
import time

args = sys.argv[1:]
prompt = ""
for i, a in enumerate(args):
    if a == "-p" and i + 1 < len(args):
        prompt = args[i + 1]
        break

name = os.environ.get("RELAY_NAME", "")
lane = os.environ.get("RELAY_LANE", "")
tmp_dir = pathlib.Path(os.environ.get("RELAY_TMP", ""))
sync_dir = pathlib.Path(os.environ["TEST_SYNC_DIR"])

m_lane = re.search(r"レーンのフォルダ：([^（\\n]+)", prompt)
lane_dir = pathlib.Path(m_lane.group(1).strip())
m_item = re.search(r"^- 項目：(?:-\\s+)?([A-Z]+\\d+)", prompt, re.M)
item = m_item.group(1)

assert name, "RELAY_NAME missing"
assert lane == "1", f"unexpected RELAY_LANE: {lane}"
assert tmp_dir == lane_dir / "work", f"unexpected RELAY_TMP: {tmp_dir} vs {lane_dir / 'work'}"
assert tmp_dir.is_dir(), f"RELAY_TMP does not exist: {tmp_dir}"
assert "/tmp/lane" not in prompt, "legacy shared /tmp/lane path leaked into prompt"
assert str(tmp_dir) in prompt, f"work tmp path missing from prompt: {tmp_dir}"

# Record pre-existing entries in RELAY_TMP before this item writes anything
pre_entries = sorted(p.name for p in tmp_dir.iterdir())
record_path = sync_dir / f"{name}-{item}.json"

# Write item-specific commit message and a dotfile to RELAY_TMP
msg_file = tmp_dir / "msg.txt"
msg_text = f"{name}:{item} commit"
msg_file.write_text(msg_text + "\\n", encoding="utf-8")
(tmp_dir / ".stale-hidden").write_text(f"{name}:{item}", encoding="utf-8")

# Coordinate proj-a Q01 so it holds its RELAY_TMP file while proj-b starts fresh Q01 and Q02
if name == "proj-a" and item == "Q01":
    (sync_dir / "a_q01_ready").write_text("1", encoding="utf-8")
    deadline = time.time() + 90
    while not (sync_dir / "b_q02_started").exists():
        if time.time() > deadline:
            raise RuntimeError("timed out waiting for proj-b Q02 to start")
        time.sleep(0.05)

if name == "proj-b" and item == "Q01":
    deadline = time.time() + 90
    while not (sync_dir / "a_q01_ready").exists():
        if time.time() > deadline:
            raise RuntimeError("timed out waiting for proj-a Q01 ready")
        time.sleep(0.05)

if name == "proj-b" and item == "Q02":
    (sync_dir / "b_q02_started").write_text("1", encoding="utf-8")

# Verify our RELAY_TMP file is intact and untouched by the other project
assert msg_file.read_text(encoding="utf-8").strip() == msg_text, "msg.txt was clobbered or removed"

# Commit a file using -F "$RELAY_TMP/msg.txt"
work_file = pathlib.Path.cwd() / f"{item}.txt"
work_file.write_text(f"{name} {item}\\n", encoding="utf-8")
git_env = dict(os.environ)
git_env["GIT_CONFIG_GLOBAL"] = "/dev/null"
git_env["GIT_CONFIG_NOSYSTEM"] = "1"
subprocess.run(["git", "add", work_file.name], env=git_env, check=True)
subprocess.run(["git", "commit", "-F", str(msg_file)], env=git_env, check=True)

(lane_dir / "done.md").write_text(f"- {item} {name} {item} done\\n", encoding="utf-8")
(lane_dir / "state").write_text("CONTINUE\\n", encoding="utf-8")

record_path.write_text(json.dumps({
    "name": name,
    "lane": lane,
    "item": item,
    "tmp_dir": str(tmp_dir),
    "pre_entries": pre_entries,
}), encoding="utf-8")

print(json.dumps({"type": "system", "subtype": "init", "session_id": f"sess-{name}-{item}"}))
print(json.dumps({
    "type": "result",
    "subtype": "success",
    "duration_ms": 1000,
    "total_cost_usd": 0.01,
    "usage": {"input_tokens": 10, "output_tokens": 5},
    "num_turns": 1,
    "result": f"done {name} {item}",
}))
"""


# 1区切りの切り替え（選定・取り込み・待ち）に負荷時は十数秒かかり、20秒では足りなかった（Q57）。待ちは余裕を持たせる。
class ParallelProjectsTest(unittest.TestCase):
    def test_two_projects_run_concurrently_without_tmp_collision(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            sync_dir = base / "sync"
            sync_dir.mkdir()

            repo_a = base / "repo-a"
            repo_b = base / "repo-b"
            init_repo(repo_a)
            init_repo(repo_b)

            dir_a = setup_project(home, "proj-a", repo_a, ["Q01 first A", "Q02 second A"])
            dir_b = setup_project(home, "proj-b", repo_b, ["Q01 first B", "Q02 second B"])

            stub = base / "fake-claude"
            stub.write_text(STUB_CLAUDE, encoding="utf-8")
            stub.chmod(0o755)

            env = dict(os.environ)
            env.update({
                "AGENT_RELAY_HOME": str(home),
                "CLAUDE_BIN": str(stub),
                "POLL_INTERVAL": "1",
                "BACKOFF_SEC": "1",
                "MAX_FAILS": "1",
                "TEST_SYNC_DIR": str(sync_dir),
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_NOSYSTEM": "1",
            })

            out_a_path = base / "proj-a.out"
            out_b_path = base / "proj-b.out"
            with out_a_path.open("w+", encoding="utf-8") as fa, out_b_path.open("w+", encoding="utf-8") as fb:
                pa = subprocess.Popen([str(RELAY), "proj-a", "2"], env=env, stdout=fa, stderr=subprocess.STDOUT)
                pb = subprocess.Popen([str(RELAY), "proj-b", "2"], env=env, stdout=fb, stderr=subprocess.STDOUT)
                try:
                    rc_a = pa.wait(timeout=120)
                    rc_b = pb.wait(timeout=120)
                except subprocess.TimeoutExpired:
                    for p in (pa, pb):
                        p.terminate()
                    pa.wait(timeout=5)
                    pb.wait(timeout=5)
                    logs = []
                    for pdir in (dir_a, dir_b):
                        for lf in sorted((pdir / "log").glob("*.jsonl")):
                            logs.append(f"=== {lf} ===\n" + lf.read_text(encoding="utf-8", errors="replace"))
                    self.fail(
                        f"Timed out.\n--- proj-a ---\n{out_a_path.read_text(encoding='utf-8', errors='replace')}\n"
                        f"--- proj-b ---\n{out_b_path.read_text(encoding='utf-8', errors='replace')}\n"
                        + "\n".join(logs)
                    )
            out_a = out_a_path.read_text(encoding="utf-8", errors="replace")
            out_b = out_b_path.read_text(encoding="utf-8", errors="replace")

            self.assertEqual(rc_a, 0, f"proj-a failed:\n{out_a}")
            self.assertEqual(rc_b, 0, f"proj-b failed:\n{out_b}")

            # Each item started with a clean RELAY_TMP (including dotfiles removed between Q01 and Q02)
            for name in ("proj-a", "proj-b"):
                for item in ("Q01", "Q02"):
                    rec = json.loads((sync_dir / f"{name}-{item}.json").read_text(encoding="utf-8"))
                    self.assertEqual(rec["pre_entries"], [], f"{name} {item} saw stale tmp entries: {rec['pre_entries']}")

            # Verify commits landed on each project's main with the right commit messages
            log_a = run_git(repo_a, "log", "--format=%s", "-n", "2").stdout.splitlines()
            log_b = run_git(repo_b, "log", "--format=%s", "-n", "2").stdout.splitlines()
            self.assertEqual(log_a, ["proj-a:Q02 commit", "proj-a:Q01 commit"])
            self.assertEqual(log_b, ["proj-b:Q02 commit", "proj-b:Q01 commit"])

            # Verify both projects finished cleanly with independent queues
            self.assertIn("Q01 proj-a Q01 done", (dir_a / "queue.md").read_text(encoding="utf-8"))
            self.assertIn("Q02 proj-a Q02 done", (dir_a / "queue.md").read_text(encoding="utf-8"))
            self.assertIn("Q01 proj-b Q01 done", (dir_b / "queue.md").read_text(encoding="utf-8"))
            self.assertIn("Q02 proj-b Q02 done", (dir_b / "queue.md").read_text(encoding="utf-8"))

    def test_same_project_name_under_separate_homes_run_concurrently(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home1 = base / "home-1"
            home2 = base / "home-2"
            repo1 = base / "repo-1"
            repo2 = base / "repo-2"
            init_repo(repo1)
            init_repo(repo2)

            dir1 = setup_project(home1, "app", repo1, ["Q01 task 1"])
            dir2 = setup_project(home2, "app", repo2, ["Q01 task 2"])

            # Put a symlink in home1's work path pointing to a sentinel file to verify target is untouched
            sentinel = base / "sentinel.txt"
            sentinel.write_text("keep-me\n", encoding="utf-8")
            (dir1 / "lanes" / "1").mkdir(parents=True)
            (dir1 / "lanes" / "1" / "work").symlink_to(sentinel)

            stub = base / "fake-claude-simple"
            stub.write_text(
                """#!/usr/bin/env python3
import json, os, pathlib, re, subprocess, sys
args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
lane_dir = pathlib.Path(re.search(r"レーンのフォルダ：([^（\\n]+)", prompt).group(1).strip())
tmp_dir = pathlib.Path(os.environ["RELAY_TMP"])
assert tmp_dir == lane_dir / "work" and tmp_dir.is_dir() and not tmp_dir.is_symlink()
assert os.environ["RELAY_NAME"] == "app"
assert list(tmp_dir.iterdir()) == []
msg = tmp_dir / "msg.txt"
msg.write_text(f"{os.environ['AGENT_RELAY_HOME']}\\n", encoding="utf-8")
f = pathlib.Path.cwd() / "out.txt"
f.write_text("ok\\n", encoding="utf-8")
env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
subprocess.run(["git", "add", "out.txt"], env=env, check=True)
subprocess.run(["git", "commit", "-F", str(msg)], env=env, check=True)
(lane_dir / "done.md").write_text("- Q01 done\\n", encoding="utf-8")
(lane_dir / "state").write_text("CONTINUE\\n", encoding="utf-8")
print(json.dumps({"type": "system", "subtype": "init", "session_id": "s1"}))
print(json.dumps({"type": "result", "subtype": "success", "duration_ms": 100, "total_cost_usd": 0.01, "usage": {"input_tokens": 1, "output_tokens": 1}, "num_turns": 1, "result": "ok"}))
""",
                encoding="utf-8",
            )
            stub.chmod(0o755)

            base_env = dict(os.environ)
            base_env.update({
                "CLAUDE_BIN": str(stub),
                "POLL_INTERVAL": "1",
                "BACKOFF_SEC": "1",
                "MAX_FAILS": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_NOSYSTEM": "1",
            })
            env1 = dict(base_env, AGENT_RELAY_HOME=str(home1))
            env2 = dict(base_env, AGENT_RELAY_HOME=str(home2))

            out1_path = base / "app1.out"
            out2_path = base / "app2.out"
            with out1_path.open("w+", encoding="utf-8") as f1, out2_path.open("w+", encoding="utf-8") as f2:
                p1 = subprocess.Popen([str(RELAY), "app", "1"], env=env1, stdout=f1, stderr=subprocess.STDOUT)
                p2 = subprocess.Popen([str(RELAY), "app", "1"], env=env2, stdout=f2, stderr=subprocess.STDOUT)
                rc1 = p1.wait(timeout=20)
                rc2 = p2.wait(timeout=20)
            out1 = out1_path.read_text(encoding="utf-8", errors="replace")
            out2 = out2_path.read_text(encoding="utf-8", errors="replace")

            self.assertEqual(rc1, 0, out1)
            self.assertEqual(rc2, 0, out2)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep-me\n")
            self.assertEqual(run_git(repo1, "log", "--format=%s", "-n", "1").stdout.strip(), str(home1))
            self.assertEqual(run_git(repo2, "log", "--format=%s", "-n", "1").stdout.strip(), str(home2))

    def test_verify_cmd_receives_relay_env_and_cost_cli_respects_home(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            repo = base / "repo"
            init_repo(repo)

            verify_log = base / "verify.env"
            d = home / "proj-v"
            d.mkdir(parents=True)
            (d / "config").write_text(
                f'REPO="{repo}"\n'
                f'MODEL=sonnet\n'
                f'LANES=2\n'
                f'VERIFY_CMD=\'printf "%s|%s|%s\\n" "$RELAY_NAME" "$RELAY_LANE" "$RELAY_TMP" >> "{verify_log}"\'\n',
                encoding="utf-8",
            )
            (d / "queue.md").write_text(
                "次の番号：Q10\n\n## 次にやる\n- Q01 first\n- Q02 second\n\n## 済んだもの\n",
                encoding="utf-8",
            )
            sync_dir = base / "sync"
            sync_dir.mkdir()

            stub = base / "fake-claude-verify"
            stub.write_text(
                """#!/usr/bin/env python3
import json, os, pathlib, re, subprocess, sys, time
args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
lane_dir = pathlib.Path(re.search(r"レーンのフォルダ：([^（\\n]+)", prompt).group(1).strip())
item = re.search(r"^- 項目：(?:-\\s+)?([A-Z]+\\d+)", prompt, re.M).group(1)
sync_dir = pathlib.Path(os.environ["TEST_SYNC_DIR"])
if item == "Q01":
    # Q02 のレーンが main（Q01 前）から作られたと確定してから Q01 を進める。
    # 待たないと、Q01 が先に取り込まれたあとで Q02 のレーンが作られ、rebase も VERIFY_CMD も起きない（Q50）
    deadline = time.time() + 90
    while not (sync_dir / "q02_started").exists():
        if time.time() > deadline:
            raise RuntimeError("timeout waiting q02")
        time.sleep(0.05)
if item == "Q02":
    (sync_dir / "q02_started").write_text("1", encoding="utf-8")
    # Wait until Q01 finishes and advances main so Q02 triggers rebase + VERIFY_CMD
    deadline = time.time() + 90
    while not (sync_dir / "q01_committed").exists():
        if time.time() > deadline:
            raise RuntimeError("timeout waiting q01")
        time.sleep(0.05)
    time.sleep(1.0)
f = pathlib.Path.cwd() / f"{item}.txt"
f.write_text(item + "\\n", encoding="utf-8")
env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
subprocess.run(["git", "add", f.name], env=env, check=True)
subprocess.run(["git", "commit", "-m", f"commit {item}"], env=env, check=True)
if item == "Q01":
    (sync_dir / "q01_committed").write_text("1", encoding="utf-8")
(lane_dir / "done.md").write_text(f"- {item} done\\n", encoding="utf-8")
(lane_dir / "state").write_text("CONTINUE\\n", encoding="utf-8")
print(json.dumps({"type": "system", "subtype": "init", "session_id": f"s-{item}"}))
print(json.dumps({"type": "result", "subtype": "success", "duration_ms": 100, "total_cost_usd": 0.02, "usage": {"input_tokens": 1, "output_tokens": 1}, "num_turns": 1, "result": "ok"}))
""",
                encoding="utf-8",
            )
            stub.chmod(0o755)

            env = dict(os.environ)
            env.update({
                "AGENT_RELAY_HOME": str(home),
                "CLAUDE_BIN": str(stub),
                "POLL_INTERVAL": "1",
                "BACKOFF_SEC": "1",
                "MAX_FAILS": "1",
                "TEST_SYNC_DIR": str(sync_dir),
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_NOSYSTEM": "1",
            })
            out_path = base / "verify.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen([str(RELAY), "proj-v", "2"], env=env, stdout=fo, stderr=subprocess.STDOUT)
                rc = p.wait(timeout=25)
            self.assertEqual(rc, 0, out_path.read_text(encoding="utf-8", errors="replace"))

            # VERIFY_CMD ran on rebase and received RELAY_NAME, RELAY_LANE, RELAY_TMP
            self.assertTrue(verify_log.exists(), "VERIFY_CMD was not invoked")
            lines = verify_log.read_text(encoding="utf-8").splitlines()
            self.assertTrue(
                any(line == f"proj-v|2|{d / 'lanes' / '2' / 'work'}" for line in lines),
                f"unexpected verify env lines: {lines}",
            )

            # dashboard/cost.py CLI respects AGENT_RELAY_HOME
            cost_res = subprocess.run(
                ["python3", str(ROOT / "dashboard" / "cost.py"), "proj-v"],
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            data = json.loads(cost_res.stdout)
            self.assertIn("usd", data)
            self.assertIn("active_min", data)


if __name__ == "__main__":
    unittest.main()
