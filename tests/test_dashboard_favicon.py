#!/usr/bin/env python3
"""ダッシュボード用 favicon（dashboard/favicon.py・build.py・serve.py 連携）のテスト。"""
import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
import xml.etree.ElementTree as ET

for _k in [k for k in os.environ if k.startswith("AGENT_RELAY_") or k in ("RELAY_NAME", "RELAY_LANE", "RELAY_TMP", "RELAY_REVIEW_EXTERNAL")]:
    del os.environ[_k]
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # python3 -I でも読めるように
import quiet_notify  # noqa: E402,F401  （本物の通知を出さない）

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dashboard"))

import build as dash_build  # noqa: E402
import favicon as dash_favicon  # noqa: E402
import serve as dash_serve  # noqa: E402


class DashboardFaviconTests(unittest.TestCase):
    def test_render_svg_valid_xml_and_status_dots(self):
        base = dash_favicon.render_svg()
        root = ET.fromstring(base)
        self.assertTrue(root.tag.endswith("svg"))
        self.assertNotIn("<circle ", base)

        # 不正なステータスは固定アイコンにフォールバック
        self.assertEqual(dash_favicon.render_svg("BOGUS"), base)
        self.assertEqual(dash_favicon.render_svg(""), base)

        for status, color in dash_favicon.STATUS_COLORS.items():
            svg = dash_favicon.render_svg(status)
            ET.fromstring(svg)
            self.assertIn(f'fill="{color}"', svg, status)
            # 小文字でも正規化される
            self.assertEqual(dash_favicon.render_svg(status.lower()), svg)

    def test_render_ico_valid_png_container(self):
        ico = dash_favicon.render_ico()
        self.assertIs(ico, dash_favicon.render_ico())  # キャッシュされる
        reserved, img_type, count = struct.unpack_from("<HHH", ico, 0)
        self.assertEqual((reserved, img_type, count), (0, 1, 1))
        w, h, _, _, _, bpp, payload_size, offset = struct.unpack_from("<BBBBHHII", ico, 6)
        self.assertEqual((w, h, bpp, offset), (32, 32, 32, 22))
        png = ico[offset:]
        self.assertEqual(len(png), payload_size)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_inject_into_html(self):
        legacy = "<!DOCTYPE html><html><head><title>X</title></head><body>hi</body></html>"
        out = dash_favicon.inject_into_html(legacy, "RUNNING")
        self.assertIn('id="relay-favicon"', out)
        self.assertIn(urllib.parse.quote("#22c55e"), out)
        # すでに rel="icon" がある場合は二重挿入しない
        self.assertEqual(dash_favicon.inject_into_html(out, "STOPPED"), out)

    def test_serve_favicon_routes_and_html_injection(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            repo = base / "repo"
            repo.mkdir(parents=True)

            # 既存 dashboard.html（favicon なし）
            proj_a = home / "alpha"
            proj_a.mkdir(parents=True)
            (proj_a / "config").write_text(f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\n', encoding="utf-8")
            (proj_a / "queue.md").write_text("## 次にやる\n- Q01 task\n\n## 済んだもの\n", encoding="utf-8")
            (proj_a / "dashboard.html").write_text(
                "<!DOCTYPE html><html><head><title>Alpha</title></head><body><h1>Alpha</h1></body></html>",
                encoding="utf-8",
            )

            # fallback（dashboard.html なし）
            proj_b = home / "beta"
            proj_b.mkdir(parents=True)
            (proj_b / "config").write_text(f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\n', encoding="utf-8")
            (proj_b / "queue.md").write_text("## 次にやる\n\n## 済んだもの\n", encoding="utf-8")
            (proj_b / "state").write_text("DONE\n", encoding="utf-8")

            norm_home = os.path.realpath(str(home))

            # /favicon.svg（固定・状態付き・不正値）
            code, ctype, body, _ = dash_serve.dispatch_request(norm_home, "GET", "/favicon.svg")
            self.assertEqual(code, 200)
            self.assertIn("image/svg+xml", ctype)
            self.assertNotIn("<circle ", body.decode("utf-8"))

            code, _, body, _ = dash_serve.dispatch_request(norm_home, "GET", "/favicon.svg?status=RUNNING")
            self.assertEqual(code, 200)
            self.assertIn('fill="#22c55e"', body.decode("utf-8"))

            code, _, body, _ = dash_serve.dispatch_request(norm_home, "GET", "/favicon.svg?status=NOPE")
            self.assertEqual(code, 200)
            self.assertNotIn("<circle ", body.decode("utf-8"))

            # /favicon.ico
            code, ctype, body, _ = dash_serve.dispatch_request(norm_home, "GET", "/favicon.ico")
            self.assertEqual(code, 200)
            self.assertEqual(ctype, "image/x-icon")
            self.assertEqual(body[:4], b"\x00\x00\x01\x00")

            # 一覧ページは固定デザイン（ドットなし）
            code, _, body, _ = dash_serve.dispatch_request(norm_home, "GET", "/")
            self.assertEqual(code, 200)
            index_html = body.decode("utf-8")
            self.assertIn('id="relay-favicon"', index_html)
            self.assertIn(dash_favicon.data_uri(None), index_html)

            # 既存 dashboard.html への自動差し込み（alpha は STOPPED → 赤ドット）
            code, _, body, _ = dash_serve.dispatch_request(norm_home, "GET", "/project/alpha/dashboard.html")
            self.assertEqual(code, 200)
            alpha_html = body.decode("utf-8")
            self.assertIn('id="relay-favicon"', alpha_html)
            self.assertIn(urllib.parse.quote("#ef4444"), alpha_html)

            # fallback ページ（beta は DONE → 青ドット）
            code, _, body, _ = dash_serve.dispatch_request(norm_home, "GET", "/project/beta/dashboard.html")
            self.assertEqual(code, 200)
            beta_html = body.decode("utf-8")
            self.assertIn('id="relay-favicon"', beta_html)
            self.assertIn(urllib.parse.quote("#38bdf8"), beta_html)

    def test_build_output_contains_favicon_and_live_updater(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            home = base / "relay-home"
            repo = base / "repo"
            repo.mkdir(parents=True)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            proj = home / "demo"
            proj.mkdir(parents=True)
            (proj / "config").write_text(f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\n', encoding="utf-8")
            (proj / "queue.md").write_text("## 次にやる\n- Q01 hello\n\n## 済んだもの\n", encoding="utf-8")
            (proj / "dashboard.json").write_text(
                json.dumps({"title": "Demo Project", "goal": "test", "scope": []}),
                encoding="utf-8",
            )

            env = dict(os.environ, AGENT_RELAY_HOME=str(home))
            subprocess.run(
                [sys.executable, str(ROOT / "dashboard" / "build.py"), "demo"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            html_text = (proj / "dashboard.html").read_text(encoding="utf-8")
            self.assertIn('id="relay-favicon"', html_text)
            self.assertIn("function setRelayFavicon(st)", html_text)
            self.assertIn("setRelayFavicon(st);", html_text)

    def test_js_updater_behavior_in_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        js = dash_favicon.js_updater() + """
let writes = 0;
const link = {
  id: 'relay-favicon',
  _href: '',
  set href(v) { writes++; this._href = v; },
  get href() { return this._href; },
};
global.document = {
  getElementById(id) { return id === 'relay-favicon' ? link : null; },
  querySelector() { return null; },
  createElement() { throw new Error('unexpected'); },
  head: { appendChild() {} },
};
const out = [];
for (const st of ['RUNNING', 'RUNNING', 'WAITING', 'STOPPED', 'DONE', 'UNKNOWN', 'BOGUS']) {
  setRelayFavicon(st);
  const svg = decodeURIComponent(link.href.replace(/^data:image\\/svg\\+xml;charset=utf-8,/, ''));
  out.push({ st, writes, svg });
}
console.log(JSON.stringify(out));
"""
        r = subprocess.run([node, "-e", js], capture_output=True, text=True, check=True)
        rows = json.loads(r.stdout)
        # 2回目の RUNNING は DOM 書き換えをスキップする
        self.assertEqual(rows[0]["writes"], 1)
        self.assertEqual(rows[1]["writes"], 1)
        self.assertEqual(rows[2]["writes"], 2)
        for row in rows:
            ET.fromstring(row["svg"])
            expected_svg = dash_favicon.render_svg(row["st"])
            self.assertEqual(row["svg"], expected_svg, row["st"])


if __name__ == "__main__":
    unittest.main()
