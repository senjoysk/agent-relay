#!/usr/bin/env python3
"""実ブラウザ検証ワーカー（Step 2-B）のユニット・統合・セキュリティテスト（Python 3.9 互換）。"""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import re
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # python3 -I でも読めるように
import clean_env  # noqa: E402,F401
import quiet_notify  # noqa: E402,F401

ROOT = pathlib.Path(__file__).resolve().parent.parent
RELAY = ROOT / "bin" / "agent-relay"
DONE_BIN = ROOT / "bin" / "relay-done"
BC_BIN = ROOT / "bin" / "relay-browser-check"
MCP_BIN = ROOT / "bin" / "relay-playwright-mcp"
SVC_BIN = ROOT / "bin" / "relay-service"

sys.path.insert(0, str(ROOT / "dashboard"))
import build as dash_build  # noqa: E402
import done_status_view as dsv  # noqa: E402
import serve as dash_serve  # noqa: E402


def _load_script_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


BC_MOD = _load_script_module("relay_browser_check_mod", BC_BIN)
SVC_MOD = _load_script_module("relay_service_mod", SVC_BIN)


def _make_tiny_png(label=b"demo"):
    """最小の正当な 1x1 PNG バイト列を生成する（label により SHA-256 を変えられる）。"""
    def chunk(ctype, data):
        c = ctype + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"tEXt", b"Comment\x00" + label)
        + chunk(b"IDAT", idat)
        + chunk(b"IEND", b"")
    )


def _git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )


def _init_demo_repo(base):
    repo = base / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Demo User")
    _git(repo, "config", "user.email", "demo@example.com")
    (repo / "app.txt").write_text("v1\n", encoding="utf-8")
    _git(repo, "add", "app.txt")
    _git(repo, "commit", "-m", "Q01 initial feature")
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    return repo, head


def _find_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _can_run_seatbelt():
    if not os.path.isfile("/usr/bin/sandbox-exec"):
        return False
    r = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", "(version 1) (allow default)", "/usr/bin/true"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return r.returncode == 0


def _make_fake_playwright_dir(base):
    """playwright-core 未導入環境でも MCP サーバーのルーティング・認証・イベント記録を検証できる軽量スタブ。"""
    pw_dir = base / "fake-pw"
    mod_dir = pw_dir / "node_modules" / "playwright-core"
    mod_dir.mkdir(parents=True, exist_ok=True)
    (mod_dir / "package.json").write_text(json.dumps({"name": "playwright-core", "main": "index.js"}), encoding="utf-8")
    png_b64 = __import__("base64").b64encode(_make_tiny_png(b"fake-pw")).decode("ascii")
    (mod_dir / "index.js").write_text(
        f"""
const PNG_BUF = Buffer.from("{png_b64}", "base64");
class FakePage {{
  constructor(ctx) {{
    this.ctx = ctx;
    this._url = "about:blank";
    this._vp = {{ width: 1280, height: 800 }};
    this._closed = false;
    this._listeners = {{}};
  }}
  isClosed() {{ return this._closed; }}
  on(ev, fn) {{ (this._listeners[ev] = this._listeners[ev] || []).push(fn); }}
  emit(ev, payload) {{ for (const fn of (this._listeners[ev] || [])) fn(payload); }}
  async setViewportSize(vp) {{ this._vp = vp; }}
  viewportSize() {{ return this._vp; }}
  url() {{ return this._url; }}
  async title() {{ return "Demo Page"; }}
  async goto(u) {{
    this._url = u;
    if (u.includes("trigger500")) {{
      this.emit("response", {{ status: () => 500, url: () => u, request: () => ({{ method: () => "GET" }}) }});
      return {{ status: () => 500 }};
    }}
    if (u.includes("trigger409")) {{
      this.emit("response", {{ status: () => 409, url: () => u, request: () => ({{ method: () => "PUT" }}) }});
      return {{ status: () => 409 }};
    }}
    return {{ status: () => 200 }};
  }}
  async waitForTimeout() {{}}
  async evaluate() {{
    return {{
      found: true, scrollWidth: 1280, innerWidth: 1280, horizontalOverflow: false,
      headings: [{{ tag: "h1", text: "Demo" }}], links: [], buttons: [{{ text: "Save", disabled: false }}],
      inputs: [], modals: [], text: "Demo App Body",
    }};
  }}
  locator() {{
    return {{
      first: () => this.locator(),
      nth: () => this.locator(),
      click: async () => {{}},
      hover: async () => {{}},
      fill: async () => {{}},
      type: async () => {{}},
      press: async () => {{}},
      waitFor: async () => {{}},
    }};
  }}
  getByText() {{ return this.locator(); }}
  async screenshot() {{ return PNG_BUF; }}
}}
class FakeContext {{
  async route() {{}}
  async routeWebSocket() {{}}
  async newPage() {{ return new FakePage(this); }}
}}
class FakeBrowser {{
  async newContext() {{ return new FakeContext(); }}
  async close() {{}}
}}
module.exports = {{
  chromium: {{
    launch: async () => new FakeBrowser(),
  }},
}};
""",
        encoding="utf-8",
    )
    return pw_dir


def _make_fake_sandbox_exec(base):
    """外側 sandbox 内でも sandbox-exec のコマンドライン展開をそのまま実行するラッパー。"""
    sb = base / "fake-sandbox-exec"
    sb.write_text('#!/bin/sh\nshift 2\nexec "$@"\n', encoding="utf-8")
    sb.chmod(0o755)
    return sb


def _make_fake_chrome(base):
    ch = base / "fake-chrome"
    ch.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    ch.chmod(0o755)
    return ch


def _make_fake_claude(base, mode="ok"):
    """MCP サーバーへ実際に JSON-RPC 呼出しを行い stream-json を出力するモック Claude CLI。"""
    cl = base / f"fake-claude-{mode}"
    cl.write_text(
        f"""#!/usr/bin/env python3
import json, os, pathlib, sys, urllib.request

args = sys.argv[1:]
if "--help" in args:
    print(
        "--restricted --add-dir --strict-mcp-config --mcp-config --disable-slash-commands "
        "--tools --allowedTools --permission-mode --permission-prompts --no-session-persistence "
        "--output-format --json-schema --effort --model"
    )
    sys.exit(0)

mcp_cfg_path = args[args.index("--mcp-config") + 1]
add_dir = args[args.index("--add-dir") + 1]
prompt = sys.stdin.read()

cfg = json.loads(pathlib.Path(mcp_cfg_path).read_text(encoding="utf-8"))
srv = cfg["mcpServers"]["relay_browser"]
url = srv["url"]
auth = srv["headers"]["Authorization"]

# プロンプトから主 URL を取得
target_url = "http://127.0.0.1:18080"
for line in prompt.splitlines():
    if "対象 URL（主ロール）：" in line:
        target_url = line.split("：", 1)[1].strip()
        break

def rpc(req_id, method, params):
    body = json.dumps({{"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={{"Content-Type": "application/json", "Authorization": auth}}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))

mode = os.environ.get("FAKE_CLAUDE_MODE", "{mode}")
# チェック単位で別挙動をテストするためのカウンタファイル
ctr_file = os.environ.get("FAKE_CLAUDE_COUNTER_FILE", "")
call_idx = 0
if ctr_file:
    p = pathlib.Path(ctr_file)
    call_idx = int(p.read_text().strip()) if p.is_file() else 0
    p.write_text(str(call_idx + 1))

rpc(1, "tools/call", {{"name": "open_tab", "arguments": {{"tab": "A", "url": target_url}}}})
shot_path = ""
if mode == "second_no_action" and call_idx == 1:
    # 2 回目のチェックでは操作・スクショ・Read を一切せず ok を主張 -> 機械証明で unclear になるはず
    pass
else:
    rpc(2, "tools/call", {{"name": "inspect_page", "arguments": {{"tab": "A"}}}})
    if mode == "no_read":
        sres = rpc(3, "tools/call", {{"name": "screenshot", "arguments": {{"tab": "A", "name": "after"}}}})
    else:
        rpc(3, "tools/call", {{"name": "click", "arguments": {{"tab": "A", "text": "Save"}}}})
        sres = rpc(4, "tools/call", {{"name": "screenshot", "arguments": {{"tab": "A", "name": "after"}}}})
        txt = sres["result"]["content"][0]["text"]
        shot_path = json.loads(txt).get("path", "")
        # Read ツール成功イベントを stream-json に出す
        print(json.dumps({{
            "type": "assistant",
            "message": {{"content": [{{"type": "tool_use", "id": "tu_read_1", "name": "Read", "input": {{"file_path": shot_path}}}}]}},
        }}))
        print(json.dumps({{
            "type": "user",
            "message": {{"content": [{{"type": "tool_result", "tool_use_id": "tu_read_1", "is_error": False, "content": "ok"}}]}},
        }}))

if mode == "needs_fix":
    out = {{
        "schema_version": 1,
        "verdict": "needs_fix",
        "summary": "保存ボタンが重なって押せない",
        "steps_executed": ["open_tab", "click Save", "screenshot"],
        "screenshots": [{{"name": "after", "caption": "崩れた画面"}}],
        "findings": [{{
            "id": "F1",
            "severity": "layout_broken",
            "title": "保存ボタン重なり",
            "expected": "ボタンが重ならないこと",
            "actual": "右端で重なっている",
            "repro": "幅 750px で確認",
            "screenshot": "after",
        }}],
    }}
else:
    out = {{
        "schema_version": 1,
        "verdict": "ok",
        "summary": "画面表示と操作を確認し問題なし",
        "steps_executed": ["open_tab", "inspect_page", "click Save", "screenshot"],
        "screenshots": [{{"name": "after", "caption": "確認後の画面"}}],
        "findings": [],
    }}

print(json.dumps({{
    "type": "result",
    "subtype": "success",
    "duration_ms": 1200,
    "total_cost_usd": 0.01,
    "num_turns": 3,
    "usage": {{"input_tokens": 100, "output_tokens": 50}},
    "structured_output": out,
}}))
""",
        encoding="utf-8",
    )
    cl.chmod(0o755)
    return cl


class BrowserCheckUnitTests(unittest.TestCase):
    """§8-2, §8-3, §8-4, §8-8 の純粋ロジック・契約テスト。"""

    def test_dynamic_allowed_origins_and_validation(self):
        origins, ports, err = BC_MOD.build_allowed_origins("http://127.0.0.1:51234/app", "http://localhost:51235/mgr")
        self.assertEqual(err, "")
        self.assertEqual(origins, ["http://127.0.0.1:51234", "http://localhost:51235"])
        self.assertEqual(ports, [51234, 51235])

        # 同一ポートは拒否
        _, _, err_same = BC_MOD.build_allowed_origins("http://127.0.0.1:51234", "http://localhost:51234")
        self.assertIn("別ポート", err_same)

        # 非ループバックは拒否
        _, _, err_ext = BC_MOD.build_allowed_origins("https://example.com:443")
        self.assertIn("ループバック", err_ext)

    def test_declared_4xx_parsing_and_exact_sequence_matching(self):
        declared = BC_MOD.parse_declared_expected_4xx(
            "CHECK: 2タブ競合時に 409 を確認 EXPECT_4XX: PUT /api/items/ 409 x1",
            "## 画面確認シナリオ\n- EXPECT_4XX: POST /api/validate 422 x2",
        )
        self.assertEqual(
            declared,
            [("PUT", "/api/items/", 409), ("POST", "/api/validate", 422), ("POST", "/api/validate", 422)],
        )

        # 完全一致
        obs_ok = [
            {"seq": 1, "method": "PUT", "path": "/api/items/123", "status": 409},
            {"seq": 2, "method": "POST", "path": "/api/validate", "status": 422},
            {"seq": 3, "method": "POST", "path": "/api/validate", "status": 422},
        ]
        st, _ = BC_MOD.match_expected_4xx(obs_ok, declared)
        self.assertEqual(st, "ok")

        # 順序不一致 -> unclear
        obs_order = [
            {"seq": 1, "method": "POST", "path": "/api/validate", "status": 422},
            {"seq": 2, "method": "PUT", "path": "/api/items/123", "status": 409},
            {"seq": 3, "method": "POST", "path": "/api/validate", "status": 422},
        ]
        st, _ = BC_MOD.match_expected_4xx(obs_order, declared)
        self.assertEqual(st, "unclear")

        # 重複過多 -> unclear
        obs_dup = obs_ok + [{"seq": 4, "method": "POST", "path": "/api/validate", "status": 422}]
        st, _ = BC_MOD.match_expected_4xx(obs_dup, declared)
        self.assertEqual(st, "unclear")

        # 欠落 -> unclear
        st, _ = BC_MOD.match_expected_4xx(obs_ok[:2], declared)
        self.assertEqual(st, "unclear")

        # 未宣言 409 -> unclear
        st, _ = BC_MOD.match_expected_4xx([{"seq": 1, "method": "PUT", "path": "/api/items/1", "status": 409}], [])
        self.assertEqual(st, "unclear")

        # 未宣言 403 -> needs_fix
        st, _ = BC_MOD.match_expected_4xx([{"seq": 1, "method": "GET", "path": "/api/admin", "status": 403}], [])
        self.assertEqual(st, "needs_fix")

    def test_normalization_mechanical_proofs_and_error_guards(self):
        with tempfile.TemporaryDirectory() as td:
            shots_td = pathlib.Path(os.path.realpath(td))
            png_bytes = _make_tiny_png(b"proof")
            shot_file = shots_td / "01-after.png"
            shot_file.write_bytes(png_bytes)
            sha = hashlib.sha256(png_bytes).hexdigest()

            base_model = {
                "schema_version": 1,
                "verdict": "ok",
                "summary": "問題なし",
                "steps_executed": ["open", "click", "shot"],
                "screenshots": [{"name": "after", "caption": "後"}],
                "findings": [],
            }
            good_stream = "\n".join([
                json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "r1", "name": "Read", "input": {"file_path": str(shot_file)}}]}}),
                json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "r1", "is_error": False, "content": "ok"}]}}),
            ])
            good_events = {
                "schema_version": 1,
                "calls": [
                    {"seq": 1, "tool": "open_tab", "ok": True},
                    {"seq": 2, "tool": "click", "ok": True},
                    {"seq": 3, "tool": "screenshot", "ok": True},
                ],
                "pageerrors": [],
                "http_5xx": [],
                "http_4xx": [],
                "console_errors": [],
                "screenshots": [{"name": "after", "filename": "01-after.png", "path": str(shot_file), "sha256": sha, "bytes": len(png_bytes), "after_seq": 3}],
            }

            # 1) 全条件満たす -> ok
            res_ok = BC_MOD.normalize_browser_result(base_model, good_events, shots_td, good_stream, [])
            self.assertEqual(res_ok["verdict"], "ok")

            # 2) Read 未呼出 -> unclear
            res_no_read = BC_MOD.normalize_browser_result(base_model, good_events, shots_td, "", [])
            self.assertEqual(res_no_read["verdict"], "unclear")
            self.assertIn("Read", res_no_read["summary"])

            # 3) 初期画面 PNG のみ（操作なし） -> unclear
            ev_only_open = dict(good_events, calls=[{"seq": 1, "tool": "open_tab", "ok": True}, {"seq": 2, "tool": "screenshot", "ok": True}])
            res_no_act = BC_MOD.normalize_browser_result(base_model, ev_only_open, shots_td, good_stream, [])
            self.assertEqual(res_no_act["verdict"], "unclear")

            # 3b) 操作前にしか撮影していない（open_tab -> screenshot -> click） -> unclear
            ev_pre_shot = dict(
                good_events,
                calls=[
                    {"seq": 1, "tool": "open_tab", "ok": True},
                    {"seq": 2, "tool": "screenshot", "ok": True},
                    {"seq": 3, "tool": "click", "ok": True},
                ],
                screenshots=[{"name": "after", "filename": "01-after.png", "path": str(shot_file), "sha256": sha, "bytes": len(png_bytes), "after_seq": 2}],
            )
            res_pre = BC_MOD.normalize_browser_result(base_model, ev_pre_shot, shots_td, good_stream, [])
            self.assertEqual(res_pre["verdict"], "unclear")

            # 3c) 操作後スクショ＋Read 後に追加の補助 navigate 確認を実施 -> 正当に ok
            ev_follow_nav = dict(
                good_events,
                calls=[
                    {"seq": 1, "tool": "open_tab", "ok": True},
                    {"seq": 2, "tool": "click", "ok": True},
                    {"seq": 3, "tool": "screenshot", "ok": True},
                    {"seq": 4, "tool": "navigate", "ok": True},
                    {"seq": 5, "tool": "get_diagnostics", "ok": True},
                ],
                screenshots=[{"name": "after", "filename": "01-after.png", "path": str(shot_file), "sha256": sha, "bytes": len(png_bytes), "after_seq": 3}],
            )
            res_follow = BC_MOD.normalize_browser_result(base_model, ev_follow_nav, shots_td, good_stream, [])
            self.assertEqual(res_follow["verdict"], "ok")

            # 4) pageerror あり -> 強制 needs_fix
            ev_pe = dict(good_events, pageerrors=[{"seq": 2, "tab": "default:A", "message": "ReferenceError: x is not defined"}])
            res_pe = BC_MOD.normalize_browser_result(base_model, ev_pe, shots_td, good_stream, [])
            self.assertEqual(res_pe["verdict"], "needs_fix")
            self.assertEqual(res_pe["findings"][0]["id"], "AUTO-PE1")

            # 5) http_5xx あり -> 強制 needs_fix
            ev_5xx = dict(good_events, http_5xx=[{"seq": 2, "tab": "default:A", "method": "POST", "path": "/api/save", "status": 500}])
            res_5xx = BC_MOD.normalize_browser_result(base_model, ev_5xx, shots_td, good_stream, [])
            self.assertEqual(res_5xx["verdict"], "needs_fix")
            self.assertEqual(res_5xx["findings"][0]["id"], "AUTO-5XX1")

            # 6) events.json 欠損 -> error
            res_missing = BC_MOD.normalize_browser_result(base_model, None, shots_td, good_stream, [])
            self.assertEqual(res_missing["verdict"], "error")

    def test_compute_scenario_hash_separates_none_and_empty(self):
        base_kwargs = dict(
            check_id="C1",
            check_kind="manual_check",
            check_source="state:CHECK",
            check_fingerprint="fp1",
            check_text="CHECK: 画面確認",
            item_head_oid=b"a" * 40,
            commit_msg_bytes=b"msg",
            summary="Q01 summary",
            intent_bytes=None,
            context_bytes=None,
            app_revision=b"a" * 40,
            app_build_fingerprint=b"fp:1234",
        )
        h_none = dsv.compute_scenario_hash(**base_kwargs)
        h_empty = dsv.compute_scenario_hash(**dict(base_kwargs, intent_bytes=b""))
        h_ctx_empty = dsv.compute_scenario_hash(**dict(base_kwargs, context_bytes=b""))
        h_msg_diff = dsv.compute_scenario_hash(**dict(base_kwargs, commit_msg_bytes=b"msg2"))
        self.assertEqual(len(h_none), 32)
        self.assertNotEqual(h_none, h_empty)
        self.assertNotEqual(h_none, h_ctx_empty)
        self.assertNotEqual(h_none, h_msg_diff)

    def test_env_passthrough_and_zero_rm_unlink_contract(self):
        browser_vars = {
            "BROWSER_CHECK",
            "BROWSER_APP_URL",
            "BROWSER_APP_MANAGER_URL",
            "BROWSER_APP_BUILD_CMD",
            "BROWSER_APP_BUILD_TIMEOUT",
            "BROWSER_APP_FINGERPRINT_CMD",
            "BROWSER_APP_START_CMD",
            "BROWSER_APP_READY_URL",
            "BROWSER_APP_READY_TIMEOUT",
            "BROWSER_APP_STOP_CMD",
            "BROWSER_CHECK_MODEL",
            "BROWSER_CHECK_EFFORT",
            "BROWSER_CHECK_IDLE_TIMEOUT",
            "BROWSER_CHECK_MAX_WALL_SEC",
            "BROWSER_CHECK_CHROME_PATH",
            "BROWSER_CHECK_PLAYWRIGHT_DIR",
        }
        self.assertTrue(browser_vars.issubset(set(SVC_MOD.ALLOWED_PASSTHROUGH_ENV)))
        self.assertTrue(browser_vars.issubset(set(clean_env.NAMES)))

        # Step 2-B 新規ファイルに rm / unlink / rmtree が一切含まれない静的検査
        forbidden_re = re.compile(r"\b(unlink|unlinkSync|rmSync|rmtree)\b|subprocess\.run\(\s*\[['\"]rm['\"]")
        for path in (BC_BIN, MCP_BIN):
            txt = path.read_text(encoding="utf-8")
            self.assertIsNone(forbidden_re.search(txt), f"forbidden deletion API found in {path.name}")

        # bin/relay-done の apply-browser-check 実装部にも unlink/rm なし
        done_txt = DONE_BIN.read_text(encoding="utf-8")
        idx = done_txt.index("def cmd_apply_browser_check")
        end_idx = done_txt.index("def cmd_resolve_publish")
        self.assertIsNone(forbidden_re.search(done_txt[idx:end_idx]))


class BrowserCheckIntegrationTests(unittest.TestCase):
    """§8-1, §8-4, §8-5, §8-6, §8-7, §8-8 のエンドツーエンド・境界・CAS・serve テスト。"""

    def _setup_project(self, base, extra_config="", include_publish=True):
        home = base / "relay-home"
        repo, head = _init_demo_repo(base)
        pdir = home / "demo"
        pdir.mkdir(parents=True)
        (pdir / "config").write_text(
            f'REPO="{repo}"\nMODEL=sonnet\nLANES=1\n{extra_config}\n',
            encoding="utf-8",
        )
        (pdir / "queue.md").write_text(
            "次の番号：Q05\n\n## 次にやる\n\n## 止めたもの（人が見る）\n\n## 済んだもの\n- Q01 demo feature\n",
            encoding="utf-8",
        )
        (pdir / "dashboard.json").write_text(
            json.dumps({"title": "Demo Project", "goal": "demo", "scope": []}),
            encoding="utf-8",
        )
        checks = [
            {
                "id": "C1",
                "fingerprint": "state_prefix:CHECK:demo1",
                "completion_id": "cid-1",
                "kind": "manual_check",
                "source": "state:CHECK",
                "hearing_ids": [],
                "text": "CHECK: 保存ボタンの動作と見た目を確認",
                "state": "open",
                "linked_item": None,
                "note": "",
                "created_at": "2026-12-27 10:00:00",
                "resolved_at": None,
                "resolved_by": None,
            }
        ]
        if include_publish:
            checks.append({
                "id": "C2",
                "fingerprint": "state_prefix:PUBLISH:demo1",
                "completion_id": "cid-1",
                "kind": "operational_task",
                "source": "state:PUBLISH",
                "hearing_ids": [],
                "text": "PUBLISH: viewer",
                "state": "open",
                "linked_item": None,
                "note": "",
                "created_at": "2026-12-27 10:00:00",
                "resolved_at": None,
                "resolved_by": None,
            })
        ledger = {
            "schema_version": 1,
            "items": {
                "Q01": {
                    "origin": "finish",
                    "completion_id": "cid-1",
                    "finished_at": "2026-12-27 10:00:00",
                    "base_oid": head,
                    "head_oid": head,
                    "commits": [head],
                    "summary": "Q01 demo feature",
                    "next_check_seq": len(checks) + 1,
                    "checks": checks,
                }
            },
        }
        (pdir / "done-status.json").write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
        return home, pdir, repo, head

    def test_full_batch_fingerprint_auto_resolve_publish_ready_and_no_fingerprint_guard(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(os.path.realpath(td))
            pw_dir = _make_fake_playwright_dir(base)
            fake_sb = _make_fake_sandbox_exec(base)
            fake_chrome = _make_fake_chrome(base)
            fake_claude = _make_fake_claude(base, mode="ok")
            port = _find_free_port()
            stop_marker = base / "stop.marker"

            # 軽量テスト HTTP サーバーを foreground 起動するコマンド
            start_cmd = f"python3 -m http.server {port} --bind 127.0.0.1"
            stop_cmd = f"echo stopped >> {stop_marker}"
            cfg = "\n".join([
                "BROWSER_CHECK=1",
                f'BROWSER_APP_URL="http://127.0.0.1:{port}"',
                'BROWSER_APP_BUILD_CMD="true"',
                "BROWSER_APP_READY_TIMEOUT=10",
                f'BROWSER_APP_START_CMD="{start_cmd}"',
                f'BROWSER_APP_STOP_CMD="{stop_cmd}"',
                f'BROWSER_CHECK_CHROME_PATH="{fake_chrome}"',
                f'BROWSER_CHECK_PLAYWRIGHT_DIR="{pw_dir}"',
            ])
            home, pdir, repo, head = self._setup_project(base, extra_config=cfg)
            env = dict(
                os.environ,
                AGENT_RELAY_HOME=str(home),
                AGENT_RELAY_SANDBOX_EXEC=str(fake_sb),
                CLAUDE_BIN=str(fake_claude),
            )

            # 1) FINGERPRINT_CMD 未設定（BUILD_CMD=true のみ）-> 自動解消抑止（ok_unverified_rev）
            r1 = subprocess.run(
                [str(RELAY), "demo", "done-status", "browser-check", "Q01"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertIn("ok_unverified_rev", r1.stdout)
            ledger1 = json.loads((pdir / "done-status.json").read_text(encoding="utf-8"))
            c1 = ledger1["items"]["Q01"]["checks"][0]
            self.assertEqual(c1["state"], "open")
            self.assertEqual(c1["evidence"]["verdict"], "ok_unverified_rev")
            self.assertEqual(len(c1["evidence"]["screenshots"]), 1)
            self.assertTrue(stop_marker.is_file())
            self.assertFalse(BC_MOD.is_port_open("127.0.0.1", port))

            # 2) FINGERPRINT_CMD を設定（環境変数上書き）-> 自動 resolved（PUBLISH 残りのため publish_pending）& PUBLISH publish_ready 昇格
            env_fp = dict(env, BROWSER_APP_FINGERPRINT_CMD="echo build-v1-$APP_REVISION")
            r2 = subprocess.run(
                [str(RELAY), "demo", "done-status", "browser-check", "Q01"],
                env=env_fp,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("現在：publish_pending", r2.stdout)
            ledger2 = json.loads((pdir / "done-status.json").read_text(encoding="utf-8"))
            c1_after = ledger2["items"]["Q01"]["checks"][0]
            self.assertEqual(c1_after["state"], "resolved")
            self.assertEqual(c1_after["resolved_by"], "browser_check")
            self.assertEqual(c1_after["evidence"]["verdict"], "ok")
            self.assertTrue(c1_after["evidence"]["app_build_fingerprint"].startswith("fp:"))

            # PUBLISH: viewer が publish_ready になっており、消化すると完全 done へ昇格
            r_pub = subprocess.run(
                [str(RELAY), "demo", "done-status", "resolve-publish", "viewer", "--dry-run"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertEqual(r_pub.returncode, 0, r_pub.stderr)
            self.assertIn("公開可能（対象 1件）：Q01", r_pub.stdout)
            r_pub_do = subprocess.run(
                [str(RELAY), "demo", "done-status", "resolve-publish", "viewer", "--note", "公開済"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertEqual(r_pub_do.returncode, 0, r_pub_do.stderr)
            ledger3 = json.loads((pdir / "done-status.json").read_text(encoding="utf-8"))
            self.assertEqual(dsv.derive_status(ledger3["items"]["Q01"]), "done")

            # browser-check-usage.tsv が記録されている
            self.assertTrue((pdir / "browser-check-usage.tsv").is_file())

            # ダッシュボードビルド＋recent_browser_checks＋PROJECT_NAME 埋込み確認
            subprocess.run(
                [sys.executable, str(ROOT / "dashboard" / "build.py"), "demo"],
                env=env,
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            html_txt = (pdir / "dashboard.html").read_text(encoding="utf-8")
            self.assertIn('const PROJECT_NAME = "demo";', html_txt)
            self.assertIn("ds-browser-history", html_txt)
            self.assertIn("data-shot-file=", html_txt)

    def test_reuse_running_never_runs_lifecycle_cmds_and_blocks_auto_resolve(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(os.path.realpath(td))
            pw_dir = _make_fake_playwright_dir(base)
            fake_sb = _make_fake_sandbox_exec(base)
            fake_chrome = _make_fake_chrome(base)
            fake_claude = _make_fake_claude(base, mode="ok")
            lifecycle_marker = base / "lifecycle.touched"

            # 事前に既存サーバーを別スレッドで立てておく
            srv = dash_serve.ThreadingHTTPServer(("127.0.0.1", 0), dash_serve.make_handler(str(base)))
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                cfg = "\n".join([
                    "BROWSER_CHECK=1",
                    f'BROWSER_APP_URL="http://127.0.0.1:{port}"',
                    "BROWSER_APP_READY_TIMEOUT=10",
                    f'BROWSER_APP_BUILD_CMD="echo b >> {lifecycle_marker}"',
                    f'BROWSER_APP_FINGERPRINT_CMD="echo f >> {lifecycle_marker}; echo v1"',
                    f'BROWSER_APP_START_CMD="echo s >> {lifecycle_marker}"',
                    f'BROWSER_APP_STOP_CMD="echo st >> {lifecycle_marker}"',
                    f'BROWSER_CHECK_CHROME_PATH="{fake_chrome}"',
                    f'BROWSER_CHECK_PLAYWRIGHT_DIR="{pw_dir}"',
                ])
                home, pdir, _, _ = self._setup_project(base, extra_config=cfg, include_publish=False)
                env = dict(
                    os.environ,
                    AGENT_RELAY_HOME=str(home),
                    AGENT_RELAY_SANDBOX_EXEC=str(fake_sb),
                    CLAUDE_BIN=str(fake_claude),
                )
                r = subprocess.run(
                    [str(RELAY), "demo", "done-status", "browser-check", "Q01", "--reuse-running"],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertFalse(lifecycle_marker.exists())
                ledger = json.loads((pdir / "done-status.json").read_text(encoding="utf-8"))
                c1 = ledger["items"]["Q01"]["checks"][0]
                self.assertEqual(c1["state"], "open")
                self.assertEqual(c1["evidence"]["verdict"], "ok_unverified_rev")
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=3)

    def test_auto_resolve_cascades_to_linked_parent_item(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(os.path.realpath(td))
            pw_dir = _make_fake_playwright_dir(base)
            fake_sb = _make_fake_sandbox_exec(base)
            fake_chrome = _make_fake_chrome(base)
            fake_claude = _make_fake_claude(base, mode="ok")
            port = _find_free_port()
            cfg = "\n".join([
                "BROWSER_CHECK=1",
                f'BROWSER_APP_URL="http://127.0.0.1:{port}"',
                "BROWSER_APP_READY_TIMEOUT=10",
                'BROWSER_APP_FINGERPRINT_CMD="echo fp-cascade"',
                f'BROWSER_APP_START_CMD="python3 -m http.server {port} --bind 127.0.0.1"',
                f'BROWSER_CHECK_CHROME_PATH="{fake_chrome}"',
                f'BROWSER_CHECK_PLAYWRIGHT_DIR="{pw_dir}"',
            ])
            home, pdir, _, head = self._setup_project(base, extra_config=cfg, include_publish=False)
            ledger = json.loads((pdir / "done-status.json").read_text(encoding="utf-8"))
            ledger["items"]["Q00"] = {
                "origin": "finish",
                "completion_id": "cid-0",
                "finished_at": "2026-12-27 09:00:00",
                "base_oid": head,
                "head_oid": head,
                "commits": [head],
                "summary": "Q00 parent item",
                "next_check_seq": 2,
                "checks": [{
                    "id": "C1",
                    "fingerprint": "parent:fp",
                    "completion_id": "cid-0",
                    "kind": "manual_check",
                    "source": "state:CHECK",
                    "hearing_ids": [],
                    "text": "CHECK: Q01 で別対処待ち",
                    "state": "linked",
                    "linked_item": "Q01",
                    "note": "",
                    "created_at": "2026-12-27 09:00:00",
                    "resolved_at": None,
                    "resolved_by": None,
                }],
            }
            (pdir / "done-status.json").write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
            env = dict(
                os.environ,
                AGENT_RELAY_HOME=str(home),
                AGENT_RELAY_SANDBOX_EXEC=str(fake_sb),
                CLAUDE_BIN=str(fake_claude),
            )
            r = subprocess.run(
                [str(RELAY), "demo", "done-status", "browser-check", "Q01"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("連鎖解消：Q00:C1", r.stdout)
            ledger_after = json.loads((pdir / "done-status.json").read_text(encoding="utf-8"))
            self.assertEqual(ledger_after["items"]["Q00"]["checks"][0]["state"], "resolved")
            self.assertEqual(ledger_after["items"]["Q00"]["checks"][0]["resolved_by"], "Q01")

    def test_batch_isolation_across_multiple_checks_and_stop_cmd_ownership(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(os.path.realpath(td))
            pw_dir = _make_fake_playwright_dir(base)
            fake_sb = _make_fake_sandbox_exec(base)
            fake_chrome = _make_fake_chrome(base)
            fake_claude = _make_fake_claude(base, mode="second_no_action")
            port = _find_free_port()
            stop_marker = base / "stop.count"
            ctr_file = base / "claude.ctr"

            cfg = "\n".join([
                "BROWSER_CHECK=1",
                f'BROWSER_APP_URL="http://127.0.0.1:{port}"',
                'BROWSER_APP_BUILD_CMD="false"',
                "BROWSER_APP_READY_TIMEOUT=10",
                f'BROWSER_APP_FINGERPRINT_CMD="echo v1"',
                f'BROWSER_APP_START_CMD="python3 -m http.server {port} --bind 127.0.0.1"',
                f'BROWSER_APP_STOP_CMD="echo x >> {stop_marker}"',
                f'BROWSER_CHECK_CHROME_PATH="{fake_chrome}"',
                f'BROWSER_CHECK_PLAYWRIGHT_DIR="{pw_dir}"',
            ])
            home, pdir, repo, head = self._setup_project(base, extra_config=cfg, include_publish=False)
            # Q02 も追加
            ledger = json.loads((pdir / "done-status.json").read_text(encoding="utf-8"))
            ledger["items"]["Q02"] = {
                "origin": "finish",
                "completion_id": "cid-2",
                "finished_at": "2026-12-27 10:05:00",
                "base_oid": head,
                "head_oid": head,
                "commits": [head],
                "summary": "Q02 second feature",
                "next_check_seq": 2,
                "checks": [{
                    "id": "C1",
                    "fingerprint": "state_prefix:CHECK:demo2",
                    "completion_id": "cid-2",
                    "kind": "manual_check",
                    "source": "state:CHECK",
                    "hearing_ids": [],
                    "text": "CHECK: 2件目の確認",
                    "state": "open",
                    "linked_item": None,
                    "note": "",
                    "created_at": "2026-12-27 10:05:00",
                    "resolved_at": None,
                    "resolved_by": None,
                }],
            }
            (pdir / "done-status.json").write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")

            env = dict(
                os.environ,
                AGENT_RELAY_HOME=str(home),
                AGENT_RELAY_SANDBOX_EXEC=str(fake_sb),
                CLAUDE_BIN=str(fake_claude),
                FAKE_CLAUDE_COUNTER_FILE=str(ctr_file),
            )

            # 1) BUILD_CMD=false 失敗時は STOP_CMD を絶対に実行しない
            r_fail = subprocess.run(
                [str(RELAY), "demo", "done-status", "browser-check", "--all"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertNotEqual(r_fail.returncode, 0)
            self.assertFalse(stop_marker.exists())

            # 2) 環境変数 BROWSER_APP_BUILD_CMD=""（存在フラグ復元テストも兼ねる）で --all 2件連続実行
            #    1 件目（Q02）は操作＋スクショ＋Read あり -> resolved
            #    2 件目（Q01）は操作なし -> 先行の証跡が混入せず unclear のまま open！
            env_empty_build = dict(env, BROWSER_APP_BUILD_CMD="")
            r_all = subprocess.run(
                [str(RELAY), "demo", "done-status", "browser-check", "--all"],
                env=env_empty_build,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.assertEqual(r_all.returncode, 0, r_all.stderr)
            ledger_after = json.loads((pdir / "done-status.json").read_text(encoding="utf-8"))
            self.assertEqual(ledger_after["items"]["Q02"]["checks"][0]["state"], "resolved")
            self.assertEqual(ledger_after["items"]["Q01"]["checks"][0]["state"], "open")
            self.assertEqual(ledger_after["items"]["Q01"]["checks"][0]["evidence"]["verdict"], "unclear")
            # STOP_CMD はバッチ終了時に 1 回だけ実行
            self.assertEqual(len(stop_marker.read_text(encoding="utf-8").splitlines()), 1)

    def test_needs_fix_adds_browser_bug_and_subsequent_ok_resolves_both(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(os.path.realpath(td))
            pw_dir = _make_fake_playwright_dir(base)
            fake_sb = _make_fake_sandbox_exec(base)
            fake_chrome = _make_fake_chrome(base)
            fake_claude = _make_fake_claude(base, mode="needs_fix")
            port = _find_free_port()
            cfg = "\n".join([
                "BROWSER_CHECK=1",
                f'BROWSER_APP_URL="http://127.0.0.1:{port}"',
                "BROWSER_APP_READY_TIMEOUT=10",
                'BROWSER_APP_FINGERPRINT_CMD="echo v1"',
                f'BROWSER_APP_START_CMD="python3 -m http.server {port} --bind 127.0.0.1"',
                f'BROWSER_CHECK_CHROME_PATH="{fake_chrome}"',
                f'BROWSER_CHECK_PLAYWRIGHT_DIR="{pw_dir}"',
            ])
            home, pdir, repo, head = self._setup_project(base, extra_config=cfg, include_publish=False)
            env = dict(
                os.environ,
                AGENT_RELAY_HOME=str(home),
                AGENT_RELAY_SANDBOX_EXEC=str(fake_sb),
                CLAUDE_BIN=str(fake_claude),
            )

            # 1) needs_fix -> browser_bug 追加、C1 は open 維持＋open 証跡描画
            r1 = subprocess.run([str(RELAY), "demo", "done-status", "browser-check", "Q01"], env=env, capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            ledger1 = json.loads((pdir / "done-status.json").read_text(encoding="utf-8"))
            checks1 = ledger1["items"]["Q01"]["checks"]
            self.assertEqual(checks1[0]["state"], "open")
            self.assertEqual(checks1[0]["evidence"]["verdict"], "needs_fix")
            self.assertTrue(any(c["kind"] == "browser_bug" and c["source"] == "browser_check:C1" for c in checks1))

            # 2) 同一リビジョン・同一シナリオで再実行 -> --force なしでスキップ
            r_skip = subprocess.run([str(RELAY), "demo", "done-status", "browser-check", "Q01"], env=env, capture_output=True, text=True)
            self.assertEqual(r_skip.returncode, 0, r_skip.stderr)
            self.assertIn("スキップ", r_skip.stdout)

            # 3) --force で再実行し ok -> C1 と過去 browser_bug の双方が自動 resolved
            env_ok = dict(env, FAKE_CLAUDE_MODE="ok")
            r2 = subprocess.run([str(RELAY), "demo", "done-status", "browser-check", "Q01", "--force"], env=env_ok, capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            ledger2 = json.loads((pdir / "done-status.json").read_text(encoding="utf-8"))
            for c in ledger2["items"]["Q01"]["checks"]:
                self.assertEqual(c["state"], "resolved")
                self.assertEqual(c["resolved_by"], "browser_check")

    def test_dirfd_staging_symlink_rejection_and_cas_checks(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(os.path.realpath(td))
            home, pdir, repo, head = self._setup_project(base, include_publish=False)

            # 1) .staging が symlink に差し替えられていたら dirfd 検証で即拒否
            bc_dir = pdir / "intents" / "browser-checks"
            bc_dir.mkdir(parents=True, exist_ok=True)
            evil_dir = base / "evil"
            evil_dir.mkdir()
            (bc_dir / ".staging").symlink_to(evil_dir)

            run_id = "20261227T111000Z-a1b2c3d4"
            r_sym = subprocess.run(
                [
                    str(DONE_BIN), "apply-browser-check", str(pdir), str(repo), "Q01", "C1", run_id,
                    "--expected-completion-id", "cid-1",
                    "--expected-check-kind", "manual_check",
                    "--expected-check-source", "state:CHECK",
                    "--expected-check-fingerprint", "state_prefix:CHECK:demo1",
                    "--expected-scenario-hash", "0" * 32,
                    "--expected-app-revision", head,
                    "--expected-app-build-fingerprint", "fp:1234",
                    "--allow-auto-resolve",
                    "--report-filename", f"Q01.C1.{run_id}.json",
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r_sym.returncode, 0)

            # 2) 不正 run_id 拒否
            r_bad_id = subprocess.run(
                [
                    str(DONE_BIN), "apply-browser-check", str(pdir), str(repo), "Q01", "C1", "../evil",
                    "--expected-check-kind", "manual_check",
                    "--expected-check-source", "state:CHECK",
                    "--expected-check-fingerprint", "state_prefix:CHECK:demo1",
                    "--expected-scenario-hash", "0" * 32,
                    "--report-filename", "Q01.C1.../evil.json",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_bad_id.returncode, 2)

            # 3) browser-context.md 変更による scenario_hash CAS 拒否
            #    正常な .staging を作り直してテスト
            os.replace(str(bc_dir / ".staging"), str(base / "moved-symlink"))
            cmsg = BC_MOD.get_commit_msg_bytes(repo, head)
            shash = dsv.compute_scenario_hash(
                check_id="C1",
                check_kind="manual_check",
                check_source="state:CHECK",
                check_fingerprint="state_prefix:CHECK:demo1",
                check_text="CHECK: 保存ボタンの動作と見た目を確認",
                item_head_oid=head.encode("utf-8"),
                commit_msg_bytes=cmsg,
                summary="Q01 demo feature",
                intent_bytes=None,
                context_bytes=None,
                app_revision=head.encode("utf-8"),
                app_build_fingerprint=b"fp:abcd",
            )
            shots, rep_name, st_err = BC_MOD.stage_artifacts_lock_free(
                pdir, "Q01", "C1", run_id,
                {"verdict": "ok", "summary": "ok", "findings": []},
                [],
            )
            self.assertEqual(st_err, "")
            # 反映直前に browser-context.md を追加 -> CAS 拒否！
            (pdir / "browser-context.md").write_text("# changed\n", encoding="utf-8")
            r_cas = subprocess.run(
                [
                    str(DONE_BIN), "apply-browser-check", str(pdir), str(repo), "Q01", "C1", run_id,
                    "--expected-completion-id", "cid-1",
                    "--expected-check-kind", "manual_check",
                    "--expected-check-source", "state:CHECK",
                    "--expected-check-fingerprint", "state_prefix:CHECK:demo1",
                    "--expected-scenario-hash", shash,
                    "--expected-app-revision", head,
                    "--expected-app-build-fingerprint", "fp:abcd",
                    "--allow-auto-resolve",
                    "--report-filename", rep_name,
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r_cas.returncode, 0)
            self.assertIn("scenario_hash", r_cas.stderr)

    def test_browser_context_cli_lifecycle(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(os.path.realpath(td))
            home, pdir, _, _ = self._setup_project(base)
            env = dict(os.environ, AGENT_RELAY_HOME=str(home))

            r_tpl = subprocess.run([str(RELAY), "demo", "browser-context", "template"], env=env, capture_output=True, text=True)
            self.assertEqual(r_tpl.returncode, 0)
            self.assertIn("EXPECT_4XX", r_tpl.stdout)

            r_set = subprocess.run(
                [str(RELAY), "demo", "browser-context", "set"],
                input="# Demo Context\n- /items\n",
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_set.returncode, 0, r_set.stderr)
            r_show = subprocess.run([str(RELAY), "demo", "browser-context", "show"], env=env, capture_output=True, text=True)
            self.assertEqual(r_show.returncode, 0)
            self.assertIn("/items", r_show.stdout)

            r_rm = subprocess.run([str(RELAY), "demo", "browser-context", "remove"], env=env, capture_output=True, text=True)
            self.assertEqual(r_rm.returncode, 0, r_rm.stderr)
            self.assertFalse((pdir / "browser-context.md").exists())

            # 引数なし done-status で shift 警告が出ないこと
            r_ds = subprocess.run([str(RELAY), "demo", "done-status"], env=env, capture_output=True, text=True)
            self.assertEqual(r_ds.returncode, 0)
            self.assertNotIn("shift", r_ds.stderr)

    def test_legacy_publish_manual_check_is_excluded_from_targets_and_apply(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(os.path.realpath(td))
            home, pdir, repo, head = self._setup_project(base, include_publish=False)
            ledger = json.loads((pdir / "done-status.json").read_text(encoding="utf-8"))
            # Step 1 互換形式：kind="manual_check" だが source="state:PUBLISH"
            ledger["items"]["Q01"]["checks"].insert(0, {
                "id": "C0",
                "fingerprint": "state_prefix:PUBLISH:legacy",
                "completion_id": "cid-1",
                "kind": "manual_check",
                "source": "state:PUBLISH",
                "hearing_ids": [],
                "text": "PUBLISH: viewer",
                "state": "open",
                "linked_item": None,
                "note": "",
                "created_at": "2026-12-27 09:00:00",
                "resolved_at": None,
                "resolved_by": None,
            })
            (pdir / "done-status.json").write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")

            targets, err = BC_MOD.select_targets(pdir, "Q01", "", False, 0)
            self.assertEqual(err, "")
            self.assertEqual([c["id"] for _, _, c in targets], ["C1"])

            # apply-browser-check 直接呼出しでも運用タスクを拒否
            run_id = "20261227T111500Z-11223344"
            _, rep_name, st_err = BC_MOD.stage_artifacts_lock_free(
                pdir, "Q01", "C0", run_id,
                {"verdict": "ok", "summary": "ok", "findings": []},
                [],
            )
            self.assertEqual(st_err, "")
            r_rej = subprocess.run(
                [
                    str(DONE_BIN), "apply-browser-check", str(pdir), str(repo), "Q01", "C0", run_id,
                    "--expected-completion-id", "cid-1",
                    "--expected-check-kind", "manual_check",
                    "--expected-check-source", "state:PUBLISH",
                    "--expected-check-fingerprint", "state_prefix:PUBLISH:legacy",
                    "--expected-scenario-hash", "0" * 32,
                    "--expected-app-revision", head,
                    "--expected-app-build-fingerprint", "fp:1234",
                    "--allow-auto-resolve",
                    "--report-filename", rep_name,
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r_rej.returncode, 0)
            self.assertIn("運用タスク", r_rej.stderr)

    def test_serve_host_validation_and_single_fd_png_endpoint(self):
        # 1) Host テーブルテスト（IPv4 & IPv6）
        allowed_v4 = dash_serve.build_allowed_hosts(18790, is_ipv6=False)
        allowed_v6 = dash_serve.build_allowed_hosts(18790, is_ipv6=True)
        for hdrs, expected in [
            (["127.0.0.1:18790"], True),
            (["localhost:18790"], True),
            (["LOCALHOST:18790"], True),
            ([], False),
            (["localhost:18790", "127.0.0.1:18790"], False),
            (["localhost.:18790"], False),
            (["127.0.0.1:18791"], False),
            (["evil.example:18790"], False),
            (["[::1]:18790"], False),
        ]:
            self.assertEqual(dash_serve.is_allowed_host_headers(hdrs, allowed_v4), expected, f"v4 {hdrs}")
        for hdrs, expected in [
            (["[::1]:18790"], True),
            (["localhost:18790"], True),
            (["127.0.0.1:18790"], False),
            (["[::1]:18791"], False),
        ]:
            self.assertEqual(dash_serve.is_allowed_host_headers(hdrs, allowed_v6), expected, f"v6 {hdrs}")

        # 2) 単一 fd PNG 配信と各種拒否テスト
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(os.path.realpath(td))
            home, pdir, _, _ = self._setup_project(base)
            bc_dir = pdir / "intents" / "browser-checks"
            bc_dir.mkdir(parents=True, exist_ok=True)
            valid_name = "Q01.C1.20261227T111000Z-a1b2c3d4-1.png"
            png_bytes = _make_tiny_png(b"serve")
            (bc_dir / valid_name).write_bytes(png_bytes)

            # symlink ファイル
            sym_name = "Q01.C1.20261227T111000Z-a1b2c3d4-2.png"
            outside = base / "secret.png"
            outside.write_bytes(png_bytes)
            (bc_dir / sym_name).symlink_to(outside)

            # 非 PNG
            non_png_name = "Q01.C1.20261227T111000Z-a1b2c3d4-3.png"
            (bc_dir / non_png_name).write_bytes(b"<html>not png</html>")

            # 2 MiB 超
            big_name = "Q01.C1.20261227T111000Z-a1b2c3d4-4.png"
            (bc_dir / big_name).write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * (2 * 1024 * 1024))

            norm_home = os.path.realpath(str(home))
            code, ctype, body, _ = dash_serve.dispatch_request(norm_home, "GET", f"/project/demo/evidence/{valid_name}")
            self.assertEqual(code, 200)
            self.assertEqual(ctype, "image/png")
            self.assertEqual(body, png_bytes)

            # HEAD も 200（純粋読取）
            code_h, ctype_h, _, _ = dash_serve.dispatch_request(norm_home, "HEAD", f"/project/demo/evidence/{valid_name}")
            self.assertEqual(code_h, 200)
            self.assertEqual(ctype_h, "image/png")

            # 各種拒否
            for bad_url, exp_code in [
                (f"/project/demo/evidence/{sym_name}", 403),
                (f"/project/demo/evidence/{non_png_name}", 403),
                (f"/project/demo/evidence/{big_name}", 403),
                ("/project/demo/evidence/bad.png", 400),
                ("/project/demo/evidence/a%2fb.png", 400),
                ("/project/demo/evidence/a%5cb.png", 400),
                ("/project/demo/evidence/..%2fsecret.png", 400),
                ("/project/demo/evidence/Q01.C1.20261227T111000Z-00000000-1.png", 404),
            ]:
                c, _, _, _ = dash_serve.dispatch_request(norm_home, "GET", bad_url)
                self.assertEqual(c, exp_code, bad_url)

            # 実ソケット経由で Host 拒否（403）＆正規 PNG ヘッダ（nosniff / no-store）確認
            try:
                server = dash_serve.create_server("127.0.0.1", 0, str(home))
            except PermissionError:
                return
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/project/demo/evidence/{valid_name}", timeout=5) as r:
                        self.assertEqual(r.status, 200)
                        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
                        self.assertEqual(r.headers.get("Cache-Control"), "no-store")
                        self.assertEqual(r.read(), png_bytes)
                except urllib.error.URLError as ex:
                    if isinstance(ex.reason, PermissionError):
                        return
                    raise

                # 不正 Host -> 403
                bad_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/project/demo/evidence/{valid_name}",
                    headers={"Host": "evil.example:18790"},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_req, timeout=5)
                self.assertEqual(ctx.exception.code, 403)
            finally:
                server.shutdown()
                server.server_close()
                t.join(timeout=3)

    def test_real_macos_seatbelt_profiles_when_available(self):
        """外側 sandbox のない実 macOS 環境で chrome.sb / claude.sb の隔離を実プロセスで検証する。"""
        if not _can_run_seatbelt():
            self.skipTest("nested sandbox-exec unavailable inside outer sandbox")
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(os.path.realpath(td))
            claude_td = base / "claude_td"
            mcp_td = base / "mcp_td"
            shots_td = base / "shots_td"
            repo = base / "repo"
            rdir = base / "rdir"
            for d in (claude_td, mcp_td, shots_td, repo, rdir):
                d.mkdir(mode=0o700)
            (mcp_td / "mcp.token").write_text("secret-token\n", encoding="utf-8")
            (mcp_td / "events.json").write_text("{}\n", encoding="utf-8")
            (shots_td / "01-shot.png").write_bytes(_make_tiny_png(b"sb"))
            (repo / "secret.txt").write_text("repo-secret\n", encoding="utf-8")

            claude_sb = claude_td / "claude.sb"
            claude_sb.write_text(
                BC_MOD.build_claude_seatbelt(str(claude_td), str(mcp_td), str(shots_td), str(repo), str(rdir)),
                encoding="utf-8",
            )
            chrome_sb = mcp_td / "chrome.sb"
            chrome_sb.write_text(
                BC_MOD.build_chrome_seatbelt(str(mcp_td), str(shots_td), BC_MOD._darwin_user_temp_dir(), str(repo), str(rdir)),
                encoding="utf-8",
            )

            # claude.sb: shots 読取 OK / mcp.token 読取拒否 / shots 書込拒否 / repo 読取拒否
            probe_claude = (
                "import pathlib, sys\n"
                "shots, mcp, repo = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])\n"
                "assert (shots / '01-shot.png').read_bytes().startswith(b'\\x89PNG')\n"
                "for p in (mcp / 'mcp.token', mcp / 'events.json', repo / 'secret.txt'):\n"
                "  try:\n"
                "    p.read_bytes(); sys.exit(10)\n"
                "  except PermissionError:\n"
                "    pass\n"
                "try:\n"
                "  (shots / 'hack.txt').write_text('x'); sys.exit(11)\n"
                "except PermissionError:\n"
                "  pass\n"
                "print('CLAUDE_SB_OK')\n"
            )
            r1 = subprocess.run(
                ["/usr/bin/sandbox-exec", "-f", str(claude_sb), sys.executable, "-c", probe_claude, str(shots_td), str(mcp_td), str(repo)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertIn("CLAUDE_SB_OK", r1.stdout)

            # chrome.sb: repo 読取拒否 / shots 書込 OK / 外部ネットワーク拒否
            probe_chrome = (
                "import pathlib, socket, sys\n"
                "shots, repo = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])\n"
                "(shots / 'out.png').write_bytes(b'ok')\n"
                "try:\n"
                "  (repo / 'secret.txt').read_bytes(); sys.exit(20)\n"
                "except PermissionError:\n"
                "  pass\n"
                "try:\n"
                "  s = socket.create_connection(('93.184.216.34', 80), timeout=2); s.close(); sys.exit(21)\n"
                "except OSError:\n"
                "  pass\n"
                "print('CHROME_SB_OK')\n"
            )
            r2 = subprocess.run(
                ["/usr/bin/sandbox-exec", "-f", str(chrome_sb), sys.executable, "-c", probe_chrome, str(shots_td), str(repo)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("CHROME_SB_OK", r2.stdout)


if __name__ == "__main__":
    unittest.main()
