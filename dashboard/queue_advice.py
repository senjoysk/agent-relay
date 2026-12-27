"""queue の直し方の提案（relay-advice summary）を読む。dashboard と status が同じ文を出す。"""
import html
import json
import os
import subprocess
import sys

ADVICE = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'bin', 'relay-advice')
VISIBLE = 5


def view_of(relay_dir):
    """{'lines': 未判断の件数など（いま・全案件一覧・status）, 'panel': 案件ページの「キューの調整」}。
    提案の記録がない（有効にしていない）案件では、何も起動しない。"""
    if not os.path.isdir(os.path.join(relay_dir, 'log', 'queue-advice')):
        return {'lines': [], 'panel': {'state': 'none', 'lines': ['記録なし（config に QUEUE_ADVICE=1 と書いた案件だけ、必要なときに Claude がキューの直し方を提案する）'], 'rows': []}}
    try:
        out = json.loads(subprocess.run(
            [sys.executable, ADVICE, 'summary', relay_dir],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=True, timeout=10,
        ).stdout)
        return {'lines': [str(x) for x in out['lines']], 'panel': out['panel']}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        text = 'キューの直し方の提案を読めない（queue-advice で確かめる）'
        return {'lines': [text], 'panel': {'state': 'error', 'lines': [text], 'rows': []}}


def lines_of(relay_dir):
    return view_of(relay_dir)['lines']


def html_of(panel):
    """build.py・serve.py の表示。build.py の renderAdvicePanel（JS）と同じ形にする。"""
    e = html.escape

    def ul(xs):
        return '<ul>' + ''.join(f'<li>{e(x)}</li>' for x in xs) + '</ul>'

    def row(r):
        return (f'<details data-key="{e(r["key"])}"><summary>{e(r["head"])}</summary>'
                + ''.join(f'<b>{e(s["t"])}</b>{ul(s["x"])}' for s in r['sections']) + '</details>')

    rows = panel['rows']
    head = ''.join(row(r) for r in rows[:VISIBLE])
    rest = rows[VISIBLE:]
    tail = (f'<details class="fold-more"><summary>前の{len(rest)}件</summary>'
            f'{"".join(row(r) for r in rest)}</details>') if rest else ''
    return ul(panel['lines']) + head + tail
