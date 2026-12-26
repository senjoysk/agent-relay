"""完了ステータス台帳（done-status.json）の純粋な読み取り・ヒアリング突合・dashboard 表示整形。

このモジュールは副作用・shell 実行・config の source を一切行わない（serve.py の GET/HEAD 契約を守る）。
Python 3.9 互換。
"""
import html
import json
import os
from pathlib import Path
import re

import hearings
import queue_view

LEDGER_SCHEMA_VERSION = 1
LEDGER_FILENAME = 'done-status.json'
TEXT_MAX_LEN = 160
QID_RE = re.compile(r'^Q\d+$')
CID_RE = re.compile(r'^C\d+$')
VALID_KINDS = ('provisional_decision', 'hearing_added', 'manual_check')
VALID_STATES = ('open', 'linked', 'resolved')
KIND_LABELS = {
    'provisional_decision': '仮決め',
    'hearing_added': 'ヒアリング追加',
    'manual_check': '確認依頼',
}
LINK_TARGET_LABELS = {
    'running': '実行中',
    'todo': '次にやる',
    'provisional': '仮完了',
    'done': '正式完了',
    'stopped': '止めたもの',
    'canceled': '取り消し',
    'missing': '不在',
    'legacy_done': '台帳外で済み',
}
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]')


def clean_text(text, max_len=TEXT_MAX_LEN):
    s = _CONTROL_RE.sub(' ', str(text or ''))
    s = ' '.join(s.split())
    if len(s) > max_len:
        s = s[:max_len - 1] + '…'
    return s


def derive_status(item_rec):
    """items[Qnn] から status（'done' または 'provisional'）を導出する唯一の規則。"""
    checks = item_rec.get('checks') or []
    for c in checks:
        if c.get('state') != 'resolved':
            return 'provisional'
    return 'done'


def _validate_check(c):
    if not isinstance(c, dict):
        return False
    if not isinstance(c.get('id'), str) or not CID_RE.match(c['id']):
        return False
    if c.get('kind') not in VALID_KINDS:
        return False
    if c.get('state') not in VALID_STATES:
        return False
    hids = c.get('hearing_ids')
    if not isinstance(hids, list) or not all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in hids):
        return False
    linked = c.get('linked_item')
    if linked is not None and (not isinstance(linked, str) or not QID_RE.match(linked)):
        return False
    if c['state'] == 'linked' and not linked:
        return False
    return True


def _validate_item(qid, rec):
    if not isinstance(qid, str) or not QID_RE.match(qid):
        return False
    if not isinstance(rec, dict):
        return False
    checks = rec.get('checks')
    if not isinstance(checks, list):
        return False
    if not all(_validate_check(c) for c in checks):
        return False
    seq = rec.get('next_check_seq')
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        return False
    return True


def load_ledger(relay_dir):
    """<DIR>/done-status.json を純粋に読み取り (state, data, error) を返す。
    state は 'missing' / 'ok' / 'unsupported_schema' / 'invalid'。"""
    path = Path(relay_dir) / LEDGER_FILENAME
    if not path.exists():
        return 'missing', {'schema_version': LEDGER_SCHEMA_VERSION, 'items': {}}, ''
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        return 'invalid', None, f'JSON読取失敗: {type(exc).__name__}'
    if not isinstance(raw, dict):
        return 'invalid', None, 'ルートがオブジェクトではない'
    ver = raw.get('schema_version')
    if ver != LEDGER_SCHEMA_VERSION:
        return 'unsupported_schema', None, f'未対応の schema_version: {ver}'
    items = raw.get('items')
    if not isinstance(items, dict):
        return 'invalid', None, 'items がオブジェクトではない'
    for qid, rec in items.items():
        if not _validate_item(qid, rec):
            return 'invalid', None, f'項目レコード不正: {qid}'
    return 'ok', raw, ''


def classify_target_item(target_id, ledger_items, todo_lines, done_lines, stopped_lines, running_set):
    """別対処キュー target_id の現在状態を 8 状態のいずれかで返す。
    running / todo / provisional / done / stopped / canceled / legacy_done / missing。"""
    if target_id in running_set:
        return 'running'
    todo_ids = {queue_view.item_id_of(l) for l in todo_lines}
    if target_id in todo_ids:
        return 'todo'
    stopped_ids = {queue_view.item_id_of(l) for l in stopped_lines}
    if target_id in stopped_ids:
        return 'stopped'
    if target_id in ledger_items:
        return derive_status(ledger_items[target_id])
    for line in done_lines:
        if queue_view.item_id_of(line) == target_id:
            if '（取り消し' in line or '(取り消し' in line:
                return 'canceled'
            return 'legacy_done'
    return 'missing'


def evaluate_hearing_id(num, cache):
    """ヒアリング番号 1 件の最新状態を 5 状態 + メタで返す。
    status: pending / answered / unnecessary / missing / unavailable。"""
    c_status = cache.get('status') if isinstance(cache, dict) else 'missing'
    if c_status != 'ok':
        return {
            'number': num,
            'status': 'unavailable',
            'raw_state': '質問表未取得',
            'priority': '',
            'person': '',
            'question': '',
        }
    row = (cache.get('rows') or {}).get(num)
    if not row:
        return {
            'number': num,
            'status': 'missing',
            'raw_state': '質問表に番号なし',
            'priority': '',
            'person': '',
            'question': '',
        }
    st = row.get('state') or '不明'
    if st == '回答済':
        h_status = 'answered'
    elif st == '不要':
        h_status = 'unnecessary'
    else:
        h_status = 'pending'
    return {
        'number': num,
        'status': h_status,
        'raw_state': st,
        'priority': row.get('priority') or '',
        'person': row.get('person') or '',
        'question': row.get('question') or '',
    }


def evaluate_check(check, ledger_items, cache, todo_lines, done_lines, stopped_lines, running_set):
    """1 件のチェックを評価し、表示・フィルタ用の派生フィールド付き辞書を返す。"""
    h_entries = [evaluate_hearing_id(num, cache) for num in check.get('hearing_ids') or []]
    state = check['state']
    linked = check.get('linked_item')
    target_state = None
    category = 'resolved'
    badge_label = '解消済'
    badge_cls = 'ok'

    if state == 'resolved':
        by = check.get('resolved_by') or 'manual'
        badge_label = '解消済' if by == 'manual' else f'解消済（{by}完了）'
        badge_cls = 'ok'
        category = 'resolved'
    elif state == 'linked':
        target_state = classify_target_item(linked, ledger_items, todo_lines, done_lines, stopped_lines, running_set)
        t_label = LINK_TARGET_LABELS.get(target_state, target_state)
        if target_state in ('running', 'todo', 'provisional'):
            category = 'linked_waiting'
            badge_label = f'別対処待ち（{linked}：{t_label}）'
            badge_cls = 'dep'
        else:
            category = 'attention'
            badge_label = f'要対応（リンク先 {linked}：{t_label}）'
            badge_cls = 'ng'
    else:
        # state == 'open'
        if h_entries:
            h_states = {h['status'] for h in h_entries}
            if 'unavailable' in h_states:
                category = 'attention'
                badge_label = '質問表未取得'
                badge_cls = 'mid'
            elif 'missing' in h_states:
                category = 'attention'
                badge_label = '質問表に番号なし（要確認）'
                badge_cls = 'ng'
            elif 'pending' in h_states:
                category = 'hearing_waiting'
                badge_label = 'ヒアリング待ち'
                badge_cls = 'mid'
            else:
                category = 'answered_ready'
                badge_label = '回答あり・対処待ち'
                badge_cls = 'ok'
        else:
            category = 'manual_waiting'
            badge_label = '確認待ち'
            badge_cls = 'mid'

    return {
        'id': check['id'],
        'kind': check['kind'],
        'kind_label': KIND_LABELS.get(check['kind'], check['kind']),
        'source': check.get('source') or '',
        'state': state,
        'category': category,
        'badge_label': badge_label,
        'badge_cls': badge_cls,
        'text': check.get('text') or '',
        'note': check.get('note') or '',
        'linked_item': linked,
        'linked_target_state': target_state,
        'hearings': h_entries,
        'created_at': check.get('created_at') or '',
        'resolved_at': check.get('resolved_at') or '',
        'resolved_by': check.get('resolved_by') or '',
    }


def _qid_sort_key(qid):
    m = re.match(r'^Q(\d+)$', qid or '')
    return (0, -int(m.group(1))) if m else (1, qid or '')


def related_provisional_by_hearing(relay_dir):
    """未解消の仮完了項目について {hearing_int_id: [Qnn, ...]} の逆引き辞書を返す（純粋読取）。"""
    st, data, _ = load_ledger(relay_dir)
    if st != 'ok':
        return {}
    out = {}
    for qid, rec in (data.get('items') or {}).items():
        if derive_status(rec) != 'provisional':
            continue
        for c in rec.get('checks') or []:
            if c.get('state') == 'resolved':
                continue
            for num in c.get('hearing_ids') or []:
                out.setdefault(num, set()).add(qid)
    return {num: sorted(qids, key=_qid_sort_key) for num, qids in out.items()}


def build_view(relay_dir):
    """dashboard（build.py / now.py / serve.py）と CLI 共通の view model を返す（純粋読取）。"""
    st, data, err = load_ledger(relay_dir)
    if st == 'missing':
        return {
            'state': 'missing',
            'error': '',
            'counts': {
                'provisional': 0,
                'done': 0,
                'answered_ready': 0,
                'hearing_waiting': 0,
                'linked_waiting': 0,
                'manual_waiting': 0,
                'attention': 0,
            },
            'cache_status': 'missing',
            'items': [],
            'all_items': [],
            'summary_line': '',
            'related_by_hearing': {},
        }
    if st != 'ok':
        msg = f'完了ステータス台帳（{LEDGER_FILENAME}）を読めない（{st}：{err}）'
        return {
            'state': st,
            'error': msg,
            'counts': {
                'provisional': 0,
                'done': 0,
                'answered_ready': 0,
                'hearing_waiting': 0,
                'linked_waiting': 0,
                'manual_waiting': 0,
                'attention': 0,
            },
            'cache_status': 'missing',
            'items': [],
            'all_items': [],
            'summary_line': msg,
            'related_by_hearing': {},
        }

    cache = hearings.read_hearings_cache(relay_dir)
    todo_lines, done_lines, stopped_lines = queue_view.parse_sections(relay_dir)
    running_set = queue_view.running_items(relay_dir)
    ledger_items = data.get('items') or {}
    item_full_map = queue_view.item_lines_by_id(todo_lines, done_lines, stopped_lines)

    provisional_items = []
    all_items = []
    related_by_hearing = {}
    counts = {
        'provisional': 0,
        'done': 0,
        'answered_ready': 0,
        'hearing_waiting': 0,
        'linked_waiting': 0,
        'manual_waiting': 0,
        'attention': 0,
    }

    for qid in sorted(ledger_items.keys(), key=_qid_sort_key):
        rec = ledger_items[qid]
        status = derive_status(rec)
        eval_checks = [
            evaluate_check(c, ledger_items, cache, todo_lines, done_lines, stopped_lines, running_set)
            for c in (rec.get('checks') or [])
        ]
        open_checks = [c for c in eval_checks if c['state'] != 'resolved']
        cats = {c['category'] for c in open_checks}
        entry = {
            'id': qid,
            'status': status,
            'origin': rec.get('origin') or 'finish',
            'completion_id': rec.get('completion_id') or '',
            'finished_at': rec.get('finished_at') or '',
            'summary': rec.get('summary') or '',
            'full_line': item_full_map.get(qid) or f'{qid} {rec.get("summary") or ""}'.strip(),
            'commits': rec.get('commits') or [],
            'open_count': len(open_checks),
            'total_checks': len(eval_checks),
            'categories': sorted(cats),
            'checks': eval_checks,
        }
        all_items.append(entry)
        if status == 'provisional':
            provisional_items.append(entry)
            counts['provisional'] += 1
            for cat in ('answered_ready', 'hearing_waiting', 'linked_waiting', 'manual_waiting', 'attention'):
                if cat in cats:
                    counts[cat] += 1
            for c in open_checks:
                for h in c['hearings']:
                    related_by_hearing.setdefault(h['number'], set()).add(qid)
        else:
            counts['done'] += 1

    parts = []
    if counts['provisional']:
        sub = []
        if counts['answered_ready']:
            sub.append(f'回答あり {counts["answered_ready"]}')
        if counts['attention']:
            sub.append(f'要対応 {counts["attention"]}')
        if counts['hearing_waiting']:
            sub.append(f'ヒアリング待ち {counts["hearing_waiting"]}')
        if counts['linked_waiting']:
            sub.append(f'別対処待ち {counts["linked_waiting"]}')
        if counts['manual_waiting']:
            sub.append(f'確認待ち {counts["manual_waiting"]}')
        tail = f'（{"・".join(sub)}）' if sub else ''
        parts.append(f'仮完了 {counts["provisional"]}件{tail}')

    return {
        'state': 'ok',
        'error': '',
        'counts': counts,
        'cache_status': cache.get('status') or 'missing',
        'cache_generated_at': cache.get('generated_at') or '',
        'items': provisional_items,
        'all_items': all_items,
        'summary_line': '／'.join(parts),
        'related_by_hearing': {str(k): sorted(v, key=_qid_sort_key) for k, v in related_by_hearing.items()},
    }


def html_of(view):
    """build.py・serve.py fallback 用の静的 HTML 描画（JS の renderDoneStatusPanel と同じ構造）。"""
    e = html.escape
    st = view.get('state')
    if st in ('invalid', 'unsupported_schema'):
        return f'<p><span class="t ng">⛔ {e(view.get("error") or "台帳エラー")}</span></p>'
    items = view.get('items') or []
    counts = view.get('counts') or {}
    if not items:
        note = 'まだ記録なし' if st == 'missing' else f'仮完了・要確認なし（台帳上の正式完了 {counts.get("done", 0)}件）'
        return f'<p><small>{e(note)}</small></p>'

    summary_bits = [f'仮完了 {counts.get("provisional", 0)}件']
    if counts.get('answered_ready'):
        summary_bits.append(f'回答あり {counts["answered_ready"]}件')
    if counts.get('attention'):
        summary_bits.append(f'要対応 {counts["attention"]}件')
    if counts.get('hearing_waiting'):
        summary_bits.append(f'ヒアリング待ち {counts["hearing_waiting"]}件')
    if counts.get('linked_waiting'):
        summary_bits.append(f'別対処待ち {counts["linked_waiting"]}件')
    if counts.get('manual_waiting'):
        summary_bits.append(f'確認待ち {counts["manual_waiting"]}件')
    if counts.get('done'):
        summary_bits.append(f'正式完了 {counts["done"]}件')

    rows = []
    for it in items:
        qid = it['id']
        full = it.get('full_line') or qid
        cats = ' '.join(it.get('categories') or [])
        open_checks = [c for c in (it.get('checks') or []) if c['state'] != 'resolved']
        badges = []
        seen_b = set()
        for c in open_checks:
            key = (c['badge_cls'], c['badge_label'])
            if key not in seen_b:
                seen_b.add(key)
                badges.append(f'<span class="t {e(c["badge_cls"])}">{e(c["badge_label"])}</span>')
        check_lis = []
        for c in it.get('checks') or []:
            h_tags = ''.join(
                f' <span class="t {e("ok" if h["status"] in ("answered", "unnecessary") else ("ng" if h["status"] == "missing" else "mid"))}">'
                f'#{h["number"]} {e(h["raw_state"])}</span>'
                for h in (c.get('hearings') or [])
            )
            note_part = f' — {e(c["note"])}' if c.get('note') else ''
            check_lis.append(
                f'<li><code>{e(c["id"])}</code> '
                f'<span class="t out">{e(c["kind_label"])}</span> '
                f'<span class="t {e(c["badge_cls"])}">{e(c["badge_label"])}</span>'
                f'{h_tags} {e(c["text"])}{note_part}</li>'
            )
        qid_html = queue_view.render_qid_link(qid, full)
        rows.append(
            f'<details data-key="{e(qid)}" data-cats="{e(cats)}">'
            f'<summary>{qid_html} {" ".join(badges)} {e(it.get("summary") or "")}</summary>'
            f'<ul>{"".join(check_lis)}</ul>'
            f'</details>'
        )

    filter_bar = (
        '<div class="ds-filters">'
        '<select data-ds-filter aria-label="仮完了の絞り込み">'
        '<option value="">すべて表示</option>'
        '<option value="answered_ready">回答あり・対処待ち</option>'
        '<option value="attention">要対応（リンク異常・質問欠損）</option>'
        '<option value="hearing_waiting">ヒアリング待ち</option>'
        '<option value="linked_waiting">別対処待ち</option>'
        '<option value="manual_waiting">確認待ち</option>'
        '</select>'
        '</div>'
    )
    return (
        f'<p><small>{" ／ ".join(e(x) for x in summary_bits)}</small></p>'
        + filter_bar
        + ''.join(rows)
    )
