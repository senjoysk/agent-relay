#!/usr/bin/env python3
"""配れないときの診断（配分・停止理由・通知・status・dashboard）のテスト。python3 tests/test_verify_queue_diagnosis.py で流す。"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

# 親の agent-relay の環境変数を子へ漏らさない
for _k in [k for k in os.environ if k.startswith("AGENT_RELAY_") or k in ("RELAY_NAME", "RELAY_LANE", "RELAY_TMP", "RELAY_REVIEW_EXTERNAL")]:
    del os.environ[_k]
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # python3 -I でも読めるように
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY_OPS = ROOT / "bin" / "relay-ops"
AGENT_RELAY = ROOT / "bin" / "agent-relay"
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "dashboard"))
import now as relay_now  # noqa: E402
import serve as relay_serve  # noqa: E402

SECRET = "token=SECRET123"
INCIDENT = [
    f"Q1578 Q1760・Q1761 のあと {SECRET}",
    "Q1586 [排他:All] Q1578 のあと 反映",
    "Q1760 前提その1",
    "Q1761 Q1760 のあと 前提その2",
]


class Diagnosis(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        self.d = self.home / "p"
        self.d.mkdir()
        repo = self.home / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "commit", "-q", "--allow-empty", "-m", "init"], check=True)
        (self.d / "config").write_text(f'REPO="{repo}"\nLANES=2\n', encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def queue(self, todo, stopped=(), done=("Q1577 済み",)):
        parts = ["次の番号：Q2000\n\n## 次にやる\n"] + [f"- {l}\n" for l in todo]
        parts += ["\n## 止めたもの（人が見る）\n"] + [f"- {l}\n" for l in stopped]
        parts += ["\n## 済んだもの\n"] + [f"- {l}\n" for l in done]
        (self.d / "queue.md").write_text("".join(parts), encoding="utf-8")

    def lane(self, n, item):
        lane = self.d / "lanes" / str(n)
        lane.mkdir(parents=True)
        (lane / "item").write_text(item + "\n", encoding="utf-8")
        (lane / "line").write_text(f"- {item}\n", encoding="utf-8")

    def select(self):
        return json.loads(subprocess.run(["python3", str(RELAY_OPS), "select-item", str(self.d), "0"],
                                         capture_output=True, text=True, check=True).stdout)

    def assert_incident(self, text):
        for word in ("Q1578", "Q1586", "Q1760", "Q1761", "Q1578→Q1760・Q1761", "間の排他All（仕切り）：Q1586",
                     "直し方：Q1760・Q1761 をこの順で Q1578 の直前へ移す"):
            self.assertIn(word, text)
        self.assertNotIn("SECRET123", text)

    def test_incident_stop_reason(self):
        self.queue(INCIDENT)
        res = self.select()
        self.assertEqual(res["status"], "blocked")
        self.assert_incident(res["stop_reason"])

    def test_coordinator_stop_notify_state_and_status(self):
        self.queue(INCIDENT)
        bindir = self.home / "bin"
        bindir.mkdir()
        for name in ("osascript", "claude"):
            (bindir / name).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (bindir / name).chmod(0o755)
        env = dict(os.environ, AGENT_RELAY_HOME=str(self.home), CLAUDE_BIN=str(bindir / "claude"),
                   PATH=f"{bindir}:{os.environ['PATH']}", POLL_INTERVAL="1",
                   GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        r = subprocess.run([str(AGENT_RELAY), "p", "1"], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assert_incident(r.stdout)
        self.assert_incident((self.d / "state").read_text(encoding="utf-8"))
        st = subprocess.run([str(AGENT_RELAY), "p", "status"], env=env, capture_output=True, text=True, check=True).stdout
        self.assertIn("⛔ queue の整合性の異常", st)
        self.assertIn("停止理由：配れる項目がない", st)
        # 「次：」の行は従来から本文を出すので、診断の行だけを見る
        self.assert_incident("\n".join(l for l in st.splitlines() if l.startswith(("⛔", "停止理由"))))
        js = subprocess.run([str(AGENT_RELAY), "p", "status", "--json"], env=env, capture_output=True, text=True, check=True).stdout
        self.assert_incident("\n".join(json.loads(js)["queue_diagnosis"]))

    def test_dashboard_and_running_lane_keeps_going(self):
        self.queue(["Q01 実行中"] + INCIDENT)
        self.lane(1, "Q01")
        res = self.select()
        self.assertEqual(res["status"], "wait")
        self.assert_incident(res["diagnosis"])
        self.assertNotIn("barrier_item", res)
        snap = relay_now.snapshot(str(self.d))
        self.assert_incident("\n".join(snap["queue_diagnosis"]))
        self.assertIsNone(snap["barrier_notice"])
        self.assertEqual(snap["lanes"][0]["item"], "Q01")

    def test_direct_edit_duplicate_and_unissued_dependency_are_not_dispatched(self):
        self.queue(["Q10 Q5000 のあと 誤記", "Q11 重複", "Q12 依存 Q11 のあと", "Q13 正常"], done=("Q11 済み",))
        res = self.select()
        self.assertEqual((res["status"], res["item"]), ("pick", "Q13"))
        self.assertIn("Q5000", res["diagnosis"])
        self.assertIn("番号の重複", res["diagnosis"])

    def test_unsafe_barrier_stops_below(self):
        self.queue(["Q10 [排他:All] Q5000 のあと", "Q11 下の項目"])
        res = self.select()
        self.assertEqual(res["status"], "blocked")
        self.assertIn("影響で配れない項目：Q11", res["diagnosis"])
        self.queue(["Q01 実行中", "Q10 [排他:All] Q5000 のあと", "Q11 下の項目"])
        self.lane(1, "Q01")
        res = self.select()
        self.assertNotIn("barrier_item", res)
        self.assertIn("間の排他All（仕切り）：Q10", res["diagnosis"])

    def test_downstream_of_unsafe_is_listed(self):
        self.queue(["Q10 Q5000 のあと", "Q11 Q10 のあと", "Q12 [排他:All]"])
        res = self.select()
        self.assertEqual(res["item"], "Q12")
        self.assertIn("影響で配れない項目：Q11", res["diagnosis"])

    def test_duplicate_outside_todo_is_not_reported_as_stuck(self):
        self.queue(["Q10 x"], stopped=("Q05 【止】",), done=("Q05 済み",))
        self.assertEqual(self.select()["diagnosis"], "")

    def test_normal_and_legacy_queue_unchanged(self):
        # 整理して消した済みの依存（注意）は配る。「次の番号」のない旧形式も配る
        self.queue(["Q1900 Q03 のあと 正常"])
        res = self.select()
        self.assertEqual((res["status"], res["item"], res["diagnosis"]), ("pick", "Q1900", ""))
        (self.d / "queue.md").write_text("## 次にやる\n- Q10 Q5000 のあと\n", encoding="utf-8")
        self.assertEqual(self.select()["item"], "Q10")

    def test_held_only_block_explains_without_error(self):
        self.queue(["Q10 Q09 のあと"], stopped=("Q09 【人待ち】",))
        res = self.select()
        self.assertEqual((res["status"], res["diagnosis"]), ("blocked", ""))
        self.assertIn("Q09", res["stop_reason"])

    def test_invalid_tag_raw_text_hidden_and_html_escaped(self):
        self.queue([f"Q10 [排他:{SECRET}] x"])
        lines = relay_now.snapshot(str(self.d))["queue_diagnosis"]
        self.assertIn("Q10", "".join(lines))
        self.assertNotIn("SECRET123", "".join(lines))
        html = relay_serve.render_fallback_project_html("p", {"queue_diagnosis": ["<script>x</script>"], "lanes": []})
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>x", html)


if __name__ == "__main__":
    unittest.main()
