"""質問表から未決の項目だけを集計する。"""
from collections import Counter
from html import escape
from pathlib import Path
import re


def read_rows(path, aliases):
    columns = None
    rows = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line.startswith('|'):
            columns = None
            continue
        cells = [v.strip().replace(r'\|', '|') for v in re.split(r'(?<!\\)\|', line[1:].removesuffix('|'))]
        if cells[0] == '#' and '質問' in cells:
            if not {'相手', '優先', '状態', '回答・メモ'}.issubset(cells):
                raise ValueError
            columns = cells
        elif columns and re.fullmatch(r'#?\d+', cells[0]):
            if len(cells) != len(columns):
                raise ValueError
            item = dict(zip(columns, cells))
            number = int(cells[0].lstrip('#'))
            if number in rows:
                raise ValueError
            note = item['回答・メモ']
            rows[number] = dict(
                number=number, question=item['質問'], person=item['相手'],
                priority=item['優先'], state='未回答' if item['状態'] == '未' else item['状態'] or '不明',
                note=note, provisional='暫定案' in note or '【仮' in note,
                mine=any(name in item['相手'] for name in aliases if name))
    if not rows:
        raise ValueError
    return [r for r in rows.values() if r['state'] not in ('回答済', '不要')]


def render(repo, config):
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
    cards = [('未決', len(rows)), ('うち仮決めあり', sum(r['provisional'] for r in rows))]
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
    items = []
    for r in rows:
        priority = escape(r['priority'] or '不明')
        state = escape(r['state'])
        plan = '<span class="t mid">仮決めあり</span>' if r['provisional'] else ''
        items.append(f'''<details data-who="{'mine' if r['mine'] else 'others'}" data-priority="{priority}"
 data-state="{state}" data-plan="{'yes' if plan else 'no'}">
<summary><strong>#{r['number']}</strong> <span class="t excl">優先度{priority}</span> {state} {plan} · {escape(r['person'])}
<span class="question">{escape(r['question'])}</span></summary>
<div><b>回答・メモ</b><br>{escape(r['note']) or '記載なし'}</div></details>''')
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
