"""queue の直し方の提案（relay-advice summary）の件数を読む。dashboard と status が同じ文を出す。"""
import json
import os
import subprocess
import sys

ADVICE = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'bin', 'relay-advice')


def lines_of(relay_dir):
    """表示用の行。提案の記録がない（有効にしていない）案件では、何も起動せず空を返す。"""
    if not os.path.isdir(os.path.join(relay_dir, 'log', 'queue-advice')):
        return []
    try:
        out = subprocess.run(
            [sys.executable, ADVICE, 'summary', relay_dir],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=True, timeout=10,
        ).stdout
        return [str(x) for x in json.loads(out)['lines']]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return ['queue の直し方の提案を読めない（queue-advice で確かめる）']
