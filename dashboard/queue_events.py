"""queue の最近の変化（bin/relay-queue-events の記録）を読む。now.py・build.py・serve.py が同じ文を出す。

記録にある値は、決めた形のもの（番号・時刻・処理の名前）だけを使う。
"""
import html
import importlib.machinery
import importlib.util
import json
import os
import re
import sys

BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'bin', 'relay-queue-events')
TAIL_BYTES = 256 << 10
LIMIT = 20
VISIBLE = 5
MAX_NUMBERS = 10
BY = {'edit': 'queue-edit', 'optimize': 'queue-optimize', 'finish': '区切りの後始末', 'upkeep': 'memory の棚卸し', 'advice': 'queue-advice（自動反映）', 'unknown': '変更元不明'}


def _load():
    loader = importlib.machinery.SourceFileLoader('relay_queue_events', BIN)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    old, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old
    return module


EV = _load()


def _row(ev):
    """1件を画面の1行にする。形が違えば None。"""
    if not isinstance(ev, dict) or ev.get('by') not in BY or not re.fullmatch(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d', str(ev.get('at'))):
        return None
    change = {}
    for kind in EV.KINDS:
        ids = ev.get(kind, [])
        if not isinstance(ids, list):
            return None
        ids = [i for i in ids if isinstance(i, str) and (i == EV.BLANK or re.fullmatch(r'Q\d+', i))]
        if ids:
            change[kind] = ids
    change['reordered'] = ev.get('reordered') is True
    text = EV.describe(change, MAX_NUMBERS)
    if not text:
        return None
    by, item = BY[ev['by']], str(ev.get('item', ''))
    if item == 'inbox' or re.fullmatch(r'Q\d+', item):
        by += f'（{item}）'
    if ev.get('startup') is True:
        by += '（止まっていた間）'
    return {'at': ev['at'], 'by': by, 'text': text}


def recent(relay_dir, limit=LIMIT):
    """{'state': none|error|ok, 'rows': 新しい順, 'note': 行の前に出す文}"""
    folder = os.path.join(relay_dir, 'log', 'queue-events')
    path = os.path.join(folder, 'events.jsonl')
    try:
        try:
            with open(path, 'rb') as f:
                size = f.seek(0, os.SEEK_END)
                f.seek(max(0, size - TAIL_BYTES))
                lines = f.read().split(b'\n')
        except FileNotFoundError:
            try:
                os.stat(os.path.join(folder, 'last.json'))
            except FileNotFoundError:
                return {'state': 'none', 'rows': [], 'note': '記録なし（この機能が入ってから、キューの変更も見回りもまだない）'}
            size, lines = 0, []
    except OSError:
        return {'state': 'error', 'rows': [], 'note': '変更の履歴を読めない（log/queue-events/ を確かめる）'}
    if size > TAIL_BYTES:
        lines = lines[1:]
    rows, bad = [], 0
    for raw in reversed([x for x in lines if x.strip()]):
        if len(rows) >= limit:
            break
        try:
            row = _row(json.loads(raw.decode('utf-8')))
        except ValueError:
            row = None
        if row:
            rows.append(row)
        else:
            bad += 1
    if bad and not rows:
        return {'state': 'error', 'rows': [], 'note': '変更の履歴を読めない（log/queue-events/events.jsonl が壊れている）'}
    note = f'読めない行が {bad} 件ある（その分は出していない）' if bad else '' if rows else '0 件（記録を始めてから変更なし）'
    return {'state': 'ok', 'rows': rows, 'note': note}


def html_of(data):
    """build.py・serve.py の表示。build.py の renderQueueEvents（JS）と同じ形にする。"""
    e = html.escape
    note = f'<p><small>{e(data["note"])}</small></p>' if data['note'] else ''
    rows = data['rows']
    if not rows:
        return note
    li = lambda r: f'<li><small>{e(r["at"])}　{e(r["by"])}</small>　{e(r["text"])}</li>'
    head = ''.join(li(r) for r in rows[:VISIBLE])
    rest = rows[VISIBLE:]
    tail = (f'<details class="fold-more"><summary>前の{len(rest)}件</summary>'
            f'<ul>{"".join(li(r) for r in rest)}</ul></details>') if rest else ''
    return f'{note}<ul>{head}</ul>{tail}'
