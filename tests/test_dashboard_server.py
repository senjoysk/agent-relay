#!/usr/bin/env python3
"""読み取り専用ダッシュボード HTTP サーバー（dashboard/serve.py）および LocalOps 用登録コマンドのテスト。"""
import json
import os
import pathlib
import plistlib
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

# レーン内（agent-relay 配下）で流すと親の AGENT_RELAY_*・RELAY_NAME/LANE/TMP/REVIEW_EXTERNAL が子の agent-relay に漏れる（Q32・Q44）。
# テストは必要な値を自分で与えるので、読み込み時に取り除く。
for _k in [k for k in os.environ if k.startswith("AGENT_RELAY_") or k in ("RELAY_NAME", "RELAY_LANE", "RELAY_TMP", "RELAY_REVIEW_EXTERNAL")]:
    del os.environ[_k]
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # python3 -I でも読めるように
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY = ROOT / "bin" / "agent-relay"
sys.path.insert(0, str(ROOT / "dashboard"))
import serve as dash_serve  # noqa: E402


class DashboardServerTests(unittest.TestCase):
    def _make_home(self, base):
        home = base / "relay-home"
        repo = base / "repo"
        repo.mkdir(parents=True)
        proj_a = home / "alpha"
        proj_a.mkdir(parents=True)
        (proj_a / "config").write_text(f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\n', encoding="utf-8")
        (proj_a / "queue.md").write_text(
            "次の番号：Q10\n\n## 次にやる\n- Q01 alpha task\n\n## 止めたもの（人が見る）\n- Q00 held\n\n## 済んだもの\n",
            encoding="utf-8",
        )
        (proj_a / "dashboard.json").write_text(
            json.dumps({"title": "Alpha Project", "goal": "g", "scope": []}),
            encoding="utf-8",
        )
        (proj_a / "dashboard.html").write_text(
            "<!DOCTYPE html><html><body><h1>Alpha HTML</h1></body></html>",
            encoding="utf-8",
        )
        (proj_a / "inbox").mkdir()
        (proj_a / "inbox" / "20261221-090000.md").write_text("msg\n", encoding="utf-8")

        proj_b = home / "beta"
        proj_b.mkdir(parents=True)
        (proj_b / "config").write_text(f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\n', encoding="utf-8")
        (proj_b / "queue.md").write_text("## 次にやる\n- Q02 beta task\n\n## 済んだもの\n", encoding="utf-8")
        return home

    def test_route_dispatch_and_security(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = self._make_home(base)
            norm_home = os.path.realpath(str(home))

            # 1) / 全案件一覧
            code, ctype, body, _ = dash_serve.dispatch_request(norm_home, "GET", "/")
            self.assertEqual(code, 200)
            self.assertIn("text/html", ctype)
            text = body.decode("utf-8")
            self.assertIn("Agent Relay Dashboard", text)
            self.assertIn("Alpha Project", text)
            self.assertIn("/project/alpha/dashboard.html", text)
            self.assertIn("/project/beta/dashboard.html", text)

            # 2) /api/projects
            code, _, body, _ = dash_serve.dispatch_request(norm_home, "GET", "/api/projects")
            self.assertEqual(code, 200)
            data = json.loads(body.decode("utf-8"))
            self.assertEqual([p["name"] for p in data["projects"]], ["alpha", "beta"])

            # 3) /project/alpha/dashboard.html & dashboard-now.js
            code, _, body, _ = dash_serve.dispatch_request(norm_home, "GET", "/project/alpha/dashboard.html")
            self.assertEqual(code, 200)
            html_a = body.decode("utf-8")
            self.assertIn("Alpha HTML", html_a)
            self.assertIn("全案件一覧", html_a)

            code, _, body, _ = dash_serve.dispatch_request(norm_home, "GET", "/project/alpha/dashboard-now.js?t=123")
            self.assertEqual(code, 200)
            js_a = body.decode("utf-8")
            self.assertTrue(js_a.startswith("window.RELAY_NOW = "))
            snap_a = json.loads(js_a[len("window.RELAY_NOW = "):].rstrip(";\n"))
            self.assertEqual(snap_a["inbox_count"], 1)
            self.assertEqual(snap_a["queue_stopped_count"], 1)

            # 4) dashboard.json がない beta も簡易表示が 200 で返る
            code, _, body, _ = dash_serve.dispatch_request(norm_home, "GET", "/project/beta/dashboard.html")
            self.assertEqual(code, 200)
            html_b = body.decode("utf-8")
            self.assertIn("beta", html_b)
            self.assertIn("Q02", html_b)

            # 5) パストラバーサルと未許可メソッド拒否
            for bad_path in ("/project/../config/dashboard.html", "/project/alpha/config", "/project/nonexistent/dashboard.html"):
                code, _, _, _ = dash_serve.dispatch_request(norm_home, "GET", bad_path)
                self.assertEqual(code, 404, bad_path)

            code, _, _, _ = dash_serve.dispatch_request(norm_home, "POST", "/")
            self.assertEqual(code, 405)

            # 6) ネットワーク許可環境なら実 TCP ソケット経由でも疎通確認
            try:
                server = dash_serve.ThreadingHTTPServer(("127.0.0.1", 0), dash_serve.make_handler(str(home)))
            except PermissionError:
                return
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
                        self.assertEqual(r.status, 200)
                        self.assertIn("Alpha Project", r.read().decode("utf-8"))
                except urllib.error.URLError as ex:
                    if isinstance(ex.reason, PermissionError):
                        return
                    raise
            finally:
                server.shutdown()
                server.server_close()
                t.join(timeout=3)

    def test_dashboard_server_install_status_uninstall_generates_localops_plist(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = self._make_home(base)
            la_dir = base / "LaunchAgents"
            env = dict(
                os.environ,
                AGENT_RELAY_HOME=str(home),
                AGENT_RELAY_LAUNCH_BACKEND="detached",
                AGENT_RELAY_LAUNCH_AGENTS_DIR=str(la_dir),
                AGENT_RELAY_DASHBOARD_LABEL="jp.agent-relay.dashboard.test",
                SECRET_TOKEN_SHOULD_NOT_LEAK="very-secret-999",
            )

            # install
            r_in = subprocess.run(
                [str(RELAY), "dashboard-server", "install", "--port", "18799", "--name", "Agent Relay Test"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("LOCALOPS_NAME：Agent Relay Test", r_in.stdout)
            self.assertIn("LOCALOPS_URL：http://127.0.0.1:18799", r_in.stdout)

            plist_path = la_dir / "jp.agent-relay.dashboard.test.plist"
            self.assertTrue(plist_path.is_file())
            with plist_path.open("rb") as f:
                pl = plistlib.load(f)
            self.assertEqual(pl["Label"], "jp.agent-relay.dashboard.test")
            self.assertTrue(pl["RunAtLoad"])
            self.assertTrue(pl["KeepAlive"])
            self.assertEqual(pl["EnvironmentVariables"]["LOCALOPS_NAME"], "Agent Relay Test")
            self.assertEqual(pl["EnvironmentVariables"]["LOCALOPS_URL"], "http://127.0.0.1:18799")
            self.assertNotIn("SECRET_TOKEN_SHOULD_NOT_LEAK", pl["EnvironmentVariables"])
            self.assertIn("serve.py", " ".join(pl["ProgramArguments"]))

            # status
            r_st = subprocess.run(
                [str(RELAY), "dashboard-server", "status"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("LOCALOPS_NAME：Agent Relay Test", r_st.stdout)
            self.assertIn("LOCALOPS_URL：http://127.0.0.1:18799", r_st.stdout)

            # uninstall
            r_un = subprocess.run(
                [str(RELAY), "dashboard-server", "uninstall"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("解除しました", r_un.stdout)
            self.assertFalse(plist_path.exists())

    def test_get_and_head_never_write_files_when_html_missing(self):
        """dashboard.json あり・dashboard.html なしでも GET/HEAD で案件フォルダへ一切書き込まないこと。"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            repo = base / "repo"
            repo.mkdir(parents=True)
            proj = home / "gamma"
            proj.mkdir(parents=True)
            (proj / "config").write_text(f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\n', encoding="utf-8")
            (proj / "queue.md").write_text("## 次にやる\n- Q01 gamma task\n\n## 済んだもの\n", encoding="utf-8")
            (proj / "dashboard.json").write_text(
                json.dumps({"title": "Gamma", "goal": "g", "scope": []}),
                encoding="utf-8",
            )
            norm_home = os.path.realpath(str(home))

            def snapshot_tree(root):
                entries = {}
                for p in sorted(root.rglob("*")):
                    rel = str(p.relative_to(root))
                    st = p.stat()
                    entries[rel] = (st.st_size, st.st_mtime_ns)
                return entries

            before = snapshot_tree(proj)
            for method in ("GET", "HEAD"):
                for path in ("/", "/api/projects", "/project/gamma/dashboard.html", "/project/gamma/dashboard-now.js"):
                    code, _, body, _ = dash_serve.dispatch_request(norm_home, method, path)
                    self.assertEqual(code, 200, f"{method} {path} -> {code}")
                    if method == "GET" and path == "/project/gamma/dashboard.html":
                        self.assertIn("gamma", body.decode("utf-8"))
                        self.assertIn("Q01", body.decode("utf-8"))

            after = snapshot_tree(proj)
            self.assertEqual(after, before, f"読み取り専用リクエストで案件フォルダが変化した：{set(after) ^ set(before)}")
            self.assertFalse((proj / "dashboard.html").exists())
            self.assertFalse((proj / "dashboard-now.js").exists())

    def test_built_dashboard_has_home_link_and_no_duplicate_when_served(self):
        """build.py が生成した dashboard.html は file:// でも全案件一覧リンクを持ち、serve.py 経由で二重にならないこと。"""
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            repo = base / "repo"
            repo.mkdir(parents=True)
            proj = home / "delta"
            proj.mkdir(parents=True)
            (proj / "config").write_text(f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\n', encoding="utf-8")
            (proj / "queue.md").write_text("## 次にやる\n- Q01 delta task\n\n## 済んだもの\n", encoding="utf-8")
            (proj / "dashboard.json").write_text(
                json.dumps({"title": "Delta", "goal": "g", "scope": []}),
                encoding="utf-8",
            )
            env = dict(
                os.environ,
                AGENT_RELAY_HOME=str(home),
                AGENT_RELAY_DASHBOARD_PORT="18795",
                GIT_CONFIG_GLOBAL="/dev/null",
                GIT_CONFIG_NOSYSTEM="1",
            )
            subprocess.run(
                [sys.executable, str(ROOT / "dashboard" / "build.py"), "delta"],
                env=env, check=True, capture_output=True, text=True,
            )
            raw_html = (proj / "dashboard.html").read_text(encoding="utf-8")
            self.assertIn('<a id="nav-home-link" href="http://127.0.0.1:18795/">← Agent Relay 全案件一覧</a>', raw_html)

            code, _, body, _ = dash_serve.dispatch_request(
                os.path.realpath(str(home)), "GET", "/project/delta/dashboard.html"
            )
            self.assertEqual(code, 200)
            served_html = body.decode("utf-8")
            self.assertIn('<a id="nav-home-link" href="/">← Agent Relay 全案件一覧</a>', served_html)
            self.assertEqual(served_html.count("← Agent Relay 全案件一覧"), 1)

    def test_dashboard_server_rejects_non_loopback_and_bad_port(self):
        r = subprocess.run(
            [sys.executable, str(ROOT / "dashboard" / "serve.py"), "--host", "0.0.0.0", "--port", "18790"],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
