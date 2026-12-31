#!/usr/bin/env python3
"""agent-relay 全案件ダッシュボード用の読み取り専用ローカル HTTP サーバー（Python 3.9 互換）。

使い方：
    python3 dashboard/serve.py --host 127.0.0.1 --port 18790 --home ~/.agent-relay

機能（読み取り専用・127.0.0.1 バインド）：
  GET /                              … 全案件の稼働状態・残件・受信箱・各ダッシュボードへの一覧
  GET /api/projects                  … 全案件のスナップショット JSON
  GET /project/<案件>/dashboard.html … 案件ダッシュボード HTML（未生成時は簡易状態ページ・書き込みなし）
  GET /project/<案件>/dashboard-now.js … リアルタイム状態 JS（now.py の最新スナップショット）
"""
import argparse
import datetime
import errno
import html
import http.server
import json
import os
import pathlib
import re
import socket
import socketserver
import stat
import sys
import urllib.parse

HERE = os.path.dirname(os.path.realpath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import now as relay_now  # noqa: E402
import done_status_view  # noqa: E402
import favicon  # noqa: E402
import queue_advice  # noqa: E402
import queue_events  # noqa: E402

e = html.escape
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18790
EVIDENCE_FILENAME_RE = re.compile(r"^Q\d+\.C\d+\.20\d{6}T\d{6}Z-[0-9a-f]{8}-\d+\.png$")
MAX_EVIDENCE_BYTES = 2 * 1024 * 1024
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_BAD_RAW_PATH_RE = re.compile(r"(?:%2f|%5c|\x00)", re.IGNORECASE)


def build_allowed_hosts(port, is_ipv6=False):
    p = int(port)
    if is_ipv6:
        return frozenset({f"localhost:{p}", f"[::1]:{p}"})
    return frozenset({f"localhost:{p}", f"127.0.0.1:{p}"})


def is_allowed_host_headers(host_headers, allowed_hosts):
    if not host_headers or len(host_headers) != 1:
        return False
    raw = str(host_headers[0])
    if not raw or any(ch in raw for ch in ("\r", "\n", "\t", " ", "\x00")):
        return False
    # 末尾ドット（localhost.:port 等）を拒否
    host_only = raw.rsplit(":", 1)[0] if (":" in raw and not raw.endswith("]")) else raw
    if host_only.endswith("."):
        return False
    norm = raw.lower()
    return norm in allowed_hosts


def _read_evidence_png(pdir, filename):
    """<DIR> -> intents -> browser-checks -> <filename> を単一 fd（O_NOFOLLOW）で読み取り検証する。
    返り値: (status_code, content_type, body_bytes)"""
    if not EVIDENCE_FILENAME_RE.match(filename):
        return 400, "text/plain; charset=utf-8", b"bad evidence filename\n"
    dir_flags = os.O_RDONLY | os.O_DIRECTORY
    file_flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        dir_flags |= os.O_NOFOLLOW
        file_flags |= os.O_NOFOLLOW

    pdir_fd = -1
    intents_fd = -1
    bc_fd = -1
    file_fd = -1
    try:
        pdir_fd = os.open(os.path.realpath(pdir), dir_flags)
        intents_fd = os.open("intents", dir_flags, dir_fd=pdir_fd)
        bc_fd = os.open("browser-checks", dir_flags, dir_fd=intents_fd)
        file_fd = os.open(filename, file_flags, dir_fd=bc_fd)
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            return 403, "text/plain; charset=utf-8", b"forbidden\n"
        if st.st_size <= 0 or st.st_size > MAX_EVIDENCE_BYTES:
            return 403, "text/plain; charset=utf-8", b"evidence size invalid\n"
        chunks = []
        total = 0
        while True:
            chunk = os.read(file_fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_EVIDENCE_BYTES:
                return 403, "text/plain; charset=utf-8", b"evidence size exceeded\n"
            chunks.append(chunk)
        data = b"".join(chunks)
        if not data.startswith(PNG_MAGIC):
            return 403, "text/plain; charset=utf-8", b"invalid png\n"
        return 200, "image/png", data
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return 404, "text/plain; charset=utf-8", b"evidence not found\n"
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EACCES, errno.EPERM):
            return 403, "text/plain; charset=utf-8", b"forbidden\n"
        return 404, "text/plain; charset=utf-8", b"evidence not found\n"
    finally:
        for fd in (file_fd, bc_fd, intents_fd, pdir_fd):
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass


def is_valid_project_name(name):
    if not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name or "\x00" in name or "\n" in name or "\r" in name:
        return False
    if name.startswith(".") or name.startswith("-"):
        return False
    return True


def resolve_project_dir(home_dir, name):
    if not is_valid_project_name(name):
        return None
    norm_home = os.path.realpath(home_dir)
    cand = os.path.realpath(os.path.join(norm_home, name))
    if os.path.dirname(cand) != norm_home:
        return None
    if not os.path.isfile(os.path.join(cand, "config")):
        return None
    return cand


def list_projects(home_dir):
    norm_home = os.path.realpath(home_dir)
    if not os.path.isdir(norm_home):
        return []
    out = []
    for entry in sorted(os.listdir(norm_home)):
        pdir = resolve_project_dir(norm_home, entry)
        if not pdir:
            continue
        snap = relay_now.snapshot(pdir)
        title = entry
        dash_cfg_path = os.path.join(pdir, "dashboard.json")
        has_dash_cfg = os.path.isfile(dash_cfg_path)
        if has_dash_cfg:
            try:
                cfg = json.loads(pathlib.Path(dash_cfg_path).read_text(encoding="utf-8"))
                if isinstance(cfg, dict) and cfg.get("title"):
                    title = str(cfg["title"])
            except (OSError, ValueError):
                pass
        out.append({
            "name": entry,
            "title": title,
            "has_dashboard_json": has_dash_cfg,
            "has_dashboard_html": os.path.isfile(os.path.join(pdir, "dashboard.html")),
            "snapshot": snap,
        })
    return out


def status_badge_cls(st):
    if st in ("RUNNING", "DONE"):
        return "ok"
    if st in ("WAITING", "RECOVERING", "UNKNOWN"):
        return "mid"
    return "ng"


def render_index_html(home_dir):
    projects = list_projects(home_dir)
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for p in projects:
        s = p["snapshot"]
        st = s.get("status", "STOPPED")
        st_label = s.get("status_label", st)
        cls = status_badge_cls(st)
        href = f"/project/{urllib.parse.quote(p['name'], safe='')}/dashboard.html"
        stop_badge = (
            f' <span class="t mid">{e(s.get("stop_text") or "停止待ち")}</span>'
            f'<div class="sub">停止までに残っている項目：{e(s.get("stop_left") or "なし")}</div>'
            if s.get("stopping_in_progress") else ""
        )
        lanes_active = [
            f"L{l['n']}:{l['item']}（{l['tag']}）"
            for l in (s.get("lanes") or [])
            if l.get("item")
        ]
        lanes_text = " / ".join(lanes_active) if lanes_active else "空き"
        cond = s.get("condition") or "-"
        reason = s.get("stop_reason") or (s.get("wait_reason") or "")
        q_rem = len(s.get("queue_next") or [])
        q_stop = int(s.get("queue_stopped_count", 0) or 0)
        ds = s.get("done_status") or {}
        ds_sub = ""
        if ds.get("state") in ("invalid", "unsupported_schema"):
            ds_sub = f'<div class="sub">⛔ {e(ds.get("error") or "完了台帳エラー")}</div>'
        elif ds.get("summary_line"):
            ds_sub = f'<div class="sub">{e(ds["summary_line"])}</div>'
        inbox_desc = s.get("inbox_desc") or "未処理 0 件"
        upd = s.get("updated_at") or s.get("at") or "-"
        rows.append(
            f"<tr>"
            f'<td><a class="proj" href="{href}">{e(p["name"])}</a>'
            + (f'<div class="sub">{e(p["title"])}</div>' if p["title"] != p["name"] else "")
            + f"</td>"
            f'<td><span class="t {cls}">{e(st)}（{e(st_label)}）</span>{stop_badge}'
            + (f'<div class="sub">{e(reason)}</div>' if reason else "")
            + "".join(f'<div class="sub">⛔ {e(x)}</div>' for x in s.get("queue_diagnosis") or [])
            + "".join(f'<div class="sub">💡 {e(x)}</div>' for x in s.get("queue_advice") or [])
            + f"</td>"
            f"<td>{e(lanes_text)}</td>"
            f"<td>{e(cond)}</td>"
            f"<td>残り {q_rem} ／ 保留 {q_stop}{ds_sub}</td>"
            f"<td>{e(inbox_desc)}</td>"
            f"<td><small>{e(upd)}</small></td>"
            f"</tr>"
        )
    table_body = "".join(rows) if rows else '<tr><td colspan="7">案件が見つかりません</td></tr>'
    return f"""<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="30">
<title>Agent Relay Dashboard</title>
{favicon.link_tag()}
<style>
body{{font-family:-apple-system,"Hiragino Sans",sans-serif;margin:24px auto;max-width:1200px;color:#1f2328;background:#fff;padding:0 16px}}
h1{{font-size:22px;margin-bottom:4px}}
small{{color:#59636e}}
table{{border-collapse:collapse;width:100%;font-size:13px;margin-top:16px}}
th,td{{border-bottom:1px solid #eaeef2;padding:10px 8px;text-align:left;vertical-align:top}}
th{{background:#f6f8fa;font-weight:600}}
a.proj{{font-weight:600;color:#0969da;text-decoration:none}}
a.proj:hover{{text-decoration:underline}}
.sub{{font-size:12px;color:#59636e;margin-top:2px}}
.t{{padding:2px 8px;border-radius:10px;font-size:12px;white-space:nowrap;display:inline-block}}
.ok{{background:#dafbe1}} .mid{{background:#fff8c5}} .ng{{background:#ffebe9}} .out{{background:#eaeef2}}
</style></head><body>
<h1>Agent Relay Dashboard</h1>
<small>集計時点：{e(now_str)}（30秒ごとに自動更新・読み取り専用・HOME: {e(os.path.realpath(home_dir))}）</small>
<table>
<tr><th>案件</th><th>状態</th><th>レーン</th><th>実行条件</th><th>キュー</th><th>受信箱</th><th>最終更新</th></tr>
{table_body}
</table>
</body></html>"""


def render_fallback_project_html(name, snap, has_dashboard_json=False):
    st = snap.get("status", "STOPPED")
    st_label = snap.get("status_label", st)
    cls = status_badge_cls(st)
    note = "dashboard.html 未生成のため簡易表示（読み取り専用）" if has_dashboard_json else "dashboard.json 未設定のため簡易表示（読み取り専用）"
    lanes_html = "".join(
        f'<div class="c"><b>レーン{l["n"]}：{e(l.get("item") or "空き")}</b> '
        f'<span class="t out">{e(l.get("tag") or "")}</span></div>'
        for l in (snap.get("lanes") or [])
    )
    q_next = "".join(
        f"<li>{e(it.get('id') or '')} {e(it.get('body') or '')}</li>"
        for it in (snap.get("queue_next") or [])
    ) or "<li>なし</li>"
    q_stopped = "".join(
        f"<li>{e(it.get('id') or '')} {e(it.get('body') or '')}</li>"
        for it in (snap.get("queue_stopped") or [])
    ) or "<li>なし</li>"
    diag = "".join(f"<li>{e(x)}</li>" for x in snap.get("queue_diagnosis") or [])
    diag_html = f'<div class="c"><span class="t ng">⛔ キューの整合性の異常</span><ul>{diag}</ul></div>' if diag else ""
    diag_html += "".join(f'<p><span class="t mid">💡 {e(x)}</span></p>' for x in snap.get("queue_advice") or [])
    return f"""<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="30">
<title>{e(name)} — Agent Relay</title>
{favicon.link_tag(st)}
<style>
body{{font-family:-apple-system,"Hiragino Sans",sans-serif;margin:24px auto;max-width:960px;color:#1f2328;background:#fff;padding:0 16px}}
h1{{font-size:20px}} h2{{font-size:16px;margin-top:24px;border-bottom:1px solid #d0d7de;padding-bottom:4px}}
.c{{border:1px solid #d0d7de;border-radius:8px;padding:10px 14px;margin:8px 0}}
.t{{padding:2px 8px;border-radius:10px;font-size:12px}} .ok{{background:#dafbe1}} .mid{{background:#fff8c5}} .ng{{background:#ffebe9}} .out{{background:#eaeef2}} .excl{{background:#ddf4ff;color:#0969da}} .dep{{background:#fff1e5;color:#bc4c00}}
.ds-tasks{{border:1px solid #9cd0ff;background:#f0f7ff;border-radius:8px;padding:10px 14px;margin:10px 0 14px}}
.ds-tasks-head{{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:baseline;font-size:13px;margin-bottom:4px}}
.ds-tasks ul{{margin:4px 0 0;padding-left:18px}} .ds-tasks li{{margin:4px 0;line-height:1.55}}
.ds-task-row{{margin:4px 0 2px 6px;font-size:12px;line-height:1.6}}
.ds-requesters{{margin:8px 0 12px;border:1px solid #d0d7de;border-radius:8px;padding:8px 12px;background:#f6f8fa}}
.ds-requesters ul{{margin:6px 0 0;padding-left:18px}} .ds-requesters li{{margin:4px 0;font-size:12px;line-height:1.6}}
.ds-copy-btn{{font:inherit;font-size:11px;padding:1px 6px;border:1px solid #afb8c1;border-radius:4px;background:#fff;color:#1f2328;cursor:pointer;margin-left:4px}}
.ds-more-ids{{display:inline;margin:0}} .ds-more-ids>summary{{display:inline;cursor:pointer;color:#0969da;font-size:12px}}
.ds-list{{display:flex;flex-direction:column;gap:8px;margin-top:8px}}
.ds-card{{border:1px solid #d0d7de;border-radius:8px;padding:10px 14px;background:#fff;overflow-wrap:anywhere}}
.ds-card-head{{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 8px;margin-bottom:6px;font-size:13px}}
.ds-summary{{color:#59636e;font-size:12px}} .ds-checks{{margin:0;padding-left:18px}} .ds-checks li{{margin:4px 0;font-size:13px;line-height:1.55}}
.ds-cid{{color:#59636e;font-size:11px;margin-left:4px;background:#f6f8fa;padding:1px 4px;border-radius:4px}}
.ds-resolved{{opacity:.6}} .ds-resolved .ds-body{{text-decoration:line-through}}
.ds-ev{{margin-top:4px;padding:4px 8px;background:#f6f8fa;border-radius:6px;font-size:12px}}
.ds-shot-link{{margin-left:6px;color:#0969da;text-decoration:none;font-size:12px}} .ds-shot-link:hover{{text-decoration:underline}}
.ds-df{{margin:4px 0 2px;padding:6px 10px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;font-size:12px}}
.ds-df-row{{display:flex;gap:8px;margin:2px 0;line-height:1.5}}
.ds-df-row dt{{min-width:96px;color:#57606a;font-weight:600;flex-shrink:0}}
.ds-df-row dd{{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}}
.ds-subhead{{list-style:none;margin:8px 0 2px -18px;font-size:12px;font-weight:600;color:#57606a}}
.ds-unverified{{margin-top:12px;border:1px solid #d4a72c;border-radius:8px;padding:8px 12px;background:#fffbeb}}
.ds-unverified ul{{margin:6px 0 0;padding-left:18px}} .ds-unverified li{{margin:4px 0;font-size:12px;line-height:1.55}}
.ds-browser-history{{margin-top:12px;border:1px solid #d0d7de;border-radius:8px;padding:8px 12px;background:#f6f8fa}}
.ds-browser-history ul{{margin:6px 0 0;padding-left:18px}} .ds-browser-history li{{margin:4px 0;font-size:12px;line-height:1.55}}
.queue-history{{overflow-wrap:anywhere}}
@media (min-width:800px){{.queue-history{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:20px}}}}
small{{color:#59636e}} a{{color:#0969da}} details{{margin:6px 0;overflow-wrap:anywhere}} details>summary{{cursor:pointer;font-size:13px}} details.fold-more>summary::after{{content:"も出す"}} details.fold-more[open]>summary::after{{content:"を閉じる"}} details.fold-more>ul{{margin-top:4px}} details.fold-more>details{{margin-left:14px}}
</style></head><body>
<p><a href="/">← 全案件一覧へ戻る</a></p>
<h1>{e(name)}</h1>
<p><small>集計時点：{e(snap.get("at") or "-")}（{e(note)}）</small></p>
<p>状態：<span class="t {cls}">{e(st)}（{e(st_label)}）</span>
{(' — ' + e(snap.get('stop_reason'))) if snap.get('stop_reason') else ''}
{(' — ' + e(snap.get('stop_text')) + '（残っている項目：' + e(snap.get('stop_left')) + '）') if snap.get('stop_text') else ''}</p>
<p><small>{"いまの" if st in ("RUNNING", "WAITING", "RECOVERING") else "前回の"}実行条件：{e(snap.get("condition") or "-")} ／ 受信箱：{e(snap.get("inbox_desc") or "-")}</small></p>
{diag_html}<h2>レーン</h2>{lanes_html}
<div class="queue-history">
<section><h2>キューの最近の変化</h2>{queue_events.html_of(snap["queue_events"]) if snap.get("queue_events") else ""}</section>
<section><h2>キューの調整</h2>{queue_advice.html_of(snap["queue_advice_panel"]) if snap.get("queue_advice_panel") else ""}</section>
</div>
<h2>次にやる</h2><ol>{q_next}</ol>
<h2>止めたもの（人が見る）</h2><ul>{q_stopped}</ul>
<section><h2>仮完了・要確認</h2>{done_status_view.html_of(snap["done_status"], evidence_url_prefix=f"/project/{urllib.parse.quote(name, safe='')}/evidence/") if snap.get("done_status") else ""}</section>
</body></html>"""


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class ThreadingHTTPServerV6(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def dispatch_request(norm_home, method, raw_path):
    """(status_code, content_type, body_bytes, extra_headers) を返す。"""
    if method not in ("GET", "HEAD"):
        return 405, "text/plain; charset=utf-8", b"method not allowed\n", {"Allow": "GET, HEAD"}

    parsed = urllib.parse.urlsplit(raw_path)
    path = parsed.path
    if _BAD_RAW_PATH_RE.search(path):
        return 400, "text/plain; charset=utf-8", b"bad request\n", {}

    if path in ("/", "/index.html"):
        return 200, "text/html; charset=utf-8", render_index_html(norm_home).encode("utf-8"), {}

    if path == "/favicon.svg":
        qs = urllib.parse.parse_qs(parsed.query)
        st = (qs.get("status") or [None])[0]
        return 200, "image/svg+xml; charset=utf-8", favicon.render_svg(st).encode("utf-8"), {}

    if path == "/favicon.ico":
        return 200, "image/x-icon", favicon.render_ico(), {}

    if path == "/api/projects":
        data = {
            "at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "home_dir": norm_home,
            "projects": list_projects(norm_home),
        }
        return 200, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"), {}

    if path.startswith("/project/"):
        parts = path[len("/project/"):].split("/")
        proj_name = urllib.parse.unquote(parts[0]) if parts else ""
        pdir = resolve_project_dir(norm_home, proj_name)
        if not pdir:
            return 404, "text/plain; charset=utf-8", b"project not found\n", {}

        sub = parts[1] if len(parts) > 1 else ""
        if len(parts) == 1 or (len(parts) == 2 and sub == ""):
            loc = f"/project/{urllib.parse.quote(proj_name, safe='')}/dashboard.html"
            return 302, "text/plain; charset=utf-8", b"", {"Location": loc}

        if len(parts) == 2 and sub == "dashboard-now.js":
            snap = relay_now.snapshot(pdir)
            js = ("window.RELAY_NOW = " + json.dumps(snap, ensure_ascii=False) + ";\n").encode("utf-8")
            return 200, "application/javascript; charset=utf-8", js, {}

        if len(parts) >= 2 and sub == "evidence":
            if len(parts) != 3 or ".." in parts[2]:
                return 400, "text/plain; charset=utf-8", b"bad request\n", {}
            code, ctype, body = _read_evidence_png(pdir, parts[2])
            return code, ctype, body, {}

        if len(parts) == 2 and sub == "dashboard.html":
            html_path = os.path.join(pdir, "dashboard.html")
            if os.path.isfile(html_path):
                raw = pathlib.Path(html_path).read_text(encoding="utf-8", errors="replace")
                if 'id="nav-home-link"' in raw:
                    raw = re.sub(r'(<a\s+id="nav-home-link"\s+href=")[^"]*(")', r"\1/\2", raw, count=1)
                else:
                    nav = '<div class="nav-home" style="margin-bottom:10px;font-size:12px"><a id="nav-home-link" href="/">← Agent Relay 全案件一覧</a></div>'
                    if "<body>" in raw:
                        raw = raw.replace("<body>", "<body>\n" + nav, 1)
                if not re.search(r'<link\b[^>]*\brel\s*=\s*["\'][^"\']*\bicon\b', raw, re.I):
                    snap = relay_now.snapshot(pdir)
                    raw = favicon.inject_into_html(raw, snap.get("status"))
                return 200, "text/html; charset=utf-8", raw.encode("utf-8"), {}
            # 読み取り専用サーバーのため GET/HEAD で build.py 実行やファイル生成は行わず簡易表示を返す
            snap = relay_now.snapshot(pdir)
            has_cfg = os.path.isfile(os.path.join(pdir, "dashboard.json"))
            return 200, "text/html; charset=utf-8", render_fallback_project_html(proj_name, snap, has_dashboard_json=has_cfg).encode("utf-8"), {}

    return 404, "text/plain; charset=utf-8", b"not found\n", {}


def make_handler(home_dir, allowed_hosts=None):
    norm_home = os.path.realpath(home_dir)

    class DashboardHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            sys.stdout.write(f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {self.address_string()} {fmt % args}\n")
            sys.stdout.flush()

        def _resolved_allowed_hosts(self):
            if allowed_hosts is not None:
                return allowed_hosts
            srv = getattr(self, "server", None)
            if srv is not None:
                is_v6 = getattr(srv, "address_family", socket.AF_INET) == socket.AF_INET6
                port = srv.server_address[1]
                return build_allowed_hosts(port, is_ipv6=is_v6)
            return build_allowed_hosts(DEFAULT_PORT, is_ipv6=False)

        def _handle(self, method):
            host_headers = self.headers.get_all("Host") or []
            if not is_allowed_host_headers(host_headers, self._resolved_allowed_hosts()):
                code, ctype, body, extra = 403, "text/plain; charset=utf-8", b"forbidden host\n", {}
            else:
                raw_path_only = urllib.parse.urlsplit(self.path).path
                if _BAD_RAW_PATH_RE.search(raw_path_only) or ".." in raw_path_only.split("/"):
                    code, ctype, body, extra = 400, "text/plain; charset=utf-8", b"bad request\n", {}
                else:
                    code, ctype, body, extra = dispatch_request(norm_home, method, self.path)
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            if method != "HEAD" and body:
                self.wfile.write(body)

        def do_GET(self):
            self._handle("GET")

        def do_HEAD(self):
            self._handle("HEAD")

        def do_POST(self):
            self._handle("POST")

    return DashboardHandler


def create_server(host, port, home_dir):
    is_v6 = (host == "::1")
    srv_cls = ThreadingHTTPServerV6 if is_v6 else ThreadingHTTPServer
    server = srv_cls((host, port), make_handler(home_dir))
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="agent-relay 読み取り専用ダッシュボード HTTP サーバー")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=int(os.environ.get("AGENT_RELAY_DASHBOARD_PORT", str(DEFAULT_PORT))))
    parser.add_argument("--home", default=os.environ.get("AGENT_RELAY_HOME", os.path.expanduser("~/.agent-relay")))
    args = parser.parse_args(argv)

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"エラー：セキュリティ保護のためループバックアドレスのみバインド可能です：{args.host}", file=sys.stderr)
        return 2
    if not (1 <= args.port <= 65535):
        print(f"エラー：ポート番号が範囲外です：{args.port}", file=sys.stderr)
        return 2

    server = create_server(args.host, args.port, args.home)
    host_disp = f"[{args.host}]" if ":" in args.host else args.host
    print(f"Agent Relay Dashboard Server listening on http://{host_disp}:{server.server_address[1]}/ (home={os.path.realpath(args.home)})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
