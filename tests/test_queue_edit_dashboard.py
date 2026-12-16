#!/usr/bin/env python3
"""queue-edit end / insert 後のダッシュボード裏再生成のテスト。

python3 tests/test_queue_edit_dashboard.py で流す。
"""
import json
import os
import pathlib
import re
import subprocess
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY = ROOT / "bin" / "agent-relay"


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


def wait_until(pred, timeout=10, msg="condition not met"):
    deadline = time.time() + timeout
    while not pred():
        if time.time() > deadline:
            raise AssertionError(f"timed out: {msg}")
        time.sleep(0.05)


class QueueEditDashboardTest(unittest.TestCase):
    def _setup(self, base, dashboard_json=None):
        home = base / "relay-home"
        repo = base / "repo"
        init_repo(repo)
        proj = home / "proj"
        proj.mkdir(parents=True)
        (proj / "config").write_text(f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\n', encoding="utf-8")
        (proj / "queue.md").write_text(
            "次の番号：Q10\n\n## 次にやる\n- Q01 既存の項目\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        if dashboard_json is not None:
            (proj / "dashboard.json").write_text(dashboard_json, encoding="utf-8")
        env = dict(
            os.environ,
            AGENT_RELAY_HOME=str(home),
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_CONFIG_NOSYSTEM="1",
        )
        return proj, env

    def test_queue_edit_end_triggers_dashboard_rebuild(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._setup(
                pathlib.Path(td),
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            subprocess.run([str(RELAY), "proj", "queue-edit", "begin"], env=env, check=True, capture_output=True)
            edit = proj / "queue.md.edit"
            edit.write_text(
                edit.read_text(encoding="utf-8").replace(
                    "## 次にやる\n", "## 次にやる\n- Q10 エンド経由の新項目\n", 1
                ),
                encoding="utf-8",
            )
            res = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "end"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            html_path = proj / "dashboard.html"
            wait_until(
                lambda: html_path.is_file() and "エンド経由の新項目" in html_path.read_text(encoding="utf-8", errors="replace"),
                msg="dashboard.html rebuilt with Q10 after queue-edit end",
            )

    def test_queue_edit_insert_triggers_dashboard_rebuild(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._setup(
                pathlib.Path(td),
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            res = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--top", "- Q? インサート経由の新項目"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            html_path = proj / "dashboard.html"
            wait_until(
                lambda: html_path.is_file() and "インサート経由の新項目" in html_path.read_text(encoding="utf-8", errors="replace"),
                msg="dashboard.html rebuilt with Q10 after queue-edit insert",
            )

    def test_no_dashboard_json_does_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._setup(pathlib.Path(td), dashboard_json=None)
            res = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--top", "- Q10 ダッシュボードなし"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            time.sleep(0.4)
            self.assertFalse((proj / "dashboard.html").exists())
            self.assertFalse((proj / "dashboard.err").exists())

    def test_broken_dashboard_json_does_not_fail_queue_edit(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._setup(pathlib.Path(td), dashboard_json="{broken json")
            res = subprocess.run(
                [str(RELAY), "proj", "queue-edit", "insert", "--top", "- Q10 壊れた設定でも通る"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            err_path = proj / "dashboard.err"
            wait_until(
                lambda: err_path.is_file() and err_path.stat().st_size > 0,
                msg="dashboard.err written when build.py fails",
            )

    def test_dashboard_queue_todo_renders_exclusive_tags_as_badges(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._setup(
                pathlib.Path(td),
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            long_desc = "あ" * 180
            (proj / "queue.md").write_text(
                "次の番号：Q20\n\n"
                "## 次にやる\n"
                "- Q10 [排他:マイグレーション] [排他:Q01] マイグレ作業\n"
                f"- Q11 {long_desc} [排他:画面の枠]\n"
                "- Q12 [仕切り] 仕切り作業\n"
                "- Q13 [排他:All] 全体排他作業\n\n"
                "## 済んだもの\n"
                "- Q01 済み\n",
                encoding="utf-8",
            )
            res = subprocess.run(
                ["python3", str(ROOT / "dashboard" / "build.py"), "proj"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            self.assertIn('<span class="t excl">[排他:マイグレーション]</span>', html_text)
            self.assertIn('<span class="t excl">[排他:Q01]</span>', html_text)
            # 160文字より後ろにある [排他:画面の枠] も切り捨てられずバッジで出る
            self.assertIn('<span class="t excl">[排他:画面の枠]</span>', html_text)
            # [排他:All] と旧 [仕切り] の行は同じ [排他:All] バッジで出る
            self.assertEqual(html_text.count('<span class="t mid">[排他:All]</span>'), 2, html_text)
            self.assertNotIn('<span class="t mid">[仕切り]</span>', html_text)

    def test_dashboard_excludes_running_lane_items_from_next_queue(self):
        with tempfile.TemporaryDirectory() as td:
            proj, env = self._setup(
                pathlib.Path(td),
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            (proj / "queue.md").write_text(
                "次の番号：Q20\n\n"
                "## 次にやる\n"
                "- Q10 レーン1で実行中の項目\n"
                "- Q11 レーン2で実行中の項目\n"
                "- Q12 まだ待っている項目A\n"
                "- Q13 まだ待っている項目B\n\n"
                "## 済んだもの\n",
                encoding="utf-8",
            )
            for n, item in ((1, "Q10"), (2, "Q11")):
                ld = proj / "lanes" / str(n)
                ld.mkdir(parents=True)
                (ld / "item").write_text(f"{item}\n", encoding="utf-8")
                (ld / "phase").write_text("work\n", encoding="utf-8")
                (ld / "line").write_text(f"- {item} 実行中\n", encoding="utf-8")

            res = subprocess.run(
                ["python3", str(ROOT / "dashboard" / "build.py"), "proj"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            # queue：次にやる の一覧に実行中の Q10・Q11 が含まれず、未着手の Q12・Q13 だけが出ること
            self.assertIn('<ol id="queue-next">', html_text)
            next_section = html_text.split('<ol id="queue-next">', 1)[1].split("</ol>", 1)[0]
            self.assertNotIn("Q10", next_section)
            self.assertNotIn("Q11", next_section)
            self.assertIn('data-item="Q12"', next_section)
            self.assertIn('data-item="Q13"', next_section)
            # KPI「queue の残り」も実行中を除いた件数（2）であること
            self.assertIn("<b>2</b><span>queue の残り</span>", html_text)
            # 30秒更新（renderNow）でも実行中タスクを動的に隠すコードがあること
            self.assertIn("queue-next", html_text)

            # dashboard-now.js の next（いまセクションの「次にやる」）にも実行中の Q10・Q11 が入らないこと
            now_js = (proj / "dashboard-now.js").read_text(encoding="utf-8")
            prefix = "window.RELAY_NOW = "
            self.assertTrue(now_js.startswith(prefix))
            now_data = json.loads(now_js[len(prefix):].rstrip(";\n"))
            joined_next = "\n".join(now_data["next"])
            self.assertNotIn("Q10", joined_next)
            self.assertNotIn("Q11", joined_next)
            self.assertIn("Q12", joined_next)
            self.assertIn("Q13", joined_next)

    def test_dashboard_render_now_hides_recently_done_items_before_html_rebuild(self):
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._setup(
                td,
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            # 1) build.py 時点では Q12・Q13 が両方「次にやる」にある
            (proj / "queue.md").write_text(
                "次の番号：Q20\n\n"
                "## 次にやる\n"
                "- Q12 これから実行してすぐ終わる項目\n"
                "- Q13 まだ残る項目\n\n"
                "## 済んだもの\n"
                "- Q01 古い完了項目\n",
                encoding="utf-8",
            )
            subprocess.run(
                ["python3", str(ROOT / "dashboard" / "build.py"), "proj"],
                env=env, check=True, capture_output=True, text=True,
            )
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            next_section = html_text.split('<ol id="queue-next">', 1)[1].split("</ol>", 1)[0]
            self.assertIn('data-item="Q12"', next_section)
            self.assertIn('data-item="Q13"', next_section)

            # 2) Q12 が終わってレーンから消え、「済んだもの」先頭へ移る。
            #    dashboard.html は作り直さず、now.py だけ更新された状態を再現する。
            (proj / "queue.md").write_text(
                "次の番号：Q20\n\n"
                "## 次にやる\n"
                "- Q13 まだ残る項目\n\n"
                "## 済んだもの\n"
                "- Q12 終わった（abc1234）\n"
                "- Q01 古い完了項目\n",
                encoding="utf-8",
            )
            subprocess.run(
                ["python3", str(ROOT / "dashboard" / "now.py"), "proj"],
                env=env, check=True, capture_output=True, text=True,
            )
            now_js = (proj / "dashboard-now.js").read_text(encoding="utf-8")
            prefix = "window.RELAY_NOW = "
            self.assertTrue(now_js.startswith(prefix))
            now_data = json.loads(now_js[len(prefix):].rstrip(";\n"))
            self.assertIn("done", now_data)
            self.assertEqual(now_data["done"][:2], ["Q12", "Q01"])

            # 3) 古い dashboard.html の renderNow() を node で実行し、Q12 が隠れたままになることを確かめる
            script = re.search(r"<script>(.*?)</script>", html_text, re.S).group(1)
            runner = td / "run_render.js"
            runner.write_text(
                f"""
const items = [
  {{ dataset: {{ item: 'Q12' }}, hidden: false }},
  {{ dataset: {{ item: 'Q13' }}, hidden: false }},
];
let emptyEl = null;
const qEl = {{
  querySelectorAll: (sel) => (sel === 'li[data-item]' ? items : []),
  querySelector: (sel) => (sel === 'li.empty-msg' ? emptyEl : null),
  appendChild: (el) => {{ emptyEl = el; }},
}};
global.window = {{ RELAY_NOW: {json.dumps(now_data, ensure_ascii=False)} }};
global.document = {{
  querySelectorAll: () => [],
  getElementById: (id) => (id === 'queue-next' ? qEl : null),
  createElement: () => ({{ className: '', textContent: '', hidden: false, remove() {{}} }}),
  addEventListener: () => {{}},
  body: {{ appendChild: () => {{}} }},
}};
global.setInterval = () => {{}};
{script}
renderNow();
console.log(JSON.stringify({{
  q12Hidden: items[0].hidden,
  q13Hidden: items[1].hidden,
  emptyShown: !!(emptyEl && !emptyEl.hidden),
}}));
""",
                encoding="utf-8",
            )
            r = subprocess.run(["node", str(runner)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            res_obj = json.loads(r.stdout.strip().splitlines()[-1])
            self.assertTrue(res_obj["q12Hidden"], res_obj)
            self.assertFalse(res_obj["q13Hidden"], res_obj)
            self.assertFalse(res_obj["emptyShown"], res_obj)


if __name__ == "__main__":
    unittest.main()
