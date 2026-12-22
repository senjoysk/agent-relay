"""Agent Relay ダッシュボード用 favicon（リレー循環アイコン・状態色連動）の単一ソース。

dashboard/build.py と dashboard/serve.py の両方からこれを使い、
全案件一覧（固定デザイン）と案件ページ（稼働状態ドット連動）の SVG / data URI /
クライアント側 JS 更新・ICO 生成を 1 か所にまとめる。Python 3.9 互換・標準ライブラリのみ。
"""
import json
import math
import re
import struct
import urllib.parse
import zlib

# 案件の稼働状態 → 右下ステータスドットの色
STATUS_COLORS = {
    "RUNNING": "#22c55e",     # 緑（作業中）
    "WAITING": "#f59e0b",     # 黄（待機中）
    "RECOVERING": "#f59e0b",  # 黄（復旧中）
    "STOPPED": "#ef4444",     # 赤（停止）
    "DONE": "#38bdf8",        # 青（完了）
    "UNKNOWN": "#94a3b8",     # 灰（確認不能）
}

# 2本の矢印がバトンを渡すように時計回りに循環するリレーアイコン（64x64）
_SVG_HEAD = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<defs>'
    '<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0%" stop-color="#223046"/>'
    '<stop offset="100%" stop-color="#0f172a"/>'
    '</linearGradient>'
    '<linearGradient id="a1" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0%" stop-color="#38bdf8"/>'
    '<stop offset="100%" stop-color="#60a5fa"/>'
    '</linearGradient>'
    '<clipPath id="sq"><rect x="2" y="2" width="60" height="60" rx="15"/></clipPath>'
    '</defs>'
    '<rect x="2" y="2" width="60" height="60" rx="15" fill="url(#bg)"/>'
    '<rect x="2.8" y="2.8" width="58.4" height="58.4" rx="14.2" fill="none" '
    'stroke="#fff" stroke-opacity=".22" stroke-width="1.6"/>'
    '<path d="M17.43,26.70 A15.5,15.5 0 0 1 45.69,24.72" fill="none" '
    'stroke="url(#a1)" stroke-width="6" stroke-linecap="round"/>'
    '<path d="M48.78,33.95 L51.51,21.62 L39.86,27.82 Z" fill="#60a5fa"/>'
    '<path d="M46.57,37.30 A15.5,15.5 0 0 1 18.31,39.28" fill="none" '
    'stroke="#f8fafc" stroke-width="6" stroke-linecap="round"/>'
    '<path d="M15.22,30.05 L12.49,42.38 L24.14,36.18 Z" fill="#f8fafc"/>'
)
_SVG_TAIL = "</svg>"

_ICO_CACHE = None


def normalize_status(status):
    """未知の状態は None にして固定アイコンへフォールバックする。"""
    if not status:
        return None
    key = str(status).strip().upper()
    return key if key in STATUS_COLORS else None


def render_svg(status=None):
    """リレー循環 favicon の SVG 文字列を返す。status が有効なら右下ドットを添える。"""
    key = normalize_status(status)
    dot = ""
    if key:
        col = STATUS_COLORS[key]
        dot = (
            '<circle cx="51.5" cy="51.5" r="11.4" fill="#0f172a" clip-path="url(#sq)"/>'
            f'<circle cx="51.5" cy="51.5" r="8.8" fill="{col}"/>'
        )
    return _SVG_HEAD + dot + _SVG_TAIL


def data_uri(status=None):
    """file:// と http:// の両方でそのまま使える SVG data URI を返す。"""
    encoded = urllib.parse.quote(render_svg(status), safe=":;=,/()")
    return f"data:image/svg+xml;charset=utf-8,{encoded}"


def link_tag(status=None):
    """<head> 内に置く favicon の <link> タグを返す。"""
    return f'<link id="relay-favicon" rel="icon" type="image/svg+xml" href="{data_uri(status)}">'


def js_updater():
    """dashboard.html 内で稼働状態の変化に合わせて favicon を切り替える JS 関数を返す。"""
    colors_js = json.dumps(STATUS_COLORS, ensure_ascii=True, separators=(",", ":"))
    head_js = json.dumps(_SVG_HEAD, ensure_ascii=True)
    tail_js = json.dumps(_SVG_TAIL, ensure_ascii=True)
    return (
        f"const RELAY_FAVICON_COLORS={colors_js};\n"
        f"const RELAY_FAVICON_HEAD={head_js};\n"
        f"const RELAY_FAVICON_TAIL={tail_js};\n"
        "let _lastFaviconStatus=undefined;\n"
        "function setRelayFavicon(st){\n"
        "  if(typeof document==='undefined'||!document) return;\n"
        "  const key=st&&Object.prototype.hasOwnProperty.call(RELAY_FAVICON_COLORS,st)?st:'';\n"
        "  if(_lastFaviconStatus===key) return;\n"
        "  _lastFaviconStatus=key;\n"
        "  let link=(typeof document.getElementById==='function'&&document.getElementById('relay-favicon'))"
        "||(typeof document.querySelector==='function'&&document.querySelector('link[rel~=\"icon\"]'))||null;\n"
        "  if(!link){\n"
        "    if(typeof document.createElement!=='function'||!document.head||typeof document.head.appendChild!=='function') return;\n"
        "    link=document.createElement('link');link.id='relay-favicon';link.rel='icon';link.type='image/svg+xml';document.head.appendChild(link);\n"
        "  }\n"
        "  const dot=key?'<circle cx=\"51.5\" cy=\"51.5\" r=\"11.4\" fill=\"#0f172a\" clip-path=\"url(#sq)\"/><circle cx=\"51.5\" cy=\"51.5\" r=\"8.8\" fill=\"'+RELAY_FAVICON_COLORS[key]+'\"/>':'';\n"
        "  link.href='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(RELAY_FAVICON_HEAD+dot+RELAY_FAVICON_TAIL);\n"
        "}\n"
    )


def inject_into_html(raw_html, status=None):
    """既存の dashboard.html に favicon <link> がないときだけ <head> に差し込む（読み取り専用表示向け）。"""
    if re.search(r'<link\b[^>]*\brel\s*=\s*["\'][^"\']*\bicon\b', raw_html, re.I):
        return raw_html
    tag = link_tag(status)
    if re.search(r"</head>", raw_html, re.I):
        return re.sub(r"</head>", tag + "</head>", raw_html, count=1, flags=re.I)
    if re.search(r"<head\b[^>]*>", raw_html, re.I):
        return re.sub(r"(<head\b[^>]*>)", r"\1" + tag, raw_html, count=1, flags=re.I)
    if re.search(r"<html\b[^>]*>", raw_html, re.I):
        return re.sub(r"(<html\b[^>]*>)", r"\1<head>" + tag + "</head>", raw_html, count=1, flags=re.I)
    return tag + raw_html


def _pt(cx, cy, r, deg):
    rad = math.radians(deg)
    return cx + r * math.cos(rad), cy + r * math.sin(rad)


def _arrow_tri(cx, cy, r, base_deg, length=9.6, half_width=6.6, bias_inward=1.6):
    rad = math.radians(base_deg)
    tx, ty = -math.sin(rad), math.cos(rad)
    rx, ry = math.cos(rad), math.sin(rad)
    bx, by = cx + r * rx, cy + r * ry
    tip = (bx + length * tx - bias_inward * rx, by + length * ty - bias_inward * ry)
    p1 = (bx + half_width * rx, by + half_width * ry)
    p2 = (bx - half_width * rx, by - half_width * ry)
    return tip, p1, p2


def _in_tri(px, py, a, b, c):
    d1 = (px - b[0]) * (a[1] - b[1]) - (a[0] - b[0]) * (py - b[1])
    d2 = (px - c[0]) * (b[1] - c[1]) - (b[0] - c[0]) * (py - c[1])
    d3 = (px - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (py - a[1])
    return not (((d1 < 0) or (d2 < 0) or (d3 < 0)) and ((d1 > 0) or (d2 > 0) or (d3 > 0)))


def _in_round_rect(x, y, x0, y0, w, h, r):
    if x < x0 or x > x0 + w or y < y0 or y > y0 + h:
        return False
    cx = min(max(x, x0 + r), x0 + w - r)
    cy = min(max(y, y0 + r), y0 + h - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def _in_arc(x, y, cx, cy, r, a0, a1, half_w):
    dx, dy = x - cx, y - cy
    dist = math.hypot(dx, dy)
    ang = math.degrees(math.atan2(dy, dx)) % 360.0
    if a0 <= ang <= a1 and abs(dist - r) <= half_w:
        return True
    sx, sy = _pt(cx, cy, r, a0)
    return math.hypot(x - sx, y - sy) <= half_w


def _render_base_png(size=32):
    """ベースアイコンの RGBA PNG バイト列を純 Python で生成する（2x スーパーサンプリング）。"""
    ss = 2
    cx, cy, r = 32.0, 32.0, 15.5
    t1 = _arrow_tri(cx, cy, r, 332.0)
    t2 = _arrow_tri(cx, cy, r, 152.0)
    raw = bytearray()
    inv = 64.0 / size
    n = ss * ss
    for py in range(size):
        raw.append(0)
        for px in range(size):
            sr = sg = sb = sa = 0
            for sy in range(ss):
                y = (py + (sy + 0.5) / ss) * inv
                for sx in range(ss):
                    x = (px + (sx + 0.5) / ss) * inv
                    if not _in_round_rect(x, y, 2.0, 2.0, 60.0, 60.0, 15.0):
                        continue
                    t = max(0.0, min(1.0, (x + y - 4.0) / 120.0))
                    cr = int(34 * (1.0 - t) + 15 * t)
                    cg = int(48 * (1.0 - t) + 23 * t)
                    cb = int(70 * (1.0 - t) + 42 * t)
                    if not _in_round_rect(x, y, 3.6, 3.6, 56.8, 56.8, 13.4):
                        cr = int(cr * 0.78 + 255 * 0.22)
                        cg = int(cg * 0.78 + 255 * 0.22)
                        cb = int(cb * 0.78 + 255 * 0.22)
                    if _in_arc(x, y, cx, cy, r, 200.0, 332.0, 3.0) or _in_tri(x, y, *t1):
                        tt = max(0.0, min(1.0, (x - 14.0) / 36.0))
                        cr = int(56 * (1.0 - tt) + 96 * tt)
                        cg = int(189 * (1.0 - tt) + 165 * tt)
                        cb = int(248 * (1.0 - tt) + 250 * tt)
                    elif _in_arc(x, y, cx, cy, r, 20.0, 152.0, 3.0) or _in_tri(x, y, *t2):
                        cr, cg, cb = 248, 250, 252
                    sr += cr
                    sg += cg
                    sb += cb
                    sa += 255
            if sa == 0:
                raw.extend((0, 0, 0, 0))
            else:
                # プリマルチプライではなく通常 RGBA へ戻す
                cnt = sa // 255
                raw.extend((sr // cnt, sg // cnt, sb // cnt, sa // n))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")


def render_ico():
    """/favicon.ico 向けに 32x32 PNG 格納の ICO バイト列を返す（メモリキャッシュあり）。"""
    global _ICO_CACHE
    if _ICO_CACHE is None:
        png = _render_base_png(32)
        # ICONDIR (6 bytes) + ICONDIRENTRY (16 bytes) + PNG payload
        header = struct.pack("<HHH", 0, 1, 1)
        entry = struct.pack("<BBBBHHII", 32, 32, 0, 0, 1, 32, len(png), 22)
        _ICO_CACHE = header + entry + png
    return _ICO_CACHE
