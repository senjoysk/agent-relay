"""queue の整合性の異常（relay-ops queue-diagnose）を読む。dashboard と status が同じ文を出す。"""
import json
import os
import subprocess
import sys

OPS = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'bin', 'relay-ops')


def lines_of(relay_dir):
    """異常の表示用の行。なければ空。調べられなければ、その旨の1行（中身は出さない）。"""
    try:
        out = subprocess.run(
            [sys.executable, OPS, 'queue-diagnose', relay_dir],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=True, timeout=10,
        ).stdout
        return [str(x) for x in json.loads(out)['lines']]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return ['queue の整合性を調べられない（queue-check で確かめる）']
