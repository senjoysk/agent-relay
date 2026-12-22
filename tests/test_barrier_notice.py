#!/usr/bin/env python3
"""[仕切り] が下の配れる項目を堰き止めているときの通知とダッシュボード表示のテスト。

python3 tests/test_barrier_notice.py で流す。
"""
import json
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
RELAY_OPS = ROOT / "bin" / "relay-ops"
sys.path.insert(0, str(ROOT / "dashboard"))
import now as relay_now  # noqa: E402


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


def select_item(d, has_inbox="0"):
    out = subprocess.run(
        ["python3", str(RELAY_OPS), "select-item", str(d), has_inbox],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return json.loads(out)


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
lane_dir = pathlib.Path(re.search(r"レーンのフォルダ：([^（\\n]+)", prompt).group(1).strip())
item = re.search(r"^- 項目：(?:-\\s+)?([A-Z]+\\d+)", prompt, re.M).group(1)
sync_dir = pathlib.Path(os.environ["TEST_SYNC_DIR"])

(sync_dir / f"started_{item}").write_text(str(lane_dir), encoding="utf-8")
with (sync_dir / "order.log").open("a", encoding="utf-8") as f:
    f.write(item + "\\n")

if item == "Q01" or item == "Q653":
    # Wait long enough for several poll cycles so duplicate-notice suppression is tested
    release = sync_dir / f"release_{item}"
    if (sync_dir / f"hold_{item}").exists():
        deadline = time.time() + 25
        while not release.exists():
            if time.time() > deadline:
                raise RuntimeError(f"timed out waiting release_{item}")
            time.sleep(0.05)

(sync_dir / f"prompt_{item}.txt").write_text(prompt, encoding="utf-8")

f = pathlib.Path.cwd() / f"{item}.txt"
f.write_text(item + "\\n", encoding="utf-8")
env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
subprocess.run(["git", "add", f.name], env=env, check=True)
subprocess.run(["git", "commit", "-m", f"commit {item}"], env=env, check=True)

(lane_dir / "done.md").write_text(f"- {item} done\\n", encoding="utf-8")
(lane_dir / "state").write_text("CONTINUE\\n", encoding="utf-8")

print(json.dumps({"type": "system", "subtype": "init", "session_id": f"sess-{item}"}))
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


class BarrierNoticeUnitTest(unittest.TestCase):
    def test_select_item_reports_barrier_blocking_runnable_items(self):
        for tag in ("[排他:All]", "[仕切り]"):
            with self.subTest(tag=tag):
                with tempfile.TemporaryDirectory() as td:
                    d = pathlib.Path(td)
                    (d / "queue.md").write_text(
                        "次の番号：Q900\n\n"
                        "## 次にやる\n"
                        "- Q01 回っている項目\n"
                        f"- Q653 {tag} 堰き止めている仕切り\n"
                        f"- Q654 {tag} 2つ目の仕切り\n"
                        "- Q701 配れる1\n"
                        "- Q702 配れる2\n"
                        "- Q703 Q701 のあと 依存待ち\n"
                        "- Q704 [最後] 最後\n\n"
                        "## 済んだもの\n",
                        encoding="utf-8",
                    )
                    lane1 = d / "lanes" / "1"
                    lane1.mkdir(parents=True)
                    (lane1 / "item").write_text("Q01\n", encoding="utf-8")
                    (lane1 / "line").write_text("- Q01 回っている項目\n", encoding="utf-8")

                    r = select_item(d)
                    self.assertEqual(r["status"], "wait")
                    self.assertEqual(r.get("barrier_item"), "Q653")
                    self.assertEqual(r.get("blocked_runnable"), 2)

    def test_select_item_no_barrier_notice_when_nothing_runnable_below(self):
        for tag in ("[排他:All]", "[仕切り]"):
            with self.subTest(tag=tag):
                with tempfile.TemporaryDirectory() as td:
                    d = pathlib.Path(td)
                    (d / "queue.md").write_text(
                        "次の番号：Q900\n\n"
                        "## 次にやる\n"
                        "- Q01 回っている項目\n"
                        f"- Q653 {tag} 仕切り\n"
                        "- Q703 Q01 のあと 依存待ち\n"
                        "- Q704 [最後] 最後\n\n"
                        "## 済んだもの\n",
                        encoding="utf-8",
                    )
                    lane1 = d / "lanes" / "1"
                    lane1.mkdir(parents=True)
                    (lane1 / "item").write_text("Q01\n", encoding="utf-8")
                    (lane1 / "line").write_text("- Q01 回っている項目\n", encoding="utf-8")

                    r = select_item(d)
                    self.assertEqual(r["status"], "wait")
                    self.assertFalse(r.get("blocked_runnable"))

    def test_now_snapshot_includes_barrier_notice_only_when_idle_lane_exists(self):
        for tag in ("[排他:All]", "[仕切り]"):
            with self.subTest(tag=tag):
                with tempfile.TemporaryDirectory() as td:
                    d = pathlib.Path(td)
                    (d / "config").write_text("LANES=2\n", encoding="utf-8")
                    (d / "queue.md").write_text(
                        "次の番号：Q900\n\n"
                        "## 次にやる\n"
                        "- Q01 回っている項目\n"
                        f"- Q653 {tag} 仕切り\n"
                        "- Q701 配れる1\n"
                        "- Q702 配れる2\n\n"
                        "## 済んだもの\n",
                        encoding="utf-8",
                    )
                    lane1 = d / "lanes" / "1"
                    lane1.mkdir(parents=True)
                    (lane1 / "item").write_text("Q01\n", encoding="utf-8")
                    (lane1 / "line").write_text("- Q01 回っている項目\n", encoding="utf-8")

                    snap = relay_now.snapshot(str(d))
                    self.assertEqual(
                        snap.get("barrier_notice"),
                        "[排他:All] Q653 の下に配れる区切りが 2 件ある。レーン2が空いている。実行順を調整できる可能性がある",
                    )

                    # When lane 2 is also busy, no idle lane -> no barrier_notice
                    lane2 = d / "lanes" / "2"
                    lane2.mkdir(parents=True)
                    (lane2 / "item").write_text("Q701\n", encoding="utf-8")
                    (lane2 / "line").write_text("- Q701 配れる1\n", encoding="utf-8")
                    snap2 = relay_now.snapshot(str(d))
                    self.assertFalse(snap2.get("barrier_notice"))

    def test_now_snapshot_includes_exclusive_wait_notice_when_idle_lane_exists(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            (d / "config").write_text('LANES=2\nEXCLUSIVE_GROUPS="マイグレーション"\n', encoding="utf-8")
            (d / "queue.md").write_text(
                "次の番号：Q900\n\n"
                "## 次にやる\n"
                "- Q653 [排他:マイグレーション] 先のマイグレ\n"
                "- Q654 [排他:マイグレーション] 次のマイグレ\n\n"
                "## 済んだもの\n",
                encoding="utf-8",
            )
            lane1 = d / "lanes" / "1"
            lane1.mkdir(parents=True)
            (lane1 / "item").write_text("Q653\n", encoding="utf-8")
            (lane1 / "line").write_text("- Q653 [排他:マイグレーション] 先のマイグレ\n", encoding="utf-8")

            snap = relay_now.snapshot(str(d))
            self.assertEqual(
                snap.get("barrier_notice"),
                "Q654 は [排他:マイグレーション] で Q653 を待っている。レーン2が空いている",
            )

    def test_now_snapshot_includes_invalid_exclusive_warning(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            (d / "config").write_text('LANES=2\nEXCLUSIVE_GROUPS="マイグレーション"\n', encoding="utf-8")
            (d / "queue.md").write_text(
                "次の番号：Q900\n\n"
                "## 次にやる\n"
                "- Q01 稼働中\n"
                "- Q655 [排他:存在しない] 書き間違い\n\n"
                "## 済んだもの\n",
                encoding="utf-8",
            )
            lane1 = d / "lanes" / "1"
            lane1.mkdir(parents=True)
            (lane1 / "item").write_text("Q01\n", encoding="utf-8")
            (lane1 / "line").write_text("- Q01 稼働中\n", encoding="utf-8")

            snap = relay_now.snapshot(str(d))
            notice = snap.get("barrier_notice") or ""
            self.assertIn("Q655", notice)
            self.assertIn("[排他:存在しない]", notice)


class BarrierNoticeIntegrationTest(unittest.TestCase):
    def test_notifies_once_while_blocked_and_updates_dashboard_now_without_changing_dispatch_order(self):
        for tag in ("[排他:All]", "[仕切り]"):
            with self.subTest(tag=tag):
                with tempfile.TemporaryDirectory() as td:
                    base = pathlib.Path(td)
                    home = base / "relay-home"
                    repo = base / "repo"
                    sync_dir = base / "sync"
                    sync_dir.mkdir()
                    init_repo(repo)

                    proj = home / "proj"
                    proj.mkdir(parents=True)
                    (proj / "config").write_text(
                        f'REPO="{repo}"\nMODEL=sonnet\nLANES=2\n',
                        encoding="utf-8",
                    )
                    (proj / "dashboard.json").write_text(
                        json.dumps({"title": "test", "goal": "test", "scope": []}),
                        encoding="utf-8",
                    )
                    (proj / "queue.md").write_text(
                        "次の番号：Q900\n\n"
                        "## 次にやる\n"
                        "- Q01 回っている項目\n"
                        f"- Q653 {tag} 堰き止め\n"
                        "- Q701 配れる1\n"
                        "- Q702 配れる2\n\n"
                        "## 済んだもの\n",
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
                        TEST_SYNC_DIR=str(sync_dir),
                        GIT_CONFIG_GLOBAL="/dev/null",
                        GIT_CONFIG_NOSYSTEM="1",
                    )

                    (sync_dir / "hold_Q01").write_text("1", encoding="utf-8")
                    expected_msg = "[排他:All] Q653 の下に配れる区切りが 2 件ある。レーン2が空いている。実行順を調整できる可能性がある"
                    out_path = base / "relay.out"
                    with out_path.open("w+", encoding="utf-8") as fo:
                        p = subprocess.Popen(
                            [str(RELAY), "proj", "2"], env=env, stdout=fo, stderr=subprocess.STDOUT
                        )
                        try:
                            deadline = time.time() + 15
                            while not (sync_dir / "started_Q01").exists():
                                if time.time() > deadline:
                                    raise AssertionError("Q01 never started")
                                time.sleep(0.05)

                            # Wait > 2.5s so at least 2-3 poll intervals pass while Q01 is running
                            time.sleep(2.8)

                            # Check dashboard-now.js contains barrier_notice while blocked
                            now_js = (proj / "dashboard-now.js").read_text(encoding="utf-8")
                            self.assertIn(expected_msg, now_js)

                            # Release Q01 -> next dispatched must be Q653 (dispatch order unchanged)
                            (sync_dir / "release_Q01").write_text("1", encoding="utf-8")
                            rc = p.wait(timeout=20)
                        finally:
                            if p.poll() is None:
                                p.terminate()
                                p.wait(timeout=5)

                    out = out_path.read_text(encoding="utf-8", errors="replace")
                    self.assertEqual(rc, 0, out)
                    self.assertEqual(out.count(expected_msg), 1, f"expected once in output:\n{out}")
                    order = (sync_dir / "order.log").read_text(encoding="utf-8").splitlines()
                    self.assertEqual(order, ["Q01", "Q653"])

                    # Verify dashboard/build.py renders barrier_notice in dashboard.html
                    build_res = subprocess.run(
                        ["python3", str(ROOT / "dashboard" / "build.py"), "proj"],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(build_res.returncode, 0, build_res.stderr)
                    html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
                    self.assertIn("barrier_notice", html_text)

    def test_exclusive_wait_notifies_once_and_injects_exclusive_groups_into_prompt(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            repo = base / "repo"
            sync_dir = base / "sync"
            sync_dir.mkdir()
            init_repo(repo)

            proj = home / "proj"
            proj.mkdir(parents=True)
            (proj / "config").write_text(
                f'REPO="{repo}"\nMODEL=sonnet\nLANES=2\nEXCLUSIVE_GROUPS="マイグレーション 画面の枠"\n',
                encoding="utf-8",
            )
            (proj / "dashboard.json").write_text(
                json.dumps({"title": "test", "goal": "test", "scope": []}),
                encoding="utf-8",
            )
            (proj / "queue.md").write_text(
                "次の番号：Q900\n\n"
                "## 次にやる\n"
                "- Q653 [排他:マイグレーション] 先のマイグレ\n"
                "- Q654 [排他:マイグレーション] 次のマイグレ\n\n"
                "## 済んだもの\n",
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
                TEST_SYNC_DIR=str(sync_dir),
                GIT_CONFIG_GLOBAL="/dev/null",
                GIT_CONFIG_NOSYSTEM="1",
            )
            (sync_dir / "hold_Q653").write_text("1", encoding="utf-8")
            expected_msg = "Q654 は [排他:マイグレーション] で Q653 を待っている。レーン2が空いている"

            out_path = base / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen(
                    [str(RELAY), "proj", "2"], env=env, stdout=fo, stderr=subprocess.STDOUT
                )
                try:
                    deadline = time.time() + 15
                    while not (sync_dir / "started_Q653").exists():
                        if time.time() > deadline:
                            raise AssertionError("Q653 never started")
                        time.sleep(0.05)

                    time.sleep(2.8)
                    now_js = (proj / "dashboard-now.js").read_text(encoding="utf-8")
                    self.assertIn(expected_msg, now_js)

                    (sync_dir / "release_Q653").write_text("1", encoding="utf-8")
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)

            out = out_path.read_text(encoding="utf-8", errors="replace")
            self.assertEqual(rc, 0, out)
            self.assertEqual(out.count(expected_msg), 1, f"expected once in output:\n{out}")
            order = (sync_dir / "order.log").read_text(encoding="utf-8").splitlines()
            self.assertEqual(order, ["Q653", "Q654"])
            prompt_q653 = (sync_dir / "prompt_Q653.txt").read_text(encoding="utf-8")
            self.assertIn("マイグレーション 画面の枠", prompt_q653)

    def test_invalid_exclusive_is_skipped_and_notified_without_stopping_valid_items(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            repo = base / "repo"
            sync_dir = base / "sync"
            sync_dir.mkdir()
            init_repo(repo)

            proj = home / "proj"
            proj.mkdir(parents=True)
            (proj / "config").write_text(
                f'REPO="{repo}"\nMODEL=sonnet\nLANES=2\nEXCLUSIVE_GROUPS="マイグレーション"\n',
                encoding="utf-8",
            )
            (proj / "queue.md").write_text(
                "次の番号：Q900\n\n"
                "## 次にやる\n"
                "- Q10 [排他:未知の名前] タイポ\n"
                "- Q11 正常な項目\n\n"
                "## 済んだもの\n",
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
                TEST_SYNC_DIR=str(sync_dir),
                GIT_CONFIG_GLOBAL="/dev/null",
                GIT_CONFIG_NOSYSTEM="1",
            )

            out_path = base / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen(
                    [str(RELAY), "proj", "1"], env=env, stdout=fo, stderr=subprocess.STDOUT
                )
                try:
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)

            out = out_path.read_text(encoding="utf-8", errors="replace")
            self.assertEqual(rc, 0, out)
            order = (sync_dir / "order.log").read_text(encoding="utf-8").splitlines()
            self.assertEqual(order, ["Q11"])
            self.assertIn("Q10", out)
            self.assertIn("[排他:未知の名前]", out)

    def test_notify_passes_message_as_osascript_argv_not_interpolated_source(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            repo = base / "repo"
            sync_dir = base / "sync"
            sync_dir.mkdir()
            fake_bin = base / "fake-bin"
            fake_bin.mkdir()
            init_repo(repo)

            # stub osascript that logs raw argv JSON without executing AppleScript
            osa_log = base / "osascript.jsonl"
            fake_osa = fake_bin / "osascript"
            fake_osa.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                f"with open({str(osa_log)!r}, 'a', encoding='utf-8') as f:\n"
                "    f.write(json.dumps(sys.argv[1:], ensure_ascii=False) + '\\n')\n",
                encoding="utf-8",
            )
            fake_osa.chmod(0o755)

            proj = home / "proj"
            proj.mkdir(parents=True)
            (proj / "config").write_text(
                f'REPO="{repo}"\nMODEL=sonnet\nLANES=2\nEXCLUSIVE_GROUPS="マイグレーション"\n',
                encoding="utf-8",
            )
            payload = '[排他:x" & (do shell script "touch /tmp/should_not_run") & "]'
            (proj / "queue.md").write_text(
                "次の番号：Q900\n\n"
                "## 次にやる\n"
                f"- Q10 {payload} インジェクション試験\n"
                "- Q11 正常な項目\n\n"
                "## 済んだもの\n",
                encoding="utf-8",
            )

            stub = base / "fake-claude"
            stub.write_text(STUB_CLAUDE, encoding="utf-8")
            stub.chmod(0o755)
            env = dict(
                os.environ,
                PATH=f"{fake_bin}:{os.environ.get('PATH', '')}",
                AGENT_RELAY_NOTIFIER_APP="",
                AGENT_RELAY_HOME=str(home),
                CLAUDE_BIN=str(stub),
                POLL_INTERVAL="1",
                BACKOFF_SEC="1",
                MAX_FAILS="1",
                TEST_SYNC_DIR=str(sync_dir),
                GIT_CONFIG_GLOBAL="/dev/null",
                GIT_CONFIG_NOSYSTEM="1",
            )

            out_path = base / "relay.out"
            with out_path.open("w+", encoding="utf-8") as fo:
                p = subprocess.Popen(
                    [str(RELAY), "proj", "1"], env=env, stdout=fo, stderr=subprocess.STDOUT
                )
                try:
                    rc = p.wait(timeout=20)
                finally:
                    if p.poll() is None:
                        p.terminate()
                        p.wait(timeout=5)

            out = out_path.read_text(encoding="utf-8", errors="replace")
            self.assertEqual(rc, 0, out)
            calls = [json.loads(l) for l in osa_log.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertTrue(calls, "osascript should have been called")
            matched_payload = False
            for argv in calls:
                self.assertIn("--", argv, f"notify must pass data after --: {argv}")
                sep = argv.index("--")
                script_args = argv[:sep]
                data_args = argv[sep + 1:]
                # AppleScript ソース部分にペイロード文字列が埋め込まれていないこと
                for sa in script_args:
                    self.assertNotIn("do shell script", sa, f"payload leaked into AppleScript source: {argv}")
                if any(payload in da for da in data_args):
                    matched_payload = True
            self.assertTrue(matched_payload, f"expected payload as argv data in calls: {calls}")


if __name__ == "__main__":
    unittest.main()
