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
# bin/relay-ops の DEPS_RUN と同じ規則で「Qnn のあと」の依存先を拾う
DEPS_RUN = re.compile(r'((?:Q[0-9]+\s*(?:・|、|,|，|と|及び|および)\s*)*Q[0-9]+)\s*のあと')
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


# bin/agent-relay の stop_failed_item が書く理由
FAILED_RE = re.compile(r'(Q\d+) この項目だけ止めた：(.*)】')


def failed_items(stopped_lines):
    """「止めたもの」のうち、失敗が上限に達して agent-relay が移した項目を「Qnn：理由」で返す。
    「次にやる」へ戻した行には前の理由が残るので、最後の理由だけを見る。"""
    return [f'{m.group(1)}：{m.group(2)}'
            for m in (FAILED_RE.match(x.rpartition('【止めた理由：')[2]) for x in stopped_lines) if m]


def deps_of(line):
    """行に含まれる「Qnn のあと」の依存先 ID を出現順（重複除外）で返す。"""
    deps = []
    seen = set()
    for run in DEPS_RUN.findall(line or ''):
        for q in re.findall(r'Q[0-9]+', run):
            if q not in seen:
                seen.add(q)
                deps.append(q)
    return deps


def extract_badges(text, model=None):
    """項目テキストから実行モデル・排他・順序制約などの強調バッジ一覧を抽出する。"""
    badges = []
    seen = set()

    def add(label, cls):
        key = (cls, label)
        if key not in seen:
            seen.add(key)
            badges.append({'label': label, 'cls': cls})

    for t in TAG_RE.findall(text or ''):
        if t in ('[排他:All]', '[仕切り]'):
            add('[排他:All]', 'mid')
        elif t.startswith('[排他:'):
            add(t, 'excl')
        elif t == '[要承認]':
            add(t, 'mid')
        elif t == '[Opus]':
            add('[Opus]', 'opus')
        elif t == '[最後]':
            add('[最後]', 'dep')
        else:
            add(t, 'out')

    if (model or '').strip().lower() == 'opus':
        add('[Opus]', 'opus')

    deps = deps_of(text)
    if deps:
        add('・'.join(deps) + ' のあと', 'dep')

    return badges


def item_lines_by_id(todo, done, stopped, extra_lines=None):
    """項目 ID → 全文行の辞書を返す（次にやる・止めたもの・済んだもの・補助行の順で優先）。"""
    out = {}
    for lines in (todo, stopped, done, extra_lines or ()):
        for line in lines:
            iid = item_id_of(line)
            if iid and iid not in out:
                out[iid] = line
    return out


def format_item(raw_line, max_len=BODY_MAX_LEN, model=None, extra_lines=None):
    """1行の項目を、HTML 生成・JS 描画・いまレーン表示で共通に使う構造化 dict に変換する。"""
    raw_line = raw_line or ''
    m = re.match(r'([A-Z]+\d+)(?![A-Za-z0-9_])\s*(.*)', raw_line, re.S)
    if m:
        item_id = m.group(1)
        rest = m.group(2)
    else:
        item_id = ''
        rest = raw_line
    badges = extract_badges(rest, model=model)
    if extra_lines:
        seen = {(b['cls'], b['label']) for b in badges}
        for extra in extra_lines:
            if not extra:
                continue
            em = re.match(r'([A-Z]+\d+)(?![A-Za-z0-9_])\s*(.*)', extra, re.S)
            erest = em.group(2) if em else extra
            for b in extract_badges(erest):
                key = (b['cls'], b['label'])
                if key not in seen:
                    seen.add(key)
                    badges.append(b)
    body_clean = re.sub(r'\s+', ' ', TAG_RE.sub('', rest)).strip()
    if len(body_clean) > max_len:
        body_short = body_clean[:max_len] + '…'
    else:
        body_short = body_clean
    return {
        'id': item_id,
        'badges': badges,
        'body': body_short,
        'full': raw_line,
    }


def render_qid_link(item_id, full_text):
    """Q 番号を押すと全文モーダルを開くリンク HTML を生成する。"""
    return f'<a href="#" class="qid" data-full="{html.escape(full_text)}">{html.escape(item_id)}</a>'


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
            link = render_qid_link(it['id'], it['full'])
            parts.append(
                f'<li data-item="{qid}">{link}'
                f'{badge_html} {body_html}</li>'
            )
        else:
            prefix = (badges + ' ') if badges else ''
            parts.append(f'<li>{prefix}{body_html}</li>')
    return ''.join(parts)
