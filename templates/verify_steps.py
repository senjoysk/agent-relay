"""案件ごとにコマンドと入力・成果物の列挙を実装する例。毎回新しくビルドする。
focus/full はビルドなしで実行し、正常終了時に RELAY_REPORT に
{"passed":1,"failed":0,"complete":true} の形式で実際の集計を書く。
inputs はソース・依存定義・設定等を毎回再列挙し、outputs は全成果物を返す。
ログは作業ツリー外の非公開ディレクトリに保存し、再表示にはそのファイルを読む。
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


def snapshot(files):
    result = {}
    for name in files():
        path = Path(name).resolve(strict=True)
        with path.open('rb') as stream:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(65536), b''):
                digest.update(chunk)
        result[path] = digest.digest()
    if not result:
        raise ValueError("empty manifest")
    return result


def verify(commands, inputs, outputs, log_root):
    root = Path.cwd().resolve()
    run = Path(tempfile.mkdtemp(dir=log_root)).resolve()
    print(f'log={run}', flush=True)
    source = snapshot(inputs)
    for stage in ('build', 'focus', 'full'):
        if stage != 'build' and (Path.cwd().resolve() != root or
                                 source != snapshot(inputs) or artifacts != snapshot(outputs)):
            raise ValueError('inputs or artifacts changed')
        report = run / (stage + '.json')
        with (run / (stage + '.log')).open('xb') as log:
            subprocess.run(commands[stage], cwd=root, check=True, stdout=log,
                           stderr=subprocess.STDOUT, env=dict(os.environ, RELAY_REPORT=str(report)))
        if stage == 'build':
            artifacts = snapshot(outputs)
            continue
        data = json.loads(report.read_text())
        if not (data['complete'] is True and type(data['passed']) is int and data['passed'] > 0
                and type(data['failed']) is int and data['failed'] == 0):
            raise ValueError('no confirmed pass: ' + stage)
    if source != snapshot(inputs) or artifacts != snapshot(outputs):
        raise ValueError('inputs or artifacts changed')
    return run
