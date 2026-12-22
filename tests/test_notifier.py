#!/usr/bin/env python3
"""クリックで関連ダッシュボードへ戻る macOS 通知ヘルパー（bin/relay-notify・AgentRelayNotifier）のテスト。"""
import ast
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # python3 -I でも読めるように
import clean_env  # noqa: E402,F401  （親の agent-relay の環境変数を外す）

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY = ROOT / "bin" / "agent-relay"
NOTIFY_BIN = ROOT / "bin" / "relay-notify"


def _load_notify_module():
    loader = importlib.machinery.SourceFileLoader("relay_notify_mod", str(NOTIFY_BIN))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


relay_notify = _load_notify_module()


class NotifierUrlAndDispatchTests(unittest.TestCase):
    def test_url_resolution_priority_and_validation(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            la_dir = base / "LaunchAgents"
            la_dir.mkdir()
            plist_path = la_dir / "jp.agent-relay.dashboard.test.plist"
            plist_path.write_bytes(
                plistlib.dumps(
                    {
                        "Label": "jp.agent-relay.dashboard.test",
                        "EnvironmentVariables": {"LOCALOPS_URL": "http://127.0.0.1:18799"},
                    },
                    fmt=plistlib.FMT_XML,
                )
            )

            # 1) plist なし・env なし -> 既定 18790
            empty_la = base / "EmptyLA"
            empty_la.mkdir()
            env_default = {
                "AGENT_RELAY_LAUNCH_AGENTS_DIR": str(empty_la),
                "AGENT_RELAY_DASHBOARD_LABEL": "jp.agent-relay.dashboard.test",
            }
            self.assertEqual(
                relay_notify.project_dashboard_url("demo", env=env_default),
                "http://127.0.0.1:18790/project/demo/dashboard.html",
            )
            self.assertEqual(
                relay_notify.project_dashboard_url(None, env=env_default),
                "http://127.0.0.1:18790/",
            )
            # 不正案件名はトップ一覧へ丸める
            self.assertEqual(
                relay_notify.project_dashboard_url("../etc", env=env_default),
                "http://127.0.0.1:18790/",
            )

            # 2) dashboard-server 登録 plist の LOCALOPS_URL を自動検出
            env_plist = {
                "AGENT_RELAY_LAUNCH_AGENTS_DIR": str(la_dir),
                "AGENT_RELAY_DASHBOARD_LABEL": "jp.agent-relay.dashboard.test",
            }
            self.assertEqual(
                relay_notify.project_dashboard_url("demo", env=env_plist),
                "http://127.0.0.1:18799/project/demo/dashboard.html",
            )

            # 3) AGENT_RELAY_DASHBOARD_PORT は plist より優先
            env_port = dict(env_plist, AGENT_RELAY_DASHBOARD_PORT="19001")
            self.assertEqual(
                relay_notify.project_dashboard_url("demo", env=env_port),
                "http://127.0.0.1:19001/project/demo/dashboard.html",
            )

            # 4) AGENT_RELAY_DASHBOARD_URL が最優先（不正スキームは無視）
            env_url = dict(env_port, AGENT_RELAY_DASHBOARD_URL="http://127.0.0.1:19999/")
            self.assertEqual(
                relay_notify.project_dashboard_url("demo", env=env_url),
                "http://127.0.0.1:19999/project/demo/dashboard.html",
            )
            env_bad = dict(env_port, AGENT_RELAY_DASHBOARD_URL="javascript:alert(1)")
            self.assertEqual(
                relay_notify.project_dashboard_url("demo", env=env_bad),
                "http://127.0.0.1:19001/project/demo/dashboard.html",
            )

    def test_other_tests_do_not_show_real_notifications(self):
        """親の AGENT_RELAY_* を外すテスト（agent-relay を起こすもの）は、代わりの通知アプリを必ず使う"""
        for p in sorted((ROOT / "tests").glob("test_*.py")):
            text = p.read_text(encoding="utf-8")
            if "import clean_env" in text:
                self.assertTrue("import quiet_notify" in text or "AGENT_RELAY_NOTIFIER_APP" in text, p.name)

    def test_every_test_drops_the_callers_settings(self):
        """どのテストも clean_env を読み込み、呼び出し元の agent-relay の設定を持ち込まない"""
        missing = [p.name for p in sorted((ROOT / "tests").glob("test_*.py"))
                   if not re.search(r"^import clean_env\b", p.read_text(encoding="utf-8"), re.M)]
        self.assertEqual(missing, [])

    def test_clean_env_covers_settings_passed_to_the_loop(self):
        """relay-service がループへ渡す設定は、テストの冒頭（clean_env）で外れる"""
        tree = ast.parse((ROOT / "bin" / "relay-service").read_text(encoding="utf-8"))
        passed = next(ast.literal_eval(n.value) for n in tree.body
                      if isinstance(n, ast.Assign) and n.targets[0].id == "ALLOWED_PASSTHROUGH_ENV")
        leaked = [k for k in (*passed, "SKIP_ON_STOP", "UNTIL")
                  if not (k.startswith(("GIT_CONFIG_", *clean_env.PREFIXES)) or k in clean_env.NAMES)]
        self.assertEqual(leaked, [])

    def test_send_uses_notifier_app_when_present_and_falls_back_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            proj = home / "demo"
            proj.mkdir(parents=True)
            (proj / "dashboard.html").write_text("<!DOCTYPE html><html></html>", encoding="utf-8")

            fake_bin = base / "fake-bin"
            fake_bin.mkdir()
            osa_log = base / "osa.jsonl"
            fake_osa = fake_bin / "osascript"
            fake_osa.write_text(
                "#!/usr/bin/env python3\n"
                "import json, sys\n"
                f"with open({str(osa_log)!r}, 'a', encoding='utf-8') as f:\n"
                "    f.write(json.dumps(sys.argv[1:], ensure_ascii=False) + '\\n')\n",
                encoding="utf-8",
            )
            fake_osa.chmod(0o755)

            env = dict(
                os.environ,
                PATH=f"{fake_bin}:{os.environ.get('PATH', '')}",
                AGENT_RELAY_HOME=str(home),
                AGENT_RELAY_DASHBOARD_PORT="18795",
                AGENT_RELAY_LAUNCH_AGENTS_DIR=str(base / "no-la"),
            )

            # 1) 通知アプリ未導入 -> osascript へ安全フォールバック
            payload = 'x" & (do shell script "touch /tmp/nope") & "'
            r1 = subprocess.run(
                [str(NOTIFY_BIN), "send", "--home", str(home), "--project", "demo", "--message", payload],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertEqual(r1.returncode, 0)
            osa_calls = [json.loads(l) for l in osa_log.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(len(osa_calls), 1)
            self.assertIn("--", osa_calls[0])
            sep = osa_calls[0].index("--")
            self.assertEqual(osa_calls[0][sep + 1:], ["demo", payload])

            # 2) 通知アプリ導入済み -> 通知アプリを呼び osascript は呼ばない
            notifier_log = base / "notifier.jsonl"
            stub_bin = home / ".notifier" / "AgentRelayNotifier.app" / "Contents" / "MacOS" / "AgentRelayNotifier"
            stub_bin.parent.mkdir(parents=True)
            stub_bin.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                f"with open({str(notifier_log)!r}, 'a', encoding='utf-8') as f:\n"
                "    f.write(json.dumps(sys.argv[1:], ensure_ascii=False) + '\\n')\n"
                "rc = int(os.environ.get('STUB_NOTIFIER_RC', '0'))\n"
                "sys.exit(rc)\n",
                encoding="utf-8",
            )
            stub_bin.chmod(0o755)

            r2 = subprocess.run(
                [str(NOTIFY_BIN), "send", "--home", str(home), "--project", "demo", "--message", "Q01 が終わった"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertEqual(r2.returncode, 0)
            ncalls = [json.loads(l) for l in notifier_log.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(len(ncalls), 1)
            argv = ncalls[0]
            self.assertIn("--post", argv)
            self.assertEqual(argv[argv.index("--title") + 1], "agent-relay demo")
            self.assertEqual(argv[argv.index("--body") + 1], "Q01 が終わった")
            self.assertEqual(argv[argv.index("--url") + 1], "http://127.0.0.1:18795/project/demo/dashboard.html")
            self.assertEqual(argv[argv.index("--project") + 1], "demo")
            self.assertTrue(argv[argv.index("--fallback-url") + 1].startswith("file://"))
            # osascript の呼び出し回数は増えていない
            self.assertEqual(len(osa_log.read_text(encoding="utf-8").splitlines()), 1)

            # 3) 通知拒否（rc=3）では osascript へフォールバックしない
            env_denied = dict(env, STUB_NOTIFIER_RC="3")
            subprocess.run(
                [str(NOTIFY_BIN), "send", "--home", str(home), "--project", "demo", "--message", "拒否時"],
                env=env_denied, capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(osa_log.read_text(encoding="utf-8").splitlines()), 1)

            # 4) 実行異常（rc=1）では osascript へフォールバック
            env_err = dict(env, STUB_NOTIFIER_RC="1")
            subprocess.run(
                [str(NOTIFY_BIN), "send", "--home", str(home), "--project", "demo", "--message", "異常時"],
                env=env_err, capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(osa_log.read_text(encoding="utf-8").splitlines()), 2)

            # 5) agent-relay notifier url サブコマンド確認
            r_url = subprocess.run(
                [str(RELAY), "notifier", "url", "--project", "demo"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertEqual(r_url.stdout.strip(), "http://127.0.0.1:18795/project/demo/dashboard.html")

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("swiftc"), "macOS + swiftc required")
    def test_native_bundle_install_validate_and_uninstall(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            proj = home / "demo"
            proj.mkdir(parents=True)
            local_html = proj / "dashboard.html"
            local_html.write_text("<!DOCTYPE html><html><body>demo</body></html>", encoding="utf-8")

            env = dict(
                os.environ,
                AGENT_RELAY_HOME=str(home),
                AGENT_RELAY_DASHBOARD_PORT="18790",
                AGENT_RELAY_LAUNCH_AGENTS_DIR=str(base / "no-la"),
            )

            r_in = subprocess.run(
                [str(RELAY), "notifier", "install", "--no-authorize"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("通知アプリをインストールしました", r_in.stdout)

            app = home / ".notifier" / "AgentRelayNotifier.app"
            bin_path = app / "Contents" / "MacOS" / "AgentRelayNotifier"
            self.assertTrue(bin_path.is_file())
            self.assertTrue((app / "Contents" / "Resources" / "AppIcon.icns").is_file())

            with (app / "Contents" / "Info.plist").open("rb") as f:
                pl = plistlib.load(f)
            self.assertEqual(pl["CFBundleIdentifier"], "jp.agent-relay.notifier")
            self.assertTrue(pl["LSUIElement"])

            # 署名検証
            cs = subprocess.run(["codesign", "-v", "--deep", str(app)], capture_output=True, text=True)
            self.assertEqual(cs.returncode, 0, cs.stderr)

            # --version / --open-url --dry-run
            rv = subprocess.run([str(bin_path), "--version"], capture_output=True, text=True, check=True)
            self.assertEqual(rv.stdout.strip(), "1.0.0")

            ro = subprocess.run(
                [str(bin_path), "--open-url", "http://127.0.0.1:18790/project/demo/dashboard.html", "--dry-run"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(ro.stdout.strip(), "http://127.0.0.1:18790/project/demo/dashboard.html")

            # 未応答ポート + ローカル fallback HTML あり -> file:// へフォールバック
            # 未使用の一時ポートを確保して即閉鎖
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.bind(("127.0.0.1", 0))
                closed_port = s.getsockname()[1]
            except PermissionError:
                closed_port = 59991
            finally:
                s.close()

            rfb = subprocess.run(
                [
                    str(bin_path),
                    "--open-url", f"http://127.0.0.1:{closed_port}/project/demo/dashboard.html",
                    "--fallback-url", local_html.resolve().as_uri(),
                    "--dry-run",
                ],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(rfb.stdout.strip(), local_html.resolve().as_uri())

            # 危険スキームは拒否
            rbad = subprocess.run(
                [str(bin_path), "--open-url", "javascript:alert(1)", "--dry-run"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(rbad.returncode, 0)

            # uninstall
            r_un = subprocess.run(
                [str(RELAY), "notifier", "uninstall"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("削除しました", r_un.stdout)
            self.assertFalse(app.exists())

            # 誤パス削除ガード
            bad_target = base / "other.app"
            bad_target.mkdir()
            r_guard = subprocess.run(
                [str(NOTIFY_BIN), "uninstall", "--app", str(bad_target)],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(r_guard.returncode, 2)
            self.assertTrue(bad_target.exists())


if __name__ == "__main__":
    unittest.main()
