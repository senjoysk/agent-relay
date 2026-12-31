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
import loop_usage
import queue_advice
import queue_events
import queue_view
import verify_view
import efficiency_view
import favicon
import done_status_view
import hearings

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
    return queue_view.parse_sections(relay_dir)


def running_items(relay_dir):
    return queue_view.running_items(relay_dir)


def item_id_of(line):
    return queue_view.item_id_of(line)


def relay_usage(relay_dir):
    return loop_usage.summary(relay_dir)


busy_minutes = loop_usage.busy_minutes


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


def bars(items, w=560, item_details=None):
    if not items:
        return ''
    mx = max(v for _, v in items) or 1
    details = item_details or {}
    rows = []
    for k, v in items:
        label = queue_view.render_qid_link(k, details[k]) if k in details else e(k)
        rows.append(
            f'<div class="b"><span class="l">{label}</span>'
            f'<span class="r" style="width:{v / mx * w:.0f}px"></span>'
            f'<span class="v">${v:.2f}</span></div>'
        )
    return fold(rows, 15, '件')


def fold(parts, n, unit):
    """先頭の n 個だけ出し、残りは隠して押しボタンで全部出す。もう一度押すとまた隠す。"""
    rest = len(parts) - n
    if rest <= 0:
        return ''.join(parts)
    hide = [re.sub(r'^<(\w+)', r'<\1 hidden data-fold', x, count=1) for x in parts[n:]]
    return (''.join(parts[:n]) + ''.join(hide)
            + f'<!--fold--><button class="more" data-label="前の{rest}{unit}も出す" onclick="unfold(this)">前の{rest}{unit}も出す</button>')


def usage_sig(by_item):
    """区切り一覧の中身の印（dashboard-now.js の loop_usage と同じ並びで作る。同じなら描き直さない）"""
    return ','.join(f'{k}:{v:.2f}' for k, v in by_item.items())


def hm(m):
    return f'{m // 60}時間{m % 60}分'


def dashboard_index_url():
    url = os.environ.get('AGENT_RELAY_DASHBOARD_URL', '').strip()
    if url:
        return url.rstrip('/') + '/'
    port = os.environ.get('AGENT_RELAY_DASHBOARD_PORT', '18790').strip()
    if not port.isdigit():
        port = '18790'
    return f'http://127.0.0.1:{port}/'


def main(name):
    relay_dir = f'{HOME_DIR}/{name}'
    cfg = json.load(open(f'{relay_dir}/dashboard.json'))
    repo = config_repo(relay_dir)
    nxt, done, stopped = queue_sections(relay_dir)
    running = running_items(relay_dir)
    nxt_waiting = queue_view.waiting_next(nxt, running)
    lane_lines = [
        queue_view.read_text(p).strip().removeprefix('- ')
        for p in sorted(glob.glob(f'{relay_dir}/lanes/*/line'))
    ]
    item_details = queue_view.item_lines_by_id(nxt, done, stopped, extra_lines=lane_lines)
    inbox_pending = sorted(glob.glob(f'{relay_dir}/inbox/*.md'))
    if repo:
        try:
            hearings.refresh_hearings_cache(relay_dir, repo, cfg.get('hearings'))
        except Exception:
            pass
    done_view = done_status_view.build_view(relay_dir)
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
                    + '<br>例のテストは API・計算の検証が多く、画面ができたかは上の表で確認する。</small></p>')

    def items(xs):
        # 長い行は切って出し、番号を押すと全文をモーダルで出す。排他・仕切り等の印は番号の横にバッジで出す
        return queue_view.render_items_html([queue_view.format_item(x) for x in xs])
    days = sorted(set(talk["active_by_day"]) | set(talk["usd_by_day"]), reverse=True)
    day_rows = fold([f'<tr><td>{d}</td><td>{hm(talk["active_by_day"].get(d, 0))}</td><td>${talk["usd_by_day"].get(d, 0):.1f}</td></tr>'
                     for d in days], 7, '日')
    unpriced = '、'.join(f'{m} {v:,}' for m, v in talk['unpriced_tokens'].items() if m != '<synthetic>')
    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
    home_url = dashboard_index_url()

    page = f'''<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8"><meta http-equiv="refresh" content="300"><title>{e(cfg.get("title", name))}</title>{favicon.link_tag()}<style>
body{{font-family:-apple-system,"Hiragino Sans",sans-serif;margin:24px auto;max-width:1100px;color:#1f2328;background:#fff;padding:0 16px}}
h1{{font-size:22px}} h2{{font-size:17px;margin-top:32px;border-bottom:1px solid #d0d7de;padding-bottom:4px}}
.k{{display:flex;gap:12px;flex-wrap:wrap}} .c{{border:1px solid #d0d7de;border-radius:8px;padding:12px 16px;min-width:150px}}
.c b{{display:block;font-size:26px}} .c span{{color:#59636e;font-size:12px}}
table{{border-collapse:collapse;width:100%;font-size:13px}} td,th{{border-bottom:1px solid #eaeef2;padding:6px;text-align:left;vertical-align:top}}
.t{{padding:2px 8px;border-radius:10px;font-size:12px;white-space:nowrap;color:#1f2328}} .t.ok{{background:#dafbe1;color:#1f2328}} .t.mid{{background:#fff8c5;color:#1f2328}} .t.ng{{background:#ffebe9;color:#1f2328}} .t.out{{background:#eaeef2;color:#1f2328}} .t.excl{{background:#ddf4ff;color:#0969da}} .t.opus{{background:#fbefff;color:#8250df;font-weight:600}} .t.dep{{background:#fff1e5;color:#bc4c00;font-weight:600}}
.b{{display:flex;align-items:center;font-size:12px;margin:2px 0}} .l{{width:60px;flex-shrink:0}} .r{{height:12px;background:#4f6bed;display:inline-block;margin-right:6px}}
li{{font-size:13px;margin:3px 0}} small{{color:#59636e}}
dialog{{max-width:760px;width:90%;border:1px solid #d0d7de;border-radius:8px;padding:16px 20px}} dialog::backdrop{{background:rgba(0,0,0,.35)}}
dialog .body{{white-space:pre-wrap;font-size:14px;line-height:1.7;margin-bottom:12px}} .qid{{font-weight:600}} button.more{{margin:6px 0;font-size:12px}}
[hidden]{{display:none!important}}
.cond{{border:2px solid #8c959f;border-radius:6px;padding:6px 12px;margin:8px 0;background:#f6f8fa}} .cond.live{{border-color:#0969da;background:#ddf4ff}} .cond ul{{margin:4px 0 2px;padding-left:18px}} .cond li{{font-size:13px;margin:1px 0}}
.lane{{margin:8px 0}} .ln{{font-size:12px;color:#59636e;margin:4px 0}} .said{{font-size:13px;margin:6px 0}} .ev{{margin:4px 0;padding-left:18px}} .ev li{{font-size:12px;margin:1px 0}}
details{{margin:6px 0}} #queue-advice-panel{{font-size:13px;overflow-wrap:anywhere}} details>summary{{cursor:pointer;font-size:13px;color:#59636e}} details[open]>summary{{margin-bottom:8px}}
details.fold-more>summary::after{{content:"も出す"}} details.fold-more[open]>summary::after{{content:"を閉じる"}} details.fold-more>ul{{margin-top:4px}} details.fold-more>details{{margin-left:14px}}
#queue-overview,#queue-history {{overflow-wrap:anywhere}}
#queue-overview .now p {{margin:3px 0}}
#queue-overview .cond ul {{display:flex;flex-wrap:wrap;gap:0 28px}}
#queue-overview .lane .ln,#queue-overview .lane .said {{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden}}
#queue-overview .lane .ev {{max-height:10vh;overflow:auto}}
#queue-overview .lane {{margin:4px 0;padding:8px 12px}}
.queue-columns h2 {{margin-top:16px}}
.queue-columns :is(ol,ul) {{padding-left:26px;margin:8px 0}}
@media (min-width:800px) {{
  #queue-overview .now,.queue-columns {{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));column-gap:20px}}
  #queue-overview .now > :not(.lane) {{grid-column:1/-1}}
  #queue-overview .lane {{min-width:0}}
  #queue-overview .cond {{display:flex;align-items:center;flex-wrap:wrap;gap:0 12px}}
  #queue-overview .queue-columns :is(ol,ul) {{max-height:30vh;overflow:auto}}
}}
.ds-filters{{margin:6px 0}} .ds-filters select{{font:inherit;font-size:13px;border:1px solid #afb8c1;background:#fff;border-radius:6px;padding:4px 8px}}
.ds-tasks{{border:1px solid #9cd0ff;background:#f0f7ff;border-radius:8px;padding:10px 14px;margin:10px 0 14px}}
.ds-tasks-head{{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:baseline;font-size:13px;margin-bottom:4px}}
.ds-tasks ul{{margin:4px 0 0;padding-left:18px}} .ds-tasks li{{margin:4px 0;line-height:1.55}}
.ds-task-row{{margin:4px 0 2px 6px;font-size:12px;line-height:1.6}}
.ds-requesters{{margin:8px 0 12px;border:1px solid #d0d7de;border-radius:8px;padding:8px 12px;background:#f6f8fa}}
.ds-requesters ul{{margin:6px 0 0;padding-left:18px}} .ds-requesters li{{margin:4px 0;font-size:12px;line-height:1.6}}
.ds-copy-btn{{font:inherit;font-size:11px;padding:1px 6px;border:1px solid #afb8c1;border-radius:4px;background:#fff;color:#1f2328;cursor:pointer;margin-left:4px}}
.ds-copy-btn:hover{{background:#eaeef2}} .ds-req-tag{{font-size:11px}}
.ds-more-ids{{display:inline;margin:0}} .ds-more-ids>summary{{display:inline;cursor:pointer;color:#0969da;font-size:12px}} .ds-more-ids[open]>summary{{margin-right:4px}}
.ds-list{{display:flex;flex-direction:column;gap:8px;margin-top:8px}}
.ds-card{{border:1px solid #d0d7de;border-radius:8px;padding:10px 14px;background:#fff;overflow-wrap:anywhere}}
.ds-card-head{{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 8px;margin-bottom:6px;font-size:13px}}
.ds-summary{{color:#59636e;font-size:12px;flex:1 1 240px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.ds-checks{{margin:0;padding-left:18px}} .ds-checks li{{margin:4px 0;font-size:13px;line-height:1.55}}
.ds-body{{color:#1f2328}} .ds-cid{{color:#59636e;font-size:11px;margin-left:4px;background:#f6f8fa;padding:1px 4px;border-radius:4px}}
.ds-resolved{{opacity:.6}} .ds-resolved .ds-body{{text-decoration:line-through}}
.ds-ev{{margin-top:4px;padding:4px 8px;background:#f6f8fa;border-radius:6px;font-size:12px}}
.ds-shot-link{{margin-left:6px;color:#0969da;text-decoration:none;font-size:12px}} .ds-shot-link:hover{{text-decoration:underline}}
.ds-df{{margin:4px 0 2px;padding:6px 10px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;font-size:12px}}
.ds-df-row{{display:flex;gap:8px;margin:2px 0;line-height:1.5}}
.ds-df-row dt{{min-width:96px;color:#57606a;font-weight:600;flex-shrink:0}}
.ds-df-row dd{{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}}
.ds-subhead{{list-style:none;margin:8px 0 2px -18px;font-size:12px;font-weight:600;color:#57606a}}
.ds-unverified{{margin-top:12px;border:1px solid #d4a72c;border-radius:8px;padding:8px 12px;background:#fffbeb}}
.ds-unverified ul{{margin:6px 0 0;padding-left:18px}} .ds-unverified li{{margin:4px 0;font-size:12px;line-height:1.55}}
.ds-browser-history{{margin-top:12px;border:1px solid #d0d7de;border-radius:8px;padding:8px 12px;background:#f6f8fa}}
.ds-browser-history ul{{margin:6px 0 0;padding-left:18px}} .ds-browser-history li{{margin:4px 0;font-size:12px;line-height:1.55}}
{hearings.CSS if cfg.get("hearings") else ""}
</style></head><body>
<div class="nav-home" style="margin-bottom:10px;font-size:12px"><a id="nav-home-link" href="{e(home_url)}">← Agent Relay 全案件一覧</a></div>
<h1>{e(cfg.get("title", name))}</h1><small>{now} に生成（agent-relay/dashboard/build.py {e(name)}。ループが区切りを終えるたびに作り直し、ページは5分ごとに読み直す。「いま」とキューは30秒ごと）</small>
<p><a href="#queue-overview">レーン・次にやる・止めたもの・仮完了をまとめて見る ↓</a></p>
<h2>いま</h2><div class="now" data-next="1"><small>dashboard-now.js がまだない（ループが動くと書く。すぐ作るなら python3 agent-relay/dashboard/now.py {e(name)}）</small></div>
<script>
const PROJECT_NAME = {json.dumps(name, ensure_ascii=False)};
// ループが待つたびに書く dashboard-now.js を30秒ごとに読み直して描く（file:// でも <script src> は読める）
{favicon.js_updater()}function esc(s){{return String(s??'').replace(/[&<>"]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]))}}
function renderBadges(badges){{
  return (badges||[]).map(b=>'<span class="t '+esc(b.cls)+'">'+esc(b.label)+'</span>').join(' ');
}}
function renderItemInline(it){{
  const badges=renderBadges(it.badges);
  if(it.id){{
    return '<a href="#" class="qid" data-full="'+esc(it.full)+'">'+esc(it.id)+'</a>'+(badges?' '+badges:'')+' '+esc(it.body);
  }}
  return (badges?badges+' ':'')+esc(it.body);
}}
function renderQueueList(el,items){{
  if(!el) return;
  if(!items||!items.length){{el.innerHTML='<li class="empty-msg">なし</li>'; return;}}
  el.innerHTML=items.map(it=>it.id?'<li data-item="'+esc(it.id)+'">'+renderItemInline(it)+'</li>':'<li>'+renderItemInline(it)+'</li>').join('');
}}
function setKpi(id,val){{
  const c=document.getElementById(id); if(!c) return;
  const b=c.querySelector('b'); if(b) b.textContent=String(val);
}}
function renderCondition(d,live){{
  if(!d.condition) return '';
  const rows=[];
  const mc=d.max_count;
  if(mc==null) rows.push('範囲：キューがすべて終わるまで');
  else{{
    const rem=d.remaining!=null?d.remaining:Math.max(0,mc-(d.dispatched||0));
    rows.push('範囲：個数指定（最大 '+mc+' 区切り・残り '+rem+'・着手済み '+(d.dispatched||0)+'）');
  }}
  if(d.until_at||d.until_hm){{
    let u='時刻上限：'+(d.until_at||d.until_hm)+(d.tz?' '+d.tz:'');
    if(d.until_source==='file') u+='（untilファイルで上書き）';
    if(mc!=null) u+='（併用：先に達した方で停止）';
    rows.push(u);
  }} else rows.push('時刻上限：なし');
  if(d.skip_on_stop!=null) rows.push('STOP 時：'+(d.skip_on_stop?'その項目を飛ばして次へ進む':'止まる（項目を飛ばさない）'));
  if(d.mode) rows.push('起動方式：'+(d.mode==='service'?'常駐サービス':d.mode==='direct'?'直接起動':d.mode));
  const title=live?'いまの実行条件':'前回の実行条件';
  return '<div class="cond'+(live?' live':'')+'"><b>'+title+'</b><ul>'+rows.map(r=>'<li>'+esc(r)+'</li>').join('')+'</ul></div>';
}}
function hmText(m){{return Math.floor(m/60)+'時間'+(m%60)+'分'}}
// 初期 DOM の .qid[data-full] を id→全文で覚える（dashboard-now.js が全文を持たない古い行のモーダルを保つ）
const fullCache=new Map();
let fullCached=false;
function cacheFulls(){{
  if(fullCached) return; fullCached=true;
  document.querySelectorAll('.qid[data-full]').forEach(a=>{{
    const id=String(a.textContent||'').trim(); if(id&&!fullCache.has(id)) fullCache.set(id,a.dataset.full);
  }});
}}
function renderLoopUsage(d){{
  const lu=d.loop_usage; if(!lu||typeof lu!=='object') return;
  cacheFulls();
  const items=Array.isArray(lu.items)?lu.items:[];
  items.forEach(it=>{{if(it.full) fullCache.set(it.id,it.full);}});
  if(typeof lu.minutes==='number') setKpi('kpi-loop-min',hmText(lu.minutes));
  if(typeof lu.usd==='number'){{
    setKpi('kpi-loop-usd','$'+lu.usd.toFixed(0));
    const t=document.getElementById('kpi-total-usd');
    if(t&&t.dataset&&t.dataset.talkUsd!=null) setKpi('kpi-total-usd','≈$'+(lu.usd+Number(t.dataset.talkUsd)).toFixed(0));
  }}
  const adv=document.getElementById('kpi-advice-usd');
  if(adv&&typeof lu.advice==='string') adv.textContent=lu.advice;
  const runs=document.getElementById('kpi-loop-runs');
  if(runs&&typeof lu.runs==='number') runs.textContent=String(lu.runs);
  const el=document.getElementById('loop-usage-list'); if(!el) return;
  const sig=items.map(it=>it.id+':'+Number(it.usd).toFixed(2)).join(',');
  if(el.dataset.sig!==sig){{
    const old=el.querySelectorAll('[data-fold]');
    const wasOpen=old.length>0&&!old[0].hidden;
    const mx=Math.max(0,...items.map(it=>it.usd))||1;
    const rows=items.map((it,i)=>{{
      const full=fullCache.get(it.id);
      const label=full?'<a href="#" class="qid" data-full="'+esc(full)+'">'+esc(it.id)+'</a>':esc(it.id);
      const hide=i>=15?' hidden data-fold':'';
      return '<div class="b"'+hide+'><span class="l">'+label+'</span><span class="r" style="width:'+Math.round(it.usd/mx*560)+'px"></span><span class="v">$'+Number(it.usd).toFixed(2)+'</span></div>';
    }});
    const rest=rows.length-15;
    el.innerHTML=rows.join('')+(rest>0?'<button class="more" data-label="前の'+rest+'件も出す" onclick="unfold(this)">前の'+rest+'件も出す</button>':'');
    el.dataset.sig=sig;
    if(wasOpen&&rest>0){{
      el.querySelectorAll('[data-fold]').forEach(x=>x.hidden=false);
      const b=el.querySelector('button.more'); if(b) b.textContent='前の行を閉じる';
    }}
  }} else {{
    // 並びが同じでも、全文が変わっていればモーダルの中身だけ差し替える（DOM は作り直さない）
    el.querySelectorAll('.qid').forEach(a=>{{const id=String(a.textContent||'').trim(); const f=fullCache.get(id); if(f&&a.dataset.full!==f) a.dataset.full=f;}});
  }}
}}
function renderNow(){{
  const d=window.RELAY_NOW; if(!d) return;
  const age=Math.floor(Date.now()/1000-d.at_epoch);
  const staleSec=d.stale_sec||180;
  let st=d.status||(d.running_pid?'RUNNING':((d.state&&d.state[0]&&d.state[0].startsWith('DONE'))?'DONE':'STOPPED'));
  const labels={{RUNNING:'作業中',WAITING:'待機中',RECOVERING:'復旧中',STOPPED:'停止',DONE:'完了',UNKNOWN:'確認不能'}};
  const isActive=(st==='RUNNING'||st==='WAITING'||st==='RECOVERING');
  const stale=isActive&&age>staleSec;
  if(stale) st='UNKNOWN';
  setRelayFavicon(st);
  const badgeCls=st==='RUNNING'?'ok':st==='DONE'?'ok':(st==='WAITING'||st==='RECOVERING'||st==='UNKNOWN')?'mid':'ng';
  const stLabel=labels[st]||st;
  let h='<p><small>集計時点：'+esc(d.at)+'（'+(age<90?age+'秒前':Math.floor(age/60)+'分前')+'）';
  if(stale) h+=' ⚠ 更新が途絶えているため確認不能に切り替え（agent-relay {e(name)} status で実プロセスを確認）';
  h+='</small></p><p>状態：<span class="t '+badgeCls+'">'+esc(st)+'（'+esc(stLabel)+'）</span>';
  const stopping=!stale&&(d.stopping_in_progress||(d.stop_requested&&isActive));
  if(stopping) h+=' <span class="t mid">'+esc(d.stop_text||'停止待ち')+'</span>';
  if(!stale&&d.backoff_min&&st!=='DONE'&&st!=='STOPPED') h+=' <span class="t mid">待機：あと'+d.backoff_min+'分</span>';
  if(d.coordinator_alive!=null){{
    h+=' <small>実行管理：'+(stale?'確認不能':(d.coordinator_alive?'稼働中（pid '+esc(d.running_pid)+'）':'停止'))+'</small>';
  }}
  h+='</p>';
  if(stopping&&d.stop_left) h+='<p><small>停止までに残っている項目：'+esc(d.stop_left)+'</small></p>';
  h+=renderCondition(d,isActive&&!stale);
  const meta=[];
  if(d.run_id) meta.push('実行ID：'+d.run_id);
  if(d.started_at) meta.push('開始：'+d.started_at);
  if(d.updated_at) meta.push('最終更新：'+d.updated_at);
  if(d.recovery_attempts>0||st==='RECOVERING') meta.push('復旧回数：'+d.recovery_attempts+'回'+(d.next_recovery_at&&!stale?'（次回 '+d.next_recovery_at+'）':''));
  if(d.wait_until_at&&!stale&&st==='WAITING') meta.push('次回試行：'+d.wait_until_at+(d.wait_reason?'（'+d.wait_reason+'）':''));
  if((st==='STOPPED'||st==='DONE'||st==='UNKNOWN')&&d.stop_reason) meta.push('理由：'+d.stop_reason);
  if(typeof d.queue_stopped_count==='number') meta.push('保留：'+d.queue_stopped_count+'件');
  if(d.inbox_desc) meta.push('受信箱：'+d.inbox_desc);
  if(meta.length) h+='<p><small>'+meta.map(esc).join(' ／ ')+'</small></p>';
  if(d.state&&d.state[0]&&d.state[0]!=='RUNNING'&&st!=='DONE') h+='<p><small>state：'+esc(d.state[0])+'</small></p>';
  if(d.queue_diagnosis&&d.queue_diagnosis.length) h+='<div class="c"><span class="t ng">⛔ キューの整合性の異常</span><ul>'+d.queue_diagnosis.map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul></div>';
  if(d.queue_advice) for(const x of d.queue_advice) h+='<p><span class="t mid">💡 '+esc(x)+'</span></p>';
  if(d.failed_items) for(const x of d.failed_items) h+='<p><span class="t mid">⚠ 失敗が続いて止めた項目：'+esc(x)+(st==='RUNNING'?'（ほかの項目は続けている）':'')+'</span></p>';
  if(d.barrier_notice) h+='<p><span class="t mid">⚠ '+esc(d.barrier_notice)+'</span></p>';
  for(const l of d.lanes){{
    const itemLabel=l.item?(l.full?'<a href="#" class="qid" data-full="'+esc(l.full)+'">'+esc(l.item)+'</a>':esc(l.item)):'空き';
    h+='<div class="c lane"><b style="font-size:15px">レーン'+l.n+'：'+itemLabel+'</b> ';
    if(l.item){{
      const cls=/HOLD/.test(l.tag)?'ng':/^停止中/.test(l.tag)?'out':/起こし直し|再開待ち|レビュー停止/.test(l.tag)?'mid':'ok';
      const badges=renderBadges(l.badges);
      h+='<span class="t '+cls+'">'+esc(l.tag)+'</span>'+(badges?' '+badges:'')+' <small>'+esc(l.model);
      if(l.elapsed_min!=null) h+='・開始から'+l.elapsed_min+'分';
      if(l.verifying&&l.verify_label) h+='・'+esc(l.verify_label);
      else if(l.idle_min!=null) h+='・会話ログ '+l.idle_min+'分前';
      else if(l.last_at){{
        const span=l.log_start?(l.log_start.slice(0,5)===l.last_at.slice(0,5)?l.log_start+'〜'+l.last_at.slice(6):l.log_start+'〜'+l.last_at):l.last_at;
        h+='・最後の実行 '+esc(span)+(l.ran_min!=null?'（'+l.ran_min+'分）':'');
      }}
      const desc=l.body!=null?l.body:(l.line||'');
      h+='</small><div class="ln">'+esc(desc)+'</div>';
      if(l.said) h+='<div class="said">💬 '+esc(l.said)+'</div>';
      if(l.events&&l.events.length) h+='<ul class="ev">'+l.events.map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul>';
    }} else if(/HOLD/.test(l.tag)) h+='<span class="t ng">'+esc(l.tag)+'</span>';
    h+='</div>';
  }}
  const nxItems=Array.isArray(d.queue_next)?d.queue_next.slice(0,3):null;
  const nx=nxItems&&nxItems.length
    ?'<p><small>次にやる：'+nxItems.map(renderItemInline).join('<br>')+'</small></p>'
    :(d.next&&d.next.length?'<p><small>次にやる：'+d.next.map(esc).join('<br>')+'</small></p>':'');
  // 一番上と「queue：次にやる」の上の2か所に出す（queue を見ているときにも分かるように）。次にやるは一番上だけ（下はすぐ下が queue）
  document.querySelectorAll('.now').forEach(el=>el.innerHTML=el.dataset.next?h+nx:h);
  // HTML 再生成前でも、dashboard-now.js の最新 queue（単一ソース）で「queue：次にやる」「止めたもの」・KPI を丸ごと同期する
  const qEl=document.getElementById('queue-next');
  if(qEl){{
    if(Array.isArray(d.queue_next)){{
      renderQueueList(qEl,d.queue_next);
      setKpi('kpi-queue-next',d.queue_next.length);
    }} else {{
      // 旧形式 dashboard-now.js の後方互換フォールバック
      const hideIds=new Set([...(d.lanes||[]).map(l=>l.item),...(d.done||[])].filter(Boolean));
      let vis=0;
      qEl.querySelectorAll('li[data-item]').forEach(li=>{{const hide=hideIds.has(li.dataset.item); li.hidden=hide; if(!hide) vis++;}});
      let em=qEl.querySelector('li.empty-msg');
      if(vis===0){{if(!em){{em=document.createElement('li'); em.className='empty-msg'; em.textContent='なし'; qEl.appendChild(em);}} em.hidden=false;}}
      else if(em){{em.hidden=true;}}
    }}
  }}
  if(Array.isArray(d.queue_stopped)) renderQueueList(document.getElementById('queue-stopped'),d.queue_stopped);
  if(typeof d.queue_done_count==='number') setKpi('kpi-queue-done',d.queue_done_count);
  if(d.done_status&&d.done_status.counts&&typeof d.done_status.counts.provisional==='number') setKpi('kpi-queue-provisional',d.done_status.counts.provisional);
  if(typeof d.inbox_count==='number') setKpi('kpi-inbox',d.inbox_count);
  renderQueueEvents(d.queue_events);
  renderAdvicePanel(d.queue_advice_panel);
  renderDoneStatusPanel(d.done_status);
  renderLoopUsage(d);
}}
// queue_events.html_of（Python）と同じ形。中身が同じなら描き直さず、変わったときも開いていた折りたたみを保つ
let _eventsSig='';
function renderQueueEvents(q){{
  const el=document.getElementById('queue-events');
  if(!el||!q||!Array.isArray(q.rows)) return;
  const sig=JSON.stringify(q); if(sig===_eventsSig) return;
  _eventsSig=sig;
  const det=el.querySelector('details');
  const wasOpen=!!(det&&det.open);
  const li=r=>'<li><small>'+esc(r.at)+'　'+esc(r.by)+'</small>　'+esc(r.text)+'</li>';
  const head=q.rows.slice(0,{queue_events.VISIBLE}), rest=q.rows.slice({queue_events.VISIBLE});
  el.innerHTML=(q.note?'<p><small>'+esc(q.note)+'</small></p>':'')
    +(head.length?'<ul>'+head.map(li).join('')+'</ul>':'')
    +(rest.length?'<details class="fold-more"><summary>前の'+rest.length+'件</summary><ul>'+rest.map(li).join('')+'</ul></details>':'');
  if(wasOpen){{const d=el.querySelector('details'); if(d) d.open=true;}}
}}
let _lastLoadNowAt=0;
// queue_advice.html_of（Python）と同じ形。中身が同じなら描き直さず、変わったときも開いていた回や折りたたみを保つ
let _adviceSig='';
function renderAdvicePanel(q){{
  const el=document.getElementById('queue-advice-panel');
  if(!el||!q||!Array.isArray(q.rows)) return;
  const sig=JSON.stringify(q); if(sig===_adviceSig) return;
  _adviceSig=sig;
  const fold=el.querySelector('details.fold-more');
  const foldOpen=!!(fold&&fold.open);
  const open=new Set([...el.querySelectorAll('details[data-key]')].filter(x=>x.open).map(x=>x.dataset.key));
  const ul=xs=>'<ul>'+xs.map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul>';
  const row=r=>'<details data-key="'+esc(r.key)+'"><summary>'+esc(r.head)+'</summary>'
    +r.sections.map(s=>'<b>'+esc(s.t)+'</b>'+ul(s.x)).join('')+'</details>';
  const head=q.rows.slice(0,{queue_advice.VISIBLE}), rest=q.rows.slice({queue_advice.VISIBLE});
  el.innerHTML=ul(q.lines)+head.map(row).join('')
    +(rest.length?'<details class="fold-more"><summary>前の'+rest.length+'件</summary>'+rest.map(row).join('')+'</details>':'');
  if(foldOpen){{const d=el.querySelector('details.fold-more'); if(d) d.open=true;}}
  el.querySelectorAll('details[data-key]').forEach(x=>{{x.open=open.has(x.dataset.key)}});
}}
let _doneSig='';
function stripDonePrefix(text){{
  const raw=String(text||'').trim();
  const body=raw.replace(/^(PUBLISH|CHECK)\s*[:：]\s*/,'').trim();
  return body||raw;
}}
function shortDoneSummary(qid,summary){{
  let s=String(summary||'').trim();
  if(qid&&s.startsWith(qid)){{
    const r=s.slice(qid.length);
    if(!r||/^[ \t　：:]/.test(r)) s=r.replace(/^[ \t　：:]+/,'');
  }}
  return s;
}}
function applyDoneStatusFilter(el){{
  if(!el) return;
  const sel=el.querySelector('select[data-ds-filter]');
  const val=sel?sel.value:'';
  const rsel=el.querySelector('select[data-ds-req-filter]');
  const rval=rsel?rsel.value:'';
  el.querySelectorAll('.ds-card[data-cats]').forEach(card=>{{
    const cats=(card.dataset.cats||'').split(/\\s+/).filter(Boolean);
    const req=card.dataset.req||'';
    const hideCat=!!val&&!cats.includes(val);
    const hideReq=!!rval&&req!==rval;
    card.hidden=hideCat||hideReq;
  }});
  const fold=el.querySelector('details.fold-more');
  if(fold){{
    if(val||rval){{
      const vis=[...fold.querySelectorAll('.ds-card[data-cats]')].some(c=>!c.hidden);
      fold.hidden=!vis;
      if(vis) fold.open=true;
    }} else {{
      fold.hidden=false;
    }}
  }}
}}
function renderQidListWithMore(arr,tkey){{
  const preview={done_status_view.TASK_IDS_PREVIEW};
  const qlink=x=>'<a href="#" class="qid" data-full="'+esc(x.full_line||x.id)+'">'+esc(x.id)+'</a>';
  const head=arr.slice(0,preview).map(qlink).join('・');
  const rest=arr.slice(preview);
  const more=rest.length?' <details class="ds-more-ids" data-tkey="'+esc(tkey)+'"><summary>ほか'+rest.length+'件</summary><span>'+rest.map(qlink).join('・')+'</span></details>':'';
  return head+more;
}}
function renderDoneTasksBox(tasks){{
  if(!Array.isArray(tasks)||!tasks.length) return '';
  const lis=tasks.map(t=>{{
    const arr=Array.isArray(t.items)?t.items:[];
    const readyArr=Array.isArray(t.ready_items)?t.ready_items:arr.filter(x=>x.ready);
    const blockedArr=Array.isArray(t.blocked_items)?t.blocked_items:arr.filter(x=>!x.ready);
    const baseKey=t.key||t.text||'';
    const rows=[];
    if(readyArr.length){{
      rows.push('<div class="ds-task-row"><span class="t ok">チェック済・公開可能 '+readyArr.length+'件</span> '+renderQidListWithMore(readyArr,baseKey+':ready')+' <small>（公開→<code>resolve-publish</code> で完全完了）</small></div>');
    }}
    if(blockedArr.length){{
      rows.push('<div class="ds-task-row"><span class="t mid">先にチェック '+blockedArr.length+'件</span> '+renderQidListWithMore(blockedArr,baseKey+':blocked')+'</div>');
    }}
    return '<li><span class="t excl">'+esc(t.prefix_label||'運用タスク')+'</span> <b>'+esc(t.label||t.text||'')+'</b> <small>（計 '+arr.length+'件）</small>'+rows.join('')+'</li>';
  }}).join('');
  return '<div class="ds-tasks"><div class="ds-tasks-head"><b>運用タスク（要修正ではない ToDo）</b><small>公開後に完全完了へ：<code>agent-relay &lt;案件&gt; done-status resolve-publish</code></small></div><ul>'+lis+'</ul></div>';
}}
function renderRequestersBox(requesters){{
  if(!Array.isArray(requesters)||!requesters.length) return '';
  const lis=requesters.map(rg=>{{
    const lbl=rg.label?' '+esc(rg.label):'';
    const bits=[];
    if(Array.isArray(rg.publish_pending_ids)&&rg.publish_pending_ids.length){{
      bits.push('<span class="t ok">公開待ち '+rg.publish_pending_ids.length+'件</span> '+rg.publish_pending_ids.map(esc).join('・'));
    }}
    if(Array.isArray(rg.provisional_ids)&&rg.provisional_ids.length){{
      bits.push('<span class="t mid">要確認 '+rg.provisional_ids.length+'件</span> '+rg.provisional_ids.map(esc).join('・'));
    }}
    const b1=rg.resume_cmd?' <button type="button" class="ds-copy-btn" data-copy="'+esc(rg.resume_cmd)+'">再開コマンドをコピー</button>':'';
    const b2=rg.handoff_text?' <button type="button" class="ds-copy-btn" data-copy="'+esc(rg.handoff_text)+'">報告文をコピー</button>':'';
    return '<li><span class="t out">'+esc(rg.tool)+'</span> <code>'+esc(rg.short_id)+'</code>'+lbl+' '+bits.join(' ／ ')+b1+b2+'</li>';
  }}).join('');
  return '<details class="ds-requesters"><summary>依頼主セッション別の伝達（'+requesters.length+'件）</summary><ul>'+lis+'</ul></details>';
}}
function renderShotLink(relPath,label){{
  const fname=String(relPath||'').split('/').pop();
  if(!fname) return '';
  return '<a class="ds-shot-link" href="intents/browser-checks/'+esc(fname)+'" data-shot-file="'+esc(fname)+'" target="_blank" rel="noopener">'+esc(label)+'</a>';
}}
function renderEvidenceHtml(ev){{
  if(!ev||ev.kind!=='browser_check') return '';
  const cls=ev.badge_cls||'out';
  const lbl=ev.badge_label||ev.verdict||'ブラウザ確認';
  const shots=Array.isArray(ev.screenshots)?ev.screenshots:[];
  const links=shots.map((s,i)=>renderShotLink(s,'スクショ'+(i+1))).filter(Boolean).join(' ');
  const sum=ev.summary?' <small>'+esc(ev.summary)+'</small>':'';
  const sh=links?' <span class="ds-shots">'+links+'</span>':'';
  return '<div class="ds-ev"><span class="t '+esc(cls)+'">'+esc(lbl)+'</span>'+sum+sh+'</div>';
}}
const DECISION_FIELD_SPECS={json.dumps([[k, lbl] for k, lbl, _ in done_status_view.DECISION_FIELD_SPECS], ensure_ascii=False)};
function renderDecisionFieldsHtml(df){{
  if(!df||typeof df!=='object') return '';
  const rows=[];
  for(const [k,lbl] of DECISION_FIELD_SPECS){{
    const val=df[k]?String(df[k]).trim():'';
    if(val) rows.push('<div class="ds-df-row"><dt>'+esc(lbl)+'</dt><dd>'+esc(val)+'</dd></div>');
  }}
  return rows.length?'<dl class="ds-df">'+rows.join('')+'</dl>':'';
}}
function renderUnverifiedBox(unverified){{
  if(!Array.isArray(unverified)||!unverified.length) return '';
  const lis=unverified.map(u=>{{
    const qlink='<a href="#" class="qid" data-full="'+esc(u.full_line||u.item_id)+'">'+esc(u.item_id)+'</a>';
    const when=u.verify_when?' <span class="t mid">確かめる時期：'+esc(u.verify_when)+'</span>':'';
    const ans=u.human_answer?' <small>— 人の回答：'+esc(u.human_answer)+'</small>':'';
    const at=u.answered_at?' <small>('+esc(u.answered_at)+')</small>':'';
    return '<li>'+qlink+' <code class="ds-cid">'+esc(u.check_id)+'</code> <span class="t out">'+esc(u.kind_label||'')+'</span> <span class="ds-body">'+esc(u.display_text||'')+'</span>'+when+ans+at+'</li>';
  }}).join('');
  return '<details class="ds-unverified"><summary>未確認のまま進行（'+unverified.length+'件）</summary><ul>'+lis+'</ul></details>';
}}
function renderBrowserHistoryBox(recent){{
  if(!Array.isArray(recent)||!recent.length) return '';
  const lis=recent.map(r=>{{
    const qlink='<a href="#" class="qid" data-full="'+esc(r.full_line||r.item_id)+'">'+esc(r.item_id)+'</a>';
    const shots=Array.isArray(r.screenshots)?r.screenshots:[];
    const links=shots.map((s,i)=>renderShotLink(s,'スクショ'+(i+1))).filter(Boolean).join(' ');
    const sh=links?' <span class="ds-shots">'+links+'</span>':'';
    const at=r.checked_at?' <small>('+esc(r.checked_at)+')</small>':'';
    const sum=r.summary?' <small>— '+esc(r.summary)+'</small>':'';
    return '<li>'+qlink+' <code class="ds-cid">'+esc(r.check_id)+'</code> <span class="t '+esc(r.badge_cls||'ok')+'">'+esc(r.badge_label||'ブラウザOK')+'</span> <span class="ds-body">'+esc(r.display_text||'')+'</span>'+sum+sh+at+'</li>';
  }}).join('');
  return '<details class="ds-browser-history"><summary>直近のブラウザ確認済み証跡（'+recent.length+'件）</summary><ul>'+lis+'</ul></details>';
}}
function rewriteEvidenceLinks(root){{
  if(typeof location==='undefined'||(location.protocol!=='http:'&&location.protocol!=='https:')) return;
  const scope=root||document;
  scope.querySelectorAll('a.ds-shot-link[data-shot-file]').forEach(a=>{{
    const fname=a.dataset.shotFile;
    if(fname) a.setAttribute('href','/project/'+encodeURIComponent(PROJECT_NAME)+'/evidence/'+encodeURIComponent(fname));
  }});
}}
function renderDoneStatusPanel(v){{
  const el=document.getElementById('done-status-panel');
  if(!el||!v) return;
  const sig=JSON.stringify({{s:v.state,e:v.error,c:v.counts,i:v.items,t:v.tasks||[],rq:v.requesters||[],u:v.unverified_checks||[],r:v.recent_browser_checks||[]}});
  if(sig===_doneSig) return;
  _doneSig=sig;
  const openTasks=new Set([...el.querySelectorAll('details.ds-more-ids')].filter(x=>x.open).map(x=>x.dataset.tkey));
  const prevFold=el.querySelector('details.fold-more');
  const wasFoldOpen=!!(prevFold&&prevFold.open);
  const prevUnv=el.querySelector('details.ds-unverified');
  const wasUnvOpen=!!(prevUnv&&prevUnv.open);
  const prevHist=el.querySelector('details.ds-browser-history');
  const wasHistOpen=!!(prevHist&&prevHist.open);
  const prevReqBox=el.querySelector('details.ds-requesters');
  const wasReqBoxOpen=!!(prevReqBox&&prevReqBox.open);
  const prevSel=el.querySelector('select[data-ds-filter]');
  const prevVal=prevSel?prevSel.value:'';
  const prevReqSel=el.querySelector('select[data-ds-req-filter]');
  const prevReqVal=prevReqSel?prevReqSel.value:'';
  if(v.state==='invalid'||v.state==='unsupported_schema'){{
    el.innerHTML='<p><span class="t ng">⛔ '+esc(v.error||'台帳エラー')+'</span></p>';
    return;
  }}
  const items=v.items||[], tasks=v.tasks||[], requesters=v.requesters||[], unverified=v.unverified_checks||[], recentBc=v.recent_browser_checks||[], c=v.counts||{{}};
  const tasksHtml=(v.decision_warning?'<p class="t ng">'+esc(v.decision_warning)+'</p>':'')+renderDoneTasksBox(tasks);
  const reqBoxHtml=renderRequestersBox(requesters);
  const unvHtml=renderUnverifiedBox(unverified);
  const histHtml=renderBrowserHistoryBox(recentBc);
  if(!items.length){{
    const pubNote=c.publish_pending?'・公開待ち '+c.publish_pending+'件':'';
    const unvNote=c.unverified?'・未確認のまま進行 '+c.unverified+'件':'';
    const note=(v.state==='missing'&&!tasks.length)?'まだ記録なし':'仮完了・要確認なし（完全完了 '+(c.done||0)+'件'+pubNote+unvNote+'）';
    el.innerHTML=tasksHtml+reqBoxHtml+'<p><small>'+esc(note)+'</small></p>'+unvHtml+histHtml;
    el.querySelectorAll('details.ds-more-ids').forEach(x=>{{x.open=openTasks.has(x.dataset.tkey);}});
    if(wasReqBoxOpen){{const rq=el.querySelector('details.ds-requesters'); if(rq) rq.open=true;}}
    if(wasUnvOpen){{const u=el.querySelector('details.ds-unverified'); if(u) u.open=true;}}
    if(wasHistOpen){{const h=el.querySelector('details.ds-browser-history'); if(h) h.open=true;}}
    rewriteEvidenceLinks(el);
    return;
  }}
  const bits=['仮完了 '+(c.provisional||0)+'件'];
  if(c.intent_mismatch) bits.push('意図ズレ '+c.intent_mismatch+'件');
  if(c.answered_ready) bits.push('回答あり '+c.answered_ready+'件');
  if(c.attention) bits.push('要対応 '+c.attention+'件');
  if(c.hearing_waiting) bits.push('ヒアリング待ち '+c.hearing_waiting+'件');
  if(c.linked_waiting) bits.push('別対処待ち '+c.linked_waiting+'件');
  if(c.manual_waiting) bits.push('確認待ち '+c.manual_waiting+'件');
  if(c.publish_pending) bits.push('公開待ち '+c.publish_pending+'件');
  if(c.done) bits.push('完全完了 '+c.done+'件');
  if(c.unverified) bits.push('未確認のまま進行 '+c.unverified+'件');
  const visible={done_status_view.VISIBLE_ITEMS};
  const cards=items.map((it,idx)=>{{
    const allCh=it.checks||[];
    const openCh=allCh.filter(x=>x.state!=='resolved');
    const resolvedCh=allCh.filter(x=>x.state==='resolved');
    const seen=new Set(), badges=[];
    if(it.intent_review&&it.intent_review.badge_label&&it.intent_review.status==='ok'){{
      const k=it.intent_review.badge_cls+'|'+it.intent_review.badge_label;
      seen.add(k); badges.push('<span class="t '+esc(it.intent_review.badge_cls)+'">'+esc(it.intent_review.badge_label)+'</span>');
    }}
    for(const x of openCh){{
      const k=x.badge_cls+'|'+x.badge_label;
      if(!seen.has(k)){{seen.add(k); badges.push('<span class="t '+esc(x.badge_cls)+'">'+esc(x.badge_label)+'</span>');}}
    }}
    const renderLi=(x,isRes)=>{{
      const ht=(x.hearings||[]).map(h=>{{
        const cls=(h.status==='answered'||h.status==='unnecessary')?'ok':(h.status==='missing'?'ng':'mid');
        return ' <span class="t '+cls+'">#'+h.number+' '+esc(h.raw_state)+'</span>';
      }}).join('');
      const stTag=(isRes||openCh.length>1||x.category==='answered_ready'||x.category==='attention'||x.category==='linked_waiting'||x.category==='intent_mismatch')
        ?' <span class="t '+esc(x.badge_cls)+'">'+esc(x.badge_label)+'</span>':'';
      const extraTags=(x.no_basis?' <span class="t mid">根拠なし</span>':'')+(x.likely_not_applicable?' <span class="t out">起きない見込み</span>':'');
      const dfHtml=renderDecisionFieldsHtml(x.decision_fields);
      const body=x.display_text||stripDonePrefix(x.text);
      const bodyHtml=dfHtml?'':' <span class="ds-body">'+esc(body)+'</span>';
      const nt=x.note?' <small>— '+esc(x.note)+'</small>':'';
      const evHtml=renderEvidenceHtml(x.evidence);
      return '<li'+(isRes?' class="ds-resolved"':'')+'><span class="t out">'+esc(x.kind_label)+'</span>'+stTag+extraTags+ht+bodyHtml+nt+' <code class="ds-cid">'+esc(x.id)+'</code>'+dfHtml+evHtml+'</li>';
    }};
    const normOpen=openCh.filter(x=>!x.likely_not_applicable);
    const lnaOpen=openCh.filter(x=>x.likely_not_applicable);
    const openLis=normOpen.map(x=>renderLi(x,false))
      .concat(lnaOpen.length?['<li class="ds-subhead">起きない見込み（人の了承後に not_applicable で閉じる）</li>'].concat(lnaOpen.map(x=>renderLi(x,false))):[]);
    const lis=openLis.concat(resolvedCh.map(x=>renderLi(x,true))).join('');
    const qlink='<a href="#" class="qid" data-full="'+esc(it.full_line||it.id)+'">'+esc(it.id)+'</a>';
    const sum=it.summary_short!=null?it.summary_short:shortDoneSummary(it.id,it.summary);
    const sumHtml=sum?'<span class="ds-summary">'+esc(sum)+'</span>':'';
    const req=it.requester;
    const reqKey=req&&req.key?req.key:'';
    const reqTag=req&&req.key
      ?' <span class="t out ds-req-tag" title="'+esc(req.resume_cmd||'')+'">依頼主:'+esc(req.tool)+':'+esc(req.short_id)+(req.label?' '+esc(req.label):'')+'</span> <button type="button" class="ds-copy-btn" data-copy="'+esc(req.resume_cmd||'')+'">再開</button>'
      :'';
    const copyHo=it.handoff_text?' <button type="button" class="ds-copy-btn" data-copy="'+esc(it.handoff_text)+'">報告コピー</button>':'';
    return '<div class="ds-card" data-key="'+esc(it.id)+'" data-cats="'+esc((it.categories||[]).join(' '))+'\" data-req="'+esc(reqKey)+'"><div class="ds-card-head">'+qlink+' '+badges.join(' ')+reqTag+copyHo+' '+sumHtml+'</div><ul class="ds-checks">'+lis+'</ul></div>';
  }});
  const headCards=cards.slice(0,visible), restCards=cards.slice(visible);
  const tailHtml=restCards.length?'<details class="fold-more"><summary>前の'+restCards.length+'件</summary><div class="ds-list">'+restCards.join('')+'</div></details>':'';
  const reqOpts=requesters.map(rg=>'<option value="'+esc(rg.key)+'">'+esc(rg.tool)+':'+esc(rg.short_id)+(rg.label?'（'+esc(rg.label)+'）':'')+'</option>').join('');
  const reqSelHtml=reqOpts?' <select data-ds-req-filter aria-label="依頼主で絞り込み"><option value="">すべての依頼主</option>'+reqOpts+'</select>':'';
  el.innerHTML=tasksHtml+reqBoxHtml+'<p><small>'+esc(bits.join(' ／ '))+'</small></p>'
    +'<div class="ds-filters"><select data-ds-filter aria-label="仮完了の絞り込み">'
    +'<option value="">すべて表示</option>'
    +'<option value="intent_mismatch">意図ズレ</option>'
    +'<option value="answered_ready">回答あり・対処待ち</option>'
    +'<option value="attention">要対応（リンク異常・未完・質問欠損）</option>'
    +'<option value="hearing_waiting">ヒアリング待ち</option>'
    +'<option value="linked_waiting">別対処待ち</option>'
    +'<option value="manual_waiting">確認待ち</option>'
    +'</select>'+reqSelHtml+'</div>'
    +'<div class="ds-list">'+headCards.join('')+'</div>'+tailHtml+unvHtml+histHtml;
  el.querySelectorAll('details.ds-more-ids').forEach(x=>{{x.open=openTasks.has(x.dataset.tkey);}});
  if(wasFoldOpen){{const d=el.querySelector('details.fold-more'); if(d) d.open=true;}}
  if(wasReqBoxOpen){{const rq=el.querySelector('details.ds-requesters'); if(rq) rq.open=true;}}
  if(wasUnvOpen){{const u=el.querySelector('details.ds-unverified'); if(u) u.open=true;}}
  if(wasHistOpen){{const h=el.querySelector('details.ds-browser-history'); if(h) h.open=true;}}
  const sel=el.querySelector('select[data-ds-filter]');
  if(sel){{sel.value=prevVal; sel.onchange=()=>applyDoneStatusFilter(el);}}
  const rsel=el.querySelector('select[data-ds-req-filter]');
  if(rsel){{rsel.value=prevReqVal; rsel.onchange=()=>applyDoneStatusFilter(el);}}
  applyDoneStatusFilter(el);
  rewriteEvidenceLinks(el);
}}
document.addEventListener('change',ev=>{{
  const sel=ev.target.closest('#done-status-panel select[data-ds-filter],#done-status-panel select[data-ds-req-filter]');
  if(sel) applyDoneStatusFilter(document.getElementById('done-status-panel'));
}});
document.addEventListener('click',ev=>{{
  const btn=ev.target.closest('.ds-copy-btn[data-copy]');
  if(!btn) return;
  const txt=btn.dataset.copy||'';
  if(!txt) return;
  const orig=btn.dataset.origLabel||btn.textContent;
  btn.dataset.origLabel=orig;
  const done=()=>{{btn.textContent='コピー済'; setTimeout(()=>{{btn.textContent=orig;}},1200);}};
  if(navigator&&navigator.clipboard&&typeof navigator.clipboard.writeText==='function'){{
    navigator.clipboard.writeText(txt).then(done).catch(()=>{{}});
  }} else {{
    const ta=document.createElement('textarea');
    ta.value=txt; ta.style.position='fixed'; ta.style.opacity='0';
    document.body.appendChild(ta); ta.select();
    try{{document.execCommand('copy'); done();}}catch(_e){{}}
    ta.remove();
  }}
}});
function loadNow(){{
  _lastLoadNowAt=Date.now();
  const s=document.createElement('script'); s.src='dashboard-now.js?t='+_lastLoadNowAt;
  s.onload=()=>{{renderNow(); s.remove()}}; s.onerror=()=>{{renderNow(); s.remove()}}; document.body.appendChild(s);
}}
function refreshNowOnReturn(){{
  if(Date.now()-_lastLoadNowAt<1500) return;
  loadNow();
}}
loadNow(); setInterval(loadNow,30000); setInterval(renderNow,15000);
if(typeof document!=='undefined'&&typeof document.addEventListener==='function') document.addEventListener('visibilitychange',()=>{{if(!document.hidden) refreshNowOnReturn();}});
if(typeof window!=='undefined'&&typeof window.addEventListener==='function') window.addEventListener('focus',refreshNowOnReturn);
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
if(typeof location!=='undefined'&&(location.protocol==='http:'||location.protocol==='https:')){{
  const nl=document.getElementById('nav-home-link');
  if(nl){{
    nl.setAttribute('href','/');
    const dup=Array.from(document.querySelectorAll('a[href="/"]')).some(a=>a!==nl&&a.textContent.includes('全案件一覧'));
    if(dup&&nl.parentElement) nl.parentElement.hidden=true;
  }}
  if(typeof document!=='undefined'){{
    if(document.readyState==='loading') document.addEventListener('DOMContentLoaded',()=>rewriteEvidenceLinks());
    else rewriteEvidenceLinks();
  }}
}}
</script>
<dialog id="full" onclick="if(event.target===this)this.close()"><div class="body"></div><form method="dialog"><button>閉じる</button></form></dialog>
{hearings.render(repo, cfg.get("hearings"), related_by_hearing=done_view.get("related_by_hearing"), queue_links_by_hearing=hearings.extract_queue_links_by_hearing(nxt, stopped, done, done_view=done_view))}
<h2>できるようになること</h2><p>{e(cfg.get("goal", ""))}</p>
<div class="k">
<div class="c"><b>{cnt["done"]}/{in_scope}</b><span>画面・塊（できた）</span></div>
<div class="c"><b>{cnt["partial"]}</b><span>一部できた</span></div>
<div class="c"><b>{cnt["todo"]}</b><span>未着手</span></div>
{req_card}
<div class="c" id="kpi-queue-done"><b>{len(done)}</b><span>キューの済んだ区切り</span></div>
<div class="c" id="kpi-queue-provisional"><b>{done_view["counts"]["provisional"]}</b><span>仮完了・要確認</span></div>
<div class="c" id="kpi-queue-next"><b>{len(nxt_waiting)}</b><span>キューの残り</span></div>
<div class="c" id="kpi-inbox"><b>{len(inbox_pending)}</b><span>受信箱（未処理・集計時点 {now}）</span></div>
<div class="c"><b>{commits}</b><span>{e(code_paths)} のコミット</span></div>
</div>
<h2>画面・塊ごと</h2><table><tr><th></th><th>名前</th><th>状態</th><th>メモ</th></tr>{scope_rows}</table>
{req_note}
<h2>時間</h2><div class="k">
<div class="c"><b>{hm(talk["active_min"])}</b><span>対話セッションの稼働（5分を超える間隔は除く）</span></div>
<div class="c" id="kpi-loop-min"><b>{hm(relay_min)}</b><span>放置ループ <i id="kpi-loop-runs" style="font-style:normal">{n_runs}</i> 回（人は見ていない）</span></div>
</div>
<p><small><b>対話セッションの稼働の数え方</b>：この案件の対話セッションの記録（ループの会話を除く）から、人の発言とモデルの応答（ツールの実行結果を含む）の時刻を取り出し、会話をまたいで時刻順に並べ、隣り合う時刻の間隔が5分以内ならその長さを足す（5分を超えたら足さない）。
人とモデルが会話でやり取りしていた時間の目安で、人の稼働時間そのものでも、モデルの計算時間そのものでもない。
入るもの：モデルが考える・ツールを動かす時間、人が返答を読んで次を打つまでの時間（5分以内）。会話を並べて開いていても重ねて数えない。
入らないもの：5分を超えた間隔（席を外した時間、5分以上かかった1回のビルドや待ち）、Claude Code の外での作業（ブラウザでの確認・打ち合わせ・資料を読む）。<br>
<b>放置ループの数え方</b>：区切りごとに、<code>claude -p</code> の会話を始めてからログを最後に書くまでの時間の合計（usage.tsv。12/13 より前の行は claude -p が返す実行時間 duration_ms の合計で、裏で動かしたレビューの待ち時間が含まれないため短い）。2本で回したときは、区切りの始まりと分から時刻を並べ、重なった時間を1回だけ数える。ループが動いていた時間で、人の稼働ではない。</small></p>
<h2>費用（USD）</h2><div class="k">
<div class="c" id="kpi-loop-usd"><b>${int(relay_usd + 0.5)}</b><span>放置ループ（実額）<span id="kpi-advice-usd" style="display:block">{e(loop_usage.advice_text(relay_dir))}</span></span></div>
<div class="c"><b>≈${talk["usd"]:.0f}</b><span>対話セッション（推定 ±15%）</span></div>
<div class="c" id="kpi-total-usd" data-talk-usd="{talk["usd"]:.4f}"><b>≈${int(relay_usd + talk["usd"] + 0.5)}</b><span>合計</span></div>
</div>
<p><small>対話セッションは、残っている記録のトークン数に、ループの記録から推定した単価を当てた見積もり。単価の分からないモデル（{e(unpriced or "なし")} トークン）は入れていない。{e(cfg.get("records_note", ""))}</small></p>
<h3 style="font-size:14px">日ごと（対話セッションの稼働・推定費用）</h3>
<div class="fold"><table><tr><th>日（新しい順）</th><th>稼働</th><th>費用</th></tr>{day_rows.split('<!--fold-->')[0]}</table>{"".join(day_rows.split('<!--fold-->')[1:])}</div>
<h3 style="font-size:14px">ループの区切りごと（最後に回した順）</h3><div class="fold" id="loop-usage-list" data-sig="{e(usage_sig(by_item))}">{bars(list(by_item.items()), item_details=item_details).replace('<!--fold-->', '')}</div>
{verify_view.render(relay_dir)}
{efficiency_view.render(relay_dir)}
<div class="queue-columns" id="queue-history">
<section><h2>キューの最近の変化（新しい順・{queue_events.LIMIT}件まで）</h2><div id="queue-events">{queue_events.html_of(queue_events.recent(relay_dir))}</div></section>
<section><h2>キューの調整（Claude の提案・新しい順）</h2><div id="queue-advice-panel">{queue_advice.html_of(queue_advice.view_of(relay_dir)["panel"])}</div></section>
</div>
<section id="queue-overview">
<h2>いま</h2><div class="now"></div>
<div class="queue-columns">
<section><h2>キュー：次にやる</h2><ol id="queue-next">{items(nxt_waiting)}</ol></section>
<section><h2>止めたもの（人が見る）</h2><ul id="queue-stopped">{items(stopped)}</ul></section>
</div>
</section>
<section id="done-status-section"><h2>仮完了・要確認</h2><div id="done-status-panel">{done_status_view.html_of(done_view)}</div></section>
</body></html>'''
    out = f'{relay_dir}/dashboard.html'
    # ループが区切りごとに作り直すので、開いているページが書きかけを読まないよう、別名に書いて置き換える
    tmp = f'{out}.{os.getpid()}.tmp'  # 2レーンがほぼ同時に終えると2本の作り直しが重なる
    with open(tmp, 'w') as f:
        f.write(page)
    os.replace(tmp, out)
    relay_now.write(relay_dir, repo=repo)
    print(out)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('使い方：python3 dashboard/build.py <案件>')
    main(sys.argv[1])
