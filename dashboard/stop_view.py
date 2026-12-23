#!/usr/bin/env python3
"""停止の印（<案件>/stop）の読み書きと、停止まわりの言葉。bin/relay-service・bin/agent-relay・dashboard・desk.py が使う。

止まり方は2つ（README「止まり方」）：
- drain＝終わったら停止（agent-relay <案件> stop）。新しい項目を配らず、作業中の項目を main に入れてレーンを空けてから止まる
- now＝すぐ停止（agent-relay <案件> stop --now）。会話・検証・レビューをその場で止め、続きをレーンに残す

印のファイルは1行目が種類、2行目が頼まれた時刻（Unix 秒）。中身が空・知らない語の印（古い版・手で置いたもの）は drain、
時刻がなければファイルの更新時刻とみなす。now は drain に戻さない。1行目の読み方は bin/agent-relay の stop_now_requested とそろえる。

  stop_view.py left <案件のフォルダ>     … レーンに残っている項目と段階を1行で出す（なければ何も出さない）
"""
import datetime
import fcntl
import os
import re
import sys
import time

LABELS = {'drain': '終わったら停止', 'now': 'すぐ停止'}
COMMANDS = {'drain': 'stop', 'now': 'stop --now'}

STAGES = {
    'fixing': '取り込みの直し（会話）',
    'reviewing': 'レビュー（Codex）',
    'review_fixing': 'レビュー指摘の直し（会話）',
    'review_stopped': 'レビューで止まった項目の退避',
    'merging': '取り込み（rebase・検証）',
    'merged': '取り込み済み・後始末の前',
    'finished': '会話は終わり・後始末の前',
}


def _read(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
    except OSError:
        return ''


def read_mark(d):
    """停止の印 {'kind', 'epoch', 'at'}。なければ None。"""
    path = os.path.join(d, 'stop')
    try:
        epoch = int(os.path.getmtime(path))
    except OSError:
        return None
    lines = _read(path).splitlines()
    kind = 'now' if lines and lines[0].strip() == 'now' else 'drain'
    if len(lines) > 1 and re.fullmatch(r'\d{1,11}', lines[1].strip()):
        epoch = int(lines[1])
    return {'kind': kind, 'epoch': epoch, 'at': datetime.datetime.fromtimestamp(epoch).strftime('%Y-%m-%d %H:%M:%S')}


def write_mark(d, kind, epoch=None):
    """印を置き、(いまの印, 前からあった印か None) を返す。同じ種類の重ねと、now のあとの drain では書き換えない。"""
    fd = os.open(os.path.join(d, 'stop.lock'), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)   # 同時に頼まれたときに now を drain で上書きしない
        before = read_mark(d)
        if before is None or (before['kind'], kind) == ('drain', 'now'):
            path = os.path.join(d, 'stop')
            tmp = f'{path}.{os.getpid()}.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(f'{kind}\n{int(time.time() if epoch is None else epoch)}\n')
            os.replace(tmp, path)
        return read_mark(d) or {'kind': kind, 'epoch': 0, 'at': ''}, before
    finally:
        os.close(fd)


def left_items(d):
    """レーンにある項目 [{'lane', 'item', 'stage', 'why'}]。後始末が済んだものは入れない。why は止まるときに残した理由。"""
    base = os.path.join(d, 'lanes')
    try:
        names = sorted((n for n in os.listdir(base) if n.isdigit()), key=int)
    except OSError:
        return []
    out = []
    for n in names:
        ld = os.path.join(base, n)
        item, phase = _read(os.path.join(ld, 'item')).strip(), _read(os.path.join(ld, 'phase')).strip()
        if not item or phase == 'reaped':
            continue
        if phase == 'held' or os.path.exists(os.path.join(ld, 'HOLD')):
            stage = 'HOLD（人が見る）'
        elif os.path.exists(os.path.join(ld, 'waiting_merge')):
            stage = '取り込み待ち'
        else:
            stage = STAGES.get(phase, '作業（会話）')
        out.append({'lane': int(n), 'item': item, 'stage': stage, 'why': _read(os.path.join(ld, 'left_why')).strip()})
    return out


def left_text(items):
    return '・'.join(f"レーン{x['lane']} {x['item']}（{x['stage']}" + (f"：{x['why']}" if x['why'] else '') + '）' for x in items)


def request_text(kind, at):
    """「終わったら停止（10:00 に依頼）」の形。"""
    return LABELS.get(kind, LABELS['drain']) + (f'（{at} に依頼）' if at else '')


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] != 'left':
        sys.exit(__doc__)
    text = left_text(left_items(sys.argv[2]))
    if text:
        print(text)
