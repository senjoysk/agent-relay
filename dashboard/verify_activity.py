"""取り込み中の検証（VERIFY_CMD）の「最終出力時刻」を、レーン n の現在の試行にだけ結び付けて返す。

dashboard/now.py と bin/relay-service status が同じ判定を使う（読み取り専用・検証の中身は読まない）。
  新版：bin/agent-relay の verify_attempt が実行前に lanes/N/verify_active を書き、終了時に空にする（空＝無効）。
        項目・レーン・試行・ログの場所が現在のレーンと一致し、取り込み開始（phase）より新しいときだけ採る。
  旧版：verify_active がない稼働中のとき、phase=merging の開始後に作られた verify-LN.*/ が
        ちょうど1つで、その最大の試行の N.log が終了前（N.meta なし）なら、その時刻を採る。
        複数・作成時刻不明（birthtime なし）・終了済みは推測せず None（呼び出し側は会話ログ時刻と明記する）。
返り値：検証中でない／特定できない → None。特定できた → dict(
  out_at=最終出力の epoch か None（空ログ＝まだ出力なし）, attempt=試行番号, source='marker'|'legacy')
"""
import glob
import os
import re

_SESS = re.compile(r'^verify-L(\d+)\.[A-Za-z0-9]+$')


def _read(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
    except OSError:
        return ''


def newest_log(relay_dir, n):
    """いまの項目のログ。ワーカーは lanes/N/logs に作業のログを書く（配った直後、作業ツリーを整える間はまだない）。
    起こし直しのログは会話が終わってから logs に足されるので、最初のログより後に始まった -fix のログも候補にする"""
    logs = [l for l in _read(f'{relay_dir}/lanes/{n}/logs').splitlines() if l.strip()]
    if not logs:
        return None
    first = os.path.basename(logs[0])
    cands = logs + [f for f in glob.glob(f'{relay_dir}/log/*-L{n}-fix*.jsonl') if os.path.basename(f) >= first]
    cands = [f for f in cands if os.path.exists(f)]
    return max(cands, key=os.path.getmtime) if cands else None


def _out_at(log):
    """N.log の最終出力時刻。空ログ・読めないものは None（作成時刻で水増ししない）。"""
    try:
        st = os.stat(log, follow_symlinks=False)
    except OSError:
        return None
    return st.st_mtime if st.st_size > 0 else None


def _marker(proj_dir, n, item, phase_mtime):
    path = os.path.join(proj_dir, 'lanes', str(n), 'verify_active')
    try:
        if os.path.islink(path) or os.stat(path).st_mtime < phase_mtime:
            return None
    except OSError:
        return None
    kv = {}
    for line in _read(path).splitlines():
        k, _, v = line.partition('=')
        kv[k] = v
    if kv.get('item') != item or kv.get('lane') != str(n) or not re.fullmatch(r'[1-9]\d*', kv.get('attempt', '')):
        return None
    # 記録の log= の文字列（ホームの正規化の違いで食い違う）は信用せず、セッション名と試行番号から組み立てる
    sess = os.path.basename(os.path.dirname(kv.get('log', '')))
    m = _SESS.match(sess)
    if not m or m.group(1) != str(n):
        return None
    log = os.path.join(proj_dir, 'log', sess, f"{kv['attempt']}.log")
    if os.path.basename(kv.get('log', '')) != f"{kv['attempt']}.log" or os.path.islink(log):
        return None
    return {'out_at': _out_at(log), 'attempt': int(kv['attempt']), 'source': 'marker'}


def _legacy(proj_dir, n, phase_mtime):
    cands = []
    for d in glob.glob(os.path.join(proj_dir, 'log', f'verify-L{n}.*')):
        try:
            born = os.stat(d, follow_symlinks=False).st_birthtime
        except (OSError, AttributeError):
            return None  # 作成時刻が取れない環境では現試行かを判定できない
        if os.path.isdir(d) and not os.path.islink(d) and born >= phase_mtime:
            cands.append(d)
    if len(cands) != 1:
        return None
    logs = [p for p in glob.glob(os.path.join(cands[0], '[0-9]*.log')) if re.fullmatch(r'\d+\.log', os.path.basename(p))]
    if not logs:
        return None
    cur = max(logs, key=lambda p: int(os.path.basename(p)[:-4]))
    if os.path.exists(cur[:-4] + '.meta'):
        return None  # その試行は終わっている（次の試行はまだ）
    return {'out_at': _out_at(cur), 'attempt': int(os.path.basename(cur)[:-4]), 'source': 'legacy'}


def current(proj_dir, n, item, phase, lane_running):
    """レーン n が実際に動いていて phase=merging のときだけ判定する。別項目・停止中・待機中は None。"""
    if not (lane_running and item and phase == 'merging'):
        return None
    try:  # 判定の失敗（壊れた記録など）で表示全体を止めない
        return _current(proj_dir, n, item)
    except Exception:
        return None


def _current(proj_dir, n, item):
    try:
        # 再開（pid の書き直し）や取り込み開始（phase）より前の記録・セッションは、前の実行の残りとして捨てる
        phase_mtime = max(os.stat(os.path.join(proj_dir, 'lanes', str(n), f)).st_mtime for f in ('phase', 'pid'))
    except OSError:
        return None
    # 新版の終了済み・不一致の記録を旧版の未完了ログとして拾い直さない。
    if os.path.lexists(os.path.join(proj_dir, 'lanes', str(n), 'verify_active')):
        return _marker(proj_dir, n, item, phase_mtime)
    return _legacy(proj_dir, n, phase_mtime)


def label(info, now_epoch, conv_epoch):
    # CLI・dashboard 共通の文言（会話ログは秒・分の同じ書式）
    """画面用の1文。検証の生ログは出さない。info は current() の返り値（None 不可）。"""
    def ago(ep):
        s = max(0, int(now_epoch - ep))
        return f'{s}秒前' if s < 60 else f'{s // 60}分前'
    out = f"検証の最終出力 {ago(info['out_at'])}" if info['out_at'] is not None else '検証の出力はまだない'
    conv = f"会話ログ {ago(conv_epoch)}" if conv_epoch is not None else '会話ログなし'
    return f"検証中（試行{info['attempt']}）・{out}・{conv}"
