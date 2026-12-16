"""案件の進み具合と、時間・費用のダッシュボード。

    python3 dashboard/build.py <案件>   → ~/.agent-relay/<案件>/dashboard.html

読むもの：~/.agent-relay/<案件>/{config,queue.md,usage.tsv,log/}・dashboard.json・会話の記録
"""
import datetime
import glob
import html
import json
import os
import re
import subprocess
import sys

from cost import estimate
import now as relay_now

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
HOME_DIR = os.environ.get('AGENT_RELAY_HOME', os.path.expanduser('~/.agent-relay'))
e = html.escape


def config_repo(relay_dir):
    r = subprocess.run(
        ['zsh', '-fc', 'REPO=""; source "$1" >/dev/null && print -rn -- "$REPO"', '_', f'{relay_dir}/config'],
        stdout=subprocess.PIPE, text=True, check=True,
    )
    return r.stdout or None


def queue_sections(relay_dir):
    q = open(f'{relay_dir}/queue.md').read()

    def section(name):
        m = re.search(r'## ' + name + r'.*?\n(.*?)(?=\n## |\Z)', q, re.S)
        return [l[2:] for l in (m.group(1) if m else '').splitlines() if re.match(r'- [A-Z]+\d+', l)]
    return section('次にやる'), section('済んだもの'), section('止めたもの')


def running_items(relay_dir):
    out = set()
    for p in glob.glob(f'{relay_dir}/lanes/*/item'):
        try:
            with open(p, encoding='utf-8', errors='replace') as f:
                s = f.read().strip()
            if s:
                out.add(s)
        except OSError:
            pass
    return out


def item_id_of(line):
    m = re.match(r'([A-Z]+\d+)\b', line)
    return m.group(1) if m else None


def relay_usage(relay_dir):
    p = f'{relay_dir}/usage.tsv'
    # 区切りの行だけ（レビューを呼ばなかった印「。⚠ …」はタブのない行で足される）
    rows = [r for r in (l.split('\t') for l in open(p).read().splitlines()[1:]) if len(r) >= 9] if os.path.exists(p) else []
    by_item = {}
    for r in rows:
        by_item[r[1]] = by_item.get(r[1], 0) + float(r[4])
    # 最後に回した順（usage.tsv は足した順なので、行の位置で新しさが分かる。開始の列は年がない）
    last = {r[1]: i for i, r in enumerate(rows)}
    by_item = dict(sorted(by_item.items(), key=lambda x: -last[x[0]]))
    return len(rows), sum(float(r[4]) for r in rows), busy_minutes(rows), by_item


def busy_minutes(rows, today=None):
    """区切りの [開始, 開始+分] を並べ、重なりを1回だけ数えた長さ（分）。2本で回すと区切りの分の和は長く出る。
    開始は「12/13 21:45」で年がない。行は終えた順に足されるので、月が大きく戻ったら年が変わったと見て、
    最後の行を今日から見た直近のその月日の年に置き、さかのぼって年を当てる（2/29 があるので本当の年にする）"""
    parsed, k, prev_month = [], 0, None
    for r in rows:
        m = re.match(r'(\d{1,2})/(\d{1,2}) (\d{1,2}):(\d{2})$', r[0].strip())
        if not m or not r[3].strip().isdigit():
            continue
        mo, d, h, mi = map(int, m.groups())
        if prev_month is not None and mo < prev_month - 6:
            k += 1
        prev_month = mo
        parsed.append((k, mo, d, h, mi, int(r[3])))
    if not parsed:
        return 0
    today = today or datetime.date.today()
    last = parsed[-1]
    last_year = today.year if (last[1], last[2]) <= (today.month, today.day) else today.year - 1
    spans = []
    for k, mo, d, h, mi, mins in parsed:
        try:
            t = datetime.datetime(last_year - (parsed[-1][0] - k), mo, d, h, mi)
        except ValueError:
            continue
        spans.append((t, t + datetime.timedelta(minutes=mins)))
    total, end = 0, None
    for a, b in sorted(spans):
        if end is None or a > end:
            total += (b - a).total_seconds()
            end = b
        elif b > end:
            total += (b - end).total_seconds()
            end = b
    return int(total // 60)


def requirement_coverage(repo, spec, code_paths):
    """要件一覧のうち、指定の位置づけ（例：MVP）の要件の例（「例1：」）に、名前が「R29_1_…」のテストがあるか。
    要件の番号がどこかに書いてあるだけでは数えない（コメントやほかの例のテストで指していても、例が確かめられたとは限らない）"""
    rows = [l for l in open(f'{repo}/{spec["file"]}') if re.match(r'\| ' + spec['id_pattern'] + r' \|', l)]
    examples, titles = {}, {}
    for l in rows:
        c = [x.strip() for x in l.split('|')]
        if len(c) > spec['phase_column'] and c[spec['phase_column']] == spec['phase']:
            examples[c[1]] = set(re.findall(r'例(\d+)：', l))
            titles[c[1]] = c[2]
    inc = ' '.join(f"--include='{g}'" for g in spec.get('grep_include', []))
    out = subprocess.run(f"grep -rhoE '{spec['id_pattern']}_[0-9]+_' {code_paths} {inc}",
                         shell=True, capture_output=True, text=True, cwd=repo).stdout
    tested = {}
    for r, n in re.findall(r'([A-Z]+\d+)_(\d+)_', out):
        tested.setdefault(r, set()).add(n)
    n_ex = sum(len(v) for v in examples.values())
    n_hit = sum(len(v & tested.get(k, set())) for k, v in examples.items())
    untested = {k: sorted(v - tested.get(k, set())) for k, v in examples.items() if v - tested.get(k, set())}
    no_example = [k for k, v in examples.items() if not v]
    return len(examples), n_ex, n_hit, untested, no_example, titles


def bars(items, w=560):
    if not items:
        return ''
    mx = max(v for _, v in items) or 1
    return fold([f'<div class="b"><span class="l">{e(k)}</span><span class="r" style="width:{v / mx * w:.0f}px"></span>'
                 f'<span class="v">${v:.2f}</span></div>' for k, v in items], 15, '件')


def fold(parts, n, unit):
    """先頭の n 個だけ出し、残りは隠して押しボタンで全部出す。もう一度押すとまた隠す。"""
    rest = len(parts) - n
    if rest <= 0:
        return ''.join(parts)
    hide = [re.sub(r'^<(\w+)', r'<\1 hidden data-fold', x, count=1) for x in parts[n:]]
    return (''.join(parts[:n]) + ''.join(hide)
            + f'<!--fold--><button class="more" data-label="前の{rest}{unit}も出す" onclick="unfold(this)">前の{rest}{unit}も出す</button>')


def hm(m):
    return f'{m // 60}時間{m % 60}分'


def main(name):
    relay_dir = f'{HOME_DIR}/{name}'
    cfg = json.load(open(f'{relay_dir}/dashboard.json'))
    repo = config_repo(relay_dir)
    nxt, done, stopped = queue_sections(relay_dir)
    running = running_items(relay_dir)
    nxt_waiting = [x for x in nxt if item_id_of(x) not in running]
    n_runs, relay_usd, relay_min, by_item = relay_usage(relay_dir)
    talk = estimate(relay_dir, cfg.get('claude_projects', []))
    code_paths = cfg.get('code_paths', 'src tests')
    commits = subprocess.run(f'git log --oneline -- {code_paths} | wc -l', shell=True,
                             capture_output=True, text=True, cwd=repo).stdout.strip() if repo else '-'

    scope = cfg.get('scope', [])
    cnt = {s: sum(1 for i in scope if i['status'] == s) for s in ('done', 'partial', 'todo', 'out')}
    in_scope = len(scope) - cnt['out']
    badge = {'done': ('できた', 'ok'), 'partial': ('一部', 'mid'), 'todo': ('未着手', 'ng'), 'out': ('範囲の外', 'out')}
    scope_rows = ''.join(
        f'<tr><td>{e(i["code"])}</td><td>{e(i["name"])}</td><td><span class="t {badge[i["status"]][1]}">'
        f'{badge[i["status"]][0]}</span></td><td>{e(i.get("note", ""))}</td></tr>' for i in scope)

    req_card, req_note = '', ''
    if repo and cfg.get('requirements'):
        n_req, n_ex, n_hit, untested, no_example, titles = requirement_coverage(repo, cfg['requirements'], code_paths)
        phase = e(cfg["requirements"]["phase"])
        req_card = f'<div class="c"><b>{n_hit}/{n_ex}</b><span>{phase} の要件の例のうち、例のテストがあるもの</span></div>'
        req_note = ('<p><small>例のテストがまだない：'
                    + e('、'.join(f'{k} 例{"・".join(v)}（{titles[k][:24]}…）' for k, v in untested.items()) or 'なし')
                    + f'<br>例がなく数えられない要件（{len(no_example)}/{n_req}）：{e("、".join(no_example))}'
                    + '<br>例のテストは API・計算の確かめが多く、画面ができたかは上の表で見る。</small></p>')

    def items(xs):
        # 長い行は切って出し、番号を押すと全文をモーダルで出す。排他・仕切り等の印は番号の横にバッジで出す
        tag_re = re.compile(r'\[(?:排他:[^\]]+|仕切り|要承認|Opus|最後)\]')

        def li(x):
            m = re.match(r'([A-Z]+\d+)\s*(.*)', x, re.S)
            if not m:
                return f'<li>{e(x[:160])}</li>'
            rest = m.group(2)
            tags = tag_re.findall(rest)
            badges = []
            seen_badges = set()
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
                if key not in seen_badges:
                    seen_badges.add(key)
                    badges.append(f'<span class="t {cls}">{e(label)}</span>')
            body = re.sub(r'\s+', ' ', tag_re.sub('', rest)).strip()
            badge_html = (' ' + ' '.join(badges)) if badges else ''
            return (f'<li data-item="{e(m.group(1))}"><a href="#" class="qid" data-full="{e(x)}">{e(m.group(1))}</a>{badge_html} '
                    f'{e(body[:160])}{"…" if len(body) > 160 else ""}</li>')
        return ''.join(li(x) for x in xs) or '<li class="empty-msg">なし</li>'
    days = sorted(set(talk["active_by_day"]) | set(talk["usd_by_day"]), reverse=True)
    day_rows = fold([f'<tr><td>{d}</td><td>{hm(talk["active_by_day"].get(d, 0))}</td><td>${talk["usd_by_day"].get(d, 0):.1f}</td></tr>'
                     for d in days], 7, '日')
    unpriced = '、'.join(f'{m} {v:,}' for m, v in talk['unpriced_tokens'].items() if m != '<synthetic>')
    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')

    page = f'''<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8"><meta http-equiv="refresh" content="300"><title>{e(cfg.get("title", name))}</title><style>
body{{font-family:-apple-system,"Hiragino Sans",sans-serif;margin:24px auto;max-width:1100px;color:#1f2328;background:#fff;padding:0 16px}}
h1{{font-size:22px}} h2{{font-size:17px;margin-top:32px;border-bottom:1px solid #d0d7de;padding-bottom:4px}}
.k{{display:flex;gap:12px;flex-wrap:wrap}} .c{{border:1px solid #d0d7de;border-radius:8px;padding:12px 16px;min-width:150px}}
.c b{{display:block;font-size:26px}} .c span{{color:#59636e;font-size:12px}}
table{{border-collapse:collapse;width:100%;font-size:13px}} td,th{{border-bottom:1px solid #eaeef2;padding:6px;text-align:left;vertical-align:top}}
.t{{padding:2px 8px;border-radius:10px;font-size:12px;white-space:nowrap}} .ok{{background:#dafbe1}} .mid{{background:#fff8c5}} .ng{{background:#ffebe9}} .out{{background:#eaeef2}} .excl{{background:#ddf4ff;color:#0969da}}
.b{{display:flex;align-items:center;font-size:12px;margin:2px 0}} .l{{width:60px}} .r{{height:12px;background:#4f6bed;display:inline-block;margin-right:6px}}
li{{font-size:13px;margin:3px 0}} small{{color:#59636e}}
dialog{{max-width:760px;width:90%;border:1px solid #d0d7de;border-radius:8px;padding:16px 20px}} dialog::backdrop{{background:rgba(0,0,0,.35)}}
dialog .body{{white-space:pre-wrap;font-size:14px;line-height:1.7;margin-bottom:12px}} .qid{{font-weight:600}} button.more{{margin:6px 0;font-size:12px}}
[hidden]{{display:none!important}}
.lane{{margin:8px 0}} .ln{{font-size:12px;color:#59636e;margin:4px 0}} .said{{font-size:13px;margin:6px 0}} .ev{{margin:4px 0;padding-left:18px}} .ev li{{font-size:12px;margin:1px 0}}
</style></head><body>
<h1>{e(cfg.get("title", name))}</h1><small>{now} に生成（agent-relay/dashboard/build.py {e(name)}。ループが区切りを終えるたびに作り直し、ページは5分ごとに読み直す。「いま」は30秒ごと）</small>
<h2>いま</h2><div class="now" data-next="1"><small>dashboard-now.js がまだない（ループが動くと書く。すぐ作るなら python3 agent-relay/dashboard/now.py {e(name)}）</small></div>
<script>
// ループが待つたびに書く dashboard-now.js を30秒ごとに読み直して描く（file:// でも <script src> は読める）
function esc(s){{return String(s??'').replace(/[&<>"]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]))}}
function renderNow(){{
  const d=window.RELAY_NOW; if(!d) return;
  const age=Math.floor(Date.now()/1000-d.at_epoch);
  let h='<p><small>'+esc(d.at)+' 時点（'+(age<90?age+'秒前':Math.floor(age/60)+'分前')+'）';
  if(age>180&&d.running_pid) h+=' ⚠ 更新が止まっている。ループが落ちたかもしれない（agent-relay {e(name)} status で確かめる）';
  h+='</small></p><p>ループ：'+(d.running_pid?'<span class="t ok">動いている</span>':'<span class="t ng">止まっている</span>');
  if(d.state&&d.state[0]&&d.state[0]!=='RUNNING') h+=' '+esc(d.state[0]);
  if(d.stop_requested) h+=' <span class="t mid">止める指示あり（区切りの切れ目で止まる）</span>';
  if(d.backoff_min) h+=' <span class="t mid">使用量の上限の待ち：あと'+d.backoff_min+'分</span>';
  h+='</p>';
  if(d.barrier_notice) h+='<p><span class="t mid">⚠ '+esc(d.barrier_notice)+'</span></p>';
  for(const l of d.lanes){{
    h+='<div class="c lane"><b style="font-size:15px">レーン'+l.n+'：'+esc(l.item||'空き')+'</b> ';
    if(l.item){{
      h+='<span class="t '+(/HOLD/.test(l.tag)?'ng':/起こし直し/.test(l.tag)?'mid':'ok')+'">'+esc(l.tag)+'</span> <small>'+esc(l.model);
      if(l.elapsed_min!=null) h+='・始めて'+l.elapsed_min+'分';
      if(l.idle_min!=null) h+='・最後の動き'+l.idle_min+'分前';
      h+='</small><div class="ln">'+esc(l.line)+'</div>';
      if(l.said) h+='<div class="said">💬 '+esc(l.said)+'</div>';
      if(l.events&&l.events.length) h+='<ul class="ev">'+l.events.map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul>';
    }} else if(/HOLD/.test(l.tag)) h+='<span class="t ng">'+esc(l.tag)+'</span>';
    h+='</div>';
  }}
  const nx=d.next&&d.next.length?'<p><small>次にやる：'+d.next.map(esc).join('<br>')+'</small></p>':'';
  // 一番上と「queue：次にやる」の上の2か所に出す（queue を見ているときにも分かるように）。次にやるは一番上だけ（下はすぐ下が queue）
  document.querySelectorAll('.now').forEach(el=>el.innerHTML=el.dataset.next?h+nx:h);
  // HTML 再生成前でも、レーンで実行中または直近で済んだ項目を「queue：次にやる」から隠す
  const qEl=document.getElementById('queue-next');
  if(qEl){{
    const hideIds=new Set([...(d.lanes||[]).map(l=>l.item),...(d.done||[])].filter(Boolean));
    let vis=0;
    qEl.querySelectorAll('li[data-item]').forEach(li=>{{const hide=hideIds.has(li.dataset.item); li.hidden=hide; if(!hide) vis++;}});
    let em=qEl.querySelector('li.empty-msg');
    if(vis===0){{if(!em){{em=document.createElement('li'); em.className='empty-msg'; em.textContent='なし'; qEl.appendChild(em);}} em.hidden=false;}}
    else if(em){{em.hidden=true;}}
  }}
}}
function loadNow(){{
  const s=document.createElement('script'); s.src='dashboard-now.js?t='+Date.now();
  s.onload=()=>{{renderNow(); s.remove()}}; s.onerror=()=>s.remove(); document.body.appendChild(s);
}}
loadNow(); setInterval(loadNow,30000);
// 隠した前の行を出す・また隠す（押すたびに切り替える）
function unfold(b){{
  const rows=b.closest('.fold').querySelectorAll('[data-fold]'); const open=rows.length&&rows[0].hidden;
  const y=b.getBoundingClientRect().top;
  rows.forEach(x=>x.hidden=!open); b.textContent=open?'前の行を閉じる':b.dataset.label;
  // 閉じると上の行が消えて押したボタンが画面の外へ行くので、ボタンを押す前の位置に戻す（Chrome は自分で合わせるので動かない）
  if(!open) window.scrollBy(0,b.getBoundingClientRect().top-y);
}}
// queue の番号を押すと全文をモーダルで出す
document.addEventListener('click',ev=>{{
  const a=ev.target.closest('.qid'); if(!a) return; ev.preventDefault();
  const dlg=document.getElementById('full'); dlg.querySelector('.body').textContent=a.dataset.full; dlg.showModal();
}});
</script>
<dialog id="full" onclick="if(event.target===this)this.close()"><div class="body"></div><form method="dialog"><button>閉じる</button></form></dialog>
<h2>できるようになること</h2><p>{e(cfg.get("goal", ""))}</p>
<div class="k">
<div class="c"><b>{cnt["done"]}/{in_scope}</b><span>画面・塊（できた）</span></div>
<div class="c"><b>{cnt["partial"]}</b><span>一部できた</span></div>
<div class="c"><b>{cnt["todo"]}</b><span>未着手</span></div>
{req_card}
<div class="c"><b>{len(done)}</b><span>queue の済んだ区切り</span></div>
<div class="c"><b>{len(nxt_waiting)}</b><span>queue の残り</span></div>
<div class="c"><b>{commits}</b><span>{e(code_paths)} のコミット</span></div>
</div>
<h2>画面・塊ごと</h2><table><tr><th></th><th>名前</th><th>状態</th><th>メモ</th></tr>{scope_rows}</table>
{req_note}
<h2>時間</h2><div class="k">
<div class="c"><b>{hm(talk["active_min"])}</b><span>対話の会話の稼働（5分を超える間は除く）</span></div>
<div class="c"><b>{hm(relay_min)}</b><span>放置ループ {n_runs} 回（人は見ていない）</span></div>
</div>
<p><small><b>対話の会話の稼働の数え方</b>：この案件の対話の会話の記録（ループの会話を除く）から、人の発言とモデルの応答（ツールの実行結果を含む）の時刻を取り出し、会話をまたいで時刻順に並べ、隣り合う時刻の間が5分以内ならその長さを足す（5分を超えたら足さない）。
人とモデルが会話でやり取りしていた時間の目安で、人の稼働時間そのものでも、モデルの計算時間そのものでもない。
入るもの：モデルが考える・ツールを動かす時間、人が返答を読んで次を打つまでの時間（5分以内）。会話を並べて開いていても重ねて数えない。
入らないもの：5分を超えた間（席を外した時間、5分以上かかった1回のビルドや待ち）、Claude Code の外での作業（ブラウザでの確認・打ち合わせ・資料を読む）。<br>
<b>放置ループの数え方</b>：区切りごとに、<code>claude -p</code> の会話を始めてからログを最後に書くまでの時間の合計（usage.tsv。12/13 より前の行は claude -p が返す実行時間 duration_ms の合計で、裏で動かしたレビューを待つ間が入らず短い）。2本で回したときは、区切りの始まりと分から時刻を並べ、重なった時間を1回だけ数える。ループが動いていた時間で、人の稼働ではない。</small></p>
<h2>費用（USD）</h2><div class="k">
<div class="c"><b>${relay_usd:.0f}</b><span>放置ループ（実額）</span></div>
<div class="c"><b>≈${talk["usd"]:.0f}</b><span>対話の会話（推定 ±15%）</span></div>
<div class="c"><b>≈${relay_usd + talk["usd"]:.0f}</b><span>合計</span></div>
</div>
<p><small>対話の会話は、残っている記録のトークン数に、ループの記録から推定した単価を当てた見積もり。単価の分からないモデル（{e(unpriced or "なし")} トークン）は入れていない。{e(cfg.get("records_note", ""))}</small></p>
<h3 style="font-size:14px">日ごと（対話の会話の稼働・推定費用）</h3>
<div class="fold"><table><tr><th>日（新しい順）</th><th>稼働</th><th>費用</th></tr>{day_rows.split('<!--fold-->')[0]}</table>{"".join(day_rows.split('<!--fold-->')[1:])}</div>
<h3 style="font-size:14px">ループの区切りごと（最後に回した順）</h3><div class="fold">{bars(list(by_item.items())).replace('<!--fold-->', '')}</div>
<h2>いま</h2><div class="now"></div>
<h2>queue：次にやる</h2><ol id="queue-next">{items(nxt_waiting)}</ol>
<h2>止めたもの（人が見る）</h2><ul>{items(stopped)}</ul>
</body></html>'''
    out = f'{relay_dir}/dashboard.html'
    # ループが区切りごとに作り直すので、開いているページが書きかけを読まないよう、別名に書いて置き換える
    tmp = f'{out}.{os.getpid()}.tmp'  # 2レーンがほぼ同時に終えると2本の作り直しが重なる
    with open(tmp, 'w') as f:
        f.write(page)
    os.replace(tmp, out)
    relay_now.write(relay_dir)
    print(out)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('使い方：python3 dashboard/build.py <案件>')
    main(sys.argv[1])
