#!/usr/bin/env python3
"""lane-waits（レーンの空きと待ちの記録・集計）のテスト。python3 tests/test_verify_lane_waits.py で流す。"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import random
import subprocess
import sys
import tempfile
import time
import unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from test_barrier_notice import RELAY, STUB_CLAUDE, init_repo  # noqa: E402  （AGENT_RELAY_* の環境変数もここで外れる）


def load_ops():
    loader = importlib.machinery.SourceFileLoader("relay_ops_waits", str(ROOT / "bin" / "relay-ops"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


OPS = load_ops()


def queue(todo, stopped=(), done=()):
    return ("次の番号：Q900\n\n## 次にやる\n" + "".join(f"- {l}\n" for l in todo)
            + "\n## 止めたもの\n" + "".join(f"- {l}\n" for l in stopped)
            + "\n## 済んだもの\n" + "".join(f"- {l}\n" for l in done))


def run(item, line=None, tag="", lane="1"):
    return (lane, item, line or f"- {item} 実行中の本文", tag)


class IdleReason(unittest.TestCase):
    def reason(self, todo, running, stopped=(), groups=("mig",), has_inbox=False):
        q = queue(todo, stopped)
        res = OPS.select_next(q, running, set(groups), has_inbox, unsafe=OPS.unsafe_ids(q, running))
        self.assertEqual(res["status"], "wait", res)
        return OPS.idle_reason(q, running, set(groups), has_inbox)

    def test_barrier_waiting_lists_what_it_holds_back(self):
        r = self.reason(["Q1 実行中", "Q5 [排他:All] 秘密の本文", "Q6 [要承認] 二つ目", "Q7 甲", "Q8 乙",
                         "Q9 Q7 のあと", "Q10 [排他:mig] 丙", "Q11 [排他:mig] 丁"], [run("Q1")])
        self.assertEqual(r, {"why": "barrier", "item": "Q5", "for": ["Q1"], "barrier": "Q5",
                             "phase": "before", "below": ["Q7", "Q8", "Q10"]})

    def test_barrier_running(self):
        r = self.reason(["Q5 [排他:All] 本文", "Q7 甲", "Q8 Q5 のあと"], [run("Q5", "- Q5 [排他:All] 本文")])
        self.assertEqual(r, {"why": "barrier", "item": "Q5", "for": [], "barrier": "Q5",
                             "phase": "running", "below": ["Q7"]})

    def test_barrier_without_runnable_below_still_waits_by_itself(self):
        r = self.reason(["Q1 実行中", "Q5 [排他:All]", "Q7 Q1 のあと"], [run("Q1")])
        self.assertEqual((r["why"], r["item"], r["below"]), ("barrier", "Q5", []))

    def test_barrier_blocked_by_dependency_and_nothing_below_is_dependency(self):
        r = self.reason(["Q1 実行中", "Q5 [排他:All] Q1 のあと"], [run("Q1")])
        self.assertEqual((r["why"], r["item"], r["for"], r["barrier"]), ("dep", "Q5", ["Q1"], "Q5"))

    def test_same_group_and_item_exclusion(self):
        r = self.reason(["Q2 [排他:mig] 次", "Q3 Q1 のあと"], [run("Q1", "- Q1 [排他:mig] 先")])
        self.assertEqual(r, {"why": "group", "item": "Q2", "for": ["Q1"]})
        r = self.reason(["Q2 [排他:Q1] 次"], [run("Q1")])
        self.assertEqual(r, {"why": "peer", "item": "Q2", "for": ["Q1"]})

    def test_dependency_and_hold(self):
        r = self.reason(["Q2 Q1 のあと", "Q3 Q9 のあと"], [run("Q1")], stopped=["Q9 止"])
        self.assertEqual(r, {"why": "dep", "item": "Q2", "for": ["Q1"]})
        # 間接に「止めたもの」を待つだけなら保留
        r = self.reason(["Q3 Q4 のあと", "Q4 Q9 のあと"], [run("Q1")], stopped=["Q9 止"])
        self.assertEqual(r, {"why": "hold", "item": "Q3", "for": ["Q9"]})
        r = self.reason(["Q2 Q1 のあと"], [run("Q1", tag="HOLD"), run("Q7", lane="2")])
        self.assertEqual(r, {"why": "hold", "item": "Q2", "for": ["Q1"]})

    def test_root_cause_behind_group_and_barrier(self):
        r = self.reason(["Q1 実行中", "Q2 [排他:mig] Q9 のあと", "Q3 [排他:mig]"], [run("Q1")], stopped=["Q9 止"])
        self.assertEqual(r, {"why": "hold", "item": "Q3", "for": ["Q9"]})
        r = self.reason(["Q1 実行中", "Q5 [排他:All] Q9 のあと", "Q7 甲"], [run("Q1")], stopped=["Q9 止"])
        self.assertEqual((r["why"], r["for"], r["below"]), ("barrier", ["Q9"], ["Q7"]))

    def test_none_last_issue_inbox(self):
        self.assertEqual(self.reason(["Q1 実行中"], [run("Q1")]), {"why": "none"})
        self.assertEqual(self.reason([], [run("Q1")]), {"why": "none"})
        self.assertEqual(self.reason(["Q2 [最後] 片付け"], [run("Q1")])["why"], "last")
        self.assertEqual(self.reason(["Q2 [排他:ない名前]"], [run("Q1")])["why"], "issue")
        r = self.reason(["Q7 甲"], [run("Q1", tag="HOLD")], has_inbox=True)
        self.assertEqual((r["why"], r["barrier"], r["phase"], r["below"]), ("barrier", "inbox", "before", ["Q7"]))
        r = self.reason(["Q7 甲"], [run("inbox", "inbox [排他:All]")])
        self.assertEqual((r["why"], r["barrier"], r["phase"], r["below"]), ("barrier", "inbox", "running", ["Q7"]))

    def test_below_matches_repeated_select_next(self):
        """1回の走査が、仕切りを外して select_next を繰り返した結果と同じ。"""
        rnd = random.Random(117)
        tags = ["", "", "", "[排他:mig] ", "[排他:ui] ", "[排他:All] ", "[要承認] ", "[排他:ない] ", "[最後] "]
        nonempty = 0
        for _ in range(400):
            n = rnd.randint(2, 9)
            todo = []
            for i in range(1, n + 1):
                line = f"- Q{i} " + rnd.choice(tags)
                if rnd.random() < 0.3:
                    line += f"[排他:Q{rnd.randint(1, n)}] "
                if rnd.random() < 0.3:
                    line += f"Q{rnd.randint(1, n + 2)} のあと "
                todo.append((f"Q{i}", line))
            running = [("1", *rnd.choice(todo), "")]
            stopped, done, groups = {f"Q{n + 1}"}, {f"Q{n + 2}"}, {"mig", "ui"}
            unsafe = OPS.unsafe_ids(queue([l[2:] for _, l in todo], [f"Q{n + 1}"], [f"Q{n + 2}"]), running)
            walls = {i for i, l in todo if i != running[0][1] and OPS.is_barrier_line(i, l)}

            def strip(line):
                return line.replace("[排他:All]", "").replace("[要承認]", "")
            text = queue([strip(l)[2:] for i, l in todo if i not in walls], sorted(stopped | walls), sorted(done))
            now, want = [(a, b, strip(c), e) for a, b, c, e in running], []
            while True:
                res = OPS.select_next(text, now, groups, unsafe=unsafe)
                if res["status"] != "pick":
                    break
                want.append(res["item"])
                now.append((str(len(now) + 1), res["item"], res["line"], ""))
            got = OPS._held_by_barrier(todo, stopped, done, running, groups, unsafe)
            self.assertEqual(got, want, (todo, running))
            nonempty += bool(got)
        self.assertGreater(nonempty, 100)

    def test_item_without_number_does_not_leak_text(self):
        r = self.reason(["Q1 実行中", "極秘 [排他:All] 本文", "社外秘 甲"], [run("Q1")])
        self.assertEqual((r["barrier"], r["below"]), ("番号なし", ["番号なし"]))

    def test_select_item_adds_idle_only_when_waiting_and_survives_failure(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            (d / "queue.md").write_text(queue(["Q1 実行中", "Q5 [排他:All]", "Q7 甲"]), encoding="utf-8")

            def select():
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    OPS.cmd_select_item([str(d), "0"])
                return json.loads(out.getvalue())
            self.assertNotIn("idle", select())
            lane = d / "lanes" / "1"
            lane.mkdir(parents=True)
            (lane / "item").write_text("Q1\n", encoding="utf-8")
            (lane / "line").write_text("- Q1 実行中\n", encoding="utf-8")
            normal = select()
            self.assertEqual(normal["idle"]["below"], ["Q7"])
            orig = OPS.idle_reason
            try:
                OPS.idle_reason = lambda *a, **k: 1 / 0
                broken = select()
            finally:
                OPS.idle_reason = orig
            normal.pop("idle")
            self.assertEqual(broken, normal)


T = 1_800_000_000


def ev(minute, name, **kw):
    return json.dumps({"t": T + minute * 60, "ev": name, **kw}, ensure_ascii=False)


# 60分・2レーンの既知の記録。レーン1は 0-60 稼働、レーン2は 0-10 稼働・10-40 Q5待ち・40-45 同名排他・45-50 依存・50-55 項目なし・55-60 停止待ち
KNOWN = [
    ev(0, "start", lanes=2),
    ev(0, "busy", lane=1, item="Q1"),
    ev(0, "busy", lane=2, item="Q2"),
    ev(10, "finish", lane=2, item="Q2", result="ok"),
    ev(10, "idle", lane=2, why="barrier", item="Q5", **{"for": ["Q1"]}, barrier="Q5", phase="before", below=["Q7", "Q8"]),
    ev(20, "idle", lane=2, why="barrier", item="Q5", **{"for": ["Q1"]}, barrier="Q5", phase="before", below=["Q8", "Q9"]),
    ev(30, "idle", lane=2, why="barrier", item="Q5", **{"for": ["Q1"]}, barrier="Q5", phase="before", below=[]),
    ev(40, "idle", lane=2, why="group", item="Q6", **{"for": ["Q1"]}),
    ev(45, "idle", lane=2, why="dep", item="Q6", **{"for": ["Q1"]}),
    ev(50, "idle", lane=2, why="none"),
    ev(55, "idle", lane=2, why="stopping"),
    ev(60, "finish", lane=1, item="Q1", result="stop"),
    ev(60, "end"),
]


class Aggregate(unittest.TestCase):
    def test_known_values(self):
        a = OPS.lane_wait_summary("\n".join(KNOWN) + "\n")
        self.assertEqual(a["span"], 3600)
        self.assertEqual(a["lanes"], {"1": {"busy": 3600, "idle": 0}, "2": {"busy": 600, "idle": 3000}})
        self.assertEqual({k: v["seconds"] for k, v in a["idle"].items()},
                         {"barrier": 1800, "group": 300, "dep": 300, "none": 300, "stopping": 300})
        self.assertEqual(sum(v["seconds"] for v in a["idle"].values()), 3000)
        # below が変わっただけの続きは1回と数える
        self.assertEqual(a["idle"]["barrier"]["count"], 1)
        self.assertEqual(a["barriers"], {"Q5": {"wait": 1800, "wait_held": 1200, "wait_held_items": ["Q7", "Q8", "Q9"],
                                                "run": 0, "run_held": 0, "run_held_items": []}})
        self.assertEqual(a["results"], {"ok": 1, "stop": 1})
        self.assertEqual((a["end"], a["breaks"], a["bad"]), ("recorded", 0, 0))

    def test_two_idle_lanes_do_not_double_barrier_wait(self):
        b = dict(why="barrier", item="Q5", barrier="Q5", phase="running", below=["Q7"])
        lines = [ev(0, "start", lanes=3), ev(0, "busy", lane=1, item="Q5"),
                 ev(0, "idle", lane=2, **b), ev(5, "idle", lane=3, **b), ev(10, "end")]
        a = OPS.lane_wait_summary("\n".join(lines))
        self.assertEqual(a["idle"]["barrier"], {"seconds": 900, "count": 2})
        self.assertEqual(a["barriers"]["Q5"]["run"], 600)
        self.assertEqual(a["barriers"]["Q5"]["run_held"], 600)
        self.assertEqual(a["barriers"]["Q5"]["wait"], 0)

    def test_missing_end_restart_and_bad_lines(self):
        lines = KNOWN[:5] + ["{broken", "[]", '{"t":true,"ev":"idle","lane":1}']
        a = OPS.lane_wait_summary("\n".join(lines))
        self.assertEqual((a["end"], a["span"], a["bad"]), ("unknown", 600, 3))
        # 動いている実行は最終更新の時刻まで数える
        a = OPS.lane_wait_summary("\n".join(lines), alive_until=T + 15 * 60)
        self.assertEqual((a["end"], a["span"], a["idle"]["barrier"]["seconds"]), ("running", 900, 300))
        # 途中で取りまとめが落ちて起こし直された間は、空きにも稼働にも数えない
        a = OPS.lane_wait_summary("\n".join(KNOWN[:5] + [
            ev(30, "start", lanes=2), ev(30, "busy", lane=1, item="Q1"), ev(40, "end")]))
        self.assertEqual((a["breaks"], a["span"]), (1, 1200))
        self.assertEqual(a["lanes"]["1"]["busy"], 1200)
        self.assertEqual(a["idle"], {"barrier": {"seconds": 0, "count": 1}})

    def test_clock_going_back_is_not_negative(self):
        a = OPS.lane_wait_summary("\n".join([ev(10, "start", lanes=1), ev(10, "idle", lane=1, why="none"),
                                             ev(5, "busy", lane=1, item="Q1"), ev(12, "end")]))
        self.assertEqual(a["lanes"]["1"], {"busy": 120, "idle": 0})


class Command(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = pathlib.Path(self.tmp.name) / "p"
        self.d.mkdir()
        (self.d / "config").write_text('REPO="/nonexistent"\nLANES=2\n', encoding="utf-8")
        (self.d / "queue.md").write_text(queue(["Q1 秘密甲", "Q2 Q1 のあと 秘密乙"]), encoding="utf-8")

    def cli(self, *args):
        env = dict(os.environ, AGENT_RELAY_HOME=self.tmp.name)
        return subprocess.run([str(RELAY), "p", "lane-waits", *args], env=env, capture_output=True, text=True)

    def test_no_record_is_not_zero(self):
        r = self.cli()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("記録なし", r.stdout)
        self.assertFalse((self.d / "log").exists())

    def test_latest_run_all_and_forecast_are_separate(self):
        logs = self.d / "log" / "lane-wait"
        logs.mkdir(parents=True)
        (logs / "20261221-000000-1-aa.jsonl").write_text(ev(0, "start", lanes=2) + "\n" + ev(1, "end") + "\n", encoding="utf-8")
        (logs / "20261222-000000-1-aa.jsonl").write_text("\n".join(KNOWN) + "\n", encoding="utf-8")
        r = self.cli()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("20261222-000000-1-aa", r.stdout)
        self.assertNotIn("20261221-000000-1-aa", r.stdout)
        for want in ("排他All：30.0分", "同名排他：5.0分", "依存：5.0分", "保留/HOLD：0.0分", "項目なし：5.0分",
                     "停止待ち：5.0分", "3件", "20.0分", "完了 1 件", "止まった 1 件", "実測", "見込み", "2 段"):
            self.assertIn(want, r.stdout)
        self.assertNotIn("秘密", r.stdout)
        self.assertLess(r.stdout.index("実測"), r.stdout.index("見込み"))
        self.assertIn("20261221-000000-1-aa", self.cli("--all").stdout)
        one = json.loads(self.cli("--run", "20261221-000000-1-aa", "--json").stdout)
        self.assertEqual([x["run_id"] for x in one["runs"]], ["20261221-000000-1-aa"])
        self.assertEqual(one["forecast"]["rounds"], 2)
        self.assertEqual(self.cli("--run", "../x").returncode, 2)
        self.assertEqual(self.cli("--run", "none").returncode, 2)


    def test_latest_skips_empty_run_and_dead_coordinator_is_not_running(self):
        logs = self.d / "log" / "lane-wait"
        logs.mkdir(parents=True)
        (logs / "20261221-1.jsonl").write_text("\n".join(KNOWN[:5]) + "\n", encoding="utf-8")
        (logs / "20261222-1.jsonl").write_text(ev(0, "start", lanes=2) + "\n" + ev(0, "end") + "\n", encoding="utf-8")
        dead = subprocess.Popen(["true"])
        dead.wait()
        for pid, want in ((os.getpid(), "running"), (dead.pid, "unknown")):
            (self.d / "run.json").write_text(json.dumps({"run_id": "20261221-1", "status": "RUNNING",
                                                         "updated_epoch": T + 900, "coordinator_pid": pid}), encoding="utf-8")
            a = json.loads(self.cli("--json").stdout)["runs"][0]
            self.assertEqual((a["run_id"], a["end"]), ("20261221-1", want))

    def test_forecast_refuses_what_optimize_refuses(self):
        (self.d / "queue.md").write_bytes(queue(["Q1 甲"]).replace("\n", "\r\n").encode("utf-8"))
        self.assertIsNone(json.loads(self.cli("--json").stdout)["forecast"])


class Integration(unittest.TestCase):
    def relay(self, base, block_log=False):
        home, repo, sync = base / "home", base / "repo", base / "sync"
        sync.mkdir()
        init_repo(repo)
        proj = home / "proj"
        proj.mkdir(parents=True)
        (proj / "config").write_text(f'REPO="{repo}"\nMODEL=sonnet\nLANES=2\n', encoding="utf-8")
        (proj / "queue.md").write_text(
            "次の番号：Q900\n\n## 次にやる\n- Q01 長い本文甲\n- Q653 [排他:All] 長い本文乙\n- Q701 長い本文丙\n\n## 済んだもの\n",
            encoding="utf-8")
        if block_log == "readonly":
            (proj / "log" / "lane-wait").mkdir(parents=True)
            (proj / "log" / "lane-wait").chmod(0o500)
        elif block_log:
            (proj / "log").mkdir()
            (proj / "log" / "lane-wait").write_text("ファイルなので書けない", encoding="utf-8")
        stub = base / "fake-claude"
        stub.write_text(STUB_CLAUDE, encoding="utf-8")
        stub.chmod(0o755)
        env = dict(os.environ, AGENT_RELAY_HOME=str(home), CLAUDE_BIN=str(stub), POLL_INTERVAL="1", BACKOFF_SEC="1",
                   MAX_FAILS="1", TEST_SYNC_DIR=str(sync), GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        (sync / "hold_Q01").write_text("1", encoding="utf-8")
        with (base / "out").open("w+", encoding="utf-8") as fo:
            p = subprocess.Popen([str(RELAY), "proj", "3"], env=env, stdout=fo, stderr=subprocess.STDOUT)
            try:
                deadline = time.time() + 20
                while not (sync / "started_Q01").exists():
                    self.assertLess(time.time(), deadline, "Q01 が始まらない")
                    time.sleep(0.05)
                time.sleep(3.5)
                (sync / "release_Q01").write_text("1", encoding="utf-8")
                rc = p.wait(timeout=40)
            finally:
                if p.poll() is None:
                    p.terminate()
                    p.wait(timeout=5)
        out = (base / "out").read_text(encoding="utf-8", errors="replace")
        self.assertEqual(rc, 0, out)
        self.assertEqual((sync / "order.log").read_text(encoding="utf-8").split(), ["Q01", "Q653", "Q701"], out)
        return proj, env, out

    def test_records_only_changes_and_aggregates(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env, out = self.relay(pathlib.Path(td))
            files = list((proj / "log" / "lane-wait").glob("*.jsonl"))
            self.assertEqual(len(files), 1, out)
            text = files[0].read_text(encoding="utf-8")
            self.assertNotIn("長い本文", text)
            self.assertNotIn("排他", text)
            rows = [json.loads(l) for l in text.splitlines()]
            self.assertEqual((rows[0]["ev"], rows[-1]["ev"]), ("start", "end"), text)
            before = [r for r in rows if r.get("phase") == "before"]
            self.assertEqual(len(before), 1, text)
            self.assertEqual((before[0]["lane"], before[0]["barrier"], before[0]["below"]), (2, "Q653", ["Q701"]))
            self.assertEqual([r["item"] for r in rows if r["ev"] == "busy"], ["Q01", "Q653", "Q701"])
            self.assertEqual([(r["item"], r["result"]) for r in rows if r["ev"] == "finish"],
                             [("Q01", "ok"), ("Q653", "ok"), ("Q701", "ok")])
            r = subprocess.run([str(RELAY), "proj", "lane-waits", "--json"], env=env, capture_output=True, text=True)
            a = json.loads(r.stdout)["runs"][0]
            self.assertGreaterEqual(a["barriers"]["Q653"]["wait_held"], 2)
            self.assertEqual(a["results"], {"ok": 3})
            self.assertEqual((a["end"], a["bad"]), ("recorded", 0))

    def test_record_failure_does_not_stop_dispatch(self):
        with tempfile.TemporaryDirectory() as td:
            proj, _, _ = self.relay(pathlib.Path(td), block_log=True)
            self.assertEqual((proj / "log" / "lane-wait").read_text(encoding="utf-8"), "ファイルなので書けない")

    def test_append_failure_does_not_stop_dispatch(self):
        with tempfile.TemporaryDirectory() as td:
            proj, _, _ = self.relay(pathlib.Path(td), block_log="readonly")
            self.assertEqual(list((proj / "log" / "lane-wait").iterdir()), [])
            (proj / "log" / "lane-wait").chmod(0o700)


if __name__ == "__main__":
    unittest.main()
