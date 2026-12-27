"""質問表の解析・キャッシュ生成・未決項目の集計と HTML 描画。Python 3.9 互換。"""
from collections import Counter
import datetime
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
import tempfile

import queue_view

CACHE_SCHEMA_VERSION = 1
CACHE_FILENAME = 'hearings-cache.json'
TEXT_MAX_LEN = 160
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]')
HEARING_REF_RE = re.compile(r'(?<![A-Za-z0-9_])#(\d+)\b')
QUEUE_STATE_META = {
    'provisional': (0, '仮完了', 'mid'),
    'publish_pending': (1, '公開待ち', 'ok'),
    'stopped': (2, '止めた', 'ng'),
    'todo': (3, '次にやる', 'excl'),
    'done': (4, '済', 'out'),
}


def _clean_text(text, max_len=TEXT_MAX_LEN):
    s = _CONTROL_RE.sub(' ', str(text or ''))
    s = ' '.join(s.split())
    if len(s) > max_len:
        s = s[:max_len - 1] + '…'
    return s


def _atomic_write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f'.{path.name}.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(json.dumps(data, ensure_ascii=False, indent=1) + '\n')
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def parse_all_rows_text(text, aliases=()):
    """質問表 Markdown 本文から全行（回答済・不要を含む）を {int_number: row_dict} で返す。
    ヘッダー欠如・列数不一致・番号重複・有効行 0 件は ValueError を送出する。"""
    columns = None
    rows = {}
    alias_list = [name for name in (aliases or ()) if name]
    for line in (text or '').splitlines():
        line = line.strip()
        if not line.startswith('|'):
            columns = None
            continue
        cells = [v.strip().replace(r'\|', '|') for v in re.split(r'(?<!\\)\|', line[1:].removesuffix('|'))]
        if cells[0] == '#' and '質問' in cells:
            if not {'相手', '優先', '状態', '回答・メモ'}.issubset(cells):
                raise ValueError('required columns missing')
            columns = cells
        elif columns and re.fullmatch(r'#?\d+', cells[0]):
            if len(cells) != len(columns):
                raise ValueError('column count mismatch')
            item = dict(zip(columns, cells))
            number = int(cells[0].lstrip('#'))
            if number in rows:
                raise ValueError(f'duplicate hearing number: {number}')
            note = item['回答・メモ']
            rows[number] = dict(
                number=number,
                question=item['質問'],
                person=item['相手'],
                priority=item['優先'],
                state='未回答' if item['状態'] == '未' else item['状態'] or '不明',
                note=note,
                provisional='暫定案' in note or '【仮' in note,
                mine=any(name in item['相手'] for name in alias_list),
            )
    if not rows:
        raise ValueError('no hearing rows found')
    return rows


def read_all_rows(path, aliases=()):
    """質問表ファイルから全行（回答済・不要を含む）を {int_number: row_dict} で返す。"""
    return parse_all_rows_text(Path(path).read_text(encoding='utf-8'), aliases=aliases)


def read_rows(path, aliases):
    """質問表ファイルから未決（回答済・不要以外）の行だけをリストで返す。"""
    rows = read_all_rows(path, aliases=aliases)
    return [r for r in rows.values() if r['state'] not in ('回答済', '不要')]


def load_hearings_config(relay_dir):
    """<DIR>/dashboard.json から hearings 設定辞書を読む。未設定・読取不能時は None。"""
    cfg_path = Path(relay_dir) / 'dashboard.json'
    if not cfg_path.is_file():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    h = data.get('hearings')
    return h if isinstance(h, dict) and h.get('file') else None


def read_hearings_cache(relay_dir):
    """<DIR>/hearings-cache.json を純粋に読み取る（副作用・shell 実行なし）。
    status は missing / disabled / ok / missing_file / error / unsupported_schema / invalid。"""
    cache_path = Path(relay_dir) / CACHE_FILENAME
    if not cache_path.exists():
        return {'status': 'missing', 'rows': {}, 'source_file': '', 'generated_at': '', 'error': ''}
    try:
        raw = json.loads(cache_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'status': 'invalid', 'rows': {}, 'source_file': '', 'generated_at': '', 'error': 'invalid_json'}
    if not isinstance(raw, dict):
        return {'status': 'invalid', 'rows': {}, 'source_file': '', 'generated_at': '', 'error': 'not_object'}
    ver = raw.get('schema_version')
    if ver != CACHE_SCHEMA_VERSION:
        return {'status': 'unsupported_schema', 'rows': {}, 'source_file': '', 'generated_at': '', 'error': f'schema_version={ver}'}
    st = raw.get('state')
    if st not in ('ok', 'disabled', 'missing_file', 'error'):
        return {'status': 'invalid', 'rows': {}, 'source_file': '', 'generated_at': '', 'error': 'invalid_state'}
    rows_raw = raw.get('rows')
    rows = {}
    if isinstance(rows_raw, dict):
        for k, v in rows_raw.items():
            if not re.fullmatch(r'\d+', str(k)) or not isinstance(v, dict):
                continue
            rows[int(k)] = {
                'number': int(k),
                'state': str(v.get('state') or '不明'),
                'priority': str(v.get('priority') or ''),
                'person': str(v.get('person') or ''),
                'question': str(v.get('question') or ''),
                'provisional': bool(v.get('provisional', False)),
                'mine': bool(v.get('mine', False)),
            }
    return {
        'status': st,
        'rows': rows,
        'source_file': str(raw.get('source_file') or ''),
        'source_mtime_ns': raw.get('source_mtime_ns'),
        'source_size': raw.get('source_size'),
        'source_sha256': str(raw.get('source_sha256') or ''),
        'generated_at': str(raw.get('generated_at') or ''),
        'error': str(raw.get('error') or ''),
    }


def refresh_hearings_cache(relay_dir, repo, cfg=None):
    """質問表キャッシュ（<DIR>/hearings-cache.json）を生成・更新する単一の副作用関数。
    鮮度判定は source_file + mtime_ns + size で行い、一致していれば再パースせず返す。"""
    relay_path = Path(relay_dir)
    cache_path = relay_path / CACHE_FILENAME
    now_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    h_cfg = cfg if cfg is not None else load_hearings_config(relay_path)

    if not h_cfg or not isinstance(h_cfg, dict) or not h_cfg.get('file'):
        payload = {
            'schema_version': CACHE_SCHEMA_VERSION,
            'state': 'disabled',
            'source_file': '',
            'source_mtime_ns': None,
            'source_size': None,
            'source_sha256': '',
            'generated_at': now_str,
            'error': '',
            'rows': {},
        }
        _atomic_write_json(cache_path, payload)
        return read_hearings_cache(relay_path)

    rel_file = str(h_cfg['file'])
    aliases = h_cfg.get('aliases') or []
    if not repo:
        payload = {
            'schema_version': CACHE_SCHEMA_VERSION,
            'state': 'error',
            'source_file': rel_file,
            'source_mtime_ns': None,
            'source_size': None,
            'source_sha256': '',
            'generated_at': now_str,
            'error': 'repo_unset',
            'rows': {},
        }
        _atomic_write_json(cache_path, payload)
        return read_hearings_cache(relay_path)

    try:
        root = Path(repo).resolve()
        target = (root / rel_file).resolve()
        if not target.is_relative_to(root):
            raise ValueError('path_outside_repo')
    except (OSError, ValueError):
        payload = {
            'schema_version': CACHE_SCHEMA_VERSION,
            'state': 'error',
            'source_file': rel_file,
            'source_mtime_ns': None,
            'source_size': None,
            'source_sha256': '',
            'generated_at': now_str,
            'error': 'path_outside_repo',
            'rows': {},
        }
        _atomic_write_json(cache_path, payload)
        return read_hearings_cache(relay_path)

    try:
        st = target.stat()
    except FileNotFoundError:
        payload = {
            'schema_version': CACHE_SCHEMA_VERSION,
            'state': 'missing_file',
            'source_file': rel_file,
            'source_mtime_ns': None,
            'source_size': None,
            'source_sha256': '',
            'generated_at': now_str,
            'error': 'file_not_found',
            'rows': {},
        }
        _atomic_write_json(cache_path, payload)
        return read_hearings_cache(relay_path)
    except OSError:
        payload = {
            'schema_version': CACHE_SCHEMA_VERSION,
            'state': 'error',
            'source_file': rel_file,
            'source_mtime_ns': None,
            'source_size': None,
            'source_sha256': '',
            'generated_at': now_str,
            'error': 'stat_failed',
            'rows': {},
        }
        _atomic_write_json(cache_path, payload)
        return read_hearings_cache(relay_path)

    existing = read_hearings_cache(relay_path)
    if (
        existing['status'] == 'ok'
        and existing.get('source_file') == rel_file
        and existing.get('source_mtime_ns') == st.st_mtime_ns
        and existing.get('source_size') == st.st_size
    ):
        return existing

    # 並行実行でより新しいファイルから作られたキャッシュを古い stat で後勝ち上書きしない
    if (
        existing['status'] == 'ok'
        and existing.get('source_file') == rel_file
        and isinstance(existing.get('source_mtime_ns'), int)
        and existing['source_mtime_ns'] > st.st_mtime_ns
    ):
        return existing

    try:
        raw_bytes = target.read_bytes()
        sha = hashlib.sha256(raw_bytes).hexdigest()[:16]
        text = raw_bytes.decode('utf-8')
        parsed = parse_all_rows_text(text, aliases=aliases)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        payload = {
            'schema_version': CACHE_SCHEMA_VERSION,
            'state': 'error',
            'source_file': rel_file,
            'source_mtime_ns': st.st_mtime_ns,
            'source_size': st.st_size,
            'source_sha256': '',
            'generated_at': now_str,
            'error': _clean_text(f'{type(exc).__name__}: {exc}', 120),
            'rows': {},
        }
        _atomic_write_json(cache_path, payload)
        return read_hearings_cache(relay_path)

    compact_rows = {}
    for num, row in parsed.items():
        compact_rows[str(num)] = {
            'state': _clean_text(row['state'], 40),
            'priority': _clean_text(row['priority'], 20),
            'person': _clean_text(row['person'], 60),
            'question': _clean_text(row['question'], TEXT_MAX_LEN),
            'provisional': bool(row['provisional']),
            'mine': bool(row['mine']),
        }
    payload = {
        'schema_version': CACHE_SCHEMA_VERSION,
        'state': 'ok',
        'source_file': rel_file,
        'source_mtime_ns': st.st_mtime_ns,
        'source_size': st.st_size,
        'source_sha256': sha,
        'generated_at': now_str,
        'error': '',
        'rows': compact_rows,
    }
    # 書込直前にもう一度鮮度を確認（並行更新での古い後勝ちを防ぐ）
    latest = read_hearings_cache(relay_path)
    if (
        latest['status'] == 'ok'
        and latest.get('source_file') == rel_file
        and isinstance(latest.get('source_mtime_ns'), int)
        and latest['source_mtime_ns'] > st.st_mtime_ns
    ):
        return latest
    _atomic_write_json(cache_path, payload)
    return read_hearings_cache(relay_path)


def extract_queue_links_by_hearing(nxt, stopped, done, done_view=None):
    """queue.md の全セクション（次にやる・止めたもの・済んだもの）と done-status の関連項目から、
    {hearing_int_id: [{'id': Qnn, 'state': ..., 'label': ..., 'cls': ..., 'full': ...}, ...]} を構築する。"""
    dv = done_view if isinstance(done_view, dict) else {}
    prov_ids = {it['id'] for it in (dv.get('items') or []) if isinstance(it, dict) and it.get('id')}
    pub_ids = {it['id'] for it in (dv.get('publish_pending_items') or []) if isinstance(it, dict) and it.get('id')}
    full_map = queue_view.item_lines_by_id(nxt or [], done or [], stopped or [])

    by_num = {}

    def _add(num, qid, state, full_line):
        if not qid:
            return
        rank, lbl, cls = QUEUE_STATE_META.get(state, (9, state, 'out'))
        cur = by_num.setdefault(num, {})
        prev = cur.get(qid)
        if prev is None or rank < prev['rank']:
            cur[qid] = {
                'id': qid,
                'state': state,
                'label': lbl,
                'cls': cls,
                'rank': rank,
                'full': full_line or full_map.get(qid) or qid,
            }

    for section_state, lines in (('todo', nxt or []), ('stopped', stopped or []), ('done', done or [])):
        for raw in lines:
            cleaned = str(raw).strip()
            if cleaned.startswith('- '):
                cleaned = cleaned[2:].strip()
            qid = queue_view.item_id_of(cleaned)
            if not qid:
                continue
            eff_state = section_state
            if qid in prov_ids:
                eff_state = 'provisional'
            elif qid in pub_ids:
                eff_state = 'publish_pending'
            full_line = full_map.get(qid) or cleaned
            for m in HEARING_REF_RE.finditer(cleaned):
                num = int(m.group(1))
                if num > 0:
                    _add(num, qid, eff_state, full_line)

    for k, qids in (dv.get('related_by_hearing') or {}).items():
        try:
            num = int(k)
        except (TypeError, ValueError):
            continue
        for qid in (qids or []):
            _add(num, qid, 'provisional', full_map.get(qid) or qid)

    out = {}
    for num, qmap in by_num.items():
        rows = sorted(
            qmap.values(),
            key=lambda x: (x['rank'], -(int(x['id'][1:]) if re.fullmatch(r'Q\d+', x['id']) else 0), x['id']),
        )
        out[num] = rows
    return out


def render(repo, config, related_by_hearing=None, queue_links_by_hearing=None):
    if not config:
        return ''
    title = '<h2 id="hearings">ヒアリングと仮決め</h2>'
    try:
        root = Path(repo).resolve()
        path = (root / config['file']).resolve()
        if not repo or not path.is_relative_to(root):
            raise ValueError
        aliases = config.get('aliases', [])
        rows = read_rows(path, aliases)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return title + '<p>質問表を集計できません。ファイル・列・番号の重複を確認してください。</p>'
    if not rows:
        return title + '<p>未決の質問はありません。</p>'
    rows.sort(key=lambda r: (r['priority'] or '不明', -r['number']))
    states = Counter(r['state'] for r in rows)
    counts = '　'.join(f'{escape(k)} {v}件' for k, v in states.items())
    rel_map = related_by_hearing or {}
    qlink_map = queue_links_by_hearing or {}

    def _links_for(num):
        if num in qlink_map:
            return qlink_map[num]
        if str(num) in qlink_map:
            return qlink_map[str(num)]
        fallback_ids = rel_map.get(num) or rel_map.get(str(num)) or []
        return [{'id': qid, 'state': 'provisional', 'label': '仮完了', 'cls': 'mid', 'full': qid} for qid in fallback_ids]

    linked_row_count = sum(1 for r in rows if _links_for(r['number']))
    cards = [('未決', len(rows)), ('うち仮決めあり', sum(r['provisional'] for r in rows))]
    if linked_row_count:
        cards.append(('関連キューあり', linked_row_count))
    if aliases:
        mine = [r for r in rows if r['mine']]
        cards.extend([('自分宛て（共同含む）', len(mine)),
                      ('自分宛ての優先度A', sum(r['priority'] == 'A' for r in mine))])
    stats = ''.join(f'<div class="c"><b>{n}件</b><span>{label}</span></div>' for label, n in cards)

    def select(key, label, options):
        return (f'<select data-key="{key}" aria-label="{label}"><option value="">{label}すべて</option>'
                + ''.join(f'<option value="{escape(v)}">{escape(t)}</option>' for v, t in options)
                + '</select>')

    filters = select('who', '相手', [('mine', '自分宛て'), ('others', 'その他')]) if aliases else ''
    priorities = Counter(r['priority'] or '不明' for r in rows)
    filters += select('priority', '優先度', [(k, f'優先度{k}（{n}件）') for k, n in sorted(priorities.items())])
    filters += select('state', '状態', [(k, k) for k in states])
    filters += select('plan', '仮決め', [('yes', '仮決めあり'), ('no', '仮決め記載なし')])
    if linked_row_count:
        filters += select('hasQueue', '関連キュー', [('yes', f'関連キューあり（{linked_row_count}件）'), ('no', '関連キューなし')])
    items = []
    for r in rows:
        priority = escape(r['priority'] or '不明')
        state = escape(r['state'])
        plan = '<span class="t mid">仮決めあり</span>' if r['provisional'] else ''
        qlinks = _links_for(r['number'])
        has_q = 'yes' if qlinks else 'no'
        rel_ids_text = '・'.join(x['id'] for x in qlinks[:6]) + (f' ほか{len(qlinks) - 6}件' if len(qlinks) > 6 else '')
        rel_html = (
            ' <span class="t dep">関連：' + escape(rel_ids_text) + '</span>'
            if qlinks else ''
        )
        qlinks_detail = ''
        if qlinks:
            qlis = ''.join(
                f'<li><span class="t {escape(x["cls"])}">{escape(x["label"])}</span> '
                f'{queue_view.render_qid_link(x["id"], x["full"])} '
                f'<small>{escape(x["full"][len(x["id"]):].strip()[:120])}</small></li>'
                for x in qlinks
            )
            qlinks_detail = f'<div class="h-qlinks"><b>関連キュー（{len(qlinks)}件）</b><ul>{qlis}</ul></div>'
        items.append(f'''<details data-who="{'mine' if r['mine'] else 'others'}" data-priority="{priority}"
 data-state="{state}" data-plan="{'yes' if plan else 'no'}" data-has-queue="{has_q}">
<summary><strong>#{r['number']}</strong> <span class="t excl">優先度{priority}</span> {state} {plan}{rel_html} · {escape(r['person'])}
<span class="question">{escape(r['question'])}</span></summary>
<div><b>回答・メモ</b><br>{escape(r['note']) or '記載なし'}{qlinks_detail}</div></details>''')
    return title + f'''<section id="questions"><div class="k">{stats}</div>
<p>{counts}<br><small>質問表の回答済・不要を除く。回答・メモに「暫定案」「【仮」のある項目を仮決めとして集計。</small></p>
<details class="all-questions"><summary>未決の全{len(rows)}件を見る　{' ／ '.join(f'優先度{escape(k)} {n}件' for k, n in sorted(priorities.items()))}</summary>
<form>{filters}<input type="search" placeholder="番号・相手・質問・メモ" aria-label="質問を検索">
<button type="reset">リセット</button></form>
<p aria-live="polite"></p>{''.join(items)}</details></section>''' + SCRIPT


CSS = """
#questions {font-size:13px;overflow-wrap:anywhere;line-height:1.6}
#questions form {display:flex;flex-wrap:wrap;gap:6px}
#questions :is(input,select,button) {font:inherit;border:1px solid #afb8c1;background:white;border-radius:6px;padding:5px 8px;max-width:100%}
#questions button {cursor:pointer;color:#0969da}
#questions details {border-top:1px solid #d0d7de;padding:8px 0;margin:0}
#questions .all-questions>summary {color:#0969da;font-weight:600}
#questions strong {color:#0969da}
#questions .question {display:block;color:#1f2328;margin:4px 0 0 16px}
#questions details:not([open]) .question {white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#questions details div {margin-left:16px;background:#f6f8fa;padding:10px}
#questions .h-qlinks {margin-top:8px;padding-top:6px;border-top:1px dashed #d0d7de}
#questions .h-qlinks ul {margin:4px 0 0;padding-left:18px}
#questions .h-qlinks li {margin:3px 0;font-size:12px}
"""

SCRIPT = """
<script>
(()=>{
  const panel=document.getElementById('questions'), form=panel.querySelector('form');
  const filters=[...form.querySelectorAll('select')];
  const rows=[...panel.querySelectorAll('details[data-priority]')].map(el=>[el,el.textContent.toLowerCase()]);

  function show(){
    const query=form.querySelector('input').value.trim().toLowerCase();
    let n=0;
    for(const [el,text] of rows){
      const match=filters.every(s=>!s.value||el.dataset[s.dataset.key]===s.value)&&text.includes(query);
      el.hidden=!match;
      if(match) n++;
      if(el.hidden) el.open=false;
    }
    panel.querySelector('[aria-live]').textContent=n? n+'件を表示（優先度順・同じ優先度は番号の大きい順）':'該当する質問はありません';
  }
  form.oninput=show;
  form.onsubmit=e=>e.preventDefault();
  form.onreset=()=>setTimeout(form.oninput,0);
  show();
})();
</script>"""
