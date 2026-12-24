#!/usr/bin/env python3
"""agent-relay バックグラウンド起動・停止・復旧・ダッシュボードの受け入れテスト（T01〜T15）。

実案件・有料モデル・Teams には接続せず、一時ホーム・架空 Git リポジトリ・模擬 CLI・差し替え時計で自動検証する。
"""
import datetime
import fcntl
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # python3 -I でも読めるように
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY = ROOT / "bin" / "agent-relay"
SERVICE = ROOT / "bin" / "relay-service"
INSTALL_SH = ROOT / "install.sh"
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
    path.mkdir(parents=True, exist_ok=True)
    run_git(path, "init", "-b", "main")
    run_git(path, "config", "user.name", "Test User")
    run_git(path, "config", "user.email", "test@example.com")
    (path / "README.md").write_text("init\n", encoding="utf-8")
    run_git(path, "add", "README.md")
    run_git(path, "commit", "-m", "init")


# 待ちの上限は、失敗を打ち切るための値（通るテストは条件がそろった時点で進むので遅くならない）。
# 負荷平均が数十〜200の端末では、手元の見積もりの8倍まで伸びる（Q127）。新しい待ちもこの2つを通す。
LOAD_SCALE = 8          # wait_until の timeout に掛ける
CMD_TIMEOUT = 240       # agent-relay の起動を待つ subprocess の上限（秒）


def wait_until(pred, timeout=20.0, interval=0.05, msg="condition not met"):
    timeout *= LOAD_SCALE
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out after {timeout}s: {msg}")
        time.sleep(interval)


def read_run_json(proj_dir):
    p = proj_dir / "run.json"
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return None


def _is_run_lock_held(proj_dir):
    lp = proj_dir / "run.lock"
    if not lp.exists():
        return False
    fd = os.open(str(lp), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_run_settled(proj_dir, expected_status, timeout=30.0, msg=None):
    def _done():
        m = read_run_json(proj_dir)
        if not m or m.get("status") != expected_status:
            return False
        if m.get("service_pid") is not None or m.get("coordinator_pid") is not None:
            return False
        if _is_run_lock_held(proj_dir):
            return False
        return True
    wait_until(_done, timeout=timeout, msg=msg or f"run settled to {expected_status}")
    return read_run_json(proj_dir)


def make_stub_claude(path, body, stub_cfg_path=None):
    cfg_lit = repr(str(stub_cfg_path)) if stub_cfg_path is not None else "''"
    rendered = body.replace("__STUB_CFG_PATH__", cfg_lit)
    path.write_text("#!/usr/bin/env python3\n" + rendered, encoding="utf-8")
    path.chmod(0o755)
    return path


STANDARD_CLAUDE_BODY = r'''
import json, os, pathlib, re, subprocess, sys, time

args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
lane_dir = pathlib.Path(re.search(r"レーンのフォルダ：([^（\n]+)", prompt).group(1).strip())
m_item = re.search(r"^- 項目：(?:-\s+)?(\S+)", prompt, re.M)
item = m_item.group(1)

cfg_file = __STUB_CFG_PATH__
cfg = json.loads(pathlib.Path(cfg_file).read_text(encoding="utf-8")) if cfg_file and os.path.isfile(cfg_file) else {}

log_file = cfg.get("call_log")
if log_file:
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(json.dumps({"item": item, "pid": os.getpid(), "ts": time.time()}) + "\n")

if cfg.get("sleep_sec"):
    time.sleep(float(cfg["sleep_sec"]))

# アイテム別カスタムフック
per_item = (cfg.get("per_item") or {}).get(item, {})
if per_item.get("touch_file"):
    pathlib.Path(per_item["touch_file"]).write_text(f"{os.getpid()}\n", encoding="utf-8")
if per_item.get("wait_for_file"):
    wf = pathlib.Path(per_item["wait_for_file"])
    dl = time.time() + float(per_item.get("wait_timeout", 160))
    while not wf.exists() and time.time() < dl:
        time.sleep(0.05)
if per_item.get("advance_clock_to") is not None and os.environ.get("AGENT_RELAY_CLOCK_FILE"):
    pathlib.Path(os.environ["AGENT_RELAY_CLOCK_FILE"]).write_text(str(per_item["advance_clock_to"]) + "\n", encoding="utf-8")
if per_item.get("sleep_sec"):
    time.sleep(float(per_item["sleep_sec"]))

# inbox 処理
if item == "inbox":
    proj_dir = lane_dir.parent.parent
    inbox_dir = proj_dir / "inbox"
    done_dir = inbox_dir / "done"
    done_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(inbox_dir.glob("*.md"))
    for f in files:
        f.rename(done_dir / f.name)
    m_nums = re.search(r"新しく足す項目に使う番号：([^\s（\n]+)", prompt)
    qid = m_nums.group(1) if m_nums else "Q?1"
    (lane_dir / "new.md").write_text(f"先頭: - {qid} inbox取り込み（{len(files)}件まとめ）\n", encoding="utf-8")
    (lane_dir / "state").write_text("CONTINUE\n", encoding="utf-8")
else:
    action = per_item.get("action", "commit_done")
    if action == "fail_once_then_done":
        marker = pathlib.Path(per_item["marker"])
        if not marker.exists():
            marker.write_text("failed_once\n", encoding="utf-8")
            print(json.dumps({"type": "result", "subtype": "error", "duration_ms": 100, "total_cost_usd": 0.0, "usage": {"input_tokens": 1, "output_tokens": 1}, "num_turns": 1, "result": "rate limit"}, separators=(",", ":")))
            sys.exit(1)
        action = "commit_done"
    if action == "always_fail":
        print(json.dumps({"type": "result", "subtype": "error", "duration_ms": 100, "total_cost_usd": 0.0, "usage": {"input_tokens": 1, "output_tokens": 1}, "num_turns": 1, "result": "rate limit"}, separators=(",", ":")))
        sys.exit(1)
    if action == "stop_item":
        (lane_dir / "state").write_text(f"STOP: {item} 人の判断が必要\n", encoding="utf-8")
    elif action == "approve_stop":
        (lane_dir / "state").write_text(f"STOP: 要承認 {item} 承認待ち\n", encoding="utf-8")
    elif action == "fast_done_no_commit":
        (lane_dir / "done.md").write_text(f"- {item} done\n", encoding="utf-8")
        (lane_dir / "state").write_text("CONTINUE\n", encoding="utf-8")
    else:
        f = pathlib.Path.cwd() / f"{item}.txt"
        f.write_text(f"done {item}\n", encoding="utf-8")
        git_env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", "add", f.name], env=git_env, check=True)
        subprocess.run(["git", "commit", "-m", f"finish {item}"], env=git_env, check=True)
        (lane_dir / "done.md").write_text(f"- {item} done\n", encoding="utf-8")
        (lane_dir / "state").write_text("CONTINUE\n", encoding="utf-8")

print(json.dumps({"type": "system", "subtype": "init", "session_id": f"sess-{item}"}, separators=(",", ":")))
print(json.dumps({"type": "result", "subtype": "success", "duration_ms": 100, "total_cost_usd": 0.01, "usage": {"input_tokens": 10, "output_tokens": 5}, "num_turns": 1, "result": f"ok {item}"}, separators=(",", ":")))
'''


class RelayTestBase(unittest.TestCase):
    def _make_project(self, base, name="demo", items=None, lanes=1, with_dashboard=False, home_name="relay-home", repo_name=None):
        home = base / home_name
        repo = base / (repo_name or f"repo-{name}")
        init_repo(repo)
        proj = home / name
        proj.mkdir(parents=True, exist_ok=True)
        (proj / "config").write_text(
            f'REPO="{repo}"\nMODEL=sonnet\nLANES={lanes}\n',
            encoding="utf-8",
        )
        todo = "\n".join(f"- {it}" for it in (items or []))
        if todo:
            todo += "\n"
        (proj / "queue.md").write_text(
            f"次の番号：Q900\n\n## 次にやる\n{todo}\n## 済んだもの\n",
            encoding="utf-8",
        )
        (home / "common.md").write_text("レーンのフォルダ：{LANE}\n", encoding="utf-8")
        if with_dashboard:
            (proj / "dashboard.json").write_text(
                json.dumps({"title": name, "goal": "test", "scope": []}),
                encoding="utf-8",
            )
        return home, proj, repo

    def _base_env(self, home, stub, stub_cfg_path=None, clock_file=None, extra=None):
        stub_notifier = pathlib.Path(home).parent / "stub-notifier" / "AgentRelayNotifier.app"
        stub_bin = stub_notifier / "Contents" / "MacOS" / "AgentRelayNotifier"
        if not stub_bin.exists():
            stub_bin.parent.mkdir(parents=True, exist_ok=True)
            stub_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            stub_bin.chmod(0o755)
        env = dict(os.environ)
        env.update({
            "AGENT_RELAY_HOME": str(home),
            "AGENT_RELAY_NOTIFIER_APP": str(stub_notifier),
            "CLAUDE_BIN": str(stub),
            "AGENT_RELAY_LAUNCH_BACKEND": "detached",
            "AGENT_RELAY_DISABLE_CAFFEINATE": "1",
            "AGENT_RELAY_LOGIN_SESSION": "test-session-1",
            "POLL_INTERVAL": "0.1",
            "BACKOFF_SEC": "60",
            "MERGE_RETRY_SEC": "1",
            "MAX_FAILS": "2",
            "RELAY_SERVICE_TICK": "0.1",
            "AGENT_RELAY_RECOVERY_DELAYS": "10,30,60",
            "AGENT_RELAY_START_TIMEOUT": str(CMD_TIMEOUT - 40),  # subprocess より先に切れて診断を出させる
            "AGENT_RELAY_STOP_LOCK_TIMEOUT": str(CMD_TIMEOUT),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
        })
        if clock_file is not None:
            env["AGENT_RELAY_CLOCK_FILE"] = str(clock_file)
        if extra:
            env.update(extra)
        return env

    def _make_configured_stub(self, base, data, name=None):
        cfg_p = self._stub_cfg(base, data)
        stub_name = name or f"fake-claude-{time.time_ns()}"
        return make_stub_claude(base / stub_name, STANDARD_CLAUDE_BODY, stub_cfg_path=cfg_p)

    def _stub_cfg(self, base, data):
        p = base / f"stub_cfg_{time.time_ns()}.json"
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return p


class BackgroundStartAcceptanceTests(RelayTestBase):
    # --- T01: 7件 + 実行中1件追加 → 8件全件完了 / 別テストで 201件も件数終了しない ---
    def test_T01_unlimited_all_items_and_dynamic_addition(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            items = [f"Q{i:02d} task {i}" for i in range(1, 8)]
            home, proj, repo = self._make_project(base, "demo", items=items, lanes=1)
            q02_started = base / "q02_started"
            q02_go = base / "q02_go"
            call_log = base / "calls.jsonl"
            stub = self._make_configured_stub(base, {
                "call_log": str(call_log),
                "per_item": {
                    "Q02": {"touch_file": str(q02_started), "wait_for_file": str(q02_go)},
                },
            })
            env = self._base_env(home, stub)

            r = subprocess.run([str(RELAY), "demo", "start"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("件数上限なし", r.stdout)

            wait_until(lambda: q02_started.exists(), msg="Q02 started")
            ins = subprocess.run(
                [str(RELAY), "demo", "queue-edit", "insert", "--after", "Q07", "- Q08 dynamic task 8"],
                env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT,
            )
            self.assertEqual(ins.returncode, 0, ins.stderr)
            q02_go.write_text("go\n", encoding="utf-8")

            meta = wait_run_settled(proj, "DONE", timeout=30, msg="T01 DONE")
            self.assertEqual(meta["status"], "DONE")
            self.assertEqual(meta["dispatched"], 8)
            calls = [json.loads(l)["item"] for l in call_log.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(sorted(calls), [f"Q{i:02d}" for i in range(1, 9)])
            self.assertEqual(len(calls), 8)

    def test_T01b_over_200_items_does_not_hit_count_cap(self):
        """件数上限なしの start は max_count=None で起動し、200件を跨いでも件数上限で止まらないこと。

        以前は 1〜201 件を愚直に全部回して 10 分以上かかっていたため、
        (1) start が max_count=None を記録すること、
        (2) 消化済み 199 件から上限なしで 200→201 件を完了すること、
        (3) 対照として max_count=200 を指定した場合は 200 件ちょうどで count_limit 停止すること
        をそれぞれ実バイナリで検証する。
        """
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            stub_body = r'''
import json, pathlib, re, sys
args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
lane_dir = pathlib.Path(re.search(r"レーンのフォルダ：([^（\n]+)", prompt).group(1).strip())
item = re.search(r"^- 項目：(?:-\s+)?(\S+)", prompt, re.M).group(1)
(lane_dir / "done.md").write_text(f"- {item} done\n", encoding="utf-8")
(lane_dir / "state").write_text("CONTINUE\n", encoding="utf-8")
print(json.dumps({"type": "result", "subtype": "success", "duration_ms": 10, "total_cost_usd": 0.0, "usage": {"input_tokens": 1, "output_tokens": 1}, "num_turns": 1, "result": "ok"}, separators=(",", ":")))
'''
            stub = make_stub_claude(base / "fake-claude-fast", stub_body)

            # (1) --count なしの start は run-request.json / run.json に max_count=None（上限なし）を記録する
            home, proj, _ = self._make_project(base, "demo201-start", items=["Q001 a"], lanes=1)
            env = self._base_env(home, stub, extra={"POLL_INTERVAL": "0.05"})
            r = subprocess.run([str(RELAY), "demo201-start", "start"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            meta = wait_run_settled(proj, "DONE", timeout=30, msg="unlimited start DONE")
            req = json.loads((proj / "service" / "run-request.json").read_text(encoding="utf-8"))
            self.assertIsNone(req["max_count"])
            self.assertIsNone(meta["max_count"])
            self.assertEqual(meta["dispatched"], 1)

            # (2) 消化済み 199 件・上限なし（AGENT_RELAY_MAX_COUNT=""）で 200→201 件を完走する
            _, proj_unlim, _ = self._make_project(
                base, "demo201", items=["Q200 item 200", "Q201 item 201"], lanes=1
            )
            run_id_unlim = "test-unlim-201"
            (proj_unlim / "run.json").write_text(json.dumps({
                "run_id": run_id_unlim, "project": "demo201", "home_dir": str(home),
                "mode": "service", "status": "RUNNING", "max_count": None, "dispatched": 199,
            }), encoding="utf-8")
            env_unlim = dict(env, AGENT_RELAY_MANAGED="1", AGENT_RELAY_RUN_ID=run_id_unlim,
                             AGENT_RELAY_MAX_COUNT="", AGENT_RELAY_INITIAL_DISPATCHED="199", SKIP_ON_STOP="1")
            ru = subprocess.run([str(RELAY), "demo201", "_managed_run"], env=env_unlim, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(ru.returncode, 0, ru.stdout + ru.stderr)
            meta_u = read_run_json(proj_unlim)
            self.assertEqual(meta_u["status"], "DONE")
            self.assertEqual(meta_u["dispatched"], 201)
            self.assertIsNone(meta_u["max_count"])

            # (3) 対照：AGENT_RELAY_MAX_COUNT=200 を明示した場合は 200 件ちょうどで count_limit 停止する
            _, proj_cap, _ = self._make_project(
                base, "demo200-cap", items=["Q200 item 200", "Q201 item 201"], lanes=1
            )
            run_id_cap = "test-cap-200"
            (proj_cap / "run.json").write_text(json.dumps({
                "run_id": run_id_cap, "project": "demo200-cap", "home_dir": str(home),
                "mode": "service", "status": "RUNNING", "max_count": 200, "dispatched": 199,
            }), encoding="utf-8")
            env_cap = dict(env, AGENT_RELAY_MANAGED="1", AGENT_RELAY_RUN_ID=run_id_cap,
                           AGENT_RELAY_MAX_COUNT="200", AGENT_RELAY_INITIAL_DISPATCHED="199", SKIP_ON_STOP="1")
            rc = subprocess.run([str(RELAY), "demo200-cap", "_managed_run"], env=env_cap, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(rc.returncode, 0, rc.stdout + rc.stderr)
            meta_c = read_run_json(proj_cap)
            self.assertEqual(meta_c["status"], "STOPPED")
            self.assertEqual(meta_c["stop_code"], "count_limit")
            self.assertEqual(meta_c["dispatched"], 200)
            todo_cap = (proj_cap / "queue.md").read_text(encoding="utf-8").split("## 次にやる", 1)[1].split("## ", 1)[0]
            self.assertIn("Q201", todo_cap)

    # --- T02: 2レーン 10件 --count 5 / 5件ちょうどで完了競合は DONE ---
    def test_T02_count_limit_and_exact_done_priority(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            items = [f"Q{i:02d} task {i}" for i in range(1, 11)]
            home, proj, _ = self._make_project(base, "demo", items=items, lanes=2)
            stub = self._make_configured_stub(base, {"per_item": {}})
            env = self._base_env(home, stub)

            r = subprocess.run([str(RELAY), "demo", "start", "--count", "5"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            meta = wait_run_settled(proj, "STOPPED", timeout=30, msg="T02 count stopped")
            self.assertEqual(meta["stop_code"], "count_limit")
            self.assertEqual(meta["dispatched"], 5)
            self.assertIn("件数上限 5/5", meta["stop_reason"])

            st = subprocess.run([str(RELAY), "demo", "status"], env=env, capture_output=True, text=True)
            self.assertIn("STOPPED（停止）", st.stdout)
            self.assertIn("件数上限 5/5", st.stdout)

            # 残り 5 件ちょうどを --count 5 で実行 → 完了が件数より優先され DONE になる
            r2 = subprocess.run([str(RELAY), "demo", "start", "--count", "5"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            meta2 = wait_run_settled(proj, "DONE", timeout=30, msg="T02 exact 5 DONE")
            self.assertEqual(meta2["status"], "DONE")
            self.assertEqual(meta2["stop_code"], "done")
            self.assertIn("done", meta2["stop_conditions"])
            self.assertIn("count_limit", meta2["stop_conditions"])

    # --- T03: 23:29 に 23:30 指定、処理が 23:31 まで続く → 新規配布なしで時刻到達 ---
    def test_T03_until_deadline_drains_and_stops(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            t_2329 = int(datetime.datetime(2026, 12, 21, 23, 29, 0).timestamp())
            t_2331 = int(datetime.datetime(2026, 12, 21, 23, 31, 0).timestamp())
            clock = base / "clock"
            clock.write_text(f"{t_2329}\n", encoding="utf-8")

            home, proj, _ = self._make_project(base, "demo", items=["Q01 first", "Q02 second", "Q03 third"], lanes=1)
            stub = self._make_configured_stub(base, {
                "per_item": {
                    "Q01": {"advance_clock_to": t_2331},
                },
            })
            env = self._base_env(home, stub, clock_file=clock)

            r = subprocess.run([str(RELAY), "demo", "start", "--until", "23:30"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            meta = wait_run_settled(proj, "STOPPED", timeout=30, msg="T03 until stopped")

            self.assertEqual(meta["stop_code"], "until_limit")
            self.assertIn("時刻到達（23:30）", meta["stop_reason"])
            self.assertEqual(meta["dispatched"], 1)
            q_text = (proj / "queue.md").read_text(encoding="utf-8")
            self.assertIn("- Q02 second", q_text)

            # 23:00 に翌 01:00 を指定できること（parse-until の日跨ぎ確認）
            t_2300 = int(datetime.datetime(2026, 12, 21, 23, 0, 0).timestamp())
            t_next0100 = int(datetime.datetime(2026, 12, 22, 1, 0, 0).timestamp())
            pu = subprocess.run(
                [str(SERVICE), "parse-until", "--hm", "01:00", "--base-epoch", str(t_2300)],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(pu.stdout.strip(), f"01:00\t{t_next0100}")

    # --- T04: 空キューで起動 → 即時 DONE。終了後の追加では起動しない ---
    def test_T04_empty_queue_immediate_done_no_auto_trigger(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home, proj, _ = self._make_project(base, "demo", items=[], lanes=1)
            stub = make_stub_claude(base / "fake-claude", STANDARD_CLAUDE_BODY)
            env = self._base_env(home, stub)

            r = subprocess.run([str(RELAY), "demo", "start"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("DONE", r.stdout)
            meta = wait_run_settled(proj, "DONE", timeout=10, msg="T04 DONE settled")
            self.assertEqual(meta["status"], "DONE")
            old_run_id = meta["run_id"]

            # 終了後に項目を追加しても自動起動しない
            subprocess.run(
                [str(RELAY), "demo", "queue-edit", "insert", "--top", "- Q10 added after done"],
                env=env, check=True, capture_output=True,
            )
            time.sleep(0.5)
            meta_after = read_run_json(proj)
            self.assertEqual(meta_after["run_id"], old_run_id)
            self.assertEqual(meta_after["status"], "DONE")
            self.assertIn("- Q10 added after done", (proj / "queue.md").read_text(encoding="utf-8"))

    # --- T05: 起動元の親シェル終了後も次工程・次項目が完走する ---
    def test_T05_survives_parent_shell_exit_and_completes_next_items(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home, proj, repo = self._make_project(base, "demo", items=["Q01 first", "Q02 second"], lanes=1)
            q01_started = base / "q01_started"
            parent_exited = base / "parent_exited"
            stub = self._make_configured_stub(base, {
                "per_item": {
                    "Q01": {"touch_file": str(q01_started), "wait_for_file": str(parent_exited)},
                },
            })
            env = self._base_env(home, stub)

            # 親シェル（zsh）から start を呼び、親シェルが完全に終了した後に Q01 完了 → Q02 開始・完了を確認
            parent = subprocess.run(
                ["zsh", "-c", f'"{RELAY}" demo start'],
                env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT,
            )
            self.assertEqual(parent.returncode, 0, parent.stdout + parent.stderr)
            wait_until(lambda: q01_started.exists(), msg="Q01 started")
            # 親シェルは既に終了済み。このタイミングで Q01 の処理を進める
            parent_exited.write_text("parent is gone\n", encoding="utf-8")

            wait_run_settled(proj, "DONE", timeout=30, msg="T05 DONE after parent exit")
            commits = run_git(repo, "log", "--format=%s", "-n", "2").stdout.splitlines()
            self.assertEqual(commits, ["finish Q02", "finish Q01"])
            logs = sorted((proj / "log").glob("*.jsonl"))
            self.assertGreaterEqual(len(logs), 2)

    # --- T06: 同一案件の同時2回起動・従来起動競合 / 別案件の並行と独立停止 ---
    def test_T06_single_instance_per_project_and_multi_project_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home, proj_a, _ = self._make_project(base, "proj-a", items=["Q01 a1", "Q02 a2"], lanes=1)
            _, proj_b, repo_b = self._make_project(base, "proj-b", items=["Q01 b1", "Q02 b2"], lanes=1)
            a_started = base / "a_started"
            a_go = base / "a_go"
            stub = self._make_configured_stub(base, {
                "per_item": {
                    "Q01": {"touch_file": str(a_started), "wait_for_file": str(a_go)},
                },
            })
            env = self._base_env(home, stub)

            # 同一案件へ同時に 2 回 start を投げる
            p1 = subprocess.Popen([str(RELAY), "proj-a", "start", "--count", "2"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            p2 = subprocess.Popen([str(RELAY), "proj-a", "start", "--count", "9"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            o1, e1 = p1.communicate(timeout=CMD_TIMEOUT)
            o2, e2 = p2.communicate(timeout=CMD_TIMEOUT)
            self.assertEqual(p1.returncode, 0, o1 + e1)
            self.assertEqual(p2.returncode, 0, o2 + e2)
            combined = o1 + "\n" + o2
            self.assertIn("既に実行中", combined)

            # 従来の直接起動も競合拒否されること
            fg = subprocess.run([str(RELAY), "proj-a", "1"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertNotEqual(fg.returncode, 0)

            # 別案件 proj-b を同時起動し、proj-a を stop しても proj-b は完走すること
            rb = subprocess.run([str(RELAY), "proj-b", "start"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
            wait_until(lambda: a_started.exists(), msg="Q01 started")

            sa = subprocess.run([str(RELAY), "proj-a", "stop"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(sa.returncode, 0, sa.stderr)
            a_go.write_text("go\n", encoding="utf-8")

            wait_run_settled(proj_a, "STOPPED", timeout=30, msg="proj-a STOPPED")
            wait_run_settled(proj_b, "DONE", timeout=30, msg="proj-b DONE")
            self.assertEqual(read_run_json(proj_a)["stop_code"], "manual_stop")
            self.assertEqual(read_run_json(proj_b)["status"], "DONE")
            self.assertEqual(run_git(repo_b, "log", "--format=%s", "-n", "2").stdout.splitlines(), ["finish Q02", "finish Q01"])

    # --- T07: 処理中・待機中・復旧待ちの各状態で stop ---
    def test_T07_stop_during_running_waiting_and_recovering(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            clock = base / "clock"
            t0 = int(time.time())
            clock.write_text(f"{t0}\n", encoding="utf-8")

            # (a) 処理中に stop
            home, proj, _ = self._make_project(base, "demo-run", items=["Q01 one", "Q02 two"], lanes=1)
            q1_s, q1_g = base / "q1s", base / "q1g"
            stub = self._make_configured_stub(base, {"per_item": {"Q01": {"touch_file": str(q1_s), "wait_for_file": str(q1_g)}}})
            env = self._base_env(home, stub, clock_file=clock)

            subprocess.run([str(RELAY), "demo-run", "start"], env=env, check=True, capture_output=True)
            wait_until(lambda: q1_s.exists(), msg="demo-run Q01 started")
            subprocess.run([str(RELAY), "demo-run", "stop"], env=env, check=True, capture_output=True)
            st_mid = subprocess.run([str(RELAY), "demo-run", "status"], env=env, capture_output=True, text=True).stdout
            self.assertIn("停止待ち：終わったら停止", st_mid)
            q1_g.write_text("go\n", encoding="utf-8")
            wait_run_settled(proj, "STOPPED", timeout=20, msg="demo-run STOPPED")
            self.assertEqual(read_run_json(proj)["stop_code"], "manual_stop")
            self.assertIn("- Q02 two", (proj / "queue.md").read_text(encoding="utf-8"))

            # 次の手動 start で残り Q02 が完走できる
            subprocess.run([str(RELAY), "demo-run", "start"], env=env, check=True, capture_output=True)
            wait_run_settled(proj, "DONE", timeout=20, msg="demo-run resumed DONE")

            # (b) 待機中（WAITING / backoff）に stop
            _, proj_w, _ = self._make_project(base, "demo-wait", items=["Q01 fail"], lanes=1)
            stub_w = self._make_configured_stub(base, {"per_item": {"Q01": {"action": "always_fail"}}})
            env_w = self._base_env(home, stub_w, clock_file=clock, extra={"BACKOFF_SEC": "1800", "MAX_FAILS": "3"})
            subprocess.run([str(RELAY), "demo-wait", "start"], env=env_w, check=True, capture_output=True)
            wait_until(lambda: (read_run_json(proj_w) or {}).get("status") == "WAITING", timeout=20, msg="demo-wait WAITING")
            subprocess.run([str(RELAY), "demo-wait", "stop"], env=env_w, check=True, capture_output=True)
            wait_run_settled(proj_w, "STOPPED", timeout=20, msg="demo-wait STOPPED")
            self.assertEqual(read_run_json(proj_w)["stop_code"], "manual_stop")

            # (c) 復旧待ち（RECOVERING）中に stop
            _, proj_r, _ = self._make_project(base, "demo-rec", items=["Q01 hang"], lanes=1)
            r_s, r_g = base / "rs", base / "rg"
            stub_r = self._make_configured_stub(base, {"per_item": {"Q01": {"touch_file": str(r_s), "wait_for_file": str(r_g)}}})
            env_r = self._base_env(home, stub_r, clock_file=clock, extra={"AGENT_RELAY_RECOVERY_DELAYS": "300,300,300"})
            subprocess.run([str(RELAY), "demo-rec", "start"], env=env_r, check=True, capture_output=True)
            wait_until(lambda: r_s.exists(), msg="demo-rec Q01 started")
            cpid = read_run_json(proj_r)["coordinator_pid"]
            os.kill(cpid, signal.SIGKILL)
            r_g.write_text("go\n", encoding="utf-8")
            wait_until(lambda: (read_run_json(proj_r) or {}).get("status") == "RECOVERING", timeout=20, msg="demo-rec RECOVERING")
            subprocess.run([str(RELAY), "demo-rec", "stop"], env=env_r, check=True, capture_output=True)
            wait_run_settled(proj_r, "STOPPED", timeout=20, msg="demo-rec STOPPED")
            self.assertEqual(read_run_json(proj_r)["stop_code"], "manual_stop")

    # --- T08: 一時失敗→WAITING→復帰 / MAX_FAILS 停止 / 待機中に期限到来 ---
    def test_T08_backoff_waiting_recovery_max_fails_and_deadline_during_wait(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            t_start = int(datetime.datetime(2026, 12, 21, 23, 10, 0).timestamp())
            clock = base / "clock"
            clock.write_text(f"{t_start}\n", encoding="utf-8")
            stub = make_stub_claude(base / "fake-claude", STANDARD_CLAUDE_BODY)

            # (1) 1回失敗 → WAITING 表示 → 時計を進めて復帰・DONE
            home, proj, _ = self._make_project(base, "demo-bo", items=["Q01 transient"], lanes=1, with_dashboard=True)
            marker = base / "fail_marker"
            stub1 = self._make_configured_stub(base, {"per_item": {"Q01": {"action": "fail_once_then_done", "marker": str(marker)}}})
            env1 = self._base_env(home, stub1, clock_file=clock, extra={"BACKOFF_SEC": "1800", "MAX_FAILS": "2"})
            subprocess.run([str(RELAY), "demo-bo", "start"], env=env1, check=True, capture_output=True)
            wait_until(lambda: (read_run_json(proj) or {}).get("status") == "WAITING", timeout=20, msg="T08 WAITING")
            st = subprocess.run([str(RELAY), "demo-bo", "status"], env=env1, capture_output=True, text=True).stdout
            self.assertIn("WAITING（待機中）", st)
            self.assertIn("次回試行", st)

            # 時計を 1805 秒進める → 待機明けで再開し DONE
            clock.write_text(f"{t_start + 1805}\n", encoding="utf-8")
            wait_run_settled(proj, "DONE", timeout=20, msg="T08 DONE after backoff")

            # (2) MAX_FAILS 到達で停止理由を表示
            clock.write_text(f"{t_start}\n", encoding="utf-8")
            _, proj_mf, _ = self._make_project(base, "demo-mf", items=["Q01 alwaysfail"], lanes=1)
            stub2 = self._make_configured_stub(base, {"per_item": {"Q01": {"action": "always_fail"}}})
            env2 = self._base_env(home, stub2, clock_file=clock, extra={"BACKOFF_SEC": "10", "MAX_FAILS": "2"})
            subprocess.run([str(RELAY), "demo-mf", "start"], env=env2, check=True, capture_output=True)
            wait_until(lambda: (read_run_json(proj_mf) or {}).get("status") == "WAITING", timeout=20, msg="mf WAITING")
            clock.write_text(f"{t_start + 20}\n", encoding="utf-8")
            wait_run_settled(proj_mf, "STOPPED", timeout=20, msg="mf STOPPED")
            self.assertEqual(read_run_json(proj_mf)["stop_code"], "max_fails")

            # (3) 23:40 まで待機中に 23:30 期限を迎えたら再配布せず時刻到達で終了
            t_2310 = int(datetime.datetime(2026, 12, 21, 23, 10, 0).timestamp())
            t_2331 = int(datetime.datetime(2026, 12, 21, 23, 31, 0).timestamp())
            clock.write_text(f"{t_2310}\n", encoding="utf-8")
            _, proj_dl, _ = self._make_project(base, "demo-dl", items=["Q01 failwait"], lanes=1)
            env3 = self._base_env(home, stub2, clock_file=clock, extra={"BACKOFF_SEC": "1800", "MAX_FAILS": "5"})
            subprocess.run([str(RELAY), "demo-dl", "start", "--until", "23:30"], env=env3, check=True, capture_output=True)
            wait_until(lambda: (read_run_json(proj_dl) or {}).get("status") == "WAITING", timeout=20, msg="dl WAITING")
            clock.write_text(f"{t_2331}\n", encoding="utf-8")
            meta_dl = wait_run_settled(proj_dl, "STOPPED", timeout=20, msg="dl until STOPPED")
            self.assertEqual(meta_dl["stop_code"], "until_limit")
            self.assertIn("時刻到達（23:30）", meta_dl["stop_reason"])

    # --- T09: 取りまとめのみ異常終了 → 同一ログイン中に復旧（二重コミット・件数リセットなし）/ 安全確認不能は停止 ---
    def test_T09_coordinator_crash_recovery_preserves_lane_and_count(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            clock = base / "clock"
            t0 = int(time.time())
            clock.write_text(f"{t0}\n", encoding="utf-8")

            home, proj, repo = self._make_project(base, "demo", items=["Q01 a", "Q02 b", "Q03 c", "Q04 d"], lanes=1)
            q1_s, q1_g = base / "q1s", base / "q1g"
            stub = self._make_configured_stub(base, {
                "per_item": {
                    "Q01": {"touch_file": str(q1_s), "wait_for_file": str(q1_g)},
                },
            })
            env = self._base_env(home, stub, clock_file=clock)

            subprocess.run([str(RELAY), "demo", "start", "--count", "3"], env=env, check=True, capture_output=True)
            wait_until(lambda: q1_s.exists(), msg="T09 Q01 started")
            cpid = read_run_json(proj)["coordinator_pid"]
            os.kill(cpid, signal.SIGKILL)

            wait_until(lambda: (read_run_json(proj) or {}).get("status") == "RECOVERING", timeout=20, msg="T09 RECOVERING")
            # 残存レーン Q01 を完了させ、復旧待機時計を進める
            q1_g.write_text("go\n", encoding="utf-8")
            clock.write_text(f"{t0 + 15}\n", encoding="utf-8")

            meta = wait_run_settled(proj, "STOPPED", timeout=30, msg="T09 STOPPED at count 3")
            self.assertEqual(meta["stop_code"], "count_limit")
            self.assertEqual(meta["dispatched"], 3)
            self.assertEqual(meta["recovery_attempts"], 1)
            commits = run_git(repo, "log", "--format=%s").stdout.splitlines()
            # Q01, Q02, Q03 各1回だけ（二重コミットなし、Q04 は未着手）
            self.assertEqual(commits.count("finish Q01"), 1)
            self.assertEqual(commits.count("finish Q02"), 1)
            self.assertEqual(commits.count("finish Q03"), 1)
            self.assertEqual(commits.count("finish Q04"), 0)

            # 安全確認不能ケース（phase を破損させてからクラッシュ）→ 復旧せず停止
            _, proj_bad, _ = self._make_project(base, "demo-bad", items=["Q01 x"], lanes=1)
            b_s, b_g = base / "bs", base / "bg"
            stub_b = self._make_configured_stub(base, {"per_item": {"Q01": {"touch_file": str(b_s), "wait_for_file": str(b_g)}}})
            env_b = self._base_env(home, stub_b, clock_file=clock)
            subprocess.run([str(RELAY), "demo-bad", "start"], env=env_b, check=True, capture_output=True)
            wait_until(lambda: b_s.exists(), msg="demo-bad Q01 started")
            lane_pid = proj_bad / "lanes" / "1" / "pid"
            wait_until(lambda: lane_pid.is_file() and lane_pid.read_text().strip(), msg="demo-bad lane pid")
            lpid_b = int(lane_pid.read_text().strip())
            cpid_b = read_run_json(proj_bad)["coordinator_pid"]
            os.kill(cpid_b, signal.SIGKILL)
            wait_until(lambda: (read_run_json(proj_bad) or {}).get("status") == "RECOVERING", timeout=20, msg="demo-bad RECOVERING")
            b_g.write_text("go\n", encoding="utf-8")
            # レーンが phase を書き終えてから壊す（固定の秒数だと、負荷が高いと後から上書きされる）
            wait_until(lambda: not _pid_alive(lpid_b), msg="demo-bad lane exited")
            (proj_bad / "lanes" / "1" / "item").write_text("Q01\n", encoding="utf-8")
            (proj_bad / "lanes" / "1" / "phase").write_text("corrupted_phase\n", encoding="utf-8")
            clock.write_text(f"{t0 + 40}\n", encoding="utf-8")
            wait_run_settled(proj_bad, "STOPPED", timeout=20, msg="demo-bad recovery_unsafe")
            self.assertEqual(read_run_json(proj_bad)["stop_code"], "recovery_unsafe")

    # --- T10: 異常終了4回で復旧上限停止 / HOLD・要承認・3連続STOP ---
    def test_T10_recovery_limit_hold_approval_and_three_stops(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            clock = base / "clock"
            t = int(time.time())
            clock.write_text(f"{t}\n", encoding="utf-8")
            stub = make_stub_claude(base / "fake-claude", STANDARD_CLAUDE_BODY)

            # (1) 異常終了を4回連続 → 3回復旧後、4回目で復旧上限停止
            home, proj, _ = self._make_project(base, "demo-rl", items=["Q01 holdme"], lanes=1)
            hold_g = base / "never_exists"
            stub_rl = self._make_configured_stub(base, {"per_item": {"Q01": {"wait_for_file": str(hold_g), "wait_timeout": 1}}})
            env_rl = self._base_env(home, stub_rl, clock_file=clock)
            subprocess.run([str(RELAY), "demo-rl", "start"], env=env_rl, check=True, capture_output=True)

            seen_pids = set()
            for idx, step_sec in enumerate((15, 35, 65, 0), 1):
                def _got_new_coord():
                    m = read_run_json(proj) or {}
                    p = m.get("coordinator_pid")
                    return p and p not in seen_pids and m.get("status") == "RUNNING"
                wait_until(_got_new_coord, timeout=20, msg=f"coord attempt {idx}")
                cpid = read_run_json(proj)["coordinator_pid"]
                seen_pids.add(cpid)
                os.kill(cpid, signal.SIGKILL)
                if idx <= 3:
                    wait_until(lambda: (read_run_json(proj) or {}).get("status") == "RECOVERING", timeout=20, msg=f"RECOVERING {idx}")
                    self.assertEqual(read_run_json(proj)["recovery_attempts"], idx)
                    t += step_sec
                    clock.write_text(f"{t}\n", encoding="utf-8")
                else:
                    wait_run_settled(proj, "STOPPED", timeout=20, msg="recovery_limit STOPPED")
            self.assertEqual(read_run_json(proj)["stop_code"], "recovery_limit")
            self.assertIn("復旧上限", read_run_json(proj)["stop_reason"])

            # (2) 3連続 STOP（start の既定 SKIP_ON_STOP=1 で 1・2 回目は保留して次へ、3 回目で全体停止）
            _, proj_3s, _ = self._make_project(base, "demo-3s", items=["Q01 s1", "Q02 s2", "Q03 s3", "Q04 after"], lanes=1)
            stub_3s = self._make_configured_stub(base, {
                "per_item": {
                    "Q01": {"action": "stop_item"},
                    "Q02": {"action": "stop_item"},
                    "Q03": {"action": "stop_item"},
                },
            })
            env_3s = self._base_env(home, stub_3s, clock_file=clock)
            subprocess.run([str(RELAY), "demo-3s", "start"], env=env_3s, check=True, capture_output=True)
            wait_run_settled(proj_3s, "STOPPED", timeout=25, msg="3s STOPPED")
            self.assertEqual(read_run_json(proj_3s)["stop_code"], "safety_stop")
            q3 = (proj_3s / "queue.md").read_text(encoding="utf-8")
            self.assertIn("Q01", q3.split("## 止めたもの", 1)[1])
            self.assertIn("Q02", q3.split("## 止めたもの", 1)[1])
            self.assertIn("- Q04 after", q3.split("## 次にやる", 1)[1].split("## ", 1)[0])

            # (3) HOLD があると起動直後に安全停止（回避しない）
            _, proj_h, _ = self._make_project(base, "demo-hold", items=["Q01 ok"], lanes=1)
            ld1 = proj_h / "lanes" / "1"
            ld1.mkdir(parents=True)
            (ld1 / "item").write_text("Q01\n", encoding="utf-8")
            (ld1 / "phase").write_text("held\n", encoding="utf-8")
            (ld1 / "HOLD").write_text("manual check needed\n", encoding="utf-8")
            rh = subprocess.run([str(RELAY), "demo-hold", "start"], env=env_3s, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(rh.returncode, 2)
            wait_run_settled(proj_h, "STOPPED", timeout=10, msg="hold settled")
            self.assertEqual(read_run_json(proj_h)["stop_code"], "hold")

    # --- T11: 別ログイン後の自動実行 0 件、手動 start まで待機、旧件数制限を持ち越さない ---
    def test_T11_new_login_no_auto_start_and_fresh_manual_start(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            items = [f"Q{i:02d} item {i}" for i in range(1, 8)]
            home, proj, _ = self._make_project(base, "demo", items=items, lanes=1)
            svc_dir = proj / "service"
            svc_dir.mkdir(parents=True)
            (proj / "desk").mkdir(parents=True)

            # 古いログインの RUNNING / PID / 復旧予約 / run-request / desk resume を残す
            (proj / "running.pid").write_text("999999\n", encoding="utf-8")
            (proj / "state").write_text("RUNNING\n", encoding="utf-8")
            (proj / "run.json").write_text(json.dumps({
                "run_id": "old-run-1",
                "project": "demo",
                "home_dir": str(home),
                "mode": "service",
                "login_session": "old-login-session",
                "status": "RECOVERING",
                "max_count": 5,
                "dispatched": 3,
                "recovery_attempts": 1,
                "updated_epoch": int(time.time()),
            }), encoding="utf-8")
            (svc_dir / "run-request.json").write_text(json.dumps({
                "run_id": "old-run-1",
                "project": "demo",
                "home_dir": str(home),
                "login_session": "old-login-session",
                "max_count": 5,
            }), encoding="utf-8")
            (svc_dir / "recovery.json").write_text(json.dumps({
                "run_id": "old-run-1",
                "login_session": "old-login-session",
                "timestamps": [int(time.time())],
            }), encoding="utf-8")
            (proj / "desk" / "login_session").write_text("old-login-session\n", encoding="utf-8")
            (proj / "desk" / "resume").write_text("2\n", encoding="utf-8")

            la_before = []
            try:
                la_real = pathlib.Path.home() / "Library" / "LaunchAgents"
                if la_real.is_dir():
                    la_before = sorted(la_real.glob("*agent-relay*"))
            except PermissionError:
                pass
            stub = make_stub_claude(base / "fake-claude", STANDARD_CLAUDE_BODY)
            new_env = self._base_env(home, stub, extra={"AGENT_RELAY_LOGIN_SESSION": "new-login-session"})

            # 1) status は別ログインによる前回中断・手動起動待ちを示す
            st = subprocess.run([str(RELAY), "demo", "status"], env=new_env, capture_output=True, text=True, check=True)
            self.assertIn("前回中断（別ログイン）・手動起動待ち", st.stdout)

            # 2) 古い run-request で supervise が呼ばれても 0 件実行で即終了
            sup = subprocess.run(
                [str(SERVICE), "supervise", "--home", str(home), "--project", "demo"],
                env=new_env, capture_output=True, text=True, timeout=CMD_TIMEOUT,
            )
            self.assertEqual(sup.returncode, 0)
            self.assertIn("自動起動しない", sup.stdout)
            self.assertEqual(len(list((proj / "log").glob("*.jsonl"))), 0)

            # 3) ログイン自動読込領域（LaunchAgents）に plist を作っていないこと
            fake_home = base / "fake-user-home"
            (fake_home / "Library" / "LaunchAgents").mkdir(parents=True)
            new_env_fh = dict(new_env, HOME=str(fake_home))
            # 実ホームの LaunchAgents には、本物のダッシュボード用 plist が元からある場合がある（Q32）。
            # 「この操作で増えていないこと」を、操作前の一覧との比較で確かめる。
            try:
                la_dir = pathlib.Path.home() / "Library" / "LaunchAgents"
                if la_dir.is_dir():
                    self.assertEqual(sorted(la_dir.glob("*agent-relay*")), la_before)
            except PermissionError:
                pass

            # 3b) 別ログインの古い desk/resume は desk 起動時に無視されること
            desk_out = subprocess.run(
                [
                    "zsh",
                    "-c",
                    'D="$1/desk"; SVC="$2"; DESK_LS=$("$SVC" login-session); '
                    'if [ -s "$D/resume" ] && [ "$(cat "$D/login_session" 2>/dev/null)" != "$DESK_LS" ]; then rm -f "$D/resume"; echo IGNORED; fi',
                    "_",
                    str(proj),
                    str(SERVICE),
                ],
                env=new_env_fh,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("IGNORED", desk_out.stdout)
            self.assertFalse((proj / "desk" / "resume").exists())

            # 4) 手動 start（引数なし）では旧件数制限 5 を持ち越さず全 7 件完走
            r = subprocess.run([str(RELAY), "demo", "start"], env=new_env_fh, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            meta = wait_run_settled(proj, "DONE", timeout=30, msg="T11 DONE all 7")
            self.assertEqual(list((fake_home / "Library" / "LaunchAgents").glob("*")), [])
            self.assertEqual(meta["dispatched"], 7)
            self.assertIsNone(meta["max_count"])

    # --- T12: 更新途絶＋別プロセスへの PID 再利用 → 確認不能、無関係プロセスへ信号を送らない ---
    def test_T12_stale_update_and_reused_pid_unknown_and_no_signal_to_unrelated(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home, proj, _ = self._make_project(base, "demo", items=["Q01 one"], lanes=1, with_dashboard=True)
            unrelated = subprocess.Popen(["/bin/sleep", "60"])
            try:
                now_ep = int(time.time())
                stale_ep = now_ep - 300
                (proj / "running.pid").write_text(f"{unrelated.pid}\n", encoding="utf-8")
                (proj / "state").write_text("RUNNING\n", encoding="utf-8")
                (proj / "run.json").write_text(json.dumps({
                    "run_id": "stale-run",
                    "project": "demo",
                    "home_dir": str(home),
                    "mode": "service",
                    "login_session": "test-session-1",
                    "status": "RUNNING",
                    "coordinator_pid": unrelated.pid,
                    "service_pid": unrelated.pid,
                    "started_epoch": stale_ep,
                    "started_at": "2026-12-21 08:00:00",
                    "updated_epoch": stale_ep,
                    "updated_at": "2026-12-21 08:00:00",
                }), encoding="utf-8")

                env = self._base_env(home, base / "unused")
                st = subprocess.run([str(RELAY), "demo", "status"], env=env, capture_output=True, text=True, check=True)
                self.assertIn("UNKNOWN（確認不能）", st.stdout)
                self.assertIn("取りまとめ：確認不能", st.stdout)

                prev_ls_env = os.environ.get("AGENT_RELAY_LOGIN_SESSION")
                os.environ["AGENT_RELAY_LOGIN_SESSION"] = "test-session-1"
                try:
                    snap = relay_now.snapshot(str(proj), now=datetime.datetime.fromtimestamp(now_ep))
                finally:
                    if prev_ls_env is None:
                        os.environ.pop("AGENT_RELAY_LOGIN_SESSION", None)
                    else:
                        os.environ["AGENT_RELAY_LOGIN_SESSION"] = prev_ls_env
                self.assertEqual(snap["status"], "UNKNOWN")
                self.assertFalse(snap["coordinator_alive"])
                self.assertIsNone(snap["running_pid"])

                # build.py の renderNow() を node で実行し、ページを開いたまま更新途絶時に「動いている」を残さないこと、
                # かつ確定済みの STOPPED は経過時間だけで UNKNOWN にしないことを検証
                subprocess.run([sys.executable, str(ROOT / "dashboard" / "build.py"), "demo"], env=env, check=True, capture_output=True)
                html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
                script = re.search(r"<script>(.*?)</script>", html_text, re.S).group(1)

                def run_render(payload):
                    runner = base / "render_check.js"
                    runner.write_text(f"""
const nowTop = {{ dataset: {{ next: '1' }}, innerHTML: '' }};
const byId = {{
  'queue-next': {{ innerHTML: '' }},
  'queue-stopped': {{ innerHTML: '' }},
  'kpi-queue-next': {{ querySelector: () => ({{ textContent: '' }}) }},
  'kpi-queue-done': {{ querySelector: () => ({{ textContent: '' }}) }},
  'kpi-inbox': {{ querySelector: () => ({{ textContent: '' }}) }},
}};
global.window = {{ RELAY_NOW: {json.dumps(payload, ensure_ascii=False)} }};
global.document = {{
  createElement: () => ({{}}),
  body: {{ appendChild: () => {{}} }},
  querySelectorAll: (s) => (s === '.now' ? [nowTop] : []),
  getElementById: (id) => byId[id] || null,
  addEventListener: () => {{}},
}};
global.setInterval = () => {{}};
{script}
renderNow();
console.log(nowTop.innerHTML);
""", encoding="utf-8")
                    res = subprocess.run(["node", str(runner)], capture_output=True, text=True, check=True)
                    return res.stdout

                # 開いたまま 300 秒経過した RUNNING → UNKNOWN に切り替わり「動いている」を残さない
                out_stale_run = run_render({
                    "at": "2026-12-21 08:00:00",
                    "at_epoch": now_ep - 300,
                    "stale_sec": 180,
                    "status": "RUNNING",
                    "coordinator_alive": True,
                    "running_pid": 12345,
                    "lanes": [],
                    "queue_next": [],
                    "queue_stopped": [],
                    "queue_done_count": 0,
                    "inbox_count": 0,
                })
                self.assertIn("UNKNOWN（確認不能）", out_stale_run)
                self.assertNotIn("動いている", out_stale_run)

                # 確定済みの STOPPED は 1000 秒経過しても STOPPED のまま（UNKNOWN にしない）
                out_stopped = run_render({
                    "at": "2026-12-21 08:00:00",
                    "at_epoch": now_ep - 1000,
                    "stale_sec": 180,
                    "status": "STOPPED",
                    "stop_reason": "手動停止",
                    "coordinator_alive": False,
                    "running_pid": None,
                    "lanes": [],
                    "queue_next": [],
                    "queue_stopped": [],
                    "queue_done_count": 0,
                    "inbox_count": 0,
                })
                self.assertIn("STOPPED（停止）", out_stopped)
                self.assertNotIn("UNKNOWN", out_stopped)

                # stop や status を呼んでも無関係プロセス sleep に一切信号を送らない
                subprocess.run([str(RELAY), "demo", "stop"], env=env, check=True, capture_output=True)
                self.assertIsNone(unrelated.poll(), "unrelated process was killed!")
            finally:
                unrelated.terminate()
                unrelated.wait(timeout=CMD_TIMEOUT)

    def test_answers_queued_while_other_lane_busy(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home, proj, _ = self._make_project(base, items=["Q01 busy"], lanes=2)
            busy, release, log = base / "busy", base / "release", base / "calls"
            stub = self._make_configured_stub(base, {
                "call_log": str(log), "per_item": {"Q01": {
                    "touch_file": str(busy), "wait_for_file": str(release)}}})
            env = self._base_env(home, stub)
            subprocess.run([str(RELAY), "demo", "start"], env=env, check=True, capture_output=True)
            try:
                wait_until(busy.exists, msg="Q01 running")
                (proj / "inbox").mkdir(exist_ok=True)
                (proj / "inbox/answer.md").write_text("- 種類：答え\n- 中身：例\n")
                wait_until((proj / "inbox_last.json").exists, msg="answer queued")
                issued = json.loads((proj / "inbox_last.json").read_text())["issued_ids"][0]
                wait_until(lambda: issued in log.read_text(), msg="independent answer started")
                self.assertIn("- Q01 busy", (proj / "queue.md").read_text())
            finally:
                release.touch()
                wait_run_settled(proj, "DONE", timeout=40, msg="answers done")
            self.assertEqual([json.loads(l)["item"] for l in log.read_text().splitlines()],
                             ["Q01", "inbox", issued])

    # --- T13: 1レーン稼働中に inbox に 3件追加 → 受付待ち3件表示 → 取込後に消えて Q番号発行・処理 ---
    def test_T13_inbox_pending_count_and_q_issuance(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home, proj, _ = self._make_project(base, "demo", items=["Q01 busy"], lanes=1, with_dashboard=True)
            q1_s, q1_g = base / "q1s", base / "q1g"
            stub = self._make_configured_stub(base, {"per_item": {"Q01": {"touch_file": str(q1_s), "wait_for_file": str(q1_g)}}})
            env = self._base_env(home, stub)

            subprocess.run([str(RELAY), "demo", "start"], env=env, check=True, capture_output=True)
            wait_until(lambda: q1_s.exists(), msg="T13 Q01 running")

            # 稼働中に inbox/*.md を 3 件追加（inbox/done/ にも 1 件置いて除外確認）
            (proj / "inbox" / "done").mkdir(parents=True, exist_ok=True)
            (proj / "inbox" / "done" / "old.md").write_text("already done\n", encoding="utf-8")
            for i in range(1, 4):
                (proj / "inbox" / f"20261221-09000{i}.md").write_text(f"- 種類：答え\n- 中身：req {i}\n", encoding="utf-8")

            st = subprocess.run([str(RELAY), "demo", "status"], env=env, capture_output=True, text=True, check=True)
            self.assertIn("受付待ち 3 件（レーンの空き・排他条件を確認中）", st.stdout)
            prev_ls = os.environ.get("AGENT_RELAY_LOGIN_SESSION")
            os.environ["AGENT_RELAY_LOGIN_SESSION"] = "test-session-1"
            try:
                snap_wait = relay_now.snapshot(str(proj))
            finally:
                if prev_ls is None:
                    os.environ.pop("AGENT_RELAY_LOGIN_SESSION", None)
                else:
                    os.environ["AGENT_RELAY_LOGIN_SESSION"] = prev_ls
            self.assertEqual(snap_wait["inbox_count"], 3)
            self.assertEqual(snap_wait["inbox_state"], "waiting_dispatch")

            q1_g.write_text("go\n", encoding="utf-8")
            wait_run_settled(proj, "DONE", timeout=30, msg="T13 DONE")

            # 取込完了後：未処理 inbox は 0 件、実際に発行された Q 番号が queue.md に入り処理済み
            self.assertEqual(list((proj / "inbox").glob("*.md")), [])
            snap_done = relay_now.snapshot(str(proj))
            self.assertEqual(snap_done["inbox_count"], 0)
            self.assertEqual(snap_done["inbox_state"], "queued")
            self.assertTrue(snap_done["inbox_issued_ids"], snap_done)
            issued_id = snap_done["inbox_issued_ids"][0]
            self.assertRegex(issued_id, r"^Q\d+$")
            self.assertIn(issued_id, (proj / "queue.md").read_text(encoding="utf-8"))

    # --- T14: 実行ファイル不足・ログイン領域なし・登録失敗・不正引数・空白入りパス ---
    def test_T14_error_handling_validation_and_paths_with_spaces(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home, proj, _ = self._make_project(base, "demo", items=["Q01 one"], lanes=1)
            stub = make_stub_claude(base / "fake-claude", STANDARD_CLAUDE_BODY)
            env = self._base_env(home, stub)

            # (1) 不正引数を配布前に拒否
            for bad_args in (
                ["start", "--count", "0"],
                ["start", "--count", "-2"],
                ["start", "--count", "abc"],
                ["start", "--until", "25:00"],
                ["start", "--until", "12:60"],
                ["start", "--until", "bad"],
                ["start", "--unknown"],
                ["start", "extra-pos"],
            ):
                res = subprocess.run([str(RELAY), "demo", *bad_args], env=env, capture_output=True, text=True)
                self.assertNotEqual(res.returncode, 0, f"should reject {bad_args}")
                self.assertIsNone(read_run_json(proj))

            # (2) 実行ファイル不足
            env_nobin = dict(env, CLAUDE_BIN="/nonexistent/path/claude")
            r_nb = subprocess.run([str(RELAY), "demo", "start"], env=env_nobin, capture_output=True, text=True)
            self.assertNotEqual(r_nb.returncode, 0)
            self.assertIn("実行ファイルが見つかりません", r_nb.stderr)
            self.assertIsNone(read_run_json(proj))

            # (3) ログイン領域なし（模擬 launchctl が print gui/<uid> で失敗）
            fake_lc_nogui = base / "fake-launchctl-nogui"
            fake_lc_nogui.write_text("#!/bin/sh\necho 'Could not find domain for gui/501' >&2\nexit 113\n", encoding="utf-8")
            fake_lc_nogui.chmod(0o755)
            env_nogui = dict(env, AGENT_RELAY_LAUNCH_BACKEND="launchd", AGENT_RELAY_LAUNCHCTL_BIN=str(fake_lc_nogui))
            r_ng = subprocess.run([str(RELAY), "demo", "start"], env=env_nogui, capture_output=True, text=True)
            self.assertNotEqual(r_ng.returncode, 0)
            self.assertIn("ログイン領域", r_ng.stderr)
            self.assertIsNone(read_run_json(proj))

            # (4) bootstrap 登録失敗（かつ秘密情報が plist に書かれないことも確認）
            fake_lc_bsfail = base / "fake-launchctl-bsfail"
            fake_lc_bsfail.write_text(
                "#!/bin/sh\n"
                "case \"$1\" in\n"
                "  print) if [ \"$2\" = \"gui/$(id -u)\" ]; then echo 'asid = 100001'; exit 0; else exit 113; fi ;;\n"
                "  bootstrap) echo 'Bootstrap failed: 5: Input/output error' >&2; exit 5 ;;\n"
                "esac\nexit 0\n",
                encoding="utf-8",
            )
            fake_lc_bsfail.chmod(0o755)
            env_bsf = dict(env, AGENT_RELAY_LAUNCH_BACKEND="launchd", AGENT_RELAY_LAUNCHCTL_BIN=str(fake_lc_bsfail), SECRET_API_TOKEN="super-secret-value-xyz")
            r_bf = subprocess.run([str(RELAY), "demo", "start"], env=env_bsf, capture_output=True, text=True)
            self.assertNotEqual(r_bf.returncode, 0)
            self.assertIn("bootstrap", r_bf.stderr)
            self.assertIsNone(read_run_json(proj))
            plist_text = (proj / "service" / "launchd.plist").read_text(encoding="utf-8")
            self.assertNotIn("super-secret-value-xyz", plist_text)
            self.assertNotIn("SECRET_API_TOKEN", plist_text)
            self.assertIn("<key>KeepAlive</key>\n\t<false/>", plist_text)
            self.assertIn("<key>RunAtLoad</key>\n\t<false/>", plist_text)

            # (5) 空白を含むホーム・リポジトリパスで正常動作
            sp_home, sp_proj, sp_repo = self._make_project(
                base, "demo", items=["Q01 space test"], lanes=1,
                home_name="relay home with spaces", repo_name="repo with spaces",
            )
            sp_env = self._base_env(sp_home, stub)
            r_sp = subprocess.run([str(RELAY), "demo", "start"], env=sp_env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r_sp.returncode, 0, r_sp.stdout + r_sp.stderr)
            wait_run_settled(sp_proj, "DONE", timeout=25, msg="space path DONE")
            self.assertIn("finish Q01", run_git(sp_repo, "log", "-1", "--format=%s").stdout)

    # --- T15: 従来起動（件数省略=6件）・queue-edit・別ホーム・install.sh 再インストール互換 ---
    def test_T15_legacy_foreground_default_6_and_reinstall_compatibility(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            items = [f"Q{i:02d} legacy {i}" for i in range(1, 8)]
            home, proj, _ = self._make_project(base, "demo", items=items, lanes=1)
            stub = make_stub_claude(base / "fake-claude", STANDARD_CLAUDE_BODY)
            env = self._base_env(home, stub)

            # 件数省略の従来フォアグラウンド起動 → 6 件で止まり 7 件目を残す
            r = subprocess.run([str(RELAY), "demo"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(read_run_json(proj)["dispatched"], 6)
            self.assertEqual(read_run_json(proj)["stop_code"], "count_limit")
            q_text = (proj / "queue.md").read_text(encoding="utf-8")
            self.assertIn("- Q07 legacy 7", q_text.split("## 次にやる", 1)[1].split("## ", 1)[0])

            # 既存の queue-edit / usage / 案件一覧がそのまま動く
            qe = subprocess.run(
                [str(RELAY), "demo", "queue-edit", "insert", "--top", "- Q? extra"],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(qe.returncode, 0, qe.stderr)
            usg = subprocess.run([str(RELAY), "demo", "usage"], env=env, capture_output=True, text=True)
            self.assertEqual(usg.returncode, 0)
            self.assertIn("Q01", usg.stdout)
            lst = subprocess.run([str(RELAY)], env=env, capture_output=True, text=True)
            self.assertEqual(lst.returncode, 0)
            self.assertIn("demo", lst.stdout)

            # 窓口（desk）からの再開：件数省略時は後方互換で 6 区切り、同じ start 経路で起動されること
            desk_items = [f"Q{i:02d} desk {i}" for i in range(1, 9)]
            _, desk_proj, _ = self._make_project(base, "demo-desk", items=desk_items, lanes=1)
            (desk_proj / "desk").mkdir(parents=True, exist_ok=True)
            (desk_proj / "desk" / "resume").write_text("\n", encoding="utf-8")
            desk_resume_cmd = (
                f'N=$(head -1 "{desk_proj}/desk/resume" | tr -cd "0-9"); '
                f'"{RELAY}" demo-desk start --count "${{N:-6}}"'
            )
            dr = subprocess.run(["zsh", "-c", desk_resume_cmd], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(dr.returncode, 0, dr.stdout + dr.stderr)
            wait_run_settled(desk_proj, "STOPPED", timeout=30, msg="desk resume 6 STOPPED")
            self.assertEqual(read_run_json(desk_proj)["dispatched"], 6)
            self.assertEqual(read_run_json(desk_proj)["stop_code"], "count_limit")

            # 別ホームで install.sh を 2 回実行しても安全・既存設定を破損しない
            fake_user_home = base / "fake-home"
            fake_user_home.mkdir()
            alt_relay_home = base / "alt-relay-home"
            (alt_relay_home / "keep-proj").mkdir(parents=True)
            (alt_relay_home / "keep-proj" / "config").write_text('REPO="/tmp"\n', encoding="utf-8")
            inst_env = dict(os.environ, HOME=str(fake_user_home), AGENT_RELAY_HOME=str(alt_relay_home))
            i1 = subprocess.run(["bash", str(INSTALL_SH)], env=inst_env, capture_output=True, text=True)
            self.assertEqual(i1.returncode, 0, i1.stdout + i1.stderr)
            i2 = subprocess.run(["bash", str(INSTALL_SH)], env=inst_env, capture_output=True, text=True)
            self.assertEqual(i2.returncode, 0, i2.stdout + i2.stderr)
            self.assertIn("ok", i2.stdout)
            self.assertEqual((alt_relay_home / "keep-proj" / "config").read_text(encoding="utf-8"), 'REPO="/tmp"\n')


class CodexReviewRegressionTests(RelayTestBase):
    """Codex 独立レビュー指摘 4 件の再現・回帰テスト。"""

    def test_R01_stop_mid_multi_lane_dispatch_blocks_subsequent_lanes(self):
        """複数レーンの配布途中で stop が置かれた場合、後続レーンへ新規配布しないこと。"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home, proj, _ = self._make_project(
                base, "demo", items=["Q01 a", "Q02 b", "Q03 c"], lanes=2
            )
            # レーン1の配布（allocate_for_lane -> counter_repo_max）中に stop を立てる
            marker = base / "stop_placed"
            (proj / "config").write_text(
                (proj / "config").read_text(encoding="utf-8")
                + 'COUNTERS="hook"\n'
                + f'COUNTER_hook_MAX=\'if [ ! -e "{marker}" ]; then touch "{marker}" "{proj}/stop"; fi; echo 1\'\n',
                encoding="utf-8",
            )
            call_log = base / "calls.jsonl"
            stub = self._make_configured_stub(base, {"call_log": str(call_log)})
            env = self._base_env(home, stub)

            r = subprocess.run([str(RELAY), "demo", "start"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            meta = wait_run_settled(proj, "STOPPED", timeout=30, msg="R01 STOPPED")
            self.assertEqual(meta["stop_code"], "manual_stop")
            calls = (
                [json.loads(l)["item"] for l in call_log.read_text(encoding="utf-8").splitlines() if l.strip()]
                if call_log.exists()
                else []
            )
            self.assertEqual(calls, [], f"配布途中の stop 後に新規配布された：{calls}")
            self.assertEqual(meta["dispatched"], 0)

    def test_R02_count_1_transient_failure_retries_after_backoff_and_succeeds(self):
        """--count 1 で最初の処理が一時失敗しても件数上限 0/1 で終わらず、backoff 後に再試行して DONE になること。"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            t0 = int(time.time())
            clock = base / "clock"
            clock.write_text(f"{t0}\n", encoding="utf-8")

            home, proj, _ = self._make_project(base, "demo", items=["Q01 transient"], lanes=1)
            marker = base / "fail_once"
            stub = self._make_configured_stub(base, {
                "per_item": {"Q01": {"action": "fail_once_then_done", "marker": str(marker)}},
            })
            env = self._base_env(home, stub, clock_file=clock, extra={"BACKOFF_SEC": "60", "MAX_FAILS": "2"})

            r = subprocess.run([str(RELAY), "demo", "start", "--count", "1"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

            wait_until(
                lambda: (read_run_json(proj) or {}).get("status") in ("WAITING", "STOPPED", "DONE"),
                timeout=30,
                msg="R02 entered WAITING",
            )
            mid = read_run_json(proj)
            self.assertEqual(mid["status"], "WAITING", f"件数上限 0/1 等で即終了してしまった：{mid}")

            clock.write_text(f"{t0 + 65}\n", encoding="utf-8")
            meta = wait_run_settled(proj, "DONE", timeout=25, msg="R02 DONE after retry")
            self.assertEqual(meta["status"], "DONE")
            self.assertEqual(meta["dispatched"], 1)

    def test_R03_crash_recovery_preserves_fails_and_stops_counters(self):
        """同一実行IDでの異常復旧時に FAILS と STOPS の連続カウンタが引き継がれ、上限を守ること。"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            t0 = int(time.time())
            clock = base / "clock"
            clock.write_text(f"{t0}\n", encoding="utf-8")

            # (a) STOPS の引き継ぎ：Q01・Q02 が STOP（STOPS=2）の後、Q03 開始時にクラッシュ復旧 → Q03（3連続目）で全体停止し Q04 は走らない
            home, proj_s, _ = self._make_project(
                base, "demo-stops", items=["Q01 s1", "Q02 s2", "Q03 s3", "Q04 after"], lanes=1
            )
            q3_s, q3_g = base / "q3s", base / "q3g"
            call_log_s = base / "calls_stops.jsonl"
            stub_s = self._make_configured_stub(base, {
                "call_log": str(call_log_s),
                "per_item": {
                    "Q01": {"action": "stop_item"},
                    "Q02": {"action": "stop_item"},
                    "Q03": {"action": "stop_item", "touch_file": str(q3_s), "wait_for_file": str(q3_g)},
                },
            })
            env_s = self._base_env(home, stub_s, clock_file=clock)
            subprocess.run([str(RELAY), "demo-stops", "start"], env=env_s, check=True, capture_output=True)
            wait_until(lambda: q3_s.exists(), timeout=25, msg="R03a Q03 started")
            cpid = read_run_json(proj_s)["coordinator_pid"]
            os.kill(cpid, signal.SIGKILL)
            wait_until(lambda: (read_run_json(proj_s) or {}).get("status") == "RECOVERING", timeout=20, msg="R03a RECOVERING")
            q3_g.write_text("go\n", encoding="utf-8")
            clock.write_text(f"{t0 + 15}\n", encoding="utf-8")
            meta_s = wait_run_settled(proj_s, "STOPPED", timeout=25, msg="R03a STOPPED on 3rd STOP")
            self.assertEqual(meta_s["stop_code"], "safety_stop")
            calls_s = [json.loads(l)["item"] for l in call_log_s.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertNotIn("Q04", calls_s, f"STOPS がリセットされ 3連続 STOP 上限を超えた：{calls_s}")

            # (b) FAILS の引き継ぎ：1回目失敗（FAILS=1, WAITING）のあとクラッシュ復旧 → 2回目失敗で MAX_FAILS=2 停止
            t1 = t0 + 100
            clock.write_text(f"{t1}\n", encoding="utf-8")
            _, proj_f, _ = self._make_project(base, "demo-fails", items=["Q01 fail"], lanes=1)
            call_log_f = base / "calls_fails.jsonl"
            stub_f = self._make_configured_stub(base, {
                "call_log": str(call_log_f),
                "per_item": {"Q01": {"action": "always_fail"}},
            })
            env_f = self._base_env(home, stub_f, clock_file=clock, extra={"BACKOFF_SEC": "60", "MAX_FAILS": "2"})
            subprocess.run([str(RELAY), "demo-fails", "start"], env=env_f, check=True, capture_output=True)
            wait_until(lambda: (read_run_json(proj_f) or {}).get("status") == "WAITING", timeout=20, msg="R03b WAITING after 1st fail")
            cpid_f = read_run_json(proj_f)["coordinator_pid"]
            os.kill(cpid_f, signal.SIGKILL)
            wait_until(lambda: (read_run_json(proj_f) or {}).get("status") == "RECOVERING", timeout=20, msg="R03b RECOVERING")
            # 復旧待機(10s)と backoff(60s)の両方を進める
            clock.write_text(f"{t1 + 75}\n", encoding="utf-8")
            meta_f = wait_run_settled(proj_f, "STOPPED", timeout=25, msg="R03b STOPPED on 2nd fail (MAX_FAILS=2)")
            self.assertEqual(meta_f["stop_code"], "max_fails")
            calls_f = [json.loads(l)["item"] for l in call_log_f.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(len(calls_f), 2, f"FAILS がリセットされ 2回を超えて再試行した：{calls_f}")

    def test_R04_no_command_not_found_on_startup(self):
        """起動時の標準エラーおよび coordinator.log に command not found が出ないこと。"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home, proj, _ = self._make_project(base, "demo", items=["Q01 ok"], lanes=1)
            stub = self._make_configured_stub(base, {})
            env = self._base_env(home, stub)

            # (1) バックグラウンド start の起動ログ確認
            r = subprocess.run([str(RELAY), "demo", "start"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            wait_run_settled(proj, "DONE", timeout=25, msg="R04 start DONE")
            coord_log = (proj / "service" / "coordinator.log").read_text(encoding="utf-8", errors="replace")
            svc_log = (proj / "service" / "service.log").read_text(encoding="utf-8", errors="replace")
            self.assertNotIn("command not found", coord_log)
            self.assertNotIn("command not found", svc_log)

            # (2) フォアグラウンド起動の標準エラー確認
            _, proj_fg, _ = self._make_project(base, "demo-fg", items=["Q01 ok"], lanes=1)
            rfg = subprocess.run([str(RELAY), "demo-fg", "1"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(rfg.returncode, 0, rfg.stdout + rfg.stderr)
            self.assertNotIn("command not found", rfg.stderr)
            self.assertNotIn("command not found", rfg.stdout)

    def test_R05_real_stop_command_during_delayed_select_item_blocks_q02(self):
        """2レーン構成で2レーン目の配布処理が4秒遅延している最中に実 stop コマンドを呼んでも、Q02が新規配布されないこと。"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home, proj, _ = self._make_project(
                base, "demo", items=["Q01 first", "Q02 second", "Q03 third"], lanes=2
            )
            # 2回目の allocate_for_lane（レーン2の配布中・$DIR/lock 保持中）に 4 秒遅延させる
            cnt_file = base / "alloc_count"
            lane2_entered = base / "lane2_alloc_entered"
            (proj / "config").write_text(
                (proj / "config").read_text(encoding="utf-8")
                + 'COUNTERS="delay"\n'
                + (
                    f'COUNTER_delay_MAX=\''
                    f'c=$(cat "{cnt_file}" 2>/dev/null || echo 0); c=$((c+1)); echo "$c" > "{cnt_file}"; '
                    f'if [ "$c" -eq 2 ]; then touch "{lane2_entered}"; sleep 4; fi; echo 1\'\n'
                ),
                encoding="utf-8",
            )
            call_log = base / "calls.jsonl"
            q1_go = base / "q1_go"
            stub = self._make_configured_stub(base, {
                "call_log": str(call_log),
                "per_item": {
                    "Q01": {"wait_for_file": str(q1_go), "wait_timeout": 160},
                },
            })
            env = self._base_env(home, stub)

            r = subprocess.run([str(RELAY), "demo", "start"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

            # レーン2の配布処理（ロック保持中・4秒遅延）に入った瞬間に実際の stop コマンドを呼ぶ
            wait_until(lambda: lane2_entered.exists(), timeout=15, msg="lane 2 entered delayed dispatch")
            stop_res = subprocess.run([str(RELAY), "demo", "stop"], env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT)
            self.assertEqual(stop_res.returncode, 0, stop_res.stdout + stop_res.stderr)

            q1_go.write_text("go\n", encoding="utf-8")
            meta = wait_run_settled(proj, "STOPPED", timeout=30, msg="R05 STOPPED")
            self.assertEqual(meta["stop_code"], "manual_stop")

            calls = [json.loads(l)["item"] for l in call_log.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(calls, ["Q01"], f"stop 受付後に Q02 等が新規配布された：{calls}")
            self.assertEqual(meta["dispatched"], 1)

    def test_R05b_stop_returns_nonzero_when_lock_times_out(self):
        """$DIR/lock の取得がタイムアウトしたとき、cmd_stop が黙って 0 を返さず非ゼロ終了すること。"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home, proj, _ = self._make_project(base, "demo", items=["Q01 one"], lanes=1)
            stub = self._make_configured_stub(base, {})
            env = self._base_env(home, stub, extra={"AGENT_RELAY_STOP_LOCK_TIMEOUT": "0.3"})

            lock_path = proj / "lock"
            lock_path.touch()
            fd = os.open(str(lock_path), os.O_RDWR)
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                res = subprocess.run([str(RELAY), "demo", "stop"], env=env, capture_output=True, text=True, timeout=25)  # 指定が無視され既定の30秒待つと落ちる
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

            self.assertNotEqual(res.returncode, 0, f"lock 取得失敗なのに 0 を返した：{res.stdout}\n{res.stderr}")
            self.assertTrue((proj / "stop").exists(), "stop 印自体は記録されていること")


if __name__ == "__main__":
    unittest.main()
