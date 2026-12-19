"""queue.md の読み込み・実行中除外・表示用整形の単一ソース。

dashboard/now.py と dashboard/build.py の両方からこれだけを使い、
「いま」の「次にやる」と下の「queue：次にやる」の母集団・件数・バッジが
構造的にズレないようにする。Python 3.9 互換。
"""
import glob
import html
import os
import re

TAG_RE = re.compile(r'\[(?:排他:[^\]]+|仕切り|要承認|Opus|最後|レビュー:[^\]]+|Review:[^\]]+)\]')
ITEM_ID_RE = re.compile(r'([A-Z]+\d+)(?![A-Za-z0-9_])')
BODY_MAX_LEN = 160


def read_text(path, default=''):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
    except OSError:
        return default


def item_id_of(line):
    m = ITEM_ID_RE.match(line)
    return m.group(1) if m else None


def _extract_section_body(text, heading):
    m = re.search(
        r'^## ' + re.escape(heading) + r'[^\n]*\n(.*?)(?=^## |\Z)',
        text,
        re.S | re.M,
    )
    return m.group(1) if m else ''


def parse_sections(relay_dir):
    """queue.md から (todo, done, stopped) の各行（先頭 '- ' を除いた文字列）を返す。

    todo / stopped は '- ' で始まる非空行をすべて拾う（bin/relay-ops の parse_todo_section と同じ）。
    done は既存の件数集計と互換のため項目 ID（[A-Z]+\\d+）で始まる行を拾う。
    """
    q = read_text(f'{relay_dir}/queue.md')

    def bullet_lines(heading):
        body = _extract_section_body(q, heading)
        return [l[2:] for l in body.splitlines() if l.startswith('- ') and l[2:].strip()]

    def id_lines(heading):
        body = _extract_section_body(q, heading)
        return [l[2:] for l in body.splitlines() if l.startswith('- ') and ITEM_ID_RE.match(l[2:])]

    return bullet_lines('次にやる'), id_lines('済んだもの'), bullet_lines('止めたもの')


def running_items(relay_dir):
    out = set()
    for p in glob.glob(f'{relay_dir}/lanes/*/item'):
        s = read_text(p).strip()
        if not s:
            continue
        lane_dir = os.path.dirname(p)
        if not os.path.exists(f'{lane_dir}/HOLD') and read_text(f'{lane_dir}/phase').strip() == 'reaped':
            continue
        out.add(s)
    return out


def waiting_next(todo_lines, running):
    """実行中レーンの項目 ID を除いた「次にやる」一覧を返す。"""
    out = []
    for x in todo_lines:
        iid = item_id_of(x)
        if iid and iid in running:
            continue
        out.append(x)
    return out


def done_recent_ids(done_lines, limit=20):
    out = []
    for x in done_lines:
        iid = item_id_of(x)
        if iid:
            out.append(iid)
            if len(out) >= limit:
                break
    return out


def format_item(raw_line):
    """1行の項目を、HTML 生成・JS 描画で共通に使う構造化 dict に変換する。"""
    m = re.match(r'([A-Z]+\d+)(?![A-Za-z0-9_])\s*(.*)', raw_line, re.S)
    if m:
        item_id = m.group(1)
        rest = m.group(2)
    else:
        item_id = ''
        rest = raw_line
    tags = TAG_RE.findall(rest)
    badges = []
    seen = set()
    for t in tags:
        if t in ('[排他:All]', '[仕切り]'):
            label, cls = '[排他:All]', 'mid'
        elif t.startswith('[排他:'):
            label, cls = t, 'excl'
        elif t == '[要承認]':
            label, cls = t, 'mid'
        else:
            label, cls = t, 'out'
        key = (cls, label)
        if key not in seen:
            seen.add(key)
            badges.append({'label': label, 'cls': cls})
    body_clean = re.sub(r'\s+', ' ', TAG_RE.sub('', rest)).strip()
    if len(body_clean) > BODY_MAX_LEN:
        body_short = body_clean[:BODY_MAX_LEN] + '…'
    else:
        body_short = body_clean
    return {
        'id': item_id,
        'badges': badges,
        'body': body_short,
        'full': raw_line,
    }


def render_items_html(formatted_items):
    """format_item() のリストから <li> 群の HTML を生成する。"""
    if not formatted_items:
        return '<li class="empty-msg">なし</li>'
    parts = []
    for it in formatted_items:
        badges = ' '.join(
            f'<span class="t {html.escape(b["cls"])}">{html.escape(b["label"])}</span>'
            for b in it['badges']
        )
        badge_html = (' ' + badges) if badges else ''
        body_html = html.escape(it['body'])
        if it['id']:
            qid = html.escape(it['id'])
            full = html.escape(it['full'])
            parts.append(
                f'<li data-item="{qid}"><a href="#" class="qid" data-full="{full}">{qid}</a>'
                f'{badge_html} {body_html}</li>'
            )
        else:
            prefix = (badges + ' ') if badges else ''
            parts.append(f'<li>{prefix}{body_html}</li>')
    return ''.join(parts)
