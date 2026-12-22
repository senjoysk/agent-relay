"""処理効率の節（Q72）。bin/relay-efficiency が書いた <案件>/log/efficiency/summary.json を読むだけ（走査・実行はしない）。
記録なし・判定不能・0件を区別する。生のコマンド・パスは持っていない（数と秒だけ）。"""
import html
import json
import os
import re
import time

MAX_ROWS = 12


def _load(relay_dir):
    p = f'{relay_dir}/log/efficiency/summary.json'
    try:
        if os.path.islink(p) or os.path.getsize(p) > 8_000_000:
            return None
        with open(p, encoding='utf-8') as f:
            s = json.load(f)
    except (OSError, ValueError):
        return None
    return s if isinstance(s, dict) and s.get('schema') == 1 and isinstance(s.get('hist'), dict) and isinstance(s.get('verify'), dict) else None


def _n(d, k):
    v = d.get(k, 0) if isinstance(d, dict) else 0
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _ks(n, s):
    return f'{int(n)}件 / {s:.1f}秒'


def _qkey(q):
    m = re.match(r'^Q(\d+)$', q)
    return (0, -int(m.group(1))) if m else (1, 0)   # Q番号の新しい順。Q以外（?・名前）は後ろ


def rows(s):
    """項目ごとの表示用の値。h=履歴の集計（なければ None）、v=検証の集計（なければ None）。"""
    out = {}
    for q in set(s['hist']) | set(s['verify']):
        h, v = s['hist'].get(q), s['verify'].get(q)
        out[q] = (h if isinstance(h, dict) else None, v if isinstance(v, dict) else None)
    return out


def render(relay_dir):
    s = _load(relay_dir)
    head = '<h2>処理効率（ローカル集計）</h2>'
    if s is None:
        return head + '<p><small>集計がない（まだ作っていない、または読めない）。再試行・反復・ビルド失敗後のテストは推測せず、表示しない。</small></p>'
    items = rows(s)
    if not items:
        return head + '<p><small>記録なし（relay-check の履歴も検証の記録もない）。0件ではなく、集計の対象がない。</small></p>'
    cells = []
    tot = dict(runs=0, sec=0.0, rr=0, rs=0.0, pr=0, ps=0.0, bc=0, bs=0.0, bu=0, uj=0, judged=0, anyv=0, anyh=0, kinds=0, unread=0, reused=0)
    order = sorted(items, key=_qkey)
    for q in order:
        h, v = items[q]
        runs = _n(h, 'runs'); sec = _n(h, 'seconds')
        tot['runs'] += runs; tot['sec'] += sec
        if h is None:
            c_run = c_rep = c_bt = '<small>履歴なし</small>'
        else:
            tot['anyh'] += 1; tot['judged'] += _n(h, 'judged'); tot['unread'] += _n(h, 'unreadable')
            tot['reused'] += _n(h, 'reused')
            tot['kinds'] += _n(h, 'bt_with_info') + _n(h, 'bt_builds')
            un = int(_n(h, 'unreadable'))
            c_run = (_ks(runs, sec) if runs or not un else f'判定不能<br><small>記録が読めない</small>') \
                + (f'<br><small>旧履歴 {int(_n(h, "legacy"))}件</small>' if _n(h, 'legacy') else '') \
                + (f'<br><small>読めない記録 {un}件</small>' if un else '') \
                + (f'<br><small>起動せず再利用 {int(_n(h, "reused"))}件（判定{_n(h, "reuse_judge_seconds"):.1f}秒）</small>' if _n(h, 'reused') else '')
            tot['pr'] += _n(h, 'repeat_runs'); tot['ps'] += _n(h, 'repeat_seconds'); tot['uj'] += _n(h, 'unjudged')
            if not _n(h, 'judged'):
                c_rep = f'判定不能<br><small>入力の識別子がなく、{int(_n(h, "unjudged"))}回を数えない</small>' if runs else ('判定不能' if un else '0件')
            else:
                c_rep = _ks(_n(h, 'repeat_runs'), _n(h, 'repeat_seconds')) \
                    + (f'<br><small>判定不能 {int(_n(h, "unjudged"))}回は除く</small>' if _n(h, 'unjudged') else '')
            tot['bc'] += _n(h, 'bt_candidates'); tot['bs'] += _n(h, 'bt_seconds'); tot['bu'] += _n(h, 'bt_unknown')
            if not (_n(h, 'bt_with_info') + _n(h, 'bt_builds')) and (runs or un):
                c_bt = '判定不能<br><small>ビルド・テストの種別が分かる実行がない</small>'
            else:
                c_bt = _ks(_n(h, 'bt_candidates'), _n(h, 'bt_seconds')) \
                    + (f'<br><small>判定不能 {int(_n(h, "bt_unknown"))}件</small>' if _n(h, 'bt_unknown') else '')
        if v is None:
            c_ret = '<small>検証なし</small>'
        else:
            tot['rr'] += _n(v, 'retries'); tot['rs'] += _n(v, 'retry_seconds'); tot['anyv'] += 1
            tot['unread'] += _n(v, 'unreadable')
            c_ret = _ks(_n(v, 'retries'), _n(v, 'retry_seconds')) + f'<br><small>検証{int(_n(v, "attempts"))}試行</small>'
        label = '項目不明' if q == '?' else q
        cells.append((html.escape(label), c_run, c_ret, c_rep, c_bt))
    shown = cells[:MAX_ROWS]
    body = ''.join(f'<tr><td>{a}</td><td>{b}</td><td>{c}</td><td>{d}</td><td>{e}</td></tr>' for a, b, c, d, e in shown)
    s_rep = _ks(tot['pr'], tot['ps']) if tot['judged'] else ('判定不能' if tot['anyh'] and tot['runs'] else _ks(0, 0))
    t_rep = s_rep
    if tot['judged'] and tot['uj']: t_rep += f'<br><small>判定不能 {int(tot["uj"])}回は除く</small>'
    t_ret = _ks(tot['rr'], tot['rs']) if tot['anyv'] else '検証なし'
    t_bt = _ks(tot['bc'], tot['bs']) if tot['kinds'] or not tot['runs'] else '判定不能'
    summary_parts = [
        f'全{len(cells)}項目',
        f'実行 {_ks(tot["runs"], tot["sec"])}',
        f'全体再試行 {t_ret}',
        f'反復 {s_rep}',
        f'ビルド後テスト候補 {t_bt}',
    ]
    if tot['reused']:
        summary_parts.append(f'再利用 {int(tot["reused"])}件')
    summary = html.escape(' ／ '.join(summary_parts) + '（開いて詳細を見る）')
    total = (f'<tr><th>全{len(cells)}項目の合計' + (f'<br><small>読めない記録 {int(tot["unread"])}件</small>' if tot['unread'] else '')
             + f'</th><th>{_ks(tot["runs"], tot["sec"])}</th><th>{t_ret}</th>'
             f'<th>{t_rep}</th><th>{t_bt}'
             + (f'<br><small>判定不能 {int(tot["bu"])}件</small>' if tot['bu'] else '') + '</th></tr>')
    upd = s.get('updated')
    note = ((f'集計時刻 {time.strftime("%m/%d %H:%M", time.localtime(upd))}。' if isinstance(upd, (int, float)) else '') + '件数と秒は実際に使った時間。節約は未測定（起動を省くのは opt-in の lint の再利用だけで件数を示す。再実行にかかった時間と同じではない）。'
            '全体再試行 = 検証コマンド全体の2回目以降。同一条件の反復 = 同じ項目・worktree・cwd・コマンド・revision・案件が示した入力IDのrelay-check実行の2回目以降（入力IDが不明なら判定不能で数えない）。'
            'ビルド失敗後のテスト候補 = 同じ worktree・cwd で直前のビルドが失敗し、revision・入力が変わっていないテスト（目的や依存は不明なので候補どまり）。'
            + (f'直近{MAX_ROWS}項目を表示。' if len(cells) > MAX_ROWS else ''))
    return (head + f'<details><summary>{summary}</summary>'
            '<table><tr><th>項目</th><th>relay-check 実行</th><th>全体再試行（検証）</th>'
            '<th>同一条件の反復（再実行にかかった時間）</th><th>ビルド失敗後のテスト候補</th></tr>'
            + body + total + f'</table><p><small>{html.escape(note)}</small></p></details>')
