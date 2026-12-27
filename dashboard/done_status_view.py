"""完了ステータス台帳（done-status.json）の純粋な読み取り・ヒアリング突合・dashboard 表示整形。

このモジュールは副作用・shell 実行・config の source を一切行わない（serve.py の GET/HEAD 契約を守る）。
Python 3.9 互換。
"""
import hashlib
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
VALID_KINDS = (
    'provisional_decision',
    'hearing_added',
    'manual_check',
    'operational_task',
    'intent_mismatch',
    'intent_review_error',
    'browser_bug',
)
VALID_STATES = ('open', 'linked', 'resolved')
KIND_LABELS = {
    'provisional_decision': '仮決め',
    'hearing_added': 'ヒアリング',
    'manual_check': '確認',
    'operational_task': '運用タスク',
    'intent_mismatch': '意図ズレ',
    'intent_review_error': '意図未完',
    'browser_bug': '画面不具合',
}
INTENT_STATUS_BADGES = {
    'ok': ('ok', '意図OK'),
    'needs_fix': ('ng', '意図ズレ'),
    'unclear': ('mid', '意図要確認'),
    'error': ('ng', '意図未完'),
}
BROWSER_VERDICT_BADGES = {
    'ok': ('ok', 'ブラウザOK'),
    'ok_unverified_rev': ('mid', 'ブラウザOK（版未証明）'),
    'needs_fix': ('ng', '画面不具合'),
    'unclear': ('mid', '画面要確認'),
    'error': ('ng', 'ブラウザ検証エラー'),
}
RECENT_BROWSER_CHECKS_LIMIT = 10
TASK_PREFIX_LABELS = {
    'PUBLISH': '公開・反映',
}
VISIBLE_ITEMS = 10
TASK_IDS_PREVIEW = 6
_DISPLAY_PREFIX_RE = re.compile(r'^(PUBLISH|CHECK)\s*[:：]\s*')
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


def compute_scenario_hash(
    *,
    check_id,
    check_kind,
    check_source,
    check_fingerprint,
    check_text,
    item_head_oid,
    commit_msg_bytes,
    summary,
    intent_bytes,
    context_bytes,
    app_revision,
    app_build_fingerprint,
):
    """snapshot 時と apply-browser-check 時で完全に共有する単一シナリオハッシュ関数（32 hex）。
    欠損（None）と空（b''）を長さ付きタグで厳密分離し、全 12 入力の曖昧性ゼロ直列化を行う。"""
    def _to_opt_bytes(val):
        if val is None:
            return None
        if isinstance(val, bytes):
            return val
        return str(val).encode('utf-8')

    fields = (
        ('check_id', _to_opt_bytes(check_id)),
        ('check_kind', _to_opt_bytes(check_kind)),
        ('check_source', _to_opt_bytes(check_source)),
        ('check_fingerprint', _to_opt_bytes(check_fingerprint)),
        ('check_text', _to_opt_bytes(check_text)),
        ('item_head_oid', _to_opt_bytes(item_head_oid)),
        ('commit_msg_bytes', _to_opt_bytes(commit_msg_bytes)),
        ('summary', _to_opt_bytes(summary)),
        ('intent_bytes', _to_opt_bytes(intent_bytes)),
        ('context_bytes', _to_opt_bytes(context_bytes)),
        ('app_revision', _to_opt_bytes(app_revision)),
        ('app_build_fingerprint', _to_opt_bytes(app_build_fingerprint)),
    )
    h = hashlib.sha256()
    for tag, bval in fields:
        tb = tag.encode('ascii')
        if bval is None:
            h.update(tb + b':N\n')
        else:
            h.update(tb + b':B:' + str(len(bval)).encode('ascii') + b':' + bval + b'\n')
    return h.hexdigest()[:32]


def is_operational_task(check):
    """PUBLISH: などの明確な運用タスク（要修正ではない ToDo）か。
    既存台帳（kind='manual_check', source='state:PUBLISH'）も後方互換で運用タスクとして扱う。"""
    if not isinstance(check, dict):
        return False
    return check.get('kind') == 'operational_task' or check.get('source') == 'state:PUBLISH'


def parse_task_display(text, source=''):
    """運用タスクのテキストから (prefix, prefix_label, body, normalized_key) を返す。"""
    raw = clean_text(text)
    m = _DISPLAY_PREFIX_RE.match(raw)
    if m:
        prefix = m.group(1)
        body = raw[m.end():].strip() or raw
    elif source.startswith('state:'):
        prefix = source.split(':', 1)[1]
        body = raw
    else:
        prefix = ''
        body = raw
    prefix_label = TASK_PREFIX_LABELS.get(prefix, prefix or '運用タスク')
    key = f'{prefix}: {body}' if prefix else body
    return prefix, prefix_label, body, key


def display_check_text(text):
    """表示用に先頭の機械 prefix（CHECK: / PUBLISH:）を除いた確認本文を返す。"""
    raw = clean_text(text)
    body = _DISPLAY_PREFIX_RE.sub('', raw, count=1).strip()
    return body or raw


def display_summary(qid, summary):
    """要約先頭の重複する Q 番号を取り除いて短く返す。"""
    s = clean_text(summary)
    if qid and s.startswith(qid):
        rest = s[len(qid):]
        if not rest or rest[0] in (' ', '\t', '　', '：', ':'):
            s = rest.lstrip(' \t　：:')
    return s


def derive_status(item_rec):
    """items[Qnn] から status（'done' または 'provisional'）を導出する唯一の規則。
    運用タスク（operational_task / state:PUBLISH）は明確な ToDo であり要修正ではないため、
    仮完了判定に含めない。"""
    checks = item_rec.get('checks') or []
    for c in checks:
        if is_operational_task(c):
            continue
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
    is_task = is_operational_task(check)
    eff_kind = 'operational_task' if is_task else check['kind']
    target_state = None
    category = 'resolved'
    badge_label = '解消済'
    badge_cls = 'ok'

    if state == 'resolved':
        by = check.get('resolved_by') or 'manual'
        if by == 'manual':
            badge_label = '完了' if is_task else '解消済'
        elif by == 'intent_review':
            badge_label = '解消済（意図レビューOK）'
        elif by == 'browser_check':
            badge_label = '解消済（ブラウザ確認OK）'
        else:
            badge_label = f'解消済（{by}完了）'
        badge_cls = 'ok'
        category = 'resolved'
    elif is_task:
        _, p_label, _, _ = parse_task_display(check.get('text') or '', check.get('source') or '')
        category = 'operational_task'
        badge_label = p_label
        badge_cls = 'excl'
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
        if eff_kind == 'intent_mismatch':
            category = 'intent_mismatch'
            badge_label = '意図ズレ'
            badge_cls = 'ng'
        elif eff_kind == 'intent_review_error':
            category = 'attention'
            badge_label = '意図レビュー未完'
            badge_cls = 'ng'
        elif eff_kind == 'browser_bug':
            category = 'attention'
            badge_label = '画面不具合'
            badge_cls = 'ng'
        elif h_entries:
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

    raw_text = check.get('text') or ''
    raw_ev = check.get('evidence')
    evidence = None
    if isinstance(raw_ev, dict):
        ev_verdict = clean_text(raw_ev.get('verdict') or '', 40)
        vb_cls, vb_label = BROWSER_VERDICT_BADGES.get(ev_verdict, ('out', ev_verdict))
        evidence = {
            'kind': clean_text(raw_ev.get('kind') or '', 40),
            'run_id': clean_text(raw_ev.get('run_id') or '', 64),
            'verdict': ev_verdict,
            'badge_cls': vb_cls,
            'badge_label': vb_label,
            'checked_at': clean_text(raw_ev.get('checked_at') or '', 32),
            'item_head_oid': clean_text(raw_ev.get('item_head_oid') or '', 64) if raw_ev.get('item_head_oid') else None,
            'app_revision': clean_text(raw_ev.get('app_revision') or '', 64) if raw_ev.get('app_revision') else None,
            'app_build_fingerprint': clean_text(raw_ev.get('app_build_fingerprint') or '', 80) if raw_ev.get('app_build_fingerprint') else None,
            'scenario_hash': clean_text(raw_ev.get('scenario_hash') or '', 64),
            'report_path': clean_text(raw_ev.get('report_path') or '', 200),
            'screenshots': [
                clean_text(s, 200) for s in (raw_ev.get('screenshots') or [])
                if isinstance(s, str) and s.strip()
            ][:10],
            'summary': clean_text(raw_ev.get('summary') or '', 240),
        }
    return {
        'id': check['id'],
        'kind': eff_kind,
        'kind_label': KIND_LABELS.get(eff_kind, eff_kind),
        'is_task': is_task,
        'source': check.get('source') or '',
        'state': state,
        'category': category,
        'badge_label': badge_label,
        'badge_cls': badge_cls,
        'text': raw_text,
        'display_text': display_check_text(raw_text),
        'note': check.get('note') or '',
        'linked_item': linked,
        'linked_target_state': target_state,
        'hearings': h_entries,
        'evidence': evidence,
        'created_at': check.get('created_at') or '',
        'resolved_at': check.get('resolved_at') or '',
        'resolved_by': check.get('resolved_by') or '',
    }


def summarize_intent_review(rec):
    """items[Qnn].intent_review を破損耐性つきで表示用辞書へ整形する（純粋読取）。"""
    ir = rec.get('intent_review') if isinstance(rec, dict) else None
    if not isinstance(ir, dict):
        return None
    status = ir.get('status')
    if not isinstance(status, str) or not status:
        return None
    badge_cls, badge_label = INTENT_STATUS_BADGES.get(status, ('', ''))
    try:
        gen = int(ir.get('review_generation') or 0)
    except (TypeError, ValueError):
        gen = 0
    try:
        fcnt = int(ir.get('findings_count') or 0)
    except (TypeError, ValueError):
        fcnt = 0
    if status == 'needs_fix' and fcnt > 0:
        badge_label = f'意図ズレ {fcnt}件'
    return {
        'review_id': clean_text(ir.get('review_id') or '', 64),
        'review_generation': max(0, gen),
        'status': status,
        'source': clean_text(ir.get('source') or '', 32),
        'intent_hash': clean_text(ir.get('intent_hash') or '', 32),
        'reviewed_at': clean_text(ir.get('reviewed_at') or '', 32),
        'backend': clean_text(ir.get('backend') or '', 32),
        'model': clean_text(ir.get('model') or '', 80),
        'base_oid': clean_text(ir.get('base_oid') or '', 64),
        'head_oid': clean_text(ir.get('head_oid') or '', 64),
        'summary': clean_text(ir.get('summary') or '', 400),
        'findings_count': max(0, fcnt),
        'error': clean_text(ir.get('error') or '', 300),
        'report_path': clean_text(ir.get('report_path') or '', 200),
        'badge_cls': badge_cls,
        'badge_label': badge_label,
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
            if is_operational_task(c) or c.get('state') == 'resolved':
                continue
            for num in c.get('hearing_ids') or []:
                out.setdefault(num, set()).add(qid)
    return {num: sorted(qids, key=_qid_sort_key) for num, qids in out.items()}


def _empty_counts():
    return {
        'provisional': 0,
        'done': 0,
        'answered_ready': 0,
        'hearing_waiting': 0,
        'linked_waiting': 0,
        'manual_waiting': 0,
        'intent_mismatch': 0,
        'intent_ok': 0,
        'intent_error': 0,
        'attention': 0,
        'tasks': 0,
        'task_entries': 0,
        'tasks_ready': 0,
        'tasks_blocked': 0,
    }


def build_view(relay_dir):
    """dashboard（build.py / now.py / serve.py）と CLI 共通の view model を返す（純粋読取）。"""
    st, data, err = load_ledger(relay_dir)
    if st == 'missing':
        return {
            'state': 'missing',
            'error': '',
            'counts': _empty_counts(),
            'cache_status': 'missing',
            'items': [],
            'tasks': [],
            'all_items': [],
            'recent_browser_checks': [],
            'summary_line': '',
            'related_by_hearing': {},
        }
    if st != 'ok':
        msg = f'完了ステータス台帳（{LEDGER_FILENAME}）を読めない（{st}：{err}）'
        return {
            'state': st,
            'error': msg,
            'counts': _empty_counts(),
            'cache_status': 'missing',
            'items': [],
            'tasks': [],
            'all_items': [],
            'recent_browser_checks': [],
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
    task_groups = {}
    counts = _empty_counts()

    for qid in sorted(ledger_items.keys(), key=_qid_sort_key):
        rec = ledger_items[qid]
        status = derive_status(rec)
        ir_summary = summarize_intent_review(rec)
        all_eval = [
            evaluate_check(c, ledger_items, cache, todo_lines, done_lines, stopped_lines, running_set)
            for c in (rec.get('checks') or [])
        ]
        eval_checks = [c for c in all_eval if not c['is_task']]
        eval_tasks = [c for c in all_eval if c['is_task']]
        open_checks = [c for c in eval_checks if c['state'] != 'resolved']
        open_tasks = [c for c in eval_tasks if c['state'] != 'resolved']
        cats = {c['category'] for c in open_checks}
        summary = rec.get('summary') or ''
        summary_short = display_summary(qid, summary)
        full_line = item_full_map.get(qid) or f'{qid} {summary}'.strip()
        if ir_summary:
            if ir_summary['status'] == 'ok':
                counts['intent_ok'] += 1
            elif ir_summary['status'] in ('unclear', 'error'):
                counts['intent_error'] += 1
        entry = {
            'id': qid,
            'status': status,
            'origin': rec.get('origin') or 'finish',
            'completion_id': rec.get('completion_id') or '',
            'finished_at': rec.get('finished_at') or '',
            'base_oid': rec.get('base_oid') or '',
            'head_oid': rec.get('head_oid') or '',
            'summary': summary,
            'summary_short': summary_short,
            'full_line': full_line,
            'commits': rec.get('commits') or [],
            'intent_review': ir_summary,
            'open_count': len(open_checks),
            'total_checks': len(eval_checks),
            'open_task_count': len(open_tasks),
            'categories': sorted(cats),
            'checks': eval_checks,
            'tasks': eval_tasks,
        }
        all_items.append(entry)
        item_ready = (status == 'done')
        for t in open_tasks:
            prefix, prefix_label, body, key = parse_task_display(t['text'], t['source'])
            grp = task_groups.setdefault(key, {
                'key': key,
                'prefix': prefix,
                'prefix_label': prefix_label,
                'label': body,
                'text': t['text'],
                'items': [],
                'ready_count': 0,
                'blocked_count': 0,
            })
            grp['items'].append({
                'id': qid,
                'check_id': t['id'],
                'full_line': full_line,
                'summary': summary_short,
                'ready': item_ready,
            })
            if item_ready:
                grp['ready_count'] += 1
                counts['tasks_ready'] += 1
            else:
                grp['blocked_count'] += 1
                counts['tasks_blocked'] += 1
        if status == 'provisional':
            provisional_items.append(entry)
            counts['provisional'] += 1
            for cat in ('answered_ready', 'hearing_waiting', 'linked_waiting', 'manual_waiting', 'intent_mismatch', 'attention'):
                if cat in cats:
                    counts[cat] += 1
            for c in open_checks:
                for h in c['hearings']:
                    related_by_hearing.setdefault(h['number'], set()).add(qid)
        else:
            counts['done'] += 1

    grouped_tasks = []
    for grp in sorted(task_groups.values(), key=lambda g: (-len(g['items']), g['key'])):
        grp['count'] = len(grp['items'])
        grouped_tasks.append(grp)
    counts['tasks'] = len(grouped_tasks)
    counts['task_entries'] = sum(g['count'] for g in grouped_tasks)

    parts = []
    if counts['provisional']:
        sub = []
        if counts['intent_mismatch']:
            sub.append(f'意図ズレ {counts["intent_mismatch"]}')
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
    if counts['tasks']:
        t_sub = []
        if counts['tasks_ready']:
            t_sub.append(f'公開可能 {counts["tasks_ready"]}')
        if counts['tasks_blocked']:
            t_sub.append(f'先にチェック {counts["tasks_blocked"]}')
        t_tail = f'（{"・".join(t_sub)}）' if t_sub else ''
        parts.append(f'運用タスク {counts["tasks"]}件{t_tail}')

    recent_browser_checks = []
    for entry in all_items:
        for c in entry.get('checks') or []:
            ev = c.get('evidence')
            if c.get('state') == 'resolved' and isinstance(ev, dict) and ev.get('kind') == 'browser_check':
                recent_browser_checks.append({
                    'item_id': entry['id'],
                    'full_line': entry.get('full_line') or entry['id'],
                    'check_id': c['id'],
                    'display_text': c.get('display_text') or '',
                    'verdict': ev.get('verdict') or 'ok',
                    'badge_cls': ev.get('badge_cls') or 'ok',
                    'badge_label': ev.get('badge_label') or 'ブラウザOK',
                    'checked_at': ev.get('checked_at') or c.get('resolved_at') or '',
                    'resolved_by': c.get('resolved_by') or '',
                    'summary': ev.get('summary') or c.get('note') or '',
                    'screenshots': list(ev.get('screenshots') or []),
                })
    recent_browser_checks.sort(key=lambda r: (r.get('checked_at') or '', r.get('item_id') or '', r.get('check_id') or ''), reverse=True)
    recent_browser_checks = recent_browser_checks[:RECENT_BROWSER_CHECKS_LIMIT]

    return {
        'state': 'ok',
        'error': '',
        'counts': counts,
        'cache_status': cache.get('status') or 'missing',
        'cache_generated_at': cache.get('generated_at') or '',
        'items': provisional_items,
        'tasks': grouped_tasks,
        'all_items': all_items,
        'recent_browser_checks': recent_browser_checks,
        'summary_line': '／'.join(parts),
        'related_by_hearing': {str(k): sorted(v, key=_qid_sort_key) for k, v in related_by_hearing.items()},
    }


def _render_tasks_box(tasks):
    """明確な運用タスク（PUBLISH 等）を内容ごとにまとめた ToDo ボックス HTML を返す。"""
    if not tasks:
        return ''
    e = html.escape
    lis = []
    for t in tasks:
        t_items = t.get('items') or []
        head = [queue_view.render_qid_link(x['id'], x.get('full_line') or x['id']) for x in t_items[:TASK_IDS_PREVIEW]]
        rest = t_items[TASK_IDS_PREVIEW:]
        ids_html = '・'.join(head)
        if rest:
            rest_links = '・'.join(queue_view.render_qid_link(x['id'], x.get('full_line') or x['id']) for x in rest)
            ids_html += f' <details class="ds-more-ids"><summary>ほか{len(rest)}件</summary><span>{rest_links}</span></details>'
        gate_bits = []
        r_cnt = int(t.get('ready_count') or 0)
        b_cnt = int(t.get('blocked_count') or 0)
        if r_cnt:
            gate_bits.append(f'<span class="t ok">チェック済・公開可能 {r_cnt}件</span>')
        if b_cnt:
            gate_bits.append(f'<span class="t mid">先にチェック {b_cnt}件</span>')
        gate_html = (' ' + ' '.join(gate_bits)) if gate_bits else ''
        lis.append(
            f'<li><span class="t excl">{e(t.get("prefix_label") or "運用タスク")}</span> '
            f'<b>{e(t.get("label") or t.get("text") or "")}</b>{gate_html} '
            f'<small>（対象 {len(t_items)}件：{ids_html}）</small></li>'
        )
    return (
        '<div class="ds-tasks">'
        '<div class="ds-tasks-head"><b>運用タスク（要修正ではない ToDo）</b>'
        '<small>チェック済のみ一括消化：<code>agent-relay &lt;案件&gt; done-status resolve-publish</code></small></div>'
        f'<ul>{"".join(lis)}</ul>'
        '</div>'
    )


def _shot_link_html(rel_path, label, evidence_url_prefix=''):
    e = html.escape
    fname = os.path.basename(str(rel_path or ''))
    if not fname:
        return ''
    href = f'{evidence_url_prefix}{fname}' if evidence_url_prefix else f'intents/browser-checks/{fname}'
    return f'<a class="ds-shot-link" href="{e(href)}" data-shot-file="{e(fname)}" target="_blank" rel="noopener">{e(label)}</a>'


def _render_evidence_html(ev, evidence_url_prefix=''):
    if not isinstance(ev, dict) or ev.get('kind') != 'browser_check':
        return ''
    e = html.escape
    b_cls = ev.get('badge_cls') or 'out'
    b_lbl = ev.get('badge_label') or ev.get('verdict') or 'ブラウザ確認'
    shots = ev.get('screenshots') or []
    shot_links = ' '.join(
        _shot_link_html(s, f'スクショ{i}', evidence_url_prefix=evidence_url_prefix)
        for i, s in enumerate(shots, 1)
    )
    summary_s = f' <small>{e(ev["summary"])}</small>' if ev.get('summary') else ''
    shots_s = f' <span class="ds-shots">{shot_links}</span>' if shot_links else ''
    return f'<div class="ds-ev"><span class="t {e(b_cls)}">{e(b_lbl)}</span>{summary_s}{shots_s}</div>'


def _render_browser_history_box(recent, evidence_url_prefix=''):
    if not recent:
        return ''
    e = html.escape
    lis = []
    for r in recent:
        qid_html = queue_view.render_qid_link(r['item_id'], r.get('full_line') or r['item_id'])
        shots = r.get('screenshots') or []
        shot_links = ' '.join(
            _shot_link_html(s, f'スクショ{i}', evidence_url_prefix=evidence_url_prefix)
            for i, s in enumerate(shots, 1)
        )
        shots_s = f' <span class="ds-shots">{shot_links}</span>' if shot_links else ''
        at_s = f' <small>({e(r["checked_at"])})</small>' if r.get('checked_at') else ''
        sum_s = f' <small>— {e(r["summary"])}</small>' if r.get('summary') else ''
        lis.append(
            f'<li>{qid_html} <code class="ds-cid">{e(r["check_id"])}</code> '
            f'<span class="t {e(r.get("badge_cls") or "ok")}">{e(r.get("badge_label") or "ブラウザOK")}</span> '
            f'<span class="ds-body">{e(r.get("display_text") or "")}</span>{sum_s}{shots_s}{at_s}</li>'
        )
    return (
        f'<details class="ds-browser-history"><summary>直近のブラウザ確認済み証跡（{len(recent)}件）</summary>'
        f'<ul>{"".join(lis)}</ul></details>'
    )


def html_of(view, evidence_url_prefix=''):
    """build.py・serve.py fallback 用の静的 HTML 描画（JS の renderDoneStatusPanel と同じ構造）。"""
    e = html.escape
    st = view.get('state')
    if st in ('invalid', 'unsupported_schema'):
        return f'<p><span class="t ng">⛔ {e(view.get("error") or "台帳エラー")}</span></p>'
    items = view.get('items') or []
    tasks = view.get('tasks') or []
    recent_bc = view.get('recent_browser_checks') or []
    counts = view.get('counts') or {}
    tasks_html = _render_tasks_box(tasks)
    history_html = _render_browser_history_box(recent_bc, evidence_url_prefix=evidence_url_prefix)
    if not items:
        if st == 'missing' and not tasks:
            note = 'まだ記録なし'
        else:
            note = f'仮完了・要確認なし（台帳上の正式完了 {counts.get("done", 0)}件）'
        return f'{tasks_html}<p><small>{e(note)}</small></p>{history_html}'

    summary_bits = [f'仮完了 {counts.get("provisional", 0)}件']
    if counts.get('intent_mismatch'):
        summary_bits.append(f'意図ズレ {counts["intent_mismatch"]}件')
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

    cards = []
    for idx, it in enumerate(items):
        qid = it['id']
        full = it.get('full_line') or qid
        cats = ' '.join(it.get('categories') or [])
        all_ch = it.get('checks') or []
        open_checks = [c for c in all_ch if c['state'] != 'resolved']
        resolved_checks = [c for c in all_ch if c['state'] == 'resolved']
        badges = []
        seen_b = set()
        ir = it.get('intent_review')
        if isinstance(ir, dict) and ir.get('badge_label') and ir.get('status') == 'ok':
            key = (ir['badge_cls'], ir['badge_label'])
            seen_b.add(key)
            badges.append(f'<span class="t {e(ir["badge_cls"])}">{e(ir["badge_label"])}</span>')
        for c in open_checks:
            key = (c['badge_cls'], c['badge_label'])
            if key not in seen_b:
                seen_b.add(key)
                badges.append(f'<span class="t {e(c["badge_cls"])}">{e(c["badge_label"])}</span>')

        def render_check_li(c, resolved=False):
            h_tags = ''.join(
                f' <span class="t {e("ok" if h["status"] in ("answered", "unnecessary") else ("ng" if h["status"] == "missing" else "mid"))}">'
                f'#{h["number"]} {e(h["raw_state"])}</span>'
                for h in (c.get('hearings') or [])
            )
            state_tag = ''
            if resolved or len(open_checks) > 1 or c['category'] in ('answered_ready', 'attention', 'linked_waiting', 'intent_mismatch'):
                state_tag = f' <span class="t {e(c["badge_cls"])}">{e(c["badge_label"])}</span>'
            body = c.get('display_text') or display_check_text(c.get('text') or '')
            note_part = f' <small>— {e(c["note"])}</small>' if c.get('note') else ''
            ev_part = _render_evidence_html(c.get('evidence'), evidence_url_prefix=evidence_url_prefix)
            cls_attr = ' class="ds-resolved"' if resolved else ''
            return (
                f'<li{cls_attr}><span class="t out">{e(c["kind_label"])}</span>'
                f'{state_tag}{h_tags} '
                f'<span class="ds-body">{e(body)}</span>{note_part} '
                f'<code class="ds-cid">{e(c["id"])}</code>{ev_part}</li>'
            )

        check_lis = [render_check_li(c, False) for c in open_checks]
        check_lis.extend(render_check_li(c, True) for c in resolved_checks)
        qid_html = queue_view.render_qid_link(qid, full)
        summary_short = it.get('summary_short') or display_summary(qid, it.get('summary') or '')
        summary_html = f'<span class="ds-summary">{e(summary_short)}</span>' if summary_short else ''
        cards.append(
            f'<div class="ds-card" data-key="{e(qid)}" data-cats="{e(cats)}">'
            f'<div class="ds-card-head">{qid_html} {" ".join(badges)} {summary_html}</div>'
            f'<ul class="ds-checks">{"".join(check_lis)}</ul>'
            f'</div>'
        )

    head_cards = cards[:VISIBLE_ITEMS]
    rest_cards = cards[VISIBLE_ITEMS:]
    tail_html = (
        f'<details class="fold-more"><summary>前の{len(rest_cards)}件</summary>'
        f'<div class="ds-list">{"".join(rest_cards)}</div></details>'
        if rest_cards else ''
    )

    filter_bar = (
        '<div class="ds-filters">'
        '<select data-ds-filter aria-label="仮完了の絞り込み">'
        '<option value="">すべて表示</option>'
        '<option value="intent_mismatch">意図ズレ</option>'
        '<option value="answered_ready">回答あり・対処待ち</option>'
        '<option value="attention">要対応（リンク異常・未完・質問欠損）</option>'
        '<option value="hearing_waiting">ヒアリング待ち</option>'
        '<option value="linked_waiting">別対処待ち</option>'
        '<option value="manual_waiting">確認待ち</option>'
        '</select>'
        '</div>'
    )
    return (
        tasks_html
        + f'<p><small>{" ／ ".join(e(x) for x in summary_bits)}</small></p>'
        + filter_bar
        + f'<div class="ds-list">{"".join(head_cards)}</div>'
        + tail_html
        + history_html
    )
