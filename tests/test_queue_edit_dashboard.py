#!/usr/bin/env python3
"""queue-edit end / insert 後のダッシュボード裏再生成のテスト。

python3 tests/test_queue_edit_dashboard.py で流す。
"""
import json
import os
import pathlib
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


if __name__ == "__main__":
    unittest.main()
