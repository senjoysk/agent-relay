#!/usr/bin/env python3
"""ダッシュボード「いま」エリアの実行条件表示（now.py の snapshot / format_condition・build.py の renderCondition）。合成データのみ。"""
import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dashboard"))
import now as relay_now  # noqa: E402
import build as dash_build  # noqa: E402


def make_proj(base, meta, until_text=None, until_mtime=None):
    proj = pathlib.Path(base) / "demo"
    proj.mkdir()
    (proj / "queue.md").write_text("## 次にやる\n\n## 済んだもの\n", encoding="utf-8")
    (proj / "config").write_text('REPO="/nonexistent"\nLANES=1\n', encoding="utf-8")
    if meta is not None:
        (proj / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    if until_text is not None:
        u = proj / "until"
        u.write_text(until_text, encoding="utf-8")
        if until_mtime is not None:
            os.utime(u, (until_mtime, until_mtime))
    return proj


class WithTZ(unittest.TestCase):
    def setUp(self):
        self._tz = os.environ.get("TZ")
        self._ls = os.environ.get("AGENT_RELAY_LOGIN_SESSION")
        os.environ["AGENT_RELAY_LOGIN_SESSION"] = "x"

    def tearDown(self):
        for k, v in (("TZ", self._tz), ("AGENT_RELAY_LOGIN_SESSION", self._ls)):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        time.tzset()

    def set_tz(self, tz):
        os.environ["TZ"] = tz
        time.tzset()


class FormatConditionTests(WithTZ):
    def test_all_queue(self):
        c = relay_now.format_condition(None, 3, None)
        self.assertIn("キューがすべて終わるまで", c)
        self.assertIn("時刻上限なし", c)
        self.assertNotIn("併用", c)

    def test_count_only(self):
        c = relay_now.format_condition(6, 2, None)
        self.assertIn("個数指定：最大 6 区切り（残り 4・着手済み 2）", c)

    def test_remaining_floor_zero(self):
        self.assertIn("残り 0", relay_now.format_condition(3, 5, None))

    def test_until_and_combined(self):
        c = relay_now.format_condition(6, 1, "01:30", "2026-12-22 01:30", "JST +09:00", "file")
        self.assertIn("時刻上限 2026-12-22 01:30 JST +09:00", c)
        self.assertIn("untilファイルで上書き", c)
        self.assertIn("先に達した方で停止", c)

    def test_tz_label(self):
        self.set_tz("Asia/Kolkata")
        self.assertEqual(relay_now.tz_label(datetime.datetime(2026, 12, 21, 12, 0)), "IST +05:30")
        self.set_tz("Asia/Tokyo")
        self.assertEqual(relay_now.tz_label(datetime.datetime(2026, 12, 21, 12, 0)), "JST +09:00")


class SnapshotConditionTests(WithTZ):
    def snap(self, proj, now):
        return relay_now.snapshot(str(proj), now=now)

    def test_arg_until_across_midnight_and_tz(self):
        self.set_tz("Asia/Tokyo")
        now = datetime.datetime(2026, 12, 21, 23, 0, 0)
        ts = int(datetime.datetime(2026, 12, 22, 1, 0, 0).timestamp())
        with tempfile.TemporaryDirectory() as t:
            proj = make_proj(t, {"status": "STOPPED", "max_count": 6, "dispatched": 2, "until_hm": "01:00",
                                 "until_ts": ts, "until_source": "arg", "skip_on_stop": True, "mode": "service"})
            s = self.snap(proj, now)
        self.assertEqual(s["until_at"], "2026-12-22 01:00")  # 日付またぎ
        self.assertEqual(s["remaining"], 4)
        self.assertEqual(s["tz"], "JST +09:00")
        self.assertEqual(s["until_source"], "arg")
        self.assertTrue(s["skip_on_stop"])
        self.assertEqual(s["mode"], "service")
        self.assertIn("2026-12-22 01:00 JST +09:00", s["condition"])

    def test_no_run_json_has_no_condition(self):
        with tempfile.TemporaryDirectory() as t:
            proj = make_proj(t, None)
            s = self.snap(proj, datetime.datetime(2026, 12, 21, 12, 0, 0))
        self.assertIsNone(s["condition"])
        self.assertIsNone(s["until_at"])

    def test_until_file_overrides_only_when_active(self):
        self.set_tz("Asia/Tokyo")
        base = int(datetime.datetime(2026, 12, 21, 22, 0, 0).timestamp())
        now = datetime.datetime(2026, 12, 21, 22, 5, 0)
        meta = {"max_count": None, "dispatched": 0, "until_hm": "23:00", "until_source": "arg",
                "until_ts": int(datetime.datetime(2026, 12, 21, 23, 0).timestamp()),
                "coordinator_pid": os.getpid(), "started_epoch": base, "updated_epoch": int(now.timestamp()),
                "project": "demo"}
        # 稼働中でない（STOPPED）→ 上書きしない
        with tempfile.TemporaryDirectory() as t:
            proj = make_proj(t, dict(meta, status="STOPPED", coordinator_pid=None), "02:00\n", base)
            s = self.snap(proj, now)
            self.assertNotEqual(s["status"], "RUNNING")
            self.assertEqual(s["until_source"], "arg")
            self.assertEqual(s["until_hm"], "23:00")
        # 稼働中 → file 優先（日付またぎは書いた時刻の次の 02:00）
        with tempfile.TemporaryDirectory() as t:
            proj = make_proj(t, dict(meta, status="RUNNING"), "02:00\n", base)
            lim = relay_now.until_file_limit(str(proj))
            self.assertEqual(lim[0], "02:00")
            self.assertEqual(lim[1], int(datetime.datetime(2026, 12, 22, 2, 0).timestamp()))
            # 稼働判定が実プロセス検証に依存するので、status を固定して snapshot 内の分岐を直接確認
            real_verify = relay_now.verify_pid
            relay_now.verify_pid = lambda *a, **k: os.getpid()
            try:
                s = self.snap(proj, now)
            finally:
                relay_now.verify_pid = real_verify
            if s["status"] in ("RUNNING", "WAITING", "RECOVERING"):
                self.assertEqual(s["until_source"], "file")
                self.assertEqual(s["until_at"], "2026-12-22 02:00")
                self.assertIn("untilファイルで上書き", s["condition"])

    def test_stale_until_ts_is_not_shown(self):
        self.set_tz("Asia/Tokyo")
        ts = int(datetime.datetime(2026, 12, 21, 23, 0).timestamp())
        with tempfile.TemporaryDirectory() as t:
            proj = make_proj(t, {"status": "STOPPED", "until_hm": "02:00", "until_ts": ts, "until_source": "arg"})
            s = self.snap(proj, datetime.datetime(2026, 12, 22, 3, 0, 0))
        self.assertIsNone(s["until_at"])
        self.assertIn("時刻上限 02:00", s["condition"])
        self.assertNotIn("12-21", s["condition"])

    def test_bad_max_count_does_not_crash(self):
        with tempfile.TemporaryDirectory() as t:
            proj = make_proj(t, {"status": "STOPPED", "max_count": "x", "dispatched": 1})
            s = self.snap(proj, datetime.datetime(2026, 12, 22, 3, 0, 0))
        self.assertIn("残り 不明", s["condition"])
        self.assertIsNone(s["remaining"])

    def test_until_file_invalid_ignored(self):
        for text in ("", "abc\n", "25:00\n", "9:7\n"):
            with tempfile.TemporaryDirectory() as t:
                proj = make_proj(t, {"status": "RUNNING"}, text)
                self.assertIsNone(relay_now.until_file_limit(str(proj)), text)


@unittest.skipUnless(subprocess.run(["which", "node"], capture_output=True).returncode == 0, "node なし")
class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(cls.tmp.name)
        home = base / "home"
        proj = home / "demo"
        proj.mkdir(parents=True)
        repo = base / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        (proj / "config").write_text(f'REPO="{repo}"\nLANES=1\n', encoding="utf-8")
        (proj / "queue.md").write_text("## 次にやる\n\n## 済んだもの\n", encoding="utf-8")
        (proj / "dashboard.json").write_text(json.dumps({"title": "Demo", "goal": "g", "scope": []}), encoding="utf-8")
        env = dict(os.environ, AGENT_RELAY_HOME=str(home))
        subprocess.run([sys.executable, str(ROOT / "dashboard" / "build.py"), "demo"], env=env, check=True, capture_output=True)
        html = (proj / "dashboard.html").read_text(encoding="utf-8")
        cls.script = re.search(r"<script>(.*?)</script>", html, re.S).group(1)
        cls.base = base
        cls.html = html

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_queue_overview_order(self):
        self.assertIn('href="#queue-overview"', self.html)
        history = self.html.split('<div class="queue-columns" id="queue-history">', 1)[1]
        self.assertIn('<section><h2>キューの最近の変化', history)
        self.assertIn('<section><h2>キューの調整', history)
        self.assertIn('<h2>キュー：次にやる</h2>', history)
        bottom = history.split('<div id="queue-events">', 1)[1]
        for marker in ('<div id="queue-advice-panel">', '<section id="queue-overview">',
                       '<h2>いま</h2>', '<ol id="queue-next">', '<ul id="queue-stopped">'):
            self.assertIn(marker, bottom)
            bottom = bottom.split(marker, 1)[1]

    def render(self, payload):
        runner = self.base / "r.js"
        runner.write_text(f"""
const nowTop = {{ dataset: {{ next: '1' }}, innerHTML: '' }};
const byId = {{'queue-next':{{innerHTML:''}},'queue-stopped':{{innerHTML:''}},
 'kpi-queue-next':{{querySelector:()=>({{textContent:''}})}},'kpi-queue-done':{{querySelector:()=>({{textContent:''}})}},'kpi-inbox':{{querySelector:()=>({{textContent:''}})}}}};
global.window = {{ RELAY_NOW: {json.dumps(payload, ensure_ascii=False)} }};
global.document = {{createElement:()=>({{}}),body:{{appendChild:()=>{{}}}},querySelectorAll:(s)=>(s==='.now'?[nowTop]:[]),getElementById:(id)=>byId[id]||null,addEventListener:()=>{{}}}};
global.setInterval = () => {{}};
{self.script}
renderNow();
console.log(nowTop.innerHTML);
""", encoding="utf-8")
        return subprocess.run(["node", str(runner)], capture_output=True, text=True, check=True).stdout

    def payload(self, **kw):
        d = {"at": "2026-12-21 08:00:00", "at_epoch": int(time.time()), "stale_sec": 180, "status": "RUNNING",
             "coordinator_alive": True, "running_pid": 1, "lanes": [], "queue_next": [], "queue_stopped": [],
             "queue_done_count": 0, "inbox_count": 0}
        d.update(kw)
        return d

    def test_active_vs_previous_and_all_fields(self):
        cond = dict(condition="x", max_count=6, dispatched=2, remaining=4, until_hm="01:00", until_at="2026-12-22 01:00",
                    until_source="file", tz="JST +09:00", skip_on_stop=True, mode="service")
        out = self.render(self.payload(**cond))
        self.assertIn("いまの実行条件", out)
        self.assertIn("個数指定（最大 6 区切り・残り 4・着手済み 2）", out)
        self.assertIn("2026-12-22 01:00 JST +09:00", out)
        self.assertIn("untilファイルで上書き", out)
        self.assertIn("先に達した方で停止", out)
        self.assertIn("その項目を飛ばして次へ進む", out)
        self.assertIn("常駐サービス", out)
        stopped = self.render(self.payload(status="STOPPED", coordinator_alive=False, running_pid=None, **cond))
        self.assertIn("前回の実行条件", stopped)
        self.assertNotIn("いまの実行条件", stopped)
        unknown = self.render(self.payload(at_epoch=int(time.time()) - 1000, **cond))
        self.assertIn("前回の実行条件", unknown)

    def test_all_queue_and_no_skip(self):
        out = self.render(self.payload(condition="x", max_count=None, dispatched=0, skip_on_stop=False, mode="direct"))
        self.assertIn("キューがすべて終わるまで", out)
        self.assertIn("時刻上限：なし", out)
        self.assertIn("止まる（項目を飛ばさない）", out)
        self.assertIn("直接起動", out)

    def test_legacy_js_still_renders(self):
        out = self.render(self.payload(condition="件数上限なし・時刻上限なし", max_count=None, dispatched=0))
        self.assertIn("キューがすべて終わるまで", out)
        out2 = self.render(self.payload())  # condition なし（旧々形式）
        self.assertNotIn("実行条件", out2)
        self.assertIn("RUNNING（作業中）", out2)


if __name__ == "__main__":
    unittest.main()
