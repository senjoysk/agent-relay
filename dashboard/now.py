"""ループがいま何をしているかを、ダッシュボードが読む dashboard-now.js に書く。

    python3 dashboard/now.py <案件>   → ~/.agent-relay/<案件>/dashboard-now.js

軽く作る（会話の記録は読まない）。ループが待つたび（POLL_INTERVAL 秒ごと）と止まるときに書き、
ダッシュボードのページが30秒ごとに読み直す。file:// のページでも <script src> なら読めるので JS にする。
"""
import datetime
import glob
import json
import os
import re
import subprocess
import sys

import queue_view

HERE = os.path.dirname(os.path.realpath(__file__))
OPS = os.path.join(os.path.dirname(HERE), 'bin', 'relay-ops')
HOME_DIR = os.environ.get('AGENT_RELAY_HOME', os.path.expanduser('~/.agent-relay'))
TAIL_BYTES = 16 << 20
EVENTS = 8


def read(path, default=''):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
    except OSError:
        return default


def alive(pid_file):
    pid = read(pid_file).strip()
    if not pid.isdigit():
        return None
    try:
        os.kill(int(pid), 0)
    except OSError:
        return None
    return int(pid)


def newest_log(relay_dir, n):
    """いまの項目のログ。ワーカーは lanes/N/logs に作業のログを書く（配った直後、作業ツリーを整える間はまだない）。
    起こし直しのログは会話が終わってから logs に足されるので、最初のログより後に始まった -fix のログも候補にする"""
    logs = [l for l in read(f'{relay_dir}/lanes/{n}/logs').splitlines() if l.strip()]
    if not logs:
        return None
    first = os.path.basename(logs[0])
    cands = logs + [f for f in glob.glob(f'{relay_dir}/log/*-L{n}-fix*.jsonl') if os.path.basename(f) >= first]
    cands = [f for f in cands if os.path.exists(f)]
    return max(cands, key=os.path.getmtime) if cands else None


def started_at(log):
    m = re.match(r'(\d{8}-\d{6})', os.path.basename(log))
    if not m:
        return None
    return datetime.datetime.strptime(m.group(1), '%Y%m%d-%H%M%S')


def short(s, n=160):
    s = ' '.join(str(s).split())
    return s if len(s) <= n else s[:n] + '…'


def events(log):
    """ログの終わりから、会話の動き（話した・道具を使った・裏のエージェント・終わり）を新しい順に EVENTS 個と、
    本体の会話（裏のエージェントでない）が最後に話したこと"""
    size = os.path.getsize(log)
    with open(log, 'rb') as f:
        f.seek(max(0, size - TAIL_BYTES))
        lines = f.read().decode('utf-8', errors='replace').splitlines()
    if size > TAIL_BYTES:
        lines = lines[1:]  # 途中から読んだ行
    out, said = [], ''
    for line in reversed(lines):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):  # stderr も同じログに入る（数字だけの行などは JSON として読めてしまう）
            continue
        t = d.get('type')
        sub = '↳ ' if d.get('parent_tool_use_id') else ''
        if t == 'assistant':
            msg = d.get('message')
            content = msg.get('content') if isinstance(msg, dict) else None
            for c in reversed(content if isinstance(content, list) else []):
                if not isinstance(c, dict):
                    continue
                if c.get('type') == 'text' and c.get('text', '').strip():
                    if not sub and not said:
                        said = short(c['text'], 400)
                    if len(out) < EVENTS:
                        out.append(sub + '💬 ' + short(c['text']))
                elif c.get('type') == 'tool_use' and len(out) < EVENTS:
                    i = c.get('input') or {}
                    what = i.get('description') or i.get('command') or i.get('file_path') or i.get('pattern') or ''
                    out.append(sub + '🔧 ' + c.get('name', '') + ' ' + short(what, 120))
        elif t == 'system' and d.get('subtype') == 'task_progress' and len(out) < EVENTS:
            out.append('🤖 裏のエージェント（' + str(d.get('subagent_type', '')) + '）：' + short(d.get('description', ''), 120))
        elif t == 'result' and len(out) < EVENTS:
            out.append('✅ 会話が終わった（' + str(d.get('subtype', '')) + '）')
        if len(out) >= EVENTS and said:
            break
    return out[:EVENTS], said


def lane_count(relay_dir):
    m = re.search(r'^\s*LANES=["\']?(\d+)', read(f'{relay_dir}/config'), re.M)
    n = int(m.group(1)) if m else 1
    for p in glob.glob(f'{relay_dir}/lanes/*/'):
        b = os.path.basename(p.rstrip('/'))
        if b.isdigit():
            n = max(n, int(b))
    return n


def barrier_notice_of(relay_dir, lanes):
    idle = [l['n'] for l in lanes if not l['item'] and 'HOLD' not in l['tag']]
    active = [l for l in lanes if l['item']]
    if not idle:
        return None
    has_inbox = '1' if glob.glob(f'{relay_dir}/inbox/*.md') else '0'
    try:
        out = subprocess.run(
            [sys.executable, OPS, 'select-item', relay_dir, has_inbox],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=True,
        ).stdout
        sel = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    notices = []
    invalids = sel.get('invalid_exclusive') or []
    if invalids:
        parts = [f"{x.get('item', '')} の {x.get('tag', '')}（{x.get('reason', '')}）" for x in invalids]
        notices.append('不正な排他の印があるため配っていない：' + '、'.join(parts))
    if active and sel.get('status') == 'wait':
        idle_str = '・'.join(str(x) for x in idle)
        b_item = sel.get('barrier_item')
        b_cnt = sel.get('blocked_runnable') or 0
        ew = sel.get('exclusive_wait')
        if b_item and b_cnt > 0:
            notices.append(f'[排他:All] {b_item} の下に配れる区切りが {b_cnt} 件ある。レーン{idle_str}が空いている。[排他:All] を下げるか、監督が見る')
        elif isinstance(ew, dict) and ew.get('item') and ew.get('tag') and ew.get('blocker'):
            if ew.get('kind') == 'item_peer':
                notices.append(f"{ew['item']} は {ew['blocker']} の {ew['tag']} で待っている。レーン{idle_str}が空いている")
            else:
                notices.append(f"{ew['item']} は {ew['tag']} で {ew['blocker']} を待っている。レーン{idle_str}が空いている")
    return ' ／ '.join(notices) if notices else None


def snapshot(relay_dir, now=None):
    now = now or datetime.datetime.now()
    running_pid = alive(f'{relay_dir}/running.pid')
    todo, done, stopped = queue_view.parse_sections(relay_dir)
    todo_ids = {queue_view.item_id_of(x) for x in todo} - {None}
    lanes = []
    for n in range(1, lane_count(relay_dir) + 1):
        ld = f'{relay_dir}/lanes/{n}'
        item = read(f'{ld}/item').strip()
        phase = read(f'{ld}/phase').strip()
        hold = os.path.exists(f'{ld}/HOLD') or phase == 'held'
        if not hold and phase == 'reaped':
            lanes.append({'n': n, 'item': '', 'line': '', 'model': '', 'start': '', 'tag': '空き'})
            continue
        lane = {'n': n, 'item': item, 'line': short(read(f'{ld}/line').strip().removeprefix('- '), 400),
                'model': read(f'{ld}/model').strip(), 'start': read(f'{ld}/start').strip()}
        if hold:
            base_tag = 'HOLD（人が見る）'
        elif not item:
            base_tag = '空き'
        elif os.path.exists(f'{ld}/waiting_merge'):
            base_tag = '取り込み待ち'
        elif phase == 'reviewing':
            base_tag = 'レビュー中（Codex）'
        elif phase == 'review_fixing':
            base_tag = 'レビュー修正中（Codex 指摘を直している）'
        elif phase == 'review_stopped':
            base_tag = 'レビュー停止・退避中'
        elif phase == 'fixing':
            base_tag = '起こし直し（取り込みで衝突・テストの失敗を直している）'
        elif phase == 'merging':
            base_tag = '取り込み中（rebase・確かめ）'
        elif phase == 'merged':
            base_tag = '取り込み済み・後始末'
        else:
            base_tag = '作業中'
        log = newest_log(relay_dir, n) if item else None
        if item and not log and base_tag == '作業中':
            base_tag = '作業の準備中（作業ツリーを整えている）'
        lane_running = bool(item and not hold and running_pid and alive(f'{ld}/pid'))
        if hold or not item or lane_running:
            lane['tag'] = base_tag
        elif item != 'inbox' and item not in todo_ids:
            lane['tag'] = '停止中（次にやるから外れた・次の起動で片付く）'
        elif running_pid:
            lane['tag'] = '再開待ち' if base_tag in ('作業中', '作業の準備中（作業ツリーを整えている）') else f'再開待ち（{base_tag}）'
        else:
            lane['tag'] = '停止中（途中）' if base_tag in ('作業中', '作業の準備中（作業ツリーを整えている）') else f'停止中（{base_tag}）'
        if log:
            st = started_at(log)
            mtime = os.path.getmtime(log)
            if lane_running:
                lane['elapsed_min'] = max(0, int((now - st).total_seconds() // 60)) if st else None
                lane['idle_min'] = max(0, int((now.timestamp() - mtime) // 60))
            else:
                lane['ran_min'] = max(0, int((mtime - st.timestamp()) // 60)) if st else None
                lane['log_start'] = st.strftime('%m/%d %H:%M') if st else ''
                lane['last_at'] = datetime.datetime.fromtimestamp(mtime).strftime('%m/%d %H:%M')
            lane['events'], lane['said'] = events(log)
        lanes.append(lane)
    backoff = read(f'{relay_dir}/backoff').strip()
    bo_min = None
    if backoff.isdigit() and int(backoff) > now.timestamp():
        bo_min = int((int(backoff) - now.timestamp() + 59) // 60)
    running_items = {l['item'] for l in lanes if l['item']}
    waiting = queue_view.waiting_next(todo, running_items)
    nxt = [short(x, 200) for x in waiting[:3]]
    done_recent = queue_view.done_recent_ids(done, limit=20)
    return {
        'at': now.strftime('%Y-%m-%d %H:%M:%S'),
        'at_epoch': int(now.timestamp()),
        'running_pid': running_pid,
        'state': read(f'{relay_dir}/state').splitlines()[:1],
        'stop_requested': os.path.exists(f'{relay_dir}/stop'),
        'backoff_min': bo_min,
        'barrier_notice': barrier_notice_of(relay_dir, lanes),
        'lanes': lanes,
        'next': nxt,
        'done': done_recent,
        'queue_next': [queue_view.format_item(x) for x in waiting],
        'queue_stopped': [queue_view.format_item(x) for x in stopped],
        'queue_done_count': len(done),
    }


def write(relay_dir):
    data = snapshot(relay_dir)
    out = f'{relay_dir}/dashboard-now.js'
    tmp = f'{out}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write('window.RELAY_NOW = ' + json.dumps(data, ensure_ascii=False) + ';\n')
    os.replace(tmp, out)
    return out


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(write(f'{HOME_DIR}/{sys.argv[1]}'))
