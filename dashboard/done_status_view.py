"""完了ステータス台帳（done-status.json）の純粋な読み取り・ヒアリング突合・dashboard 表示整形。

このモジュールは副作用・shell 実行・config の source を一切行わない（serve.py の GET/HEAD 契約を守る）。
Python 3.9 互換。
"""
import datetime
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
REQUESTERS_FILENAME = 'requesters.json'
TEXT_MAX_LEN = 160
QID_RE = re.compile(r'^Q\d+$')
CID_RE = re.compile(r'^C\d+$')
VALID_REQUESTER_TOOLS = ('claude', 'codex', 'gemini', 'agy')
REQUESTER_SESSION_RE = re.compile(r'^[A-Za-z0-9._:@/\-]{1,128}$')
HUMAN_KINDS = ('provisional_decision', 'hearing_added', 'undeclared_decision')
OUTCOMES = ('kept', 'changed', 'not_applicable', 'unverified')
RESOLVE_OUTCOMES = ('kept', 'not_applicable', 'unverified')
DECISION_FIELD_SPECS = (
    ('screen', '画面', True),
    ('trigger', 'きっかけ', True),
    ('condition', '起きる条件', True),
    ('decision', '決めたこと', True),
    ('example', '例', True),
    ('alternatives', 'ほかの案', False),
    ('basis', 'よりどころ', True),
    ('fix_target', '違ったら直す所', False),
)
DECISION_FIELD_KEYS = tuple(k for k, _, _ in DECISION_FIELD_SPECS)
DECISION_REQUIRED_KEYS = tuple(k for k, _, req in DECISION_FIELD_SPECS if req)
DECISION_LABEL_TO_KEY = {lbl: k for k, lbl, _ in DECISION_FIELD_SPECS}
DECISION_KEY_TO_LABEL = {k: lbl for k, lbl, _ in DECISION_FIELD_SPECS}
DECISION_FIELD_MAX_LEN = 2000
DECISION_TEXT_MAX_LEN = 4000
LIKELY_NOT_APPLICABLE_PHRASE = '今の前提では起きない'
DECISION_DECLARATION_NONE_MARK = '届け出：なし（計算・権限・データ・業務を見た）'
_DECISION_LABEL_ALT = '|'.join(re.escape(lbl) for _, lbl, _ in DECISION_FIELD_SPECS)
_DECISION_LABEL_RE = re.compile(rf'(?:(?<=^)|(?<=[\s／/|]))({_DECISION_LABEL_ALT})\s*[:：]')
_DECISION_LINE_START_LABEL_RE = re.compile(rf'^\s*({_DECISION_LABEL_ALT})\s*[:：]')
_DECISION_EMPTY_TOKENS = frozenset({
    '', '…', '...', '⋯', '・・・', '···', '-', '--', '---', '—', '―', '–', 'ー',
    '同上', '同左', '上記', '同前', '省略', '記載なし', '未記入', 'n/a', 'na', 'tbd', 'todo',
})
_DECISION_NONE_TOKENS = frozenset({'なし', '無し', '特になし', 'とくになし', 'none'})
_NO_BASIS_RE = re.compile(r'^なし(?:$|[（(：:\s。、])')
AUTHOR_ERROR_CAUSES = (
    '未決定を手本にした',
    '決まっている手本を探さなかった',
    '業務の意味を確かめなかった',
    '考え方が書かれていなかった',
    'その他',
)
PREMISE_CHANGE_CAUSE = '前提の機能・決まりが変わった'
CAUSES = AUTHOR_ERROR_CAUSES + (PREMISE_CHANGE_CAUSE,)
VALID_KINDS = (
    'undeclared_decision',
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
    'undeclared_decision': '未届けの業務判断',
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
    'publish_pending': '公開待ち',
    'done': '完全完了',
    'stopped': '止めたもの',
    'canceled': '取り消し',
    'missing': '不在',
    'legacy_done': '台帳外で済み',
}
STATUS_DISPLAY_LABELS = {
    'provisional': '仮完了（要確認）',
    'publish_pending': 'チェック済・公開待ち',
    'done': '完全完了',
}
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]')


def clean_text(text, max_len=TEXT_MAX_LEN):
    s = _CONTROL_RE.sub(' ', str(text or ''))
    s = ' '.join(s.split())
    if len(s) > max_len:
        s = s[:max_len - 1] + '…'
    return s


def split_decision_entries(raw_text):
    """decisions.md の本文を 1 件ごとのテキストに分割する（1件1行・複数行ブロック両対応）。"""
    entries = []
    for raw in str(raw_text or '').splitlines():
        line = raw.strip()
        if not line or re.match(r'^#{1,6}\s', line):
            continue
        is_bullet = bool(re.match(r'^(?:[-*+]|\d+[.)])\s+', line))
        m_start = _DECISION_LINE_START_LABEL_RE.match(line)
        if entries and not is_bullet and m_start and m_start.group(1) != '画面':
            entries[-1] = entries[-1] + '\n' + line
        else:
            entries.append(line)
    return entries


def parse_decision_entry(raw_text):
    """1 件の届け出から欄ラベル（画面・きっかけ…）を切り出して (fields_dict, has_labels) を返す。"""
    src = str(raw_text or '')
    matches = list(_DECISION_LABEL_RE.finditer(src))
    if not matches:
        return {}, False
    fields = {}
    for idx, m in enumerate(matches):
        key = DECISION_LABEL_TO_KEY[m.group(1)]
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(src)
        chunk = src[start:end]
        chunk = re.sub(r'\s*[／|]\s*$', '', chunk)
        val = clean_text(chunk, DECISION_FIELD_MAX_LEN)
        if key not in fields or val:
            fields[key] = val
    return fields, True


def is_empty_decision_value(val, allow_none=False):
    """欄の値が空・プレースホルダ（…・同上 等）だけかを判定する。"""
    s = clean_text(val or '', DECISION_FIELD_MAX_LEN).strip()
    if not s:
        return True
    stripped = s.strip('（）()[]【】「」『』"\' ')
    low = stripped.lower()
    if low in _DECISION_EMPTY_TOKENS:
        return True
    if not allow_none and low in _DECISION_NONE_TOKENS:
        return True
    return False


def validate_decisions_text(raw_text):
    """decisions.md 全文の必須 6 欄を検査し (ok, entries, errors) を返す。"""
    raw_entries = split_decision_entries(raw_text)
    if not raw_entries:
        return False, [], ['届け出がありません']
    parsed = []
    errors = []
    for idx, entry in enumerate(raw_entries, 1):
        fields, _ = parse_decision_entry(entry)
        missing = []
        for key, label, required in DECISION_FIELD_SPECS:
            if not required:
                continue
            if is_empty_decision_value(fields.get(key, ''), allow_none=(key == 'basis')):
                missing.append(label)
        if missing:
            errors.append(f'{idx}件目：不足または空の欄 → {"・".join(missing)}')
        parsed.append(fields)
    return (len(errors) == 0), parsed, errors


def is_no_basis_decision(fields):
    if not isinstance(fields, dict):
        return False
    basis = str(fields.get('basis') or '').strip()
    return bool(_NO_BASIS_RE.match(basis))


def is_likely_not_applicable_decision(fields):
    if not isinstance(fields, dict):
        return False
    cond = str(fields.get('condition') or '')
    return LIKELY_NOT_APPLICABLE_PHRASE in cond


def format_decision_fields_lines(fields, indent='    '):
    if not isinstance(fields, dict):
        return []
    lines = []
    for key, label, _ in DECISION_FIELD_SPECS:
        val = str(fields.get(key) or '').strip()
        if val:
            lines.append(f'{indent}{label}：{val}')
    return lines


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


def parse_requester_spec(spec):
    """'<tool>:<session_id>' を検証して (tool, session_id, err) を返す。"""
    raw = str(spec or '').strip()
    if ':' not in raw:
        return '', '', '依頼主は <tool>:<session_id> 形式で指定してください（例：claude:<id>, codex:<id>, gemini:<id>, agy:<id>）'
    tool_raw, sid_raw = raw.split(':', 1)
    tool = tool_raw.strip().lower()
    sid = sid_raw.strip()
    if tool not in VALID_REQUESTER_TOOLS:
        return '', '', f'未対応の依頼主ツール：{tool!r}（許可：{", ".join(VALID_REQUESTER_TOOLS)}）'
    if not REQUESTER_SESSION_RE.match(sid):
        return '', '', f'不正な session_id：{sid!r}（英数字と . _ : @ / - のみ 128 文字以内）'
    return tool, sid, ''


def resume_command_for(tool, session_id):
    if not tool or not session_id:
        return ''
    if tool == 'claude':
        return f'claude --resume {session_id}'
    if tool == 'codex':
        return f'codex resume {session_id}'
    if tool == 'gemini':
        return f'gemini --resume {session_id}'
    if tool == 'agy':
        return f'agy --resume {session_id}'
    return f'{tool} {session_id}'


def normalize_requester(raw):
    """台帳・requesters.json の依頼主辞書を安全な表示用辞書へ正規化する（不正なら None）。"""
    if not isinstance(raw, dict):
        return None
    tool = str(raw.get('tool') or '').strip().lower()
    sid = str(raw.get('session_id') or '').strip()
    if tool not in VALID_REQUESTER_TOOLS or not REQUESTER_SESSION_RE.match(sid):
        return None
    label = clean_text(raw.get('label') or '', 80)
    short_id = sid if len(sid) <= 12 else (sid[:8] + '…')
    key = f'{tool}:{sid}'
    return {
        'tool': tool,
        'session_id': sid,
        'short_id': short_id,
        'label': label,
        'key': key,
        'resume_cmd': resume_command_for(tool, sid),
        'recorded_at': clean_text(raw.get('recorded_at') or '', 32),
        'assignment_id': clean_text(raw.get('assignment_id') or '', 48),
    }


def load_requesters_checked(relay_dir):
    """<DIR>/requesters.json を状態付きで読み取り (status, valid_map, invalid_qids) を返す。
    status:
      - 'missing': ファイル未作成（正常に 0 件）
      - 'ok': 正常読取
      - 'error': symlink・読取失敗・JSON 破損・形式不正
    """
    path = Path(relay_dir) / REQUESTERS_FILENAME
    if path.is_symlink():
        return 'error', {}, set()
    if not path.exists():
        return 'missing', {}, set()
    if not path.is_file():
        return 'error', {}, set()
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 'error', {}, set()
    if not isinstance(raw, dict) or not isinstance(raw.get('items'), dict):
        return 'error', {}, set()
    out = {}
    invalid_qids = set()
    for qid, rec in raw['items'].items():
        if not isinstance(qid, str) or not QID_RE.match(qid):
            continue
        norm = normalize_requester(rec)
        if norm:
            out[qid] = norm
        else:
            invalid_qids.add(qid)
    return 'ok', out, invalid_qids


def load_requesters(relay_dir):
    """<DIR>/requesters.json を純粋に読み取り {Qnn: normalized_requester} を返す。"""
    status, out, _ = load_requesters_checked(relay_dir)
    return out if status == 'ok' else {}


def is_checks_cleared(item_rec):
    """運用タスク（PUBLISH 等）以外の要確認チェックがすべて解消済みか。"""
    checks = item_rec.get('checks') or []
    for c in checks:
        if is_operational_task(c):
            continue
        if c.get('state') != 'resolved':
            return False
    return True


def derive_status(item_rec):
    """items[Qnn] から 3 段階ステータスを導出する唯一の規則。
    - provisional: 要確認チェック（非運用タスク）が 1 件以上未解消
    - publish_pending: 要確認チェックはすべて解消済みだが、PUBLISH 等の運用タスクが未消化
    - done: 要確認チェックも運用タスク（PUBLISH 等）もすべて解消済み（完全完了）"""
    if not is_checks_cleared(item_rec):
        return 'provisional'
    checks = item_rec.get('checks') or []
    for c in checks:
        if is_operational_task(c) and c.get('state') != 'resolved':
            return 'publish_pending'
    return 'done'


def _validate_answer_entry(entry):
    if not isinstance(entry, dict):
        return False
    if (entry.get('outcome') not in OUTCOMES
            or not isinstance(entry.get('human_answer'), str)
            or not isinstance(entry.get('cause', ''), str)
            or not isinstance(entry.get('reason', ''), str)
            or not isinstance(entry.get('verify_when', ''), str)):
        return False
    try:
        datetime.datetime.fromisoformat(entry.get('answered_at'))
    except (TypeError, ValueError):
        return False
    return True


def _validate_check(c):
    if not isinstance(c, dict):
        return False
    if not isinstance(c.get('id'), str) or not CID_RE.match(c['id']):
        return False
    if c.get('kind') not in VALID_KINDS:
        return False
    if c.get('state') not in VALID_STATES:
        return False
    if 'answered_at' in c:
        if not _validate_answer_entry(c):
            return False
    if 'answer_history' in c:
        hist = c.get('answer_history')
        if not isinstance(hist, list) or not all(_validate_answer_entry(h) for h in hist):
            return False
    if 'decision_fields' in c and c['decision_fields'] is not None:
        df = c['decision_fields']
        if (not isinstance(df, dict)
                or any(k not in DECISION_FIELD_KEYS or not isinstance(v, str) for k, v in df.items())):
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
    window = raw.get('decision_window', [])
    if not isinstance(window, list) or any(
            not isinstance(entry, list) or len(entry) != 2 or not all(isinstance(v, str) for v in entry)
            or entry[0] not in items for entry in window):
        return 'invalid', None, '業務判断の集計対象が不正'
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
        outcome = check.get('outcome') or ''
        badge_cls = 'ok'
        if by == 'manual':
            if outcome == 'unverified':
                badge_label = '未確認のまま進行'
                badge_cls = 'mid'
            elif outcome == 'not_applicable':
                badge_label = '該当なし（起きない）'
                badge_cls = 'out'
            else:
                badge_label = '完了' if is_task else '解消済'
        elif by == 'intent_review':
            badge_label = '解消済（意図レビューOK）'
        elif by == 'browser_check':
            badge_label = '解消済（ブラウザ確認OK）'
        elif by == 'linked_done':
            badge_label = f'解消済（{linked}に紐づけ）' if linked else '解消済（完了済項目に紐づけ）'
        else:
            badge_label = f'解消済（{by}完了）'
        category = 'resolved'
    elif is_task:
        _, p_label, _, _ = parse_task_display(check.get('text') or '', check.get('source') or '')
        category = 'operational_task'
        badge_label = p_label
        badge_cls = 'excl'
    elif state == 'linked':
        target_state = classify_target_item(linked, ledger_items, todo_lines, done_lines, stopped_lines, running_set)
        t_label = LINK_TARGET_LABELS.get(target_state, target_state)
        if target_state in ('running', 'todo', 'provisional', 'publish_pending'):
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
    raw_df = check.get('decision_fields')
    decision_fields = None
    if isinstance(raw_df, dict):
        cleaned_df = {
            k: clean_text(raw_df[k], DECISION_FIELD_MAX_LEN)
            for k in DECISION_FIELD_KEYS
            if k in raw_df and isinstance(raw_df[k], str) and raw_df[k].strip()
        }
        if cleaned_df:
            decision_fields = cleaned_df
    no_basis = is_no_basis_decision(decision_fields)
    likely_not_applicable = is_likely_not_applicable_decision(decision_fields)
    if decision_fields and decision_fields.get('decision'):
        disp_text = decision_fields['decision']
    elif eff_kind in ('undeclared_decision', 'provisional_decision'):
        disp_text = raw_text
    else:
        disp_text = display_check_text(raw_text)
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
        'display_text': disp_text,
        'decision_fields': decision_fields,
        'no_basis': no_basis,
        'likely_not_applicable': likely_not_applicable,
        'human_answer': check.get('human_answer', ''),
        'outcome': check.get('outcome', ''),
        'cause': check.get('cause', ''),
        'reason': check.get('reason', ''),
        'verify_when': check.get('verify_when', ''),
        'answered_at': check.get('answered_at', ''),
        'answer_history': list(check.get('answer_history') or []),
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
        'publish_pending': 0,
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
        'unverified': 0,
    }


def build_handoff_text(view, project_name='<案件>', *, qid=None, requester_key=None):
    """依頼主セッションへそのまま貼り付けて伝達できる報告テキストを生成する。"""
    all_items = view.get('all_items') or []
    selected = []
    for it in all_items:
        if qid and it['id'] != qid:
            continue
        req = it.get('requester')
        if requester_key and (not isinstance(req, dict) or req.get('key') != requester_key):
            continue
        if not qid and it.get('status') == 'done':
            continue
        selected.append(it)

    if not selected:
        return '該当する未完了・公開待ち項目はありません。'

    prov = [it for it in selected if it['status'] == 'provisional']
    pub = [it for it in selected if it['status'] == 'publish_pending']
    done_sel = [it for it in selected if it['status'] == 'done']

    lines = [f'【agent-relay {project_name} 完了・確認レポート】']
    if requester_key:
        req_obj = next((it.get('requester') for it in selected if isinstance(it.get('requester'), dict)), None)
        if req_obj:
            lbl = f'（{req_obj["label"]}）' if req_obj.get('label') else ''
            lines.append(f'依頼主：{req_obj["tool"]}:{req_obj["session_id"]}{lbl}')
            if req_obj.get('resume_cmd'):
                lines.append(f'再開コマンド：{req_obj["resume_cmd"]}')

    if pub:
        pub_ids = '・'.join(it['id'] for it in pub)
        lines.append('')
        lines.append(f'■ チェック済・公開待ち（公開後に完全完了）：{len(pub)}件（{pub_ids}）')
        for it in pub:
            t_labels = ', '.join(
                parse_task_display(t.get('text') or '', t.get('source') or '')[2]
                for t in (it.get('tasks') or [])
                if t.get('state') != 'resolved'
            )
            lines.append(f'- {it["id"]} [{t_labels or "PUBLISH"}] {it.get("summary_short") or it.get("summary") or ""}')
        lines.append(f'公開後の消化コマンド：agent-relay {project_name} done-status resolve-publish --note "公開済"')

    if prov:
        lines.append('')
        lines.append(f'■ 仮完了・要確認（先に確認／修正が必要）：{len(prov)}件')
        for it in prov:
            lines.append(f'- {it["id"]} {it.get("summary_short") or it.get("summary") or ""}')
            for c in it.get('checks') or []:
                if c.get('state') == 'resolved':
                    continue
                lines.append(f'  - {c["id"]} [{c["kind_label"]}/{c["badge_label"]}] {c.get("display_text") or c.get("text") or ""}')
                ev = c.get('evidence')
                if isinstance(ev, dict) and ev.get('kind') == 'browser_check':
                    lines.append(f'    ブラウザ確認({ev.get("verdict")})：{ev.get("summary") or ""}')
                    if ev.get('screenshots'):
                        lines.append(f'    スクショ：{", ".join(ev["screenshots"][:3])}')

    if done_sel:
        lines.append('')
        lines.append(f'■ 完全完了：{len(done_sel)}件（{"・".join(it["id"] for it in done_sel)}）')

    return '\n'.join(lines)


def decision_warning(data):
    window = data.get('decision_window', [])
    if len(window) < 20:
        return ''
    for qid, cid in window:
        for c in data['items'][qid]['checks']:
            if c.get('completion_id') == cid and (
                    c.get('source') == 'decisions.md' or c['kind'] == 'undeclared_decision'):
                return ''
    return '⚠ 直近20項目で業務判断の届け出・未届けの指摘がともに0件です。確認手順を点検してください。'


def decision_weeks(data):
    weeks = {}
    for rec in data['items'].values():
        for c in rec['checks']:
            if not c.get('answered_at'):
                continue
            year, week, _ = datetime.date.fromisoformat(c['answered_at'][:10]).isocalendar()
            row = weeks.setdefault(
                f'{year}-W{week:02}',
                dict(
                    kept=0,
                    changed=0,
                    not_applicable=0,
                    unverified=0,
                    changed_author_error=0,
                    changed_premise=0,
                    causes={},
                    author_error_causes={},
                ),
            )
            outcome = c['outcome']
            row[outcome] += 1
            cause = c.get('cause') or ''
            if outcome == 'changed':
                if cause == PREMISE_CHANGE_CAUSE:
                    row['changed_premise'] += 1
                else:
                    row['changed_author_error'] += 1
            if cause:
                causes = row['causes']
                causes[cause] = causes.get(cause, 0) + 1
                if cause != PREMISE_CHANGE_CAUSE:
                    err_causes = row['author_error_causes']
                    err_causes[cause] = err_causes.get(cause, 0) + 1
    for row in weeks.values():
        denom = row['kept'] + row['changed']
        for key in ('kept', 'changed'):
            row[key + '_percent'] = round(100 * row[key] / denom, 1) if denom else None
    return dict(sorted(weeks.items()))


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
            'publish_pending_items': [],
            'tasks': [],
            'requesters': [],
            'all_items': [],
            'unverified_checks': [],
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
            'publish_pending_items': [],
            'tasks': [],
            'requesters': [],
            'all_items': [],
            'unverified_checks': [],
            'recent_browser_checks': [],
            'summary_line': msg,
            'related_by_hearing': {},
        }

    cache = hearings.read_hearings_cache(relay_dir)
    todo_lines, done_lines, stopped_lines = queue_view.parse_sections(relay_dir)
    running_set = queue_view.running_items(relay_dir)
    ledger_items = data.get('items') or {}
    requesters_map = load_requesters(relay_dir)
    item_full_map = queue_view.item_lines_by_id(todo_lines, done_lines, stopped_lines)
    project_name = Path(relay_dir).name or '<案件>'

    provisional_items = []
    publish_pending_items = []
    all_items = []
    related_by_hearing = {}
    task_groups = {}
    req_groups = {}
    counts = _empty_counts()

    for qid in sorted(ledger_items.keys(), key=_qid_sort_key):
        rec = ledger_items[qid]
        status = derive_status(rec)
        checks_cleared = is_checks_cleared(rec)
        ir_summary = summarize_intent_review(rec)
        req_info = normalize_requester(rec.get('requester')) or requesters_map.get(qid)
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
            'requester': req_info,
            'open_count': len(open_checks),
            'total_checks': len(eval_checks),
            'open_task_count': len(open_tasks),
            'categories': sorted(cats),
            'checks': eval_checks,
            'tasks': eval_tasks,
        }
        all_items.append(entry)
        item_ready = checks_cleared
        for t in open_tasks:
            prefix, prefix_label, body, key = parse_task_display(t['text'], t['source'])
            grp = task_groups.setdefault(key, {
                'key': key,
                'prefix': prefix,
                'prefix_label': prefix_label,
                'label': body,
                'text': t['text'],
                'items': [],
                'ready_items': [],
                'blocked_items': [],
                'ready_count': 0,
                'blocked_count': 0,
            })
            t_entry = {
                'id': qid,
                'check_id': t['id'],
                'full_line': full_line,
                'summary': summary_short,
                'ready': item_ready,
                'requester_key': req_info['key'] if req_info else '',
            }
            grp['items'].append(t_entry)
            if item_ready:
                grp['ready_items'].append(t_entry)
                grp['ready_count'] += 1
                counts['tasks_ready'] += 1
            else:
                grp['blocked_items'].append(t_entry)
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
        elif status == 'publish_pending':
            publish_pending_items.append(entry)
            counts['publish_pending'] += 1
        else:
            counts['done'] += 1

        if req_info and status != 'done':
            rg = req_groups.setdefault(req_info['key'], {
                'key': req_info['key'],
                'tool': req_info['tool'],
                'session_id': req_info['session_id'],
                'short_id': req_info['short_id'],
                'label': req_info['label'],
                'resume_cmd': req_info['resume_cmd'],
                'provisional_ids': [],
                'publish_pending_ids': [],
            })
            if status == 'provisional':
                rg['provisional_ids'].append(qid)
            elif status == 'publish_pending':
                rg['publish_pending_ids'].append(qid)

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
    if counts['publish_pending']:
        parts.append(f'公開待ち {counts["publish_pending"]}件')
    if counts['tasks']:
        t_sub = []
        if counts['tasks_ready']:
            t_sub.append(f'公開可能 {counts["tasks_ready"]}')
        if counts['tasks_blocked']:
            t_sub.append(f'先にチェック {counts["tasks_blocked"]}')
        t_tail = f'（{"・".join(t_sub)}）' if t_sub else ''
        parts.append(f'運用タスク {counts["tasks"]}件{t_tail}')

    recent_browser_checks = []
    seen_primary_runs = set()
    for entry in all_items:
        for c in entry.get('checks') or []:
            ev = c.get('evidence')
            if c.get('state') == 'resolved' and isinstance(ev, dict) and ev.get('kind') == 'browser_check':
                if c.get('kind') != 'browser_bug' and ev.get('run_id'):
                    seen_primary_runs.add((entry['id'], ev['run_id']))

    for entry in all_items:
        for c in entry.get('checks') or []:
            ev = c.get('evidence')
            if c.get('state') == 'resolved' and isinstance(ev, dict) and ev.get('kind') == 'browser_check':
                by = c.get('resolved_by') or 'manual'
                ev_verdict = ev.get('verdict') or 'ok'
                raw_lbl = ev.get('badge_label') or ev_verdict
                if by == 'browser_check' and ev_verdict == 'ok':
                    r_cls = 'ok'
                    r_lbl = 'ブラウザOK'
                    r_summary = ev.get('summary') or c.get('note') or ''
                elif QID_RE.match(by):
                    r_cls = 'ok'
                    r_lbl = f'{by} で修正解消'
                    r_summary = c.get('note') or ev.get('summary') or ''
                elif by == 'linked_done':
                    r_cls = 'ok'
                    linked_q = c.get('linked_item') or ''
                    r_lbl = f'{linked_q} に紐づけて解消' if linked_q else '完了済項目に紐づけて解消'
                    r_summary = c.get('note') or ev.get('summary') or ''
                elif by == 'manual':
                    r_cls = 'ok'
                    if ev_verdict == 'ok':
                        r_lbl = 'ブラウザOK（手動解消）'
                    else:
                        r_lbl = f'手動確認で解消（自動:{raw_lbl}）'
                    r_summary = c.get('note') or ev.get('summary') or ''
                else:
                    r_cls = 'ok'
                    r_lbl = f'解消済（{by}）'
                    r_summary = c.get('note') or ev.get('summary') or ''

                # 同一 run_id の元チェックが既に含まれている browser_bug は重複スクショを省略
                shots = list(ev.get('screenshots') or [])
                if c.get('kind') == 'browser_bug' and (entry['id'], ev.get('run_id')) in seen_primary_runs:
                    shots = []

                recent_browser_checks.append({
                    'item_id': entry['id'],
                    'full_line': entry.get('full_line') or entry['id'],
                    'check_id': c['id'],
                    'display_text': c.get('display_text') or '',
                    'verdict': ev_verdict,
                    'badge_cls': r_cls,
                    'badge_label': r_lbl,
                    'checked_at': c.get('resolved_at') or ev.get('checked_at') or '',
                    'resolved_by': by,
                    'summary': r_summary,
                    'screenshots': shots,
                })
    recent_browser_checks.sort(key=lambda r: (r.get('checked_at') or '', r.get('item_id') or '', r.get('check_id') or ''), reverse=True)
    recent_browser_checks = recent_browser_checks[:RECENT_BROWSER_CHECKS_LIMIT]

    unverified_checks = []
    for entry in all_items:
        for c in entry.get('checks') or []:
            if c.get('state') == 'resolved' and c.get('outcome') == 'unverified':
                unverified_checks.append({
                    'item_id': entry['id'],
                    'item_status': entry['status'],
                    'full_line': entry.get('full_line') or entry['id'],
                    'summary': entry.get('summary_short') or entry.get('summary') or '',
                    'check_id': c['id'],
                    'kind': c['kind'],
                    'kind_label': c['kind_label'],
                    'display_text': c.get('display_text') or c.get('text') or '',
                    'human_answer': c.get('human_answer') or '',
                    'verify_when': c.get('verify_when') or '',
                    'answered_at': c.get('answered_at') or '',
                })
    counts['unverified'] = len(unverified_checks)

    view_out = {
        'decision_warning': decision_warning(data),
        'decision_weeks': decision_weeks(data),
        'state': 'ok',
        'error': '',
        'counts': counts,
        'cache_status': cache.get('status') or 'missing',
        'cache_generated_at': cache.get('generated_at') or '',
        'items': provisional_items,
        'publish_pending_items': publish_pending_items,
        'tasks': grouped_tasks,
        'requesters': [],
        'all_items': all_items,
        'unverified_checks': unverified_checks,
        'recent_browser_checks': recent_browser_checks,
        'summary_line': '／'.join(parts),
        'related_by_hearing': {str(k): sorted(v, key=_qid_sort_key) for k, v in related_by_hearing.items()},
    }
    req_list = []
    for rg in sorted(req_groups.values(), key=lambda r: (-(len(r['provisional_ids']) + len(r['publish_pending_ids'])), r['key'])):
        rg['handoff_text'] = build_handoff_text(view_out, project_name, requester_key=rg['key'])
        req_list.append(rg)
    view_out['requesters'] = req_list
    for it in all_items:
        if it.get('status') != 'done':
            it['handoff_text'] = build_handoff_text(view_out, project_name, qid=it['id'])
    return view_out


def _render_qid_list_with_more(items):
    head = [queue_view.render_qid_link(x['id'], x.get('full_line') or x['id']) for x in items[:TASK_IDS_PREVIEW]]
    rest = items[TASK_IDS_PREVIEW:]
    out = '・'.join(head)
    if rest:
        rest_links = '・'.join(queue_view.render_qid_link(x['id'], x.get('full_line') or x['id']) for x in rest)
        out += f' <details class="ds-more-ids"><summary>ほか{len(rest)}件</summary><span>{rest_links}</span></details>'
    return out


def _render_tasks_box(tasks):
    """明確な運用タスク（PUBLISH 等）を内容ごとにまとめ、公開可能な Q と未チェックの Q を別行で明示する。"""
    if not tasks:
        return ''
    e = html.escape
    lis = []
    for t in tasks:
        t_items = t.get('items') or []
        ready_items = t.get('ready_items') if isinstance(t.get('ready_items'), list) else [x for x in t_items if x.get('ready')]
        blocked_items = t.get('blocked_items') if isinstance(t.get('blocked_items'), list) else [x for x in t_items if not x.get('ready')]
        rows = []
        if ready_items:
            rows.append(
                f'<div class="ds-task-row"><span class="t ok">チェック済・公開可能 {len(ready_items)}件</span> '
                f'{_render_qid_list_with_more(ready_items)} <small>（公開→<code>resolve-publish</code> で完全完了）</small></div>'
            )
        if blocked_items:
            rows.append(
                f'<div class="ds-task-row"><span class="t mid">先にチェック {len(blocked_items)}件</span> '
                f'{_render_qid_list_with_more(blocked_items)}</div>'
            )
        lis.append(
            f'<li><span class="t excl">{e(t.get("prefix_label") or "運用タスク")}</span> '
            f'<b>{e(t.get("label") or t.get("text") or "")}</b> '
            f'<small>（計 {len(t_items)}件）</small>{"".join(rows)}</li>'
        )
    return (
        '<div class="ds-tasks">'
        '<div class="ds-tasks-head"><b>運用タスク（要修正ではない ToDo）</b>'
        '<small>公開後に完全完了へ：<code>agent-relay &lt;案件&gt; done-status resolve-publish</code></small></div>'
        f'<ul>{"".join(lis)}</ul>'
        '</div>'
    )


def _render_requesters_box(requesters):
    if not requesters:
        return ''
    e = html.escape
    lis = []
    for rg in requesters:
        lbl = f' {e(rg["label"])}' if rg.get('label') else ''
        bits = []
        if rg.get('publish_pending_ids'):
            bits.append(f'<span class="t ok">公開待ち {len(rg["publish_pending_ids"])}件</span> {"・".join(e(x) for x in rg["publish_pending_ids"])}')
        if rg.get('provisional_ids'):
            bits.append(f'<span class="t mid">要確認 {len(rg["provisional_ids"])}件</span> {"・".join(e(x) for x in rg["provisional_ids"])}')
        copy_resume = (
            f' <button type="button" class="ds-copy-btn" data-copy="{e(rg["resume_cmd"])}">再開コマンドをコピー</button>'
            if rg.get('resume_cmd') else ''
        )
        copy_report = (
            f' <button type="button" class="ds-copy-btn" data-copy="{e(rg["handoff_text"])}">報告文をコピー</button>'
            if rg.get('handoff_text') else ''
        )
        lis.append(
            f'<li><span class="t out">{e(rg["tool"])}</span> <code>{e(rg["short_id"])}</code>{lbl} '
            f'{" ／ ".join(bits)}{copy_resume}{copy_report}</li>'
        )
    return (
        f'<details class="ds-requesters"><summary>依頼主セッション別の伝達（{len(requesters)}件）</summary>'
        f'<ul>{"".join(lis)}</ul></details>'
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


def _render_decision_fields_html(df):
    if not isinstance(df, dict):
        return ''
    e = html.escape
    rows = []
    for key, label, _ in DECISION_FIELD_SPECS:
        val = str(df.get(key) or '').strip()
        if val:
            rows.append(f'<div class="ds-df-row"><dt>{e(label)}</dt><dd>{e(val)}</dd></div>')
    if not rows:
        return ''
    return f'<dl class="ds-df">{"".join(rows)}</dl>'


def _render_unverified_box(unverified):
    if not unverified:
        return ''
    e = html.escape
    lis = []
    for u in unverified:
        qid_html = queue_view.render_qid_link(u['item_id'], u.get('full_line') or u['item_id'])
        when_s = f' <span class="t mid">確かめる時期：{e(u["verify_when"])}</span>' if u.get('verify_when') else ''
        ans_s = f' <small>— 人の回答：{e(u["human_answer"])}</small>' if u.get('human_answer') else ''
        at_s = f' <small>({e(u["answered_at"])})</small>' if u.get('answered_at') else ''
        lis.append(
            f'<li>{qid_html} <code class="ds-cid">{e(u["check_id"])}</code> '
            f'<span class="t out">{e(u.get("kind_label") or "")}</span> '
            f'<span class="ds-body">{e(u.get("display_text") or "")}</span>{when_s}{ans_s}{at_s}</li>'
        )
    return (
        f'<details class="ds-unverified"><summary>未確認のまま進行（{len(unverified)}件）</summary>'
        f'<ul>{"".join(lis)}</ul></details>'
    )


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
    requesters = view.get('requesters') or []
    unverified = view.get('unverified_checks') or []
    recent_bc = view.get('recent_browser_checks') or []
    counts = view.get('counts') or {}
    tasks_html = _render_tasks_box(tasks)
    if view.get('decision_warning'):
        tasks_html = f'<p class="t ng">{e(view["decision_warning"])}</p>' + tasks_html
    req_box_html = _render_requesters_box(requesters)
    unverified_html = _render_unverified_box(unverified)
    history_html = _render_browser_history_box(recent_bc, evidence_url_prefix=evidence_url_prefix)
    if not items:
        if st == 'missing' and not tasks:
            note = 'まだ記録なし'
        else:
            pub_note = f'・公開待ち {counts.get("publish_pending", 0)}件' if counts.get('publish_pending') else ''
            unv_note = f'・未確認のまま進行 {counts.get("unverified", 0)}件' if counts.get('unverified') else ''
            note = f'仮完了・要確認なし（完全完了 {counts.get("done", 0)}件{pub_note}{unv_note}）'
        return f'{tasks_html}{req_box_html}<p><small>{e(note)}</small></p>{unverified_html}{history_html}'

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
    if counts.get('publish_pending'):
        summary_bits.append(f'公開待ち {counts["publish_pending"]}件')
    if counts.get('done'):
        summary_bits.append(f'完全完了 {counts["done"]}件')
    if counts.get('unverified'):
        summary_bits.append(f'未確認のまま進行 {counts["unverified"]}件')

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
            extra_tags = ''
            if c.get('no_basis'):
                extra_tags += ' <span class="t mid">根拠なし</span>'
            if c.get('likely_not_applicable'):
                extra_tags += ' <span class="t out">起きない見込み</span>'
            df_html = _render_decision_fields_html(c.get('decision_fields'))
            body = c.get('display_text') or display_check_text(c.get('text') or '')
            body_html = '' if df_html else f' <span class="ds-body">{e(body)}</span>'
            note_part = f' <small>— {e(c["note"])}</small>' if c.get('note') else ''
            ev_part = _render_evidence_html(c.get('evidence'), evidence_url_prefix=evidence_url_prefix)
            cls_attr = ' class="ds-resolved"' if resolved else ''
            return (
                f'<li{cls_attr}><span class="t out">{e(c["kind_label"])}</span>'
                f'{state_tag}{extra_tags}{h_tags}{body_html}{note_part} '
                f'<code class="ds-cid">{e(c["id"])}</code>{df_html}{ev_part}</li>'
            )

        normal_open = [c for c in open_checks if not c.get('likely_not_applicable')]
        likely_na_open = [c for c in open_checks if c.get('likely_not_applicable')]
        check_lis = [render_check_li(c, False) for c in normal_open]
        if likely_na_open:
            check_lis.append('<li class="ds-subhead">起きない見込み（人の了承後に not_applicable で閉じる）</li>')
            check_lis.extend(render_check_li(c, False) for c in likely_na_open)
        check_lis.extend(render_check_li(c, True) for c in resolved_checks)
        qid_html = queue_view.render_qid_link(qid, full)
        summary_short = it.get('summary_short') or display_summary(qid, it.get('summary') or '')
        summary_html = f'<span class="ds-summary">{e(summary_short)}</span>' if summary_short else ''
        req = it.get('requester')
        req_key = req['key'] if isinstance(req, dict) else ''
        req_tag = ''
        if isinstance(req, dict):
            r_lbl = f' {req["label"]}' if req.get('label') else ''
            req_tag = (
                f' <span class="t out ds-req-tag" title="{e(req["resume_cmd"])}">'
                f'依頼主:{e(req["tool"])}:{e(req["short_id"])}{e(r_lbl)}</span>'
                f' <button type="button" class="ds-copy-btn" data-copy="{e(req["resume_cmd"])}">再開</button>'
            )
        copy_handoff = (
            f' <button type="button" class="ds-copy-btn" data-copy="{e(it["handoff_text"])}">報告コピー</button>'
            if it.get('handoff_text') else ''
        )
        cards.append(
            f'<div class="ds-card" data-key="{e(qid)}" data-cats="{e(cats)}" data-req="{e(req_key)}">'
            f'<div class="ds-card-head">{qid_html} {" ".join(badges)}{req_tag}{copy_handoff} {summary_html}</div>'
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

    req_opts = ''.join(
        f'<option value="{e(rg["key"])}">{e(rg["tool"])}:{e(rg["short_id"])}'
        + (f'（{e(rg["label"])}）' if rg.get('label') else '')
        + '</option>'
        for rg in requesters
    )
    req_filter = (
        f' <select data-ds-req-filter aria-label="依頼主で絞り込み">'
        f'<option value="">すべての依頼主</option>{req_opts}</select>'
        if req_opts else ''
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
        f'{req_filter}'
        '</div>'
    )
    return (
        tasks_html
        + req_box_html
        + f'<p><small>{" ／ ".join(e(x) for x in summary_bits)}</small></p>'
        + filter_bar
        + f'<div class="ds-list">{"".join(head_cards)}</div>'
        + tail_html
        + unverified_html
        + history_html
    )
