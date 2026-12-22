#!/usr/bin/env python3
"""queue-edit end / insert 後のダッシュボード裏再生成のテスト。

python3 tests/test_queue_edit_dashboard.py で流す。
"""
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

# レーン内（agent-relay 配下）で流すと、親の AGENT_RELAY_*（MANAGED・RUN_ID・MAX_COUNT など）と
# RELAY_NAME/LANE/TMP/REVIEW_EXTERNAL が子の agent-relay に漏れ、件数上限なしの管理起動になって失敗する（Q32）。
# テストは必要な値を自分で与えるので、読み込み時に取り除く。
for _k in [k for k in os.environ if k.startswith("AGENT_RELAY_") or k in ("RELAY_NAME", "RELAY_LANE", "RELAY_TMP", "RELAY_REVIEW_EXTERNAL")]:
    del os.environ[_k]
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # python3 -I でも読めるように
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY = ROOT / "bin" / "agent-relay"
sys.path.insert(0, str(ROOT / "dashboard"))
import now as relay_now  # noqa: E402
import queue_view  # noqa: E402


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

            # 3) 古い dashboard.html の renderNow() を node で実行し、Q12 が消え Q13 だけ表示されることを確かめる
            script = re.search(r"<script>(.*?)</script>", html_text, re.S).group(1)
            runner = td / "run_render.js"
            runner.write_text(
                f"""
const qEl = {{ innerHTML: '' }};
const sEl = {{ innerHTML: '' }};
const kNextB = {{ textContent: '2' }};
const kDoneB = {{ textContent: '1' }};
const byId = {{
  'queue-next': qEl,
  'queue-stopped': sEl,
  'kpi-queue-next': {{ querySelector: (s) => (s === 'b' ? kNextB : null) }},
  'kpi-queue-done': {{ querySelector: (s) => (s === 'b' ? kDoneB : null) }},
}};
global.window = {{ RELAY_NOW: {json.dumps(now_data, ensure_ascii=False)} }};
global.document = {{
  querySelectorAll: () => [],
  getElementById: (id) => byId[id] || null,
  createElement: () => ({{ className: '', textContent: '', hidden: false, remove() {{}} }}),
  addEventListener: () => {{}},
  body: {{ appendChild: () => {{}} }},
}};
global.setInterval = () => {{}};
{script}
renderNow();
console.log(JSON.stringify({{
  qHtml: qEl.innerHTML,
  sHtml: sEl.innerHTML,
  kpiNext: kNextB.textContent,
  kpiDone: kDoneB.textContent,
}}));
""",
                encoding="utf-8",
            )
            r = subprocess.run(["node", str(runner)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            res_obj = json.loads(r.stdout.strip().splitlines()[-1])
            self.assertNotIn('data-item="Q12"', res_obj["qHtml"], res_obj)
            self.assertIn('data-item="Q13"', res_obj["qHtml"], res_obj)
            self.assertNotIn("empty-msg", res_obj["qHtml"], res_obj)
            self.assertEqual(res_obj["kpiNext"], "1")
            self.assertEqual(res_obj["kpiDone"], "2")

    def _run_render_now(self, td, html_text, now_data, extra_dom_setup=""):
        script = re.search(r"<script>(.*?)</script>", html_text, re.S).group(1)
        runner = td / "run_render_case.js"
        runner.write_text(
            f"""
const qEl = {{ innerHTML: '' }};
const sEl = {{ innerHTML: '' }};
const kNextB = {{ textContent: '' }};
const kDoneB = {{ textContent: '' }};
const nowEls = [{{ dataset: {{ next: '1' }}, innerHTML: '' }}, {{ dataset: {{}}, innerHTML: '' }}];
const byId = {{
  'queue-next': qEl,
  'queue-stopped': sEl,
  'kpi-queue-next': {{ querySelector: (s) => (s === 'b' ? kNextB : null) }},
  'kpi-queue-done': {{ querySelector: (s) => (s === 'b' ? kDoneB : null) }},
}};
{extra_dom_setup}
global.window = {{ RELAY_NOW: {json.dumps(now_data, ensure_ascii=False)} }};
global.document = {{
  querySelectorAll: (sel) => (sel === '.now' ? nowEls : []),
  getElementById: (id) => byId[id] || null,
  createElement: () => ({{ className: '', textContent: '', hidden: false, remove() {{}} }}),
  addEventListener: () => {{}},
  body: {{ appendChild: () => {{}} }},
}};
global.setInterval = () => {{}};
{script}
renderNow();
console.log(JSON.stringify({{
  nowTopHtml: nowEls[0].innerHTML,
  qHtml: qEl.innerHTML,
  sHtml: sEl.innerHTML,
  kpiNext: kNextB.textContent,
  kpiDone: kDoneB.textContent,
}}));
""",
            encoding="utf-8",
        )
        r = subprocess.run(["node", str(runner)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def _read_now_data(self, proj):
        now_js = (proj / "dashboard-now.js").read_text(encoding="utf-8")
        prefix = "window.RELAY_NOW = "
        self.assertTrue(now_js.startswith(prefix))
        return json.loads(now_js[len(prefix):].rstrip(";\n"))

    def test_dashboard_render_now_shows_newly_added_items_when_html_was_empty(self):
        """dashboard.html 生成時に queue が空でも、後から追加された項目が renderNow() で下の queue に出ること。"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._setup(
                td,
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            # 1) build.py 時点では「次にやる」が空
            (proj / "queue.md").write_text(
                "次の番号：Q1169\n\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q1165 済み\n",
                encoding="utf-8",
            )
            subprocess.run(
                ["python3", str(ROOT / "dashboard" / "build.py"), "proj"],
                env=env, check=True, capture_output=True, text=True,
            )
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            next_section = html_text.split('<ol id="queue-next">', 1)[1].split("</ol>", 1)[0]
            self.assertIn('<li class="empty-msg">なし</li>', next_section)
            self.assertIn("<b>0</b><span>queue の残り</span>", html_text)

            # 2) dashboard.html を再生成せず、queue.md に Q1169(実行中) + Q1170〜Q1173 を積んで now.py のみ更新
            (proj / "queue.md").write_text(
                "次の番号：Q1174\n\n"
                "## 次にやる\n"
                "- Q1169 [Opus] 実行中の項目\n"
                "- Q1170 [Opus] [レビュー:codex] 待機1\n"
                "- Q1171 [Opus] 待機2\n"
                "- Q1172 [Opus] 待機3\n"
                "- Q1173 [Opus] 待機4\n\n"
                "## 止めたもの（人が見る）\n\n"
                "## 済んだもの\n"
                "- Q1165 済み\n",
                encoding="utf-8",
            )
            ld = proj / "lanes" / "1"
            ld.mkdir(parents=True)
            (ld / "item").write_text("Q1169\n", encoding="utf-8")
            (ld / "phase").write_text("work\n", encoding="utf-8")
            subprocess.run(
                ["python3", str(ROOT / "dashboard" / "now.py"), "proj"],
                env=env, check=True, capture_output=True, text=True,
            )
            now_data = self._read_now_data(proj)
            res = self._run_render_now(td, html_text, now_data)

            # 上の「いま」にも下の「queue：次にやる」にも Q1170〜 が表示され、実行中 Q1169 は出ない
            self.assertIn("Q1170", res["nowTopHtml"])
            self.assertNotIn("Q1169", res["qHtml"])
            for qid in ("Q1170", "Q1171", "Q1172", "Q1173"):
                self.assertIn(f'data-item="{qid}"', res["qHtml"])
            self.assertIn('<span class="t opus">[Opus]</span>', res["qHtml"])
            self.assertIn('<span class="t out">[レビュー:codex]</span>', res["qHtml"])
            self.assertNotIn("empty-msg", res["qHtml"])
            self.assertEqual(res["kpiNext"], "4")
            self.assertEqual(res["kpiDone"], "1")

    def test_now_and_build_share_exact_same_queue_population_and_order(self):
        """不変条件：「いま」の次にやる（先頭3件）と「queue：次にやる」（全件）の母集団・順序・HTML が常に一致する。"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._setup(
                td,
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            long_text = "長" * 180
            (proj / "queue.md").write_text(
                "# メモ：本文中に ## 次にやる という文字が混ざっていても誤認しない\n\n"
                "## 次にやる\n"
                "- Q10 レーン1実行中\n"
                "- Q11 [排他:All] [レビュー:codex] 最初の待機\n"
                "- 番号なしのメモ項目\n"
                "- Q12の続きの作業\n"
                f"- Q13 {long_text}\n\n"
                "## 止めたもの（人が見る）\n"
                "- Q09 [要承認] 止めている項目\n\n"
                "## 済んだもの\n"
                "- Q01 済み\n",
                encoding="utf-8",
            )
            ld = proj / "lanes" / "1"
            ld.mkdir(parents=True)
            (ld / "item").write_text("Q10\n", encoding="utf-8")
            subprocess.run(
                ["python3", str(ROOT / "dashboard" / "build.py"), "proj"],
                env=env, check=True, capture_output=True, text=True,
            )
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            static_next = html_text.split('<ol id="queue-next">', 1)[1].split("</ol>", 1)[0]
            static_stopped = html_text.split('<ul id="queue-stopped">', 1)[1].split("</ul>", 1)[0]
            now_data = self._read_now_data(proj)
            res = self._run_render_now(td, html_text, now_data)

            # build.py の静的 HTML と now.py → renderNow() の動的 HTML が完全一致する
            self.assertEqual(res["qHtml"], static_next)
            self.assertEqual(res["sHtml"], static_stopped)
            # now.next の全3件が queue_next の先頭3件と一致（番号なし行やスペースなし Q12 も両方に出る）
            self.assertEqual(len(now_data["next"]), 3)
            self.assertEqual(len(now_data["queue_next"]), 4)
            for idx in range(3):
                self.assertEqual(now_data["queue_next"][idx]["full"][:40], now_data["next"][idx][:40])
            self.assertNotIn("Q10", static_next)
            self.assertIn("番号なしのメモ項目", static_next)
            self.assertIn('data-item="Q12"', static_next)
            self.assertIn('data-item="Q13"', static_next)

    def test_dashboard_render_now_restores_item_returned_from_running_and_syncs_stopped(self):
        """実行中から待ちに戻った項目が復活し、止めたもの・完了件数も renderNow() で同期されること。"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._setup(
                td,
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            (proj / "queue.md").write_text(
                "## 次にやる\n"
                "- Q10 実行中から後で戻る項目\n"
                "- Q11 後で完了する項目\n"
                "- Q12 後で止めたものへ移る項目\n\n"
                "## 止めたもの（人が見る）\n\n"
                "## 済んだもの\n"
                "- Q01 済み\n",
                encoding="utf-8",
            )
            ld = proj / "lanes" / "1"
            ld.mkdir(parents=True)
            (ld / "item").write_text("Q10\n", encoding="utf-8")
            subprocess.run(
                ["python3", str(ROOT / "dashboard" / "build.py"), "proj"],
                env=env, check=True, capture_output=True, text=True,
            )
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            # 生成時は Q10 が実行中なので静的 HTML に含まれない
            static_next = html_text.split('<ol id="queue-next">', 1)[1].split("</ol>", 1)[0]
            self.assertNotIn('data-item="Q10"', static_next)

            # レーンから Q10 が外れて待ちに戻り、Q11 は完了、Q12 は止めたものへ移動（HTML は再生成しない）
            (ld / "item").unlink()
            (proj / "queue.md").write_text(
                "## 次にやる\n"
                "- Q10 実行中から後で戻る項目\n\n"
                "## 止めたもの（人が見る）\n"
                "- Q12 後で止めたものへ移る項目\n\n"
                "## 済んだもの\n"
                "- Q11 終わった\n"
                "- Q01 済み\n",
                encoding="utf-8",
            )
            subprocess.run(
                ["python3", str(ROOT / "dashboard" / "now.py"), "proj"],
                env=env, check=True, capture_output=True, text=True,
            )
            now_data = self._read_now_data(proj)
            res = self._run_render_now(td, html_text, now_data)

            self.assertIn('data-item="Q10"', res["qHtml"])
            self.assertNotIn('data-item="Q11"', res["qHtml"])
            self.assertNotIn('data-item="Q12"', res["qHtml"])
            self.assertIn('data-item="Q12"', res["sHtml"])
            self.assertEqual(res["kpiNext"], "1")
            self.assertEqual(res["kpiDone"], "2")

    def test_dashboard_render_now_legacy_now_js_fallback(self):
        """queue_next を持たない旧形式 dashboard-now.js でもフォールバックで隠せること。"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._setup(
                td,
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            subprocess.run(
                ["python3", str(ROOT / "dashboard" / "build.py"), "proj"],
                env=env, check=True, capture_output=True, text=True,
            )
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            legacy_now = {
                "at": "2026-12-18 19:00:00",
                "at_epoch": 1797600000,
                "running_pid": None,
                "state": [],
                "stop_requested": False,
                "backoff_min": None,
                "barrier_notice": None,
                "lanes": [{"n": 1, "item": "Q01", "line": "Q01", "model": "sonnet", "start": "", "tag": "作業中"}],
                "next": [],
                "done": ["Q02"],
            }
            script = re.search(r"<script>(.*?)</script>", html_text, re.S).group(1)
            runner = td / "run_legacy.js"
            runner.write_text(
                f"""
const items = [
  {{ dataset: {{ item: 'Q01' }}, hidden: false }},
  {{ dataset: {{ item: 'Q02' }}, hidden: false }},
  {{ dataset: {{ item: 'Q03' }}, hidden: false }},
];
let emptyEl = null;
const qEl = {{
  querySelectorAll: (sel) => (sel === 'li[data-item]' ? items : []),
  querySelector: (sel) => (sel === 'li.empty-msg' ? emptyEl : null),
  appendChild: (el) => {{ emptyEl = el; }},
}};
global.window = {{ RELAY_NOW: {json.dumps(legacy_now, ensure_ascii=False)} }};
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
  q01Hidden: items[0].hidden,
  q02Hidden: items[1].hidden,
  q03Hidden: items[2].hidden,
}}));
""",
                encoding="utf-8",
            )
            r = subprocess.run(["node", str(runner)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            res_obj = json.loads(r.stdout.strip().splitlines()[-1])
            self.assertTrue(res_obj["q01Hidden"])
            self.assertTrue(res_obj["q02Hidden"])
            self.assertFalse(res_obj["q03Hidden"])

    def test_relay_reap_continue_keeps_item_in_rebuilt_dashboard(self):
        """CONTINUE（done.md なし）で終わった項目が clear_lane 後の dashboard.html に残ること。"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._setup(
                td,
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            home = proj.parent
            (home / "common.md").write_text("レーンのフォルダ：{LANE}\n", encoding="utf-8")
            # 古い空の dashboard.html を置いておく
            (proj / "dashboard.html").write_text("stale", encoding="utf-8")

            stub_bin = td / "stub-bin"
            stub_bin.mkdir()
            stub_claude = stub_bin / "claude"
            stub_claude.write_text(
                r"""#!/usr/bin/env python3
import json, pathlib, re, sys
args = sys.argv[1:]
prompt = ""
for i, a in enumerate(args):
    if a == "-p" and i + 1 < len(args):
        prompt = args[i + 1]
        break
m = re.search(r"レーンのフォルダ：([^\n（]+)", prompt)
lane_dir = pathlib.Path(m.group(1).strip())
(lane_dir / "state").write_text("CONTINUE\n途中の申し送り\n", encoding="utf-8")
print(json.dumps({
    "type": "result",
    "subtype": "success",
    "duration_ms": 1000,
    "total_cost_usd": 0.01,
    "num_turns": 1,
    "usage": {"input_tokens": 10, "output_tokens": 5},
    "result": "ok",
}, separators=(",", ":")))
""",
                encoding="utf-8",
            )
            stub_claude.chmod(0o755)
            run_env = dict(env, PATH=f"{stub_bin}:{env.get('PATH', '')}", POLL_INTERVAL="1")
            res = subprocess.run(
                [str(RELAY), "proj", "1"],
                env=run_env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            html_path = proj / "dashboard.html"
            wait_until(
                lambda: html_path.is_file() and 'data-item="Q01"' in html_path.read_text(encoding="utf-8", errors="replace"),
                msg="dashboard.html rebuilt after clear_lane includes CONTINUE item Q01",
            )
            html_text = html_path.read_text(encoding="utf-8")
            next_section = html_text.split('<ol id="queue-next">', 1)[1].split("</ol>", 1)[0]
            self.assertIn('data-item="Q01"', next_section)
            self.assertIn("<b>1</b><span>queue の残り</span>", html_text)
            now_data = self._read_now_data(proj)
            self.assertEqual([x["id"] for x in now_data["queue_next"]], ["Q01"])

    def _make_lane_log(self, proj, lane_n, start_dt, end_dt):
        log_dir = proj / "log"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{start_dt.strftime('%Y%m%d-%H%M%S')}-L{lane_n}.jsonl"
        log_path.write_text(
            json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "確認中"}]}}) + "\n",
            encoding="utf-8",
        )
        end_ts = end_dt.timestamp()
        os.utime(log_path, (end_ts, end_ts))
        return log_path

    def test_reaped_lane_is_treated_as_idle_and_has_no_stale_elapsed_time(self):
        """phase=reaped の残骸レーンは空き扱いとなり、作業中や経過時間が出ないこと。"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._setup(
                td,
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            (proj / "queue.md").write_text(
                "## 次にやる\n- Q1323 次の項目\n\n## 止めたもの（人が見る）\n- Q1317 止めた項目\n\n## 済んだもの\n",
                encoding="utf-8",
            )
            start_dt = datetime.datetime(2026, 12, 19, 11, 51, 2)
            end_dt = datetime.datetime(2026, 12, 19, 11, 51, 44)
            now_dt = datetime.datetime(2026, 12, 19, 17, 14, 18)
            log_path = self._make_lane_log(proj, 1, start_dt, end_dt)
            ld = proj / "lanes" / "1"
            ld.mkdir(parents=True)
            (ld / "item").write_text("Q1317\n", encoding="utf-8")
            (ld / "phase").write_text("reaped\n", encoding="utf-8")
            (ld / "model").write_text("sonnet\n", encoding="utf-8")
            (ld / "start").write_text("12/19 11:51\n", encoding="utf-8")
            (ld / "logs").write_text(f"{log_path}\n", encoding="utf-8")

            snap = relay_now.snapshot(str(proj), now=now_dt)
            lane1 = snap["lanes"][0]
            self.assertEqual(lane1["item"], "")
            self.assertEqual(lane1["tag"], "空き")
            self.assertNotIn("elapsed_min", lane1)
            self.assertNotIn("idle_min", lane1)
            self.assertEqual(queue_view.running_items(str(proj)), set())

            st = subprocess.run(
                [str(RELAY), "proj", "status"],
                env=env, check=True, capture_output=True, text=True,
            )
            self.assertIn("レーン1：空き（Q1317 後始末済み・次の起動で片付く）", st.stdout)
            self.assertNotIn("分前", st.stdout)

    def test_stopped_and_hold_lanes_do_not_grow_elapsed_or_idle_minutes(self):
        """停止中・HOLD のレーンは『作業中・始めて323分』にならず、停止時点の実行時間を表示すること。"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._setup(
                td,
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            (proj / "config").write_text(
                (proj / "config").read_text(encoding="utf-8").replace("LANES=1", "LANES=3"),
                encoding="utf-8",
            )
            (proj / "queue.md").write_text(
                "## 次にやる\n"
                "- Q10 途中停止の項目\n"
                "- Q11 HOLDの項目\n\n"
                "## 止めたもの（人が見る）\n"
                "- Q12 外された途中項目\n\n"
                "## 済んだもの\n",
                encoding="utf-8",
            )
            start_dt = datetime.datetime(2026, 12, 19, 11, 51, 2)
            end_dt = datetime.datetime(2026, 12, 19, 11, 52, 44)
            now_dt = datetime.datetime(2026, 12, 19, 17, 14, 18)

            # レーン1: 次にやるに残っている途中停止
            log1 = self._make_lane_log(proj, 1, start_dt, end_dt)
            ld1 = proj / "lanes" / "1"
            ld1.mkdir(parents=True)
            (ld1 / "item").write_text("Q10\n", encoding="utf-8")
            (ld1 / "phase").write_text("work\n", encoding="utf-8")
            (ld1 / "model").write_text("sonnet\n", encoding="utf-8")
            (ld1 / "start").write_text("12/19 11:51\n", encoding="utf-8")
            (ld1 / "logs").write_text(f"{log1}\n", encoding="utf-8")

            # レーン2: HOLD
            log2 = self._make_lane_log(proj, 2, start_dt, end_dt)
            ld2 = proj / "lanes" / "2"
            ld2.mkdir(parents=True)
            (ld2 / "item").write_text("Q11\n", encoding="utf-8")
            (ld2 / "phase").write_text("held\n", encoding="utf-8")
            (ld2 / "HOLD").write_text("reason\n", encoding="utf-8")
            (ld2 / "model").write_text("sonnet\n", encoding="utf-8")
            (ld2 / "start").write_text("12/19 11:51\n", encoding="utf-8")
            (ld2 / "logs").write_text(f"{log2}\n", encoding="utf-8")

            # レーン3: 次にやるから外れて止めたものへ移された項目（phase=work のまま）
            log3 = self._make_lane_log(proj, 3, start_dt, end_dt)
            ld3 = proj / "lanes" / "3"
            ld3.mkdir(parents=True)
            (ld3 / "item").write_text("Q12\n", encoding="utf-8")
            (ld3 / "phase").write_text("work\n", encoding="utf-8")
            (ld3 / "model").write_text("sonnet\n", encoding="utf-8")
            (ld3 / "start").write_text("12/19 11:51\n", encoding="utf-8")
            (ld3 / "logs").write_text(f"{log3}\n", encoding="utf-8")

            snap = relay_now.snapshot(str(proj), now=now_dt)
            l1, l2, l3 = snap["lanes"]
            self.assertEqual(l1["tag"], "停止中（途中）")
            self.assertEqual(l2["tag"], "HOLD（人が見る）")
            self.assertEqual(l3["tag"], "停止中（次にやるから外れた・次の起動で片付く）")
            for lane in (l1, l2, l3):
                self.assertNotIn("elapsed_min", lane)
                self.assertNotIn("idle_min", lane)
                self.assertEqual(lane["ran_min"], 1)
                self.assertEqual(lane["log_start"], "12/19 11:51")
                self.assertEqual(lane["last_at"], "12/19 11:52")

            subprocess.run(
                ["python3", str(ROOT / "dashboard" / "build.py"), "proj"],
                env=env, check=True, capture_output=True, text=True,
            )
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            res = self._run_render_now(td, html_text, snap)
            lanes_html = res["nowTopHtml"].split('<div class="c lane">', 1)[1]
            self.assertNotIn("開始から", lanes_html)
            self.assertNotIn("最終更新", lanes_html)
            self.assertNotIn("分前", lanes_html)
            self.assertIn("最後の実行 12/19 11:51〜11:52（1分）", lanes_html)
            self.assertIn('<span class="t out">停止中（途中）</span>', lanes_html)
            self.assertIn('<span class="t ng">HOLD（人が見る）</span>', lanes_html)
            self.assertIn('<span class="t out">停止中（次にやるから外れた・次の起動で片付く）</span>', lanes_html)

            st = subprocess.run(
                [str(RELAY), "proj", "status"],
                env=env, check=True, capture_output=True, text=True,
            )
            self.assertIn("レーン1：Q10（停止中）・sonnet・開始 12/19 11:51・最終更新 12/19 11:52", st.stdout)
            self.assertIn("レーン2：HOLD Q11", st.stdout)
            self.assertNotIn("分前", st.stdout)

    def test_running_lane_reports_live_elapsed_and_idle_minutes(self):
        """実際に動いているレーン（running.pid と lanes/1/pid が生存）では従来どおり経過時間が出る。"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, _ = self._setup(
                td,
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            (proj / "queue.md").write_text("## 次にやる\n- Q10 稼働中\n\n## 済んだもの\n", encoding="utf-8")
            start_dt = datetime.datetime(2026, 12, 19, 12, 0, 0)
            end_dt = datetime.datetime(2026, 12, 19, 12, 5, 0)
            now_dt = datetime.datetime(2026, 12, 19, 12, 7, 30)
            log1 = self._make_lane_log(proj, 1, start_dt, end_dt)
            ld1 = proj / "lanes" / "1"
            ld1.mkdir(parents=True)
            (proj / "running.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
            (ld1 / "pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
            (ld1 / "item").write_text("Q10\n", encoding="utf-8")
            (ld1 / "phase").write_text("work\n", encoding="utf-8")
            (ld1 / "model").write_text("sonnet\n", encoding="utf-8")
            (ld1 / "logs").write_text(f"{log1}\n", encoding="utf-8")

            snap = relay_now.snapshot(str(proj), now=now_dt)
            l1 = snap["lanes"][0]
            self.assertEqual(l1["tag"], "作業中")
            self.assertEqual(l1["elapsed_min"], 7)
            self.assertEqual(l1["idle_min"], 2)
            self.assertNotIn("ran_min", l1)

    def test_dashboard_usage_bars_link_q_numbers_to_full_modal(self):
        """「ループの区切りごと（最後に回した順）」の Q 番号もクリックで詳細モーダルを開けること。"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._setup(
                td,
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            done_lines = [f"- Q{i:02d} 済んだ作業{i}（詳細メモ）" for i in range(1, 18)]
            (proj / "queue.md").write_text(
                "次の番号：Q50\n\n"
                "## 次にやる\n"
                "- Q20 [Opus] 次にやる作業の詳細\n\n"
                "## 止めたもの（人が見る）\n"
                "- Q19 [要承認] 止めた作業の詳細\n\n"
                "## 済んだもの\n" + "\n".join(done_lines) + "\n",
                encoding="utf-8",
            )
            usage_rows = ["開始\t項目\tモデル\t分\tUSD\t回数\t入力\t出力\t終了"]
            for i in range(1, 18):
                usage_rows.append(f"12/20 10:{i:02d}\tQ{i:02d}\tsonnet\t5\t0.50\t3\t100\t50\tdone")
            usage_rows.append("12/20 11:00\tQ19\tsonnet\t4\t0.40\t2\t100\t50\tstop")
            usage_rows.append("12/20 11:10\tQ20\topus\t8\t1.20\t4\t200\t80\tcontinue")
            usage_rows.append("12/20 11:20\tinbox\tsonnet\t2\t0.10\t1\t50\t20\tdone")
            usage_rows.append("12/20 11:30\tQ99\tsonnet\t3\t0.30\t2\t50\t20\tdone")
            (proj / "usage.tsv").write_text("\n".join(usage_rows) + "\n", encoding="utf-8")

            res = subprocess.run(
                ["python3", str(ROOT / "dashboard" / "build.py"), "proj"],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            section = html_text.split("ループの区切りごと（最後に回した順）</h3>", 1)[1].split("<h2>いま</h2>", 1)[0]

            # 次にやる・止めたもの・済んだもの（先頭15件内 & 折りたたみ内）の Q 番号が .qid リンクになる
            self.assertIn('<a href="#" class="qid" data-full="Q20 [Opus] 次にやる作業の詳細">Q20</a>', section)
            self.assertIn('<a href="#" class="qid" data-full="Q19 [要承認] 止めた作業の詳細">Q19</a>', section)
            self.assertIn('<a href="#" class="qid" data-full="Q17 済んだ作業17（詳細メモ）">Q17</a>', section)
            # 15件より後ろの折りたたみ行（Q01）も .qid リンクになっている
            self.assertIn('<a href="#" class="qid" data-full="Q01 済んだ作業1（詳細メモ）">Q01</a>', section)
            # queue.md に存在しない inbox・Q99 はリンクにならない
            self.assertIn('<span class="l">inbox</span>', section)
            self.assertIn('<span class="l">Q99</span>', section)

            # クリックイベントで #full モーダルが開き、全文が入ることを node で確認
            script = re.search(r"<script>(.*?)</script>", html_text, re.S).group(1)
            runner = td / "run_click_modal.js"
            runner.write_text(
                f"""
let clickHandler = null;
const bodyEl = {{ textContent: '' }};
let shown = false;
const dlg = {{ querySelector: (s) => (s === '.body' ? bodyEl : null), showModal: () => {{ shown = true; }} }};
global.window = {{ RELAY_NOW: null }};
global.document = {{
  querySelectorAll: () => [],
  getElementById: (id) => (id === 'full' ? dlg : null),
  createElement: () => ({{ remove() {{}} }}),
  addEventListener: (ev, fn) => {{ if (ev === 'click') clickHandler = fn; }},
  body: {{ appendChild: () => {{}} }},
}};
global.setInterval = () => {{}};
{script}
let prevented = false;
clickHandler({{
  target: {{ closest: (sel) => (sel === '.qid' ? {{ dataset: {{ full: 'Q17 済んだ作業17（詳細メモ）' }} }} : null) }},
  preventDefault: () => {{ prevented = true; }},
}});
console.log(JSON.stringify({{ shown, prevented, text: bodyEl.textContent }}));
""",
                encoding="utf-8",
            )
            r = subprocess.run(["node", str(runner)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = json.loads(r.stdout.strip().splitlines()[-1])
            self.assertTrue(out["shown"])
            self.assertTrue(out["prevented"])
            self.assertEqual(out["text"], "Q17 済んだ作業17（詳細メモ）")

    def test_dashboard_now_lane_and_queue_share_emphasis_badges(self):
        """「いま」のレーン表示・次にやる・「queue：次にやる」で Opus・排他・Q~~のあと 等が共通処理で強調表示されること。"""
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            proj, env = self._setup(
                td,
                dashboard_json=json.dumps({"title": "demo", "goal": "g", "scope": []}),
            )
            (proj / "config").write_text(
                (proj / "config").read_text(encoding="utf-8").replace("LANES=1", "LANES=3"),
                encoding="utf-8",
            )
            (proj / "queue.md").write_text(
                "次の番号：Q20\n\n"
                "## 次にやる\n"
                "- Q10 [Opus] [排他:マイグレーション] Q01・Q02 のあと 本体の修正\n"
                "- Q11 [排他:Q10] [最後] Q05のあと 仕上げ作業\n"
                "- Q12 [排他:画面の枠] モデル設定でOpusの項目\n"
                "- Q13 [Opus] [排他:All] Q10 と Q11 のあと 待機タスク\n\n"
                "## 済んだもの\n"
                "- Q01 済み1\n"
                "- Q02 済み2\n"
                "- Q05 済み5\n",
                encoding="utf-8",
            )
            lanes_setup = [
                (1, "Q10", "- Q10 [Opus] [排他:マイグレーション] Q01・Q02 のあと 本体の修正\n", "opus"),
                (2, "Q11", "- Q11 [排他:Q10] [最後] Q05のあと 仕上げ作業\n", "sonnet"),
                # レーン3 は line 側に [Opus] も [排他:画面の枠] もないが、model=opus かつ queue.md に排他追記あり
                (3, "Q12", "- Q12 モデル設定でOpusの項目\n", "opus"),
            ]
            for n, item, line_text, model in lanes_setup:
                ld = proj / "lanes" / str(n)
                ld.mkdir(parents=True)
                (ld / "item").write_text(f"{item}\n", encoding="utf-8")
                (ld / "phase").write_text("work\n", encoding="utf-8")
                (ld / "line").write_text(line_text, encoding="utf-8")
                (ld / "model").write_text(f"{model}\n", encoding="utf-8")

            res = subprocess.run(
                ["python3", str(ROOT / "dashboard" / "build.py"), "proj"],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            now_data = self._read_now_data(proj)

            # now_data の各レーンに共通の badges が入っていること
            l1, l2, l3 = now_data["lanes"]
            self.assertEqual(
                l1["badges"],
                [
                    {"label": "[Opus]", "cls": "opus"},
                    {"label": "[排他:マイグレーション]", "cls": "excl"},
                    {"label": "Q01・Q02 のあと", "cls": "dep"},
                ],
            )
            self.assertEqual(
                l2["badges"],
                [
                    {"label": "[排他:Q10]", "cls": "excl"},
                    {"label": "[最後]", "cls": "dep"},
                    {"label": "Q05 のあと", "cls": "dep"},
                ],
            )
            self.assertEqual(
                l3["badges"],
                [
                    {"label": "[Opus]", "cls": "opus"},
                    {"label": "[排他:画面の枠]", "cls": "excl"},
                ],
            )

            # renderNow() の出力を確認（レーン・いまの次にやる・下の queue：次にやる）
            rendered = self._run_render_now(td, html_text, now_data)
            top = rendered["nowTopHtml"]
            self.assertIn('<span class="t opus">[Opus]</span>', top)
            self.assertIn('<span class="t excl">[排他:マイグレーション]</span>', top)
            self.assertIn('<span class="t dep">Q01・Q02 のあと</span>', top)
            self.assertIn('<span class="t excl">[排他:Q10]</span>', top)
            self.assertIn('<span class="t dep">[最後]</span>', top)
            self.assertIn('<span class="t dep">Q05 のあと</span>', top)
            self.assertIn('<span class="t excl">[排他:画面の枠]</span>', top)
            # レーン見出しの Q10 もクリック詳細リンクになっている
            self.assertIn('<a href="#" class="qid" data-full="Q10 [Opus] [排他:マイグレーション] Q01・Q02 のあと 本体の修正">Q10</a>', top)
            # 待機タスク Q13 も「いま」の次にやる・下の queue：次にやるの両方で同じ強調バッジが出る
            self.assertIn('<span class="t dep">Q10・Q11 のあと</span>', top)
            self.assertIn('<span class="t mid">[排他:All]</span>', rendered["qHtml"])
            self.assertIn('<span class="t opus">[Opus]</span>', rendered["qHtml"])
            self.assertIn('<span class="t dep">Q10・Q11 のあと</span>', rendered["qHtml"])

            # 静的 HTML と renderNow() の queue：次にやるが完全一致する
            static_next = html_text.split('<ol id="queue-next">', 1)[1].split("</ol>", 1)[0]
            self.assertEqual(rendered["qHtml"], static_next)

    def test_now_events_formats_subagent_and_result_labels_naturally(self):
        """サブエージェント進捗と終了イベントが自然な日本語で整形され、空型名で空括弧にならないこと。"""
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / "20261221-120000-L1.jsonl"
            rows = [
                {"type": "system", "subtype": "task_progress", "subagent_type": "Explore", "description": "コード調査"},
                {"type": "system", "subtype": "task_progress", "subagent_type": "", "description": "型名なしの進捗"},
                {"type": "result", "subtype": "success"},
                {"type": "result"},
            ]
            log.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
            evs, _ = relay_now.events(str(log))
            self.assertEqual(
                evs,
                [
                    "✅ セッション終了",
                    "✅ セッション終了（success）",
                    "🤖 サブエージェント：型名なしの進捗",
                    "🤖 サブエージェント（Explore）：コード調査",
                ],
            )


if __name__ == "__main__":
    unittest.main()
