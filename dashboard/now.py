"""ループがいま何をしているかを、ダッシュボードが読む dashboard-now.js に書く。

    python3 dashboard/now.py <案件>   → ~/.agent-relay/<案件>/dashboard-now.js

軽く作る（会話の記録は読まない）。ループが待つたび（POLL_INTERVAL 秒ごと）と止まるときに書き、
ダッシュボードのページが30秒ごとに読み直す。file:// のページでも <script src> なら読めるので JS にする。
"""
import ctypes
import ctypes.util
import datetime
import glob
import json
import os
import re
import struct
import subprocess
import sys
import time

import done_status_view
import hearings
import loop_usage
import queue_advice
import queue_diagnosis
import queue_events
import queue_view
import stop_view
import verify_activity

HERE = os.path.dirname(os.path.realpath(__file__))
OPS = os.path.join(os.path.dirname(HERE), 'bin', 'relay-ops')
SVC = os.path.join(os.path.dirname(HERE), 'bin', 'relay-service')
HOME_DIR = os.environ.get('AGENT_RELAY_HOME', os.path.expanduser('~/.agent-relay'))
TAIL_BYTES = 16 << 20
EVENTS = 8
STALE_SEC_DEFAULT = 180

STATUS_LABELS = {
    'RUNNING': '作業中',
    'WAITING': '待機中',
    'RECOVERING': '復旧中',
    'STOPPED': '停止',
    'DONE': '完了',
    'UNKNOWN': '確認不能',
}


def read(path, default=''):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
    except OSError:
        return default


def read_json(path, default=None):
    raw = read(path, '')
    if not raw.strip():
        return default
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else default
    except ValueError:
        return default


def clock_now():
    clock_file = os.environ.get('AGENT_RELAY_CLOCK_FILE', '').strip()
    if clock_file:
        try:
            raw = read(clock_file).strip()
            if raw:
                if raw.startswith('+') or raw.startswith('-'):
                    ep = int(time.time()) + int(raw)
                else:
                    ep = int(raw)
                return datetime.datetime.fromtimestamp(ep)
        except (OSError, ValueError):
            pass
    return datetime.datetime.now()


_LIBC = None
_LIBPROC = None


def _native_proc_info(pid_int):
    global _LIBC, _LIBPROC
    args_list = None
    start_fp = ''
    try:
        if _LIBC is None:
            _LIBC = ctypes.CDLL(ctypes.util.find_library('c'))
        mib = (ctypes.c_int * 3)(1, 49, pid_int)  # CTL_KERN=1, KERN_PROCARGS2=49
        size = ctypes.c_size_t(0)
        if _LIBC.sysctl(mib, 3, None, ctypes.byref(size), None, 0) == 0 and size.value > 4:
            buf = ctypes.create_string_buffer(size.value)
            if _LIBC.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) == 0:
                raw = buf.raw[:size.value]
                argc = struct.unpack('i', raw[:4])[0]
                rest = raw[4:]
                idx = rest.find(b'\x00')
                if idx != -1:
                    i = idx
                    while i < len(rest) and rest[i] == 0:
                        i += 1
                    parsed = []
                    for _ in range(max(0, argc)):
                        end = rest.find(b'\x00', i)
                        if end == -1:
                            break
                        parsed.append(rest[i:end].decode('utf-8', 'replace'))
                        i = end + 1
                    if parsed:
                        args_list = parsed
    except Exception:
        args_list = None
    try:
        if _LIBPROC is None and os.path.exists('/usr/lib/libproc.dylib'):
            _LIBPROC = ctypes.CDLL('/usr/lib/libproc.dylib')
        if _LIBPROC is not None:
            buf = ctypes.create_string_buffer(256)
            ret = _LIBPROC.proc_pidinfo(pid_int, 3, 0, buf, 256)
            if ret >= 136:
                sec, usec = struct.unpack_from('<QQ', buf.raw, 120)
                if sec > 0:
                    start_fp = f'{sec}.{usec:06d}'
    except Exception:
        pass
    if args_list is not None:
        return (start_fp, ' '.join(args_list), args_list)
    return None


def _proc_info(pid):
    try:
        pid_int = int(pid)
        if pid_int <= 0:
            return None
        os.kill(pid_int, 0)
    except (OSError, ValueError, TypeError):
        return None
    native = _native_proc_info(pid_int)
    if native is not None:
        return native
    try:
        res = subprocess.run(
            ['/bin/ps', '-p', str(pid_int), '-o', 'lstart=', '-o', 'args='],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=5,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        line = res.stdout.strip()
        parts = line.split(None, 5)
        if len(parts) < 6:
            return ('', line, line.split())
        return (' '.join(parts[:5]), parts[5], parts[5].split())
    except (OSError, subprocess.SubprocessError):
        return None


def _project_matches_args(project, args, args_list=None):
    if not project:
        return True
    if args_list and project in args_list:
        return True
    if ' ' in project or '\t' in project:
        return project in args
    return bool(re.search(r'(?:^|\s)' + re.escape(project) + r'(?:\s|$)', args))


def verify_pid(pid, kind='coordinator', project=None, expected_lstart=None, allow_self=False):
    if pid is None:
        return None
    try:
        pid_int = int(pid)
        if pid_int <= 0:
            return None
    except (ValueError, TypeError):
        return None
    if allow_self and pid_int == os.getpid():
        return pid_int
    info = _proc_info(pid_int)
    if info is None:
        return None
    lstart, args, args_list = info
    if expected_lstart and lstart and lstart != expected_lstart:
        return None
    if kind == 'service':
        if 'relay-service' not in args:
            return None
        return pid_int if _project_matches_args(project, args, args_list) else None
    if 'agent-relay' not in args:
        return None
    return pid_int if _project_matches_args(project, args, args_list) else None


def alive(pid_file, project=None, allow_self=False):
    pid = read(pid_file).strip()
    if not pid.isdigit():
        return None
    return verify_pid(int(pid), kind='coordinator', project=project, allow_self=allow_self)


def current_login_session():
    override = os.environ.get('AGENT_RELAY_LOGIN_SESSION', '').strip()
    if override:
        return override
    try:
        res = subprocess.run(
            [sys.executable, SVC, 'login-session'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return ''


def tz_label(dt):
    """ローカルTZの略称+UTCオフセット（例：JST +09:00）。略称が取れなければオフセットだけ"""
    try:
        d = dt.astimezone()
        off = d.utcoffset() or datetime.timedelta(0)
        mins = int(off.total_seconds() // 60)
        sign = '+' if mins >= 0 else '-'
        mins = abs(mins)
        offs = f'{sign}{mins // 60:02d}:{mins % 60:02d}'
        name = d.tzname() or ''
        return f'{name} {offs}'.strip()
    except (OverflowError, OSError, ValueError):
        return ''


def until_file_limit(relay_dir):
    """案件フォルダの until（HH:MM）を bin/agent-relay の until_from_file と同じ基準で読む：
    書いた時刻（mtime）のあとで最初に来るその時刻の epoch。無効・空なら None"""
    path = f'{relay_dir}/until'
    try:
        if os.path.getsize(path) <= 0:
            return None
        base = int(os.stat(path).st_mtime)
    except OSError:
        return None
    first = read(path, '').split('\n', 1)[0]
    hm = re.sub(r'[^0-9:]', '', first)
    m = re.fullmatch(r'(\d{1,2}):(\d{2})', hm)
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    cand = datetime.datetime.fromtimestamp(base).replace(hour=hh, minute=mm, second=0, microsecond=0)
    ts = int(cand.timestamp())
    if ts <= base:
        ts = int((cand + datetime.timedelta(days=1)).timestamp())
    return f'{hh:02d}:{mm:02d}', ts


def format_condition(max_count, dispatched, until_hm, until_at=None, tz=None, until_source=None):
    parts = []
    if max_count is None:
        parts.append('キューがすべて終わるまで')
    else:
        try:
            remaining = max(0, int(max_count) - int(dispatched or 0))
        except (TypeError, ValueError):
            remaining = '不明'
        parts.append(f'個数指定：最大 {max_count} 区切り（残り {remaining}・着手済み {dispatched}）')
    if until_at:
        t = f'時刻上限 {until_at}' + (f' {tz}' if tz else '')
        if until_source == 'file':
            t += '（untilファイルで上書き）'
        parts.append(t)
    elif until_hm:
        parts.append(f'時刻上限 {until_hm}' + (f' {tz}' if tz else ''))
    else:
        parts.append('時刻上限なし')
    text = '・'.join(parts)
    if max_count is not None and (until_at or until_hm):
        text += '（併用：先に達した方で停止）'
    return text


def started_at(log):
    m = re.match(r'(\d{8}-\d{6})', os.path.basename(log))
    if not m:
        return None
    return datetime.datetime.strptime(m.group(1), '%Y%m%d-%H%M%S')


def short(s, n=160):
    s = ' '.join(str(s).split())
    return s if len(s) <= n else s[:n] + '…'


def events(log):
    """ログの終わりから、会話の動き（話した・ツール実行・サブエージェント・終了）を新しい順に EVENTS 個と、
    本体の会話（サブエージェントでない）が最後に話したこと"""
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
            st_type = str(d.get('subagent_type') or '').strip()
            prefix = f'🤖 サブエージェント（{st_type}）：' if st_type else '🤖 サブエージェント：'
            out.append(prefix + short(d.get('description', ''), 120))
        elif t == 'result' and len(out) < EVENTS:
            res_sub = str(d.get('subtype') or '').strip()
            out.append(f'✅ セッション終了（{res_sub}）' if res_sub else '✅ セッション終了')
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
            notices.append(f'[排他:All] {b_item} の下に配れる区切りが {b_cnt} 件ある。レーン{idle_str}が空いている。実行順を調整できる可能性がある')
        elif isinstance(ew, dict) and ew.get('item') and ew.get('tag') and ew.get('blocker'):
            if ew.get('kind') == 'item_peer':
                notices.append(f"{ew['item']} は {ew['blocker']} の {ew['tag']} で待っている。レーン{idle_str}が空いている")
            else:
                notices.append(f"{ew['item']} は {ew['tag']} で {ew['blocker']} を待っている。レーン{idle_str}が空いている")
    return ' ／ '.join(notices) if notices else None


def inbox_summary_of(relay_dir, lanes, status):
    """inbox/*.md の未処理件数（inbox/done/ は除く）と段階（受付待ち／取込処理中／Q番号発行済み）を返す。"""
    inbox_files = sorted(glob.glob(f'{relay_dir}/inbox/*.md'))
    inbox_count = len(inbox_files)
    inbox_last = read_json(f'{relay_dir}/inbox_last.json', None)
    issued_ids = [x for x in (inbox_last.get('issued_ids') or []) if x] if isinstance(inbox_last, dict) else []

    processing_lane = None
    busy_lanes = []
    for l in lanes:
        if l['item']:
            if l['item'] == 'inbox':
                processing_lane = l['n']
            else:
                busy_lanes.append(l['n'])

    if processing_lane is not None:
        state = 'processing'
        desc = f'取込処理中（レーン{processing_lane}・未移動 {inbox_count} 件）'
    elif inbox_count > 0:
        if status in ('RUNNING', 'WAITING', 'RECOVERING') and busy_lanes:
            state = 'waiting_dispatch'
            desc = f'受付待ち {inbox_count} 件（レーンの空き・排他条件を確認中）'
        elif status in ('RUNNING', 'WAITING', 'RECOVERING'):
            state = 'waiting_dispatch'
            desc = f'受付待ち {inbox_count} 件（まもなく取込）'
        else:
            state = 'waiting_stopped'
            desc = f'未処理 {inbox_count} 件（停止中・次回起動で取込）'
    elif issued_ids:
        state = 'queued'
        desc = f"未処理 0 件（直近 Q 番号発行済み：{', '.join(issued_ids)}）"
    else:
        state = 'idle'
        desc = '未処理 0 件'
    return {
        'inbox_count': inbox_count,
        'inbox_state': state,
        'inbox_desc': desc,
        'inbox_issued_ids': issued_ids,
    }


LOOP_USAGE_FULL_MAX = 30


def loop_usage_of(relay_dir, todo, done, stopped):
    """放置ループの集計（回数・分・実額）と、区切りごとの実額（最後に回した順）。直近の項目だけ全文つき。
    会話の記録は読まない（usage.tsv だけ）。build.py と同じ loop_usage を使う。"""
    runs, usd, minutes, by_item = loop_usage.summary(relay_dir)
    lane_lines = [
        queue_view.read_text(p).strip().removeprefix('- ')
        for p in sorted(glob.glob(f'{relay_dir}/lanes/*/line'))
    ]
    details = queue_view.item_lines_by_id(todo, done, stopped, extra_lines=lane_lines)
    items = []
    for i, (k, v) in enumerate(by_item.items()):
        it = {'id': k, 'usd': round(v, 4)}
        if i < LOOP_USAGE_FULL_MAX and k in details:
            it['full'] = details[k]
        items.append(it)
    return {'runs': runs, 'usd': round(usd, 4), 'minutes': minutes, 'items': items,
            'advice': loop_usage.advice_text(relay_dir)}


def _loop_usage_field(relay_dir, todo, done, stopped):
    # usage.tsv の読み取り失敗で「いま」の更新まで止めない（キーなし＝旧形式として表示側が飛ばす）
    try:
        return {'loop_usage': loop_usage_of(relay_dir, todo, done, stopped)}
    except (OSError, ValueError, IndexError):
        return {}


def snapshot(relay_dir, now=None):
    now = now or clock_now()
    now_ep = int(now.timestamp())
    project = os.path.basename(os.path.abspath(relay_dir))
    meta = read_json(f'{relay_dir}/run.json', None)
    allow_self = meta is None
    stale_sec = int(os.environ.get('AGENT_RELAY_STALE_SEC', str(STALE_SEC_DEFAULT)))

    coord_pid = None
    if meta and meta.get('coordinator_pid'):
        coord_pid = verify_pid(
            meta.get('coordinator_pid'),
            kind='coordinator',
            project=project,
            expected_lstart=meta.get('coordinator_lstart'),
            allow_self=False,
        )
    if coord_pid is None:
        coord_pid = alive(f'{relay_dir}/running.pid', project=project, allow_self=allow_self)

    svc_pid = None
    if meta and meta.get('service_pid'):
        svc_pid = verify_pid(
            meta.get('service_pid'),
            kind='service',
            project=project,
            expected_lstart=meta.get('service_lstart'),
            allow_self=False,
        )

    running_pid = coord_pid
    state_lines = read(f'{relay_dir}/state').splitlines()[:1]
    state_first = state_lines[0].strip() if state_lines else ''
    stop_mark = stop_view.read_mark(relay_dir)
    stop_flag = stop_mark is not None

    backoff = read(f'{relay_dir}/backoff').strip()
    bo_ts = int(backoff) if backoff.isdigit() else None
    bo_min = None
    if bo_ts and bo_ts > now_ep:
        bo_min = int((bo_ts - now_ep + 59) // 60)

    # 状態の決定（確定停止は時刻だけで確認不能にしない。更新途絶や実プロセス不在は UNKNOWN）
    status = 'STOPPED'
    stop_code = None
    stop_reason = None
    stop_conditions = []
    stop_requested = stop_flag
    wait_reason = None
    wait_until_at = None
    recovery_attempts = 0
    next_recovery_at = None

    if meta:
        meta_status = meta.get('status', 'STOPPED')
        meta_session = meta.get('login_session')
        cur_session = current_login_session()
        stop_requested = bool(stop_flag or meta.get('stop_requested'))
        recovery_attempts = int(meta.get('recovery_attempts', 0) or 0)
        stop_conditions = list(meta.get('stop_conditions') or [])
        upd_ep = meta.get('updated_epoch')
        age = (now_ep - int(upd_ep)) if upd_ep is not None else None

        if meta_status in ('DONE', 'STOPPED'):
            status = meta_status
            stop_code = meta.get('stop_code')
            stop_reason = meta.get('stop_reason')
        elif meta_session and cur_session and meta_session != cur_session and not (coord_pid or svc_pid):
            status = 'STOPPED'
            stop_code = 'previous_login'
            stop_reason = '前回中断（別ログイン）・手動起動待ち'
        elif coord_pid or svc_pid:
            if meta_status == 'RECOVERING' and not coord_pid:
                status = 'RECOVERING'
                next_recovery_at = meta.get('next_recovery_at')
                wait_reason = meta.get('wait_reason')
            elif meta_status == 'WAITING' or bo_min is not None:
                status = 'WAITING'
                wait_reason = meta.get('wait_reason') or '一時失敗・使用量上限の待機'
                wait_until_at = meta.get('wait_until_at') or (
                    datetime.datetime.fromtimestamp(bo_ts).strftime('%Y-%m-%d %H:%M:%S') if bo_ts and bo_ts > now_ep else None
                )
            else:
                status = 'RUNNING'
        else:
            status = 'UNKNOWN'
            if age is not None and age > stale_sec:
                stop_reason = f'最終更新から {age} 秒経過し、プロセスも確認できない'
            else:
                stop_reason = 'プロセスが確認できない（異常終了または更新途絶）'
    else:
        if coord_pid:
            status = 'WAITING' if bo_min is not None else 'RUNNING'
            if status == 'WAITING' and bo_ts:
                wait_reason = '一時失敗・使用量上限の待機'
                wait_until_at = datetime.datetime.fromtimestamp(bo_ts).strftime('%Y-%m-%d %H:%M:%S')
        elif state_first.startswith('DONE'):
            status = 'DONE'
            stop_reason = '完了'
        elif state_first.startswith('RUNNING'):
            status = 'UNKNOWN'
            stop_reason = 'state が RUNNING だが実行管理プロセスが確認できない'
        elif state_first.startswith('STOP'):
            status = 'STOPPED'
            stop_reason = state_first[5:].strip() or state_first
        else:
            status = 'STOPPED'
            stop_reason = '停止済み' if state_first else '未起動'

    todo, done, stopped = queue_view.parse_sections(relay_dir)
    todo_by_id = {queue_view.item_id_of(x): x for x in todo if queue_view.item_id_of(x)}
    todo_ids = set(todo_by_id)
    lanes = []
    for n in range(1, lane_count(relay_dir) + 1):
        ld = f'{relay_dir}/lanes/{n}'
        item = read(f'{ld}/item').strip()
        phase = read(f'{ld}/phase').strip()
        hold = os.path.exists(f'{ld}/HOLD') or phase == 'held'
        if not hold and phase == 'reaped':
            lanes.append({
                'n': n, 'item': '', 'line': '', 'body': '', 'full': '',
                'badges': [], 'model': '', 'start': '', 'tag': '空き',
            })
            continue
        raw_line = read(f'{ld}/line').strip().removeprefix('- ')
        queue_line = todo_by_id.get(item, '') if item else ''
        effective_line = raw_line or queue_line
        lane_model = read(f'{ld}/model').strip()
        if item:
            extra = [queue_line] if raw_line and queue_line and queue_line != raw_line else None
            fmt = queue_view.format_item(effective_line, max_len=400, model=lane_model, extra_lines=extra)
        else:
            fmt = {'id': '', 'badges': [], 'body': '', 'full': ''}
        lane = {
            'n': n,
            'item': item,
            'line': short(effective_line, 400),
            'body': fmt['body'],
            'full': fmt['full'],
            'badges': fmt['badges'],
            'model': lane_model,
            'start': read(f'{ld}/start').strip(),
        }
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
            base_tag = '取り込み中（rebase・検証）'
        elif phase == 'merged':
            base_tag = '取り込み済み・後始末'
        elif phase == 'intent_review':
            base_tag = '意図レビュー中'
        elif phase == 'finishing':
            base_tag = '後始末中'
        else:
            base_tag = '作業中'
        log = verify_activity.newest_log(relay_dir, n) if item else None
        if item and not log and base_tag == '作業中':
            base_tag = '作業の準備中（作業ツリーを整えている）'
        lane_running = bool(item and not hold and running_pid and alive(f'{ld}/pid', project=project, allow_self=allow_self))
        if hold or not item or lane_running:
            lane['tag'] = base_tag
        elif item != 'inbox' and item not in todo_ids:
            lane['tag'] = '停止中（次にやるから外れた・次の起動で片付く）'
        elif running_pid:
            lane['tag'] = '再開待ち' if base_tag in ('作業中', '作業の準備中（作業ツリーを整えている）') else f'再開待ち（{base_tag}）'
        else:
            lane['tag'] = '停止中（途中）' if base_tag in ('作業中', '作業の準備中（作業ツリーを整えている）') else f'停止中（{base_tag}）'
        left_why = read(f'{ld}/left_why').strip() if item and not hold and not lane_running else ''
        if left_why:
            lane['tag'] += f'・残した理由：{left_why}'
        fails = read(f'{ld}/item_fails').strip() if item and not hold else ''
        if fails:
            why = read(f'{ld}/item_fail_why').strip()
            lane['tag'] += f'・起こし直し{fails}回' + (f'（{why}）' if why else '')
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
        # 取り込み中の検証：会話ログとは別に、現在の試行の最終出力時刻を出す（特定できないときは出さず会話ログ時刻のまま）
        vinfo = verify_activity.current(relay_dir, n, item, phase, lane_running)
        if vinfo:
            lane['verifying'] = True
            lane['verify_attempt'] = vinfo['attempt']
            lane['verify_source'] = vinfo['source']
            lane['verify_label'] = verify_activity.label(vinfo, now.timestamp(), mtime if log else None)
            lane['verify_out_sec'] = max(0, int(now.timestamp() - vinfo['out_at'])) if vinfo['out_at'] is not None else None
        lanes.append(lane)

    running_items = {l['item'] for l in lanes if l['item']}
    waiting = queue_view.waiting_next(todo, running_items)
    nxt = [short(x, 200) for x in waiting[:3]]
    done_recent = queue_view.done_recent_ids(done, limit=20)
    inbox_info = inbox_summary_of(relay_dir, lanes, status)

    max_count = meta.get('max_count') if meta else None
    dispatched = int(meta.get('dispatched', 0) or 0) if meta else 0
    until_hm = meta.get('until_hm') if meta else None
    until_ts = meta.get('until_ts') if meta else None
    until_source = (meta.get('until_source') or ('arg' if until_hm else None)) if meta else None
    if status in ('RUNNING', 'WAITING', 'RECOVERING'):
        # 実行中は案件フォルダの until が有効なら、実効の時刻上限として優先する
        f_lim = until_file_limit(relay_dir)
        if f_lim:
            until_hm, until_ts = f_lim
            until_source = 'file'
    until_at = None
    if isinstance(until_ts, (int, float)) and not isinstance(until_ts, bool):
        try:
            udt = datetime.datetime.fromtimestamp(int(until_ts))
            until_at = udt.strftime('%Y-%m-%d %H:%M')
            if until_hm and re.fullmatch(r'\d{1,2}:\d{2}', str(until_hm)) and udt.strftime('%H:%M') != '%02d:%s' % (int(str(until_hm).split(':')[0]), str(until_hm).split(':')[1]):
                # 停止時に until_hm だけ更新され until_ts が古いままのとき：実際の上限と食い違う日付は出さない
                until_at = None
                until_ts = None
        except (OverflowError, OSError, ValueError):
            until_ts = None
    else:
        until_ts = None
    tz = tz_label(datetime.datetime.fromtimestamp(until_ts) if until_ts else now)
    advice = queue_advice.view_of(relay_dir)
    stopping = bool(stop_requested and status in ('RUNNING', 'WAITING', 'RECOVERING'))
    stop_kind = (stop_mark['kind'] if stop_mark else (meta or {}).get('stop_kind') or 'drain') if stop_requested else None
    stop_at = stop_mark['at'] if stop_mark else ((meta or {}).get('stop_requested_at') if stop_requested else None)
    remaining = max(0, max_count - dispatched) if isinstance(max_count, int) and not isinstance(max_count, bool) else None

    return {
        'at': now.strftime('%Y-%m-%d %H:%M:%S'),
        'at_epoch': now_ep,
        'stale_sec': stale_sec,
        'status': status,
        'status_label': STATUS_LABELS.get(status, status),
        'stopping_in_progress': stopping,
        'stop_kind': stop_kind,
        'stop_kind_label': stop_view.LABELS.get(stop_kind),
        'stop_requested_at': stop_at,
        'stop_text': f"停止待ち：{stop_view.request_text(stop_kind, stop_at)}" if stopping else None,
        'stop_left': (stop_view.left_text(stop_view.left_items(relay_dir)) or 'なし') if stopping else None,
        'run_id': meta.get('run_id') if meta else None,
        'started_at': meta.get('started_at') if meta else None,
        'updated_at': meta.get('updated_at') if meta else now.strftime('%Y-%m-%d %H:%M:%S'),
        'finished_at': meta.get('finished_at') if meta else None,
        'max_count': max_count,
        'dispatched': dispatched,
        'until_hm': until_hm,
        'until_ts': until_ts,
        'until_at': until_at,
        'until_source': until_source,
        'remaining': remaining,
        'tz': tz,
        'skip_on_stop': meta.get('skip_on_stop') if meta else None,
        'mode': meta.get('mode') if meta else None,
        'condition': format_condition(max_count, dispatched, until_hm, until_at, tz, until_source) if meta else None,
        'running_pid': running_pid,
        'coordinator_alive': bool(coord_pid),
        'service_alive': bool(svc_pid),
        'service_pid': svc_pid,
        'state': state_lines,
        'stop_requested': stop_requested,
        'stop_code': stop_code,
        'stop_reason': stop_reason,
        'stop_conditions': stop_conditions,
        'wait_reason': wait_reason,
        'wait_until_at': wait_until_at,
        'recovery_attempts': recovery_attempts,
        'next_recovery_at': next_recovery_at,
        'backoff_min': bo_min,
        'barrier_notice': barrier_notice_of(relay_dir, lanes),
        'queue_diagnosis': queue_diagnosis.lines_of(relay_dir),
        'queue_advice': advice['lines'],
        'queue_advice_panel': advice['panel'],
        'queue_events': queue_events.recent(relay_dir),
        'done_status': done_status_view.build_view(relay_dir),
        'lanes': lanes,
        'next': nxt,
        'done': done_recent,
        'queue_next': [queue_view.format_item(x) for x in waiting],
        'queue_stopped': [queue_view.format_item(x) for x in stopped],
        'queue_stopped_count': len(stopped),
        'failed_items': queue_view.failed_items(stopped),
        'queue_done_count': len(done),
        **_loop_usage_field(relay_dir, todo, done, stopped),
        **inbox_info,
    }


def write(relay_dir, repo=None):
    if repo:
        try:
            hearings.refresh_hearings_cache(relay_dir, repo)
        except Exception:
            pass
    data = snapshot(relay_dir)
    out = f'{relay_dir}/dashboard-now.js'
    tmp = f'{out}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write('window.RELAY_NOW = ' + json.dumps(data, ensure_ascii=False) + ';\n')
    os.replace(tmp, out)
    return out


if __name__ == '__main__':
    args = sys.argv[1:]
    if not args:
        sys.exit(__doc__)
    proj = args[0]
    repo_arg = None
    i = 1
    while i < len(args):
        if args[i] == '--repo' and i + 1 < len(args):
            repo_arg = args[i + 1]
            i += 2
        elif args[i].startswith('--repo='):
            repo_arg = args[i].split('=', 1)[1]
            i += 1
        else:
            sys.exit(__doc__)
    print(write(f'{HOME_DIR}/{proj}', repo=repo_arg))
